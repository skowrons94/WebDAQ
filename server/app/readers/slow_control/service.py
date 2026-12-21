"""
Slow control: vacuum gauges and pumps on serial ports, read on a cadence and
told what to do only when a person asks.

The devices are listed in the experiment's conf/slow_control.json. Each
enabled one is read by a thread of its own, so a slow or silent device never
delays another. What it reads is kept in memory (the last value and a few
hours of history), written to the experiment's metric store or Graphite under
``slowcontrol.<device>.<reading>`` (services/metrics.py) when the reading is
marked for it, and so offered to stats.csv and to the alert rules.

Rules that do not bend:
* losing contact never sends anything: the thread only reads, and closes
  the port when the device stops answering;
* a command is sent once, never retried, and only to a device that answered
  in the last three poll periods;
* every command goes through the route, which the audit log records with
  the account that asked.

Drivers (registry.py: built in and plug-ins), simulators and the port layer:
beside this file. routes.py is what the pages call.
"""

import logging
import os
import re
import threading
from contextlib import contextmanager
import time
import uuid
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from . import daqmx, interlocks, protection, registry, transport
from .checks import _check_label, _config, _serial_settings, _watchdog_fits
from .commands import Commands
from .scheme import check as scheme_check
from .base import DeviceBusy, DeviceError, DeviceRefused, SerialSettings
from .. import sink
from ...utils.serial_ports import identity

logger = logging.getLogger(__name__)

CONF_FILE = os.path.join('conf', 'slow_control.json')
METRIC_ROOT = 'slowcontrol'
MIN_POLL_S, MAX_POLL_S, DEFAULT_POLL_S = 1.0, 3600.0, 2.0
STALE_POLLS = 3                     # a device older than this many polls is not commanded
HISTORY_S = 6 * 3600                # what is kept in memory per reading
MAX_DEVICES = 50
MAX_LABEL = 60
DISCOVERY_TIMEOUT_S = 0.3
# Kinds written to the metric store unless switched off: numbers worth a trend.
TREND_KINDS = ('pressure', 'speed', 'temperature', 'power', 'current', 'voltage')
# Serial devices only: ttyUSB0, ttyS1, ttyACM0, cu.usbserial-…, the stable
# /dev/serial/by-id/… names, COM ports, and the simulated ones.
_PORT_NAME = re.compile(r'^(/dev/(tty[\w.-]{1,40}|cu\.[\w.-]{1,60}|rfcomm\d{1,3}|'
                        r'serial/by-(id|path)/[\w.:+-]{1,120})|(?i:COM)\d{1,3}|\\\\\.\\(?i:COM)\d{1,3}|'
                        r'sim:[a-z0-9_]+:\d{1,2}|(socket|rfc2217)://[A-Za-z0-9.-]{1,253}:\d{1,5}|'
                        r'daqmx:[A-Za-z0-9._-]{1,64})$')
# How long stopping a device waits for its reading thread to finish.
JOIN_S = 5.0


def port_name_ok(port: str) -> bool:
    return bool(_PORT_NAME.match(port)) and '..' not in port



# How long a page's command or probe waits for a port that a reader holds:
# a device that stopped answering must not hold the request for good.
PORT_WAIT_S = 10.0


@contextmanager
def _port_for_request(port: str, wait_s: Optional[float] = None):
    lock = transport.port_lock(port)
    if not lock.acquire(timeout=PORT_WAIT_S if wait_s is None else wait_s):
        raise SlowControlError(f'{port} is busy: a device on it does not answer. Nothing was sent.', 409)
    try:
        yield
    finally:
        lock.release()


class SlowControlError(ValueError):
    """A refusal with a message for the person at the screen, and its HTTP status."""

    def __init__(self, message: str, status: int = 400, code: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.code = code


def slug(text: str) -> str:
    s = re.sub(r'[^a-z0-9]+', '_', str(text or '').lower()).strip('_')
    return s[:40] or 'x'


class _Runtime:
    """What the server knows about one device while it runs."""

    def __init__(self):
        self.values: Dict[str, Dict[str, Any]] = {}
        self.history: Dict[str, Deque[Tuple[float, float]]] = {}
        self.last_ok: Optional[float] = None
        self.error: Optional[str] = None
        self.connected = False
        self.thread: Optional[threading.Thread] = None
        self.stop = threading.Event()
        self.last_action: Optional[Dict[str, Any]] = None
        # Held by another computer: not read, nor tried again, until Connect.
        self.busy = False
        # Given back by Release (busy too): shown as such, not "in use elsewhere".
        self.released = False


class Manager(Commands):
    def __init__(self, path: str = CONF_FILE, clock: Callable[[], float] = time.time,
                 write_metrics: Optional[Callable[[List[Tuple[str, float, float]]], Any]] = None):
        self.path = path
        self.clock = clock
        self._write_metrics = write_metrics
        self.lock = threading.RLock()
        self.devices: List[Dict[str, Any]] = []
        # A drawing of the setup (scheme.py), or None.
        self.scheme: Optional[Dict[str, Any]] = None
        self.runtime: Dict[str, _Runtime] = {}
        self.running = False
        self._metric_failures = 0
        self.discovery: Dict[str, Any] = {'state': 'idle', 'found': [], 'tried': 0, 'total': 0, 'message': ''}
        self.load_error: Optional[str] = None
        self.unloaded: List[Dict[str, Any]] = []     # stored devices that could not be loaded: kept as they are
        self.load_notes: List[str] = []              # what an older stored setup had that is read otherwise now
        self.unloaded_why: Dict[str, str] = {}       # label of a stored device not loaded -> why
        self.retired: Dict[str, str] = {}            # name -> id of one taken out unloaded (see add)
        # Conditions an older stored setup had with a word its reading never
        # shows, as they were loaded: judged "cannot be told", and not refused
        # when other rules are saved. Changed, they are judged as any other.
        self.grandfathered: Dict[str, Dict[str, str]] = {}   # device id -> condition key -> its note
        self.loading: Optional[int] = None           # the thread loading a setup file (see setups.load)
        self.guard = protection.Guard(self)          # the trips
        self._load()

    # ── The file ────────────────────────────────────────────────────────────
    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        # Cut short by a crash: set aside (never overwritten by the next save),
        # the last good copy restored, and reported (utils/conf_files.py).
        from ...utils import conf_files
        stored = conf_files.load_json(
            self.path, {'devices': []}, what='the slow-control devices',
            validate=lambda d: None if isinstance(d, dict) and isinstance(d.get('devices', []), list)
            else 'not a list of devices')
        if isinstance(stored, dict) and stored.get('scheme') is not None:
            try:
                self.scheme = scheme_check(stored['scheme'])
            except ValueError as e:
                logger.warning(f'slow control: the stored scheme was set aside: {e}')
        devices = stored.get('devices') if isinstance(stored, dict) else None
        for raw in devices or []:
            try:
                self.devices.append(self._clean_stored(raw))
            except (SlowControlError, TypeError, ValueError, KeyError) as e:
                # Not run, but never lost: written back as it was at every save
                # (an upgrade with stricter checks must not erase a setup).
                self.unloaded.append(raw)
                self.unloaded_why[str(raw.get('label') if isinstance(raw, dict) else '?')] = str(e)[:300]
                logger.error(f'slow control: a stored device is not loaded (kept in the file as it is): {e}')
                self.load_error = f'A stored device is not loaded: {e}'[:300]
        # Rules naming other devices' words an older version accepted: kept as
        # written, "cannot be told", said on the page (as their own-word kin).
        # A device named that is not here (one not loaded, say) is spared the same way.
        for p in interlocks.foreign_word_problems(self, self.devices, self.grandfathered, missing=True):
            self.grandfathered.setdefault(p['device_id'], {})[p['key']] = (
                f"{p['text']}: {interlocks.spared_note(p['text'])}")
        for d in self.devices:
            self.runtime[d['id']] = _Runtime()
        if isinstance(stored, dict):
            self.guard.restore(stored.get('trips'))
            if isinstance(stored.get('retired'), dict):
                self.retired = {str(k)[:60]: str(v)[:16] for k, v in stored['retired'].items()}

    def _clean_stored(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(raw, dict) or registry.get(str(raw.get('driver'))) is None:
            raise SlowControlError('unknown driver')
        device_id = str(raw.get('id') or uuid.uuid4().hex[:8])[:16]
        label = str(raw.get('label') or raw['driver'])[:MAX_LABEL]
        found: Dict[str, str] = {}                  # its old conditions spared, with their notes
        config = _config(registry.get(raw['driver']), raw.get('config'), stored=True,
                         notes=self.load_notes, who=label, kept=found)
        self.grandfathered.setdefault(device_id, {}).update({k: f'{label}: {v}' for k, v in found.items()})
        return {'id': device_id,
                'label': label,
                'driver': raw['driver'], 'port': str(raw.get('port') or ''),
                'address': raw.get('address'), 'serial': dict(raw.get('serial') or {}),
                'poll_s': _poll(raw.get('poll_s', DEFAULT_POLL_S)),
                'enabled': bool(raw.get('enabled', True)), 'info': dict(raw.get('info') or {}),
                'readings': {str(k): dict(v) for k, v in (raw.get('readings') or {}).items() if isinstance(v, dict)},
                'config': config}

    def _save(self) -> None:
        # Whole or not at all, and kept as the last good copy (.bak).
        from ...utils import conf_files
        stored: Dict[str, Any] = {'devices': self.devices + self.unloaded}
        if self.scheme is not None:
            stored['scheme'] = self.scheme
        if self.retired:
            stored['retired'] = self.retired
        latched = self.guard.latched()
        if latched:
            stored['trips'] = latched           # a trip waiting for its acknowledgement survives a restart
        conf_files.save_json(self.path, stored, indent=2)

    def set_scheme(self, raw: Any) -> Optional[Dict[str, Any]]:
        """A new scheme (checked), or None to have none."""
        try:
            cleaned = None if raw is None else scheme_check(raw)
        except (ValueError, TypeError) as e:
            raise SlowControlError(f'Scheme: {e}')
        with self.lock:
            self.scheme = cleaned
            self._save()
        return cleaned

    # ── Running ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        with self.lock:
            self.running = True
            for d in self.devices:
                if d['enabled']:
                    self._start_device(d)
        self.guard.start()

    def stop(self) -> None:
        with self.lock:
            self.running = False
            self.guard.halt()
            threads = [self._signal_stop(d['id']) for d in self.devices]
        self._join(threads)

    def _start_device(self, device: Dict[str, Any]) -> None:
        """A reading thread for the device, unless one is already reading it.
        A thread told to stop may still be finishing its read: a new one is
        started all the same; each holds (and gives back) its own handle on
        the port, so the two never get in each other's way."""
        rt = self.runtime.setdefault(device['id'], _Runtime())
        if rt.thread and rt.thread.is_alive() and not rt.stop.is_set():
            return
        rt.stop = threading.Event()
        rt.thread = threading.Thread(target=self._loop, args=(device['id'], device['port'], rt.stop),
                                     name=f"slowcontrol-{device['id']}", daemon=True)
        rt.thread.start()

    def _signal_stop(self, device_id: str) -> Optional[threading.Thread]:
        """Tell the device's thread to stop (call with self.lock held); join it
        after letting go of the lock, since the thread takes it too."""
        rt = self.runtime.get(device_id)
        if rt is None:
            return None
        rt.stop.set()
        rt.connected = False
        return rt.thread

    @staticmethod
    def _join(threads) -> None:
        for thread in threads:
            if thread is not None and thread is not threading.current_thread():
                thread.join(JOIN_S)

    def _loop(self, device_id: str, port: str, stop: threading.Event) -> None:
        """Read the device until told to stop. The thread owns its handle on
        the port and gives it back on the way out, whatever happened."""
        held = [False]
        try:
            while not stop.is_set():
                started = time.monotonic()
                device = self.get(device_id)
                if device is None or not device['enabled']:
                    return
                rt = self.runtime.get(device_id)
                if rt is not None and rt.busy:
                    stop.wait(device['poll_s'])     # waits for a person (connect)
                    continue
                try:
                    self._read(device, held, stop)
                except Exception:       # never let one bad read end the thread
                    logger.exception(f"slow control: {device.get('label')}: reading failed")
                stop.wait(max(0.05, device['poll_s'] - (time.monotonic() - started)))
        finally:
            if held[0]:
                with transport.port_lock(port):
                    transport.release(port)

    def _settings(self, device: Dict[str, Any]) -> SerialSettings:
        return registry.get(device['driver']).serial.merged(device.get('serial'))

    def _driver_on(self, device: Dict[str, Any], link):
        return registry.get(device['driver'])(link, device.get('address'), device.get('info'),
                                              device.get('config'))

    def poll(self, device_id: str) -> None:
        """Read one device once, not keeping the port open (tests call it)."""
        device = self.get(device_id)
        if device is None or device_id not in self.runtime:
            return
        held = [False]
        try:
            self._read(device, held, None)
        finally:
            if held[0]:
                with transport.port_lock(device['port']):
                    transport.release(device['port'])

    def _read(self, device: Dict[str, Any], held: List[bool], stop: Optional[threading.Event]) -> None:
        """One read. `held[0]`: whether the caller holds a reference on the
        port; it takes one when it has none, and gives it back on any error,
        so a port that misbehaves is opened afresh at the next read."""
        rt = self.runtime.get(device['id'])
        if rt is None:
            return
        port = device['port']
        points: List[Tuple[str, float, float]] = []
        with transport.port_lock(port):
            if stop is not None and stop.is_set():
                return                  # told to stop while waiting: do not open again
            try:
                link = transport.link_of(port) if held[0] else None
                if link is None:
                    link = transport.acquire(port, self._settings(device))
                    held[0] = True
                driver = self._driver_on(device, link)
                read = driver.read()
            except Exception as e:
                expected = isinstance(e, (DeviceError, DeviceRefused, OSError))
                if not expected:
                    logger.exception(f"slow control: {device['label']}: unexpected error")
                elif rt.connected or rt.error != str(e):
                    logger.warning(f"slow control: {device['label']}: {e}")
                rt.error = (str(e) if expected else f'Unexpected error: {e}')[:300]
                rt.connected = False
                rt.busy = isinstance(e, DeviceBusy)
                # Given back: opened again at the next read. Nothing is sent meanwhile.
                if held[0]:
                    transport.release(port)
                    held[0] = False
                return
            # Kept with the port still held: a command (which takes the port)
            # never sees, nor is overtaken by, a value read before it.
            now = self.clock()
            with self.lock:
                if stop is not None and stop.is_set():
                    return              # switched off or removed meanwhile: not "answering"
                if self.get(device['id']) is not device:
                    return              # its setup changed meanwhile: read on the old one, not kept
                self._keep(device, rt, driver, read, now, points)
        if points:
            self._push(points)

    def _keep(self, device, rt, driver, read, now, points) -> None:
        """Store one read's values (called with the port and self.lock held)."""
        rt.last_ok, rt.error, rt.connected = now, None, True
        specs = {r.id: r for r in driver.readings()}
        for rid, v in read.items():
            v = dict(v, at=now)
            rt.values[rid] = v
            number = v.get('value')
            # A gauge below or above its range reports the end of its range:
            # that bound is kept (stats.csv then says "at most 5e-4", not 0,
            # and "sends no data" stays quiet). Alert rules know the gauge is
            # out of range (alarm_sources.slow_control_reading), so the bound
            # is never taken for the pressure there.
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                hist = rt.history.setdefault(rid, deque(maxlen=self._history_len(device)))
                hist.append((now, float(number)))
                spec = specs.get(rid)
                if spec and self._reading_flag(device, spec, 'graphite'):
                    points.append((self.metric_path(device, rid, spec.label), float(number), now))

    def _renamed(self, old: str, new: str) -> None:
        interlocks.follow_rename(self, old, new)

    def forget_readings(self, device_id: str) -> None:
        """Back to "never read": no command until the next read."""
        rt = self.runtime.get(device_id)
        if rt is not None:
            rt.values, rt.last_ok, rt.connected = {}, None, False

    def _history_len(self, device: Dict[str, Any]) -> int:
        return int(min(20000, max(100, HISTORY_S / device['poll_s'])))

    def _push(self, points: List[Tuple[str, float, float]]) -> None:
        try:
            if self._write_metrics is not None:
                self._write_metrics(points)
            else:
                from ...services import metrics
                metrics.write(points)
            self._metric_failures = 0
        except Exception as e:
            self._metric_failures += 1
            if self._metric_failures in (1, 10) or self._metric_failures % 100 == 0:
                logger.warning(f'slow control: values not stored ({self._metric_failures} times): {e}')

    # ── Readings: names, flags, paths ───────────────────────────────────────
    def _reading_flag(self, device: Dict[str, Any], spec, flag: str) -> bool:
        stored = device['readings'].get(spec.id, {})
        if flag in stored:
            return bool(stored[flag])
        if flag == 'graphite':
            return spec.kind in TREND_KINDS
        return False

    def reading_label(self, device: Dict[str, Any], rid: str, default: str) -> str:
        return str(device['readings'].get(rid, {}).get('label') or default)

    def metric_path(self, device: Dict[str, Any], rid: str, default_label: str) -> str:
        return f"{METRIC_ROOT}.{slug(device['label'])}.{slug(self.reading_label(device, rid, default_label))}"

    def _specs(self, device: Dict[str, Any]):
        cls = registry.get(device['driver'])
        return cls(None, device.get('address'), device.get('info'), device.get('config'))

    # ── What the pages read ─────────────────────────────────────────────────
    def get(self, device_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            for d in self.devices:
                if d['id'] == device_id:
                    return d
        return None

    def state_of(self, device: Dict[str, Any]) -> str:
        rt = self.runtime.get(device['id'])
        if not device['enabled']:
            return 'off'
        if rt is not None and rt.busy:
            # Held by another computer, or given back here: waits for Connect.
            return 'released' if rt.released else 'busy'
        if rt is None or rt.last_ok is None:
            return 'stale'                  # never answered: "No answer", not a fault of its own
        if rt.error:
            return 'error'
        return 'ok' if not self._stale(device) else 'stale'

    def _stale(self, device: Dict[str, Any]) -> bool:
        rt = self.runtime.get(device['id'])
        if rt is None or rt.last_ok is None:
            return True
        age = self.clock() - rt.last_ok
        # A clock set back makes the last read look new: not trusted either.
        return age < -1.0 or age > STALE_POLLS * device['poll_s'] + 1.0

    def describe(self, device: Dict[str, Any]) -> Dict[str, Any]:
        rt = self.runtime.get(device['id']) or _Runtime()
        driver = self._specs(device)
        cls = registry.get(device['driver'])
        readings = []
        words = driver.state_words() if hasattr(driver, 'state_words') else {}
        for spec in driver.readings():
            v = rt.values.get(spec.id, {})
            readings.append({'id': spec.id, 'label': self.reading_label(device, spec.id, spec.label),
                             'default_label': spec.label, 'unit': spec.unit, 'kind': spec.kind,
                             'value': v.get('value'), 'status': v.get('status'), 'text': v.get('text'),
                             'at': v.get('at'), 'words': sorted(words.get(spec.id) or []),
                             'graphite': self._reading_flag(device, spec, 'graphite'),
                             'stats': self._reading_flag(device, spec, 'stats'),
                             'metric': self.metric_path(device, spec.id, spec.label)})
        return {'id': device['id'], 'label': device['label'], 'driver': device['driver'],
                'driver_label': cls.label, 'kind': cls.kind, 'port': device['port'],
                'address': device.get('address'), 'serial': self._settings(device).as_dict(),
                'enabled': device['enabled'], 'poll_s': device['poll_s'], 'info': device.get('info') or {},
                'connected': rt.connected, 'last_ok': rt.last_ok, 'error': rt.error,
                'state': self.state_of(device), 'readings': readings,
                'read_only': bool((device.get('config') or {}).get('read_only')),
                'actions': [a.describe() for a in driver.actions()],
                # Commands a trip holds now (latched, or its danger there): refused, and why.
                'held': self._held(device, driver),
                # Trips whose danger is there now: what allowing commands releases at once.
                'trips_now': self.guard.dangers(device),
                'last_action': rt.last_action}

    def rules_naming(self, device_id: str) -> List[str]:
        return interlocks.rules_naming(self, device_id)

    def _held(self, device: Dict[str, Any], driver) -> Dict[str, str]:
        if not (device.get('config') or {}).get('protect'):
            return {}
        held = {}
        for a in driver.actions():
            why = self.guard.blocks(device['id'], a.id)
            if why:
                held[a.id] = why
        return held

    def list(self) -> List[Dict[str, Any]]:
        with self.lock:
            return [self.describe(d) for d in self.devices]

    def history(self, device_id: str, reading: str, minutes: float) -> List[Dict[str, float]]:
        device = self.get(device_id)
        if device is None:
            raise SlowControlError('No such device.', 404)
        rt = self.runtime.get(device_id)
        since = self.clock() - max(1.0, min(float(minutes), HISTORY_S / 60.0)) * 60.0
        with self.lock:
            points = list(rt.history.get(reading, [])) if rt else []
        return [{'t': t, 'v': v} for t, v in points if t >= since]

    def metrics_offered(self) -> List[Dict[str, Any]]:
        """Every numeric reading as a value for stats.csv and the alert rules."""
        out = []
        with self.lock:
            for d in self.devices:
                values = self.runtime[d['id']].values if d['id'] in self.runtime else {}
                for spec in self._specs(d).readings():
                    if spec.kind == 'state':
                        continue
                    # A gauge channel with nothing on it is not offered.
                    if (values.get(spec.id) or {}).get('status') == 'no_sensor':
                        continue
                    out.append({'metric': self.metric_path(d, spec.id, spec.label), 'device': d['id'],
                                'device_label': d['label'], 'reading': spec.id,
                                'label': f"{d['label']}: {self.reading_label(d, spec.id, spec.label)}",
                                'unit': spec.unit, 'kind': spec.kind,
                                'stored': self._reading_flag(d, spec, 'graphite')})
        return out

    def live_value(self, metric: str) -> Optional[Tuple[Optional[float], Optional[float]]]:
        """(value, time) of a reading by its metric path; None when this server
        does not know it or the device has gone quiet (which is "do not know")."""
        with self.lock:
            for d in self.devices:
                for spec in self._specs(d).readings():
                    if self.metric_path(d, spec.id, spec.label) != metric:
                        continue
                    if not d['enabled'] or self._stale(d):
                        return None
                    v = self.runtime[d['id']].values.get(spec.id) or {}
                    number = v.get('value')
                    if isinstance(number, (int, float)) and not isinstance(number, bool):
                        return float(number), v.get('at')
                    return None, None
        return None

    def reading_for(self, metric: str) -> Optional[Dict[str, Any]]:
        for m in self.metrics_offered():
            if m['metric'] == metric:
                return m
        return None

    def reading_by_id(self, device_id: str, reading_id: str) -> Optional[Dict[str, Any]]:
        """A reading by its device and reading ids: what an alert rule keeps,
        so that renaming the device or the reading does not lose it."""
        for m in self.metrics_offered():
            if m['device'] == device_id and m['reading'] == reading_id:
                return m
        return None

    def live_value_by_id(self, device_id: str, reading_id: str) -> Optional[Tuple[Optional[float], Optional[float]]]:
        """As live_value, by ids."""
        with self.lock:
            d = self.get(device_id)
            if d is None:
                return None
            if not any(spec.id == reading_id for spec in self._specs(d).readings()):
                return None
            if not d['enabled'] or self._stale(d):
                return None
            v = self.runtime[d['id']].values.get(reading_id) or {}
            number = v.get('value')
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                return float(number), v.get('at')
            return None, None

    # ── Changes (administrators) ────────────────────────────────────────────
    def add(self, data: Dict[str, Any], probe: bool = True) -> Dict[str, Any]:
        cls = registry.get(str(data.get('driver') or ''))
        if cls is None:
            raise SlowControlError(f"Choose the kind of device: {', '.join(registry.drivers())}.")
        port = str(data.get('port') or '').strip()
        if not port_name_ok(port) or (cls.link_kind == 'daqmx') != daqmx.handles(port):
            raise SlowControlError('Give the chassis, e.g. daqmx:192.168.100.44.' if cls.link_kind == 'daqmx' else
                                   'Give the serial port, e.g. /dev/ttyUSB0, /dev/serial/by-id/… or COM3.')
        label = ' '.join(str(data.get('label') or cls.label).split())[:MAX_LABEL]
        config = _config(cls, data.get('config'), who=label)
        address = self._address(cls, data.get('address'))
        serial = _serial_settings(cls, data.get('serial'))
        with self.lock:
            self._check_new(cls, label, port, address, serial)
        info: Dict[str, Any] = {}
        if probe:
            info = self._probe(cls, port, cls.serial.merged(serial), address)
            if info is None:
                if not data.get('force'):
                    raise SlowControlError(f'No {cls.label} answered on {port}. Check the cable and the '
                                           f'serial settings, or add it anyway.', 409, 'no_answer')
                info = {}
        # A device taken out of the file unloaded, added again by its name: its
        # id comes back, and with it any trip it had latched.
        device = {'id': self.retired.get(slug(label)) or uuid.uuid4().hex[:8], 'label': label,
                  'driver': cls.key, 'port': port,
                  'address': address, 'serial': {k: v for k, v in serial.items()
                                                 if cls.serial.as_dict().get(k) != v},
                  'poll_s': _poll(data.get('poll_s', DEFAULT_POLL_S)), 'enabled': bool(data.get('enabled', True)),
                  'info': info, 'readings': {}, 'config': config}
        with self.lock:
            # Again: the probe ran without the lock, and someone (or a second
            # click) may have added the same port or name meanwhile.
            self._check_new(cls, label, port, address, serial)
            _watchdog_fits(device)
            interlocks.judge_with(self, self.devices + [device], missing=self.loading != threading.get_ident())
            self.devices.append(device)
            interlocks.prune_grandfathered(self)    # a device named, now here: its rules judged from now on
            if self.retired.get(slug(label)) == device['id']:
                del self.retired[slug(label)]       # used, now that the add went in
            self.runtime[device['id']] = _Runtime()
            self._save()
            if self.running:
                self._start_device(device)
            return self.describe(device)

    def _check_new(self, cls, label: str, port: str, address, serial: Dict[str, Any]) -> None:
        """Refuses a device that would share a name, a port a current monitor
        uses, or a port another device uses (unless both are addressed on one
        RS-485 bus with the same settings). Called with the lock held."""
        if len(self.devices) >= MAX_DEVICES:
            raise SlowControlError(f'At most {MAX_DEVICES} devices.')
        _check_label(self, label)
        mine = identity(port)
        if any(isinstance(d, dict) and identity(str(d.get('port') or '')) == mine for d in self.unloaded):
            raise SlowControlError(f'{port} is used by a stored device that is not loaded.', 409)
        if mine in _current_monitor_ports():
            raise SlowControlError(f'{port} is used by a current monitor (Settings, Current monitors).', 409)
        for d in self.devices:
            if identity(d['port']) == mine:
                if not cls.address or registry.get(d['driver']).address is None:
                    raise SlowControlError(f"{port} is already used by {d['label']}.", 409)
                if d.get('address') == address:
                    raise SlowControlError(f"{d['label']} already has address {address} on {port}.", 409)
                if self._settings(d).as_dict() != serial:
                    raise SlowControlError(f"{port} is used by {d['label']} with other serial settings.", 409)

    def _probe(self, cls, port: str, settings: SerialSettings, address) -> Optional[Dict[str, Any]]:
        # Through the shared handle: another device on the same RS-485 bus
        # may already hold the port open.
        with _port_for_request(port):
            try:
                link = transport.acquire(port, settings)
            except DeviceError as e:
                raise SlowControlError(str(e), 409)
            try:
                return cls.probe(link, address)
            except Exception as e:
                logger.debug(f'slow control: probe on {port}: {e}')
                return None
            finally:
                transport.release(port)

    @staticmethod
    def _address(cls, raw) -> Optional[int]:
        if cls.address is None:
            return None
        if raw in (None, ''):
            return cls.address[0]
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise SlowControlError('The address is a whole number.')
        if isinstance(raw, bool) or not cls.address[1] <= number <= cls.address[2]:
            raise SlowControlError(f'The address is from {cls.address[1]} to {cls.address[2]}.')
        return number

    def update(self, device_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            device = self.get(device_id)
            if device is None:
                raise SlowControlError('No such device.', 404)
            before = self._stats_paths(device)
            changed = dict(device, readings={k: dict(v) for k, v in device['readings'].items()})
            if 'label' in data:
                label = ' '.join(str(data.get('label') or '').split())[:MAX_LABEL]
                _check_label(self, label, own=device_id)
                # A name rules already give to a device not here: they would bind to this one unsaid.
                waiting = [] if slug(label) == slug(device['label']) else interlocks.rules_naming_label(self, label)
                if waiting:
                    raise SlowControlError(f'Rules wait for a device "{label}" that is not here '
                                           f'({"; ".join(waiting[:3])}): choose another name, or change those rules '
                                           f'first.', 409)
                changed['label'] = label
            if 'poll_s' in data:
                changed['poll_s'] = _poll(data['poll_s'])
            if 'enabled' in data:
                changed['enabled'] = bool(data['enabled'])
                if changed['enabled'] and not device['enabled'] and device_id in self.runtime:
                    # Switched on (not saved as on): one more try, from no readings.
                    self.runtime[device_id].busy = self.runtime[device_id].released = False
                    self.forget_readings(device_id)
            if 'config' in data:
                raw = data['config']
                # Channels saved without the rules keep the stored rules: an
                # interlock changed meanwhile (another page) is not undone.
                if isinstance(raw, dict) and isinstance(device.get('config'), dict):
                    raw = dict(raw, **{k: device['config'][k] for k in ('requires', 'protect')
                                       if k not in raw and k in device['config']})
                gone = interlocks.removed_but_named(self, device, raw)
                if gone:
                    raise SlowControlError(gone)
                changed['config'] = _config(registry.get(device['driver']), raw, who=changed['label'],
                                            kept=dict(self.grandfathered.get(device_id, {})))
                # Read on the old setup: not kept, so no interlock judges by it
                # (forgotten once the change is in: a refused one keeps them).
                forget = changed['config'] != device.get('config')
                # Readings the new setup has no more lose their names and flags.
                known_now = {s.id for s in self._specs(changed).readings()}
                changed['readings'] = {k: v for k, v in changed['readings'].items() if k in known_now}
            if 'readings' in data:
                if not isinstance(data['readings'], dict):
                    raise SlowControlError('readings maps a reading to its name and where it goes.')
                known = {s.id: s for s in self._specs(changed).readings()}
                for rid, given in data['readings'].items():
                    if rid not in known or not isinstance(given, dict):
                        raise SlowControlError(f'No reading "{str(rid)[:30]}" on this device.')
                    stored = changed['readings'].setdefault(rid, {})
                    if 'label' in given:
                        text = ' '.join(str(given['label'] or '').split())[:MAX_LABEL]
                        if text:
                            stored['label'] = text
                        else:
                            stored.pop('label', None)
                    for flag in ('graphite', 'stats'):
                        if flag in given:
                            stored[flag] = bool(given[flag])
                    # stats.csv reads the stored value: a reading in it is stored.
                    if stored.get('stats'):
                        stored['graphite'] = True
                labels = [slug(self.reading_label(changed, s.id, s.label)) for s in known.values()]
                if len(set(labels)) != len(labels):
                    raise SlowControlError('Two readings of this device would have the same name.')
            # A rename moves its stats.csv column to another stored name: the
            # run's column would go empty. It waits for the run to end.
            renamed = changed['label'] != device['label'] or any(
                self.reading_label(changed, sp.id, sp.label) != self.reading_label(device, sp.id, sp.label)
                for sp in self._specs(device).readings()) or \
                {p['metric'] for p in before} - {p['metric'] for p in self._stats_paths(changed)}
            if renamed and before and _run_going():
                raise SlowControlError('Its readings are in stats.csv: rename it once the run has stopped.', 409)
            _watchdog_fits(changed)
            if 'config' in data or changed['label'] != device['label']:
                # Words naming another device's states, both ways: this device's
                # rules on others, and others' rules on this device's (changed)
                # words or name; a rule naming a device that is not here is refused.
                # (A rename carries the rules naming it along.)
                trial, spared = [changed if d['id'] == device_id else d for d in self.devices], None
                if changed['label'] != device['label']:
                    trial = interlocks.renamed(trial, device['label'], changed['label'])
                    spared = interlocks.renamed_keys(self.grandfathered, device['label'], changed['label'])
                interlocks.judge_with(self, trial, missing=self.loading != threading.get_ident(), spared=spared)
            if 'config' in data and forget:
                self.forget_readings(device_id)
            # A new dict, swapped in at once: a reading thread sees the old
            # settings or the new ones, never half of each.
            self.devices = [changed if d['id'] == device_id else d for d in self.devices]
            if changed['label'] != device['label']:
                self._renamed(device['label'], changed['label'])
            device = changed
            # An old condition changed, gone or now valid is no longer spared.
            interlocks.prune_grandfathered(self)
            self._save()
            sink.sync_stats(before, self._stats_paths(device))
            stopping = None
            if self.running:
                if device['enabled']:
                    self._start_device(device)
                else:
                    stopping = self._signal_stop(device_id)
            described = self.describe(device)
        self._join([stopping])          # the port is given back when this returns
        return described

    def remove(self, device_id: str, check: bool = True) -> Dict[str, Any]:
        """`check`: refused while other devices' rules name it (off only to undo a failed load)."""
        with self.lock:
            device = self.get(device_id)
            if device is None:
                raise SlowControlError('No such device.', 404)
            named = interlocks.rules_naming_label(self, device['label'], device_id) if check else []
            if named:
                raise SlowControlError(f'Named by {"; ".join(named[:3])}{" and others" if len(named) > 3 else ""}: '
                                       f'change those rules first.', 409)
            before = self._stats_paths(device)
            stopping = self._signal_stop(device_id)
            self.devices = [d for d in self.devices if d['id'] != device_id]
            self.runtime.pop(device_id, None)
            self._save()
            sink.sync_stats(before, [])
        self._join([stopping])          # its port is closed (or given back) when this returns
        return {'id': device_id, 'label': device['label']}

    def _stats_paths(self, device: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for spec in self._specs(device).readings():
            if self._reading_flag(device, spec, 'stats'):
                out.append({'metric': self.metric_path(device, spec.id, spec.label), 'unit': spec.unit,
                            'alias': f"{device['label']} {self.reading_label(device, spec.id, spec.label)}"})
        return out

    # ── Finding devices ─────────────────────────────────────────────────────
    def ports(self, simulated: bool) -> List[Dict[str, Any]]:
        used = self._ports_in_use()
        with self.lock:
            labels = {d['id']: d['label'] for d in self.devices}
        out = []
        for p in transport.list_ports(simulated):
            p = dict(p)
            if identity(p['port']) in used:
                owner = used[identity(p['port'])]
                # By name, as the page shows it.
                p['in_use_by'] = labels.get(owner) or ('a current monitor' if owner == 'current' else owner)
            out.append(p)
        return out

    def _ports_in_use(self) -> Dict[str, str]:
        """Port identity -> device id ('current' for a current monitor's)."""
        used = {identity(d['port']): d['id'] for d in self.devices}
        for port in _current_monitor_ports():
            used.setdefault(port, 'current')
        return used

    def start_discovery(self, ports: Optional[List[str]] = None, drivers: Optional[List[str]] = None,
                        simulated: bool = False) -> Dict[str, Any]:
        with self.lock:
            if self.discovery.get('state') == 'running':
                raise SlowControlError('Already looking.', 409)
            used = self._ports_in_use()
            names = [p['port'] for p in transport.list_ports(simulated)] if not ports else \
                [str(p) for p in ports if port_name_ok(str(p))]
            # Serial ports only: a chassis is named in a setup, not looked for.
            names = [n for n in names if identity(n) not in used and not daqmx.handles(n)]
            keys = [k for k in (drivers or list(registry.drivers()))
                    if registry.get(k) and registry.get(k).link_kind == 'serial']
            self.discovery = {'state': 'running', 'found': [], 'tried': 0, 'total': len(names),
                              'message': f'Looking on {len(names)} port(s)…'}
        threading.Thread(target=self._discover, args=(names, keys), name='slowcontrol-discovery',
                         daemon=True).start()
        return dict(self.discovery)

    def _discover(self, names: List[str], keys: List[str]) -> None:
        found = []
        for name in names:
            for key in keys:
                cls = registry.get(key)
                settings = cls.serial.merged({'timeout': DISCOVERY_TIMEOUT_S})
                with transport.port_lock(name):
                    if identity(name) in self._ports_in_use():
                        break                   # added meanwhile: not probed
                    try:
                        link = transport.acquire(name, settings)
                    except DeviceError:
                        break                   # the port itself cannot be opened
                    answers = []
                    try:
                        # A bus (RS-485) can carry several of a kind: each of
                        # the first addresses is asked in turn.
                        for address in _discovery_addresses(cls):
                            try:
                                info = cls.probe(link, address) if address is not None else cls.probe(link)
                            except Exception as e:
                                logger.debug(f'slow control: probe {key} on {name} address {address}: {e}')
                                info = None
                            if info:
                                answers.append((address, info))
                    finally:
                        transport.release(name)
                for address, info in answers:
                    found.append({'port': name, 'driver': key, 'driver_label': cls.label,
                                  'model': info.get('model', ''), 'channels': info.get('channels'),
                                  'address': info.get('address', address), 'info': info})
                if answers:
                    break
            with self.lock:
                self.discovery['tried'] += 1
                self.discovery['found'] = list(found)
        with self.lock:
            n = len(found)
            self.discovery.update(state='done', found=found,
                                  message=f"Found {n} device{'' if n == 1 else 's'}." if n else
                                  'Nothing answered. Check cables, power and serial enable.')

    def discovery_status(self) -> Dict[str, Any]:
        with self.lock:
            return dict(self.discovery, found=list(self.discovery.get('found') or []))


# How many bus addresses discovery asks, from a driver's lowest one.
DISCOVERY_ADDRESSES = 4


def _discovery_addresses(cls) -> List[Optional[int]]:
    """The addresses discovery asks a driver's device at: None for a driver
    without addresses, else its first DISCOVERY_ADDRESSES (its default first)."""
    if cls.address is None:
        return [None]
    default, low, high = cls.address
    first = list(range(low, min(high, low + DISCOVERY_ADDRESSES - 1) + 1))
    return [default] + [a for a in first if a != default]


def _poll(raw) -> float:
    if isinstance(raw, bool):
        raise SlowControlError('The read interval is a number of seconds.')
    try:
        number = float(raw)
    except (TypeError, ValueError):
        raise SlowControlError('The read interval is a number of seconds.')
    if number != number or not MIN_POLL_S <= number <= MAX_POLL_S:
        raise SlowControlError(f'The read interval is from {MIN_POLL_S:g} to {MAX_POLL_S:g} s.')
    return number


def _run_going() -> bool:
    try:
        from ...runs import state
        return state.is_running()
    except Exception:
        return False


def _current_monitor_ports() -> set:
    """The ports (by identity) the current monitors and the charge source
    use, so slow control leaves them alone. Asked of the monitors in this
    server; conf/current.json only when they are not loaded (a tool, a test)."""
    try:
        from ..current import monitors as current_monitors
        if current_monitors._instance is not None:
            return {identity(p) for p in current_monitors.ports_in_use()}
    except Exception as e:
        logger.debug(f'slow control: current monitor ports not asked: {e}')
    from ...utils import conf_files
    stored = conf_files.load_json(os.path.join('conf', 'current.json'), None, what='the current module and monitors',
                                  validate=lambda d: None if isinstance(d, dict) else 'not an object')
    if stored is None:
        return []
    found: List[str] = []

    def walk(value, depth=0):
        if depth > 4:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                if isinstance(v, str) and 'port' in str(k).lower() and port_name_ok(v):
                    found.append(v)
                else:
                    walk(v, depth + 1)
        elif isinstance(value, list):
            for v in value:
                walk(v, depth + 1)
    walk(stored)
    return {identity(p) for p in found}


# ── The server's one manager ─────────────────────────────────────────────────

_manager: Optional[Manager] = None
_manager_lock = threading.Lock()


def ports_in_use() -> Dict[str, str]:
    """Port identity -> device name, of the slow-control devices: the current
    monitors refuse these ports."""
    if _manager is None:
        return {}
    with _manager.lock:
        return {identity(d['port']): d['label'] for d in _manager.devices}


def get_manager() -> Manager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = Manager()
        return _manager


def start() -> None:
    """Called by the server (main.py): tests and terminal commands read nothing."""
    get_manager().start()


def reset_manager(manager: Optional[Manager] = None) -> Optional[Manager]:
    """Replace the manager (tests); the old one's threads are stopped."""
    global _manager
    with _manager_lock:
        if _manager is not None:
            _manager.stop()
        _manager = manager
    return manager
