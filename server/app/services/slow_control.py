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

Drivers and simulators: app/hardware/slow_control/.
"""

import json
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from ..hardware.slow_control import registry, transport
from ..hardware.slow_control.base import DeviceError, DeviceRefused, SerialSettings, check_params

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
_PORT_NAME = re.compile(r'^(/dev/[\w./+-]{1,80}|COM\d{1,3}|\\\\\.\\COM\d{1,3}|sim:[a-z0-9_]+:\d{1,2})$')


class SlowControlError(ValueError):
    """A refusal with a message for the person at the screen, and its HTTP status."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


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
        self.driver = None
        self.link = None
        self.thread: Optional[threading.Thread] = None
        self.stop = threading.Event()
        self.last_action: Optional[Dict[str, Any]] = None


class Manager:
    def __init__(self, path: str = CONF_FILE, clock: Callable[[], float] = time.time,
                 write_metrics: Optional[Callable[[List[Tuple[str, float, float]]], Any]] = None):
        self.path = path
        self.clock = clock
        self._write_metrics = write_metrics
        self.lock = threading.RLock()
        self.devices: List[Dict[str, Any]] = []
        self.runtime: Dict[str, _Runtime] = {}
        self.running = False
        self._metric_failures = 0
        self.discovery: Dict[str, Any] = {'state': 'idle', 'found': [], 'tried': 0, 'total': 0, 'message': ''}
        self.load_error: Optional[str] = None
        self._load()

    # ── The file ────────────────────────────────────────────────────────────
    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding='utf-8') as f:
                stored = json.load(f)
            devices = stored.get('devices') if isinstance(stored, dict) else None
        except (OSError, ValueError) as e:
            self.load_error = f'{self.path} could not be read: {e}'
            logger.warning(self.load_error)
            return
        for raw in devices or []:
            try:
                self.devices.append(self._clean_stored(raw))
            except (SlowControlError, TypeError, ValueError, KeyError) as e:
                logger.warning(f'slow control: a stored device was skipped: {e}')
        for d in self.devices:
            self.runtime[d['id']] = _Runtime()

    def _clean_stored(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(raw, dict) or registry.get(str(raw.get('driver'))) is None:
            raise SlowControlError('unknown driver')
        return {'id': str(raw.get('id') or uuid.uuid4().hex[:8])[:16],
                'label': str(raw.get('label') or raw['driver'])[:MAX_LABEL],
                'driver': raw['driver'], 'port': str(raw.get('port') or ''),
                'address': raw.get('address'), 'serial': dict(raw.get('serial') or {}),
                'poll_s': _poll(raw.get('poll_s', DEFAULT_POLL_S)),
                'enabled': bool(raw.get('enabled', True)), 'info': dict(raw.get('info') or {}),
                'readings': {str(k): dict(v) for k, v in (raw.get('readings') or {}).items() if isinstance(v, dict)}}

    def _save(self) -> None:
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        temp = self.path + '.tmp'
        with open(temp, 'w', encoding='utf-8') as f:
            json.dump({'devices': self.devices}, f, indent=2, ensure_ascii=False)
        os.replace(temp, self.path)

    # ── Running ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        with self.lock:
            self.running = True
            for d in self.devices:
                if d['enabled']:
                    self._start_device(d)

    def stop(self) -> None:
        with self.lock:
            self.running = False
            for d in self.devices:
                self._stop_device(d['id'])

    def _start_device(self, device: Dict[str, Any]) -> None:
        rt = self.runtime.setdefault(device['id'], _Runtime())
        if rt.thread and rt.thread.is_alive():
            return
        rt.stop = threading.Event()
        rt.thread = threading.Thread(target=self._loop, args=(device['id'], rt.stop),
                                     name=f"slowcontrol-{device['id']}", daemon=True)
        rt.thread.start()

    def _stop_device(self, device_id: str) -> None:
        rt = self.runtime.get(device_id)
        if rt is None:
            return
        rt.stop.set()
        self._close(device_id)

    def _loop(self, device_id: str, stop: threading.Event) -> None:
        while not stop.is_set():
            started = time.monotonic()
            device = self.get(device_id)
            if device is None or not device['enabled']:
                return
            self.poll(device_id)
            stop.wait(max(0.05, device['poll_s'] - (time.monotonic() - started)))

    def _close(self, device_id: str) -> None:
        rt = self.runtime.get(device_id)
        if rt and rt.link is not None:
            rt.link.close()
        if rt:
            rt.link, rt.driver, rt.connected = None, None, False

    def _settings(self, device: Dict[str, Any]) -> SerialSettings:
        return registry.get(device['driver']).serial.merged(device.get('serial'))

    def _driver(self, device: Dict[str, Any], rt: _Runtime):
        """The device's driver on an open port (opened here if it was closed)."""
        if rt.driver is None:
            rt.link = transport.open_link(device['port'], self._settings(device))
            rt.driver = registry.get(device['driver'])(rt.link, device.get('address'), device.get('info'))
        return rt.driver

    def poll(self, device_id: str) -> None:
        """Read one device once (the thread's work; tests call it directly)."""
        device = self.get(device_id)
        rt = self.runtime.get(device_id)
        if device is None or rt is None:
            return
        points: List[Tuple[str, float, float]] = []
        with transport.port_lock(device['port']):
            try:
                read = self._driver(device, rt).read()
            except (DeviceError, DeviceRefused, OSError) as e:
                if rt.connected or rt.error != str(e):
                    logger.warning(f"slow control: {device['label']}: {e}")
                rt.error, rt.connected = str(e)[:300], False
                # Closed, and opened again at the next poll: nothing is sent meanwhile.
                if rt.link is not None:
                    rt.link.close()
                rt.link, rt.driver = None, None
                return
            except Exception as e:     # a driver bug must not end the thread
                logger.exception(f"slow control: {device['label']}: unexpected error")
                rt.error, rt.connected = f'Unexpected error: {e}'[:300], False
                return
        now = self.clock()
        with self.lock:
            rt.last_ok, rt.error, rt.connected = now, None, True
            specs = {r.id: r for r in rt.driver.readings()} if rt.driver else {}
            for rid, v in read.items():
                v = dict(v, at=now)
                rt.values[rid] = v
                number = v.get('value')
                if isinstance(number, (int, float)) and not isinstance(number, bool):
                    hist = rt.history.setdefault(rid, deque(maxlen=self._history_len(device)))
                    hist.append((now, float(number)))
                    spec = specs.get(rid)
                    if spec and self._reading_flag(device, spec, 'graphite'):
                        points.append((self.metric_path(device, rid, spec.label), float(number), now))
        if points:
            self._push(points)

    def _history_len(self, device: Dict[str, Any]) -> int:
        return int(min(20000, max(100, HISTORY_S / device['poll_s'])))

    def _push(self, points: List[Tuple[str, float, float]]) -> None:
        try:
            if self._write_metrics is not None:
                self._write_metrics(points)
            else:
                from . import metrics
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
        return cls(None, device.get('address'), device.get('info'))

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
        if rt is None or rt.last_ok is None:
            return 'error' if rt and rt.error else 'stale'
        if rt.error:
            return 'error'
        return 'ok' if not self._stale(device) else 'stale'

    def _stale(self, device: Dict[str, Any]) -> bool:
        rt = self.runtime.get(device['id'])
        return rt is None or rt.last_ok is None or \
            self.clock() - rt.last_ok > STALE_POLLS * device['poll_s'] + 1.0

    def describe(self, device: Dict[str, Any]) -> Dict[str, Any]:
        rt = self.runtime.get(device['id']) or _Runtime()
        driver = self._specs(device)
        cls = registry.get(device['driver'])
        readings = []
        for spec in driver.readings():
            v = rt.values.get(spec.id, {})
            readings.append({'id': spec.id, 'label': self.reading_label(device, spec.id, spec.label),
                             'default_label': spec.label, 'unit': spec.unit, 'kind': spec.kind,
                             'value': v.get('value'), 'status': v.get('status'), 'text': v.get('text'),
                             'at': v.get('at'),
                             'graphite': self._reading_flag(device, spec, 'graphite'),
                             'stats': self._reading_flag(device, spec, 'stats'),
                             'metric': self.metric_path(device, spec.id, spec.label)})
        return {'id': device['id'], 'label': device['label'], 'driver': device['driver'],
                'driver_label': cls.label, 'kind': cls.kind, 'port': device['port'],
                'address': device.get('address'), 'serial': self._settings(device).as_dict(),
                'enabled': device['enabled'], 'poll_s': device['poll_s'], 'info': device.get('info') or {},
                'connected': rt.connected, 'last_ok': rt.last_ok, 'error': rt.error,
                'state': self.state_of(device), 'readings': readings,
                'actions': [a.describe() for a in driver.actions()],
                'last_action': rt.last_action}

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
                for spec in self._specs(d).readings():
                    if spec.kind == 'state':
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

    # ── Changes (administrators) ────────────────────────────────────────────
    def add(self, data: Dict[str, Any], probe: bool = True) -> Dict[str, Any]:
        cls = registry.get(str(data.get('driver') or ''))
        if cls is None:
            raise SlowControlError(f"Choose the kind of device: {', '.join(registry.DRIVERS)}.")
        port = str(data.get('port') or '').strip()
        if not _PORT_NAME.match(port):
            raise SlowControlError('Give the serial port, e.g. /dev/ttyUSB0 or COM3.')
        label = ' '.join(str(data.get('label') or cls.label).split())[:MAX_LABEL]
        address = self._address(cls, data.get('address'))
        try:
            serial = cls.serial.merged(data.get('serial')).as_dict()
        except (TypeError, ValueError):
            raise SlowControlError('The serial settings are numbers: baud rate, data bits, parity, stop bits.')
        with self.lock:
            if len(self.devices) >= MAX_DEVICES:
                raise SlowControlError(f'At most {MAX_DEVICES} devices.')
            self._check_label(label)
            for d in self.devices:
                if d['port'] == port:
                    if not cls.address or registry.get(d['driver']).address is None:
                        raise SlowControlError(f"{port} is already used by {d['label']}.", 409)
                    if d.get('address') == address:
                        raise SlowControlError(f"{d['label']} already has address {address} on {port}.", 409)
                    if self._settings(d).as_dict() != serial:
                        raise SlowControlError(f"{port} is used by {d['label']} with other serial settings.", 409)
        info: Dict[str, Any] = {}
        if probe:
            info = self._probe(cls, port, cls.serial.merged(serial), address)
            if info is None:
                if not data.get('force'):
                    raise SlowControlError(f'No {cls.label} answered on {port}. Check the cable and the '
                                           f'serial settings, or add it anyway.', 409)
                info = {}
        device = {'id': uuid.uuid4().hex[:8], 'label': label, 'driver': cls.key, 'port': port,
                  'address': address, 'serial': {k: v for k, v in serial.items()
                                                 if cls.serial.as_dict().get(k) != v},
                  'poll_s': _poll(data.get('poll_s', DEFAULT_POLL_S)), 'enabled': True, 'info': info,
                  'readings': {}}
        with self.lock:
            self.devices.append(device)
            self.runtime[device['id']] = _Runtime()
            self._save()
            if self.running:
                self._start_device(device)
            return self.describe(device)

    def _probe(self, cls, port: str, settings: SerialSettings, address) -> Optional[Dict[str, Any]]:
        with transport.port_lock(port):
            try:
                link = transport.open_link(port, settings)
            except DeviceError as e:
                raise SlowControlError(str(e), 409)
            try:
                return cls.probe(link, address)
            finally:
                link.close()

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

    def _check_label(self, label: str, own: Optional[str] = None) -> None:
        if not label:
            raise SlowControlError('Give the device a name.')
        for d in self.devices:
            if d['id'] != own and slug(d['label']) == slug(label):
                raise SlowControlError(f'"{d["label"]}" already has that name.', 409)

    def update(self, device_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            device = self.get(device_id)
            if device is None:
                raise SlowControlError('No such device.', 404)
            before = {m['metric']: m for m in self._stats_paths(device)}
            changed = dict(device, readings={k: dict(v) for k, v in device['readings'].items()})
            if 'label' in data:
                label = ' '.join(str(data.get('label') or '').split())[:MAX_LABEL]
                self._check_label(label, own=device_id)
                changed['label'] = label
            if 'poll_s' in data:
                changed['poll_s'] = _poll(data['poll_s'])
            if 'enabled' in data:
                changed['enabled'] = bool(data['enabled'])
            if 'readings' in data:
                if not isinstance(data['readings'], dict):
                    raise SlowControlError('readings maps a reading to its name and where it goes.')
                known = {s.id: s for s in self._specs(device).readings()}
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
            device.clear()
            device.update(changed)
            self._save()
            self._sync_stats(before, {m['metric']: m for m in self._stats_paths(device)})
            if self.running:
                if device['enabled']:
                    self._start_device(device)
                else:
                    self._stop_device(device_id)
            return self.describe(device)

    def remove(self, device_id: str) -> Dict[str, Any]:
        with self.lock:
            device = self.get(device_id)
            if device is None:
                raise SlowControlError('No such device.', 404)
            before = {m['metric']: m for m in self._stats_paths(device)}
            self._stop_device(device_id)
            self.devices = [d for d in self.devices if d['id'] != device_id]
            self.runtime.pop(device_id, None)
            self._save()
            self._sync_stats(before, {})
            return {'id': device_id, 'label': device['label']}

    def _stats_paths(self, device: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for spec in self._specs(device).readings():
            if self._reading_flag(device, spec, 'stats'):
                out.append({'metric': self.metric_path(device, spec.id, spec.label), 'unit': spec.unit,
                            'alias': f"{device['label']} {self.reading_label(device, spec.id, spec.label)}"})
        return out

    @staticmethod
    def _sync_stats(before: Dict[str, Dict[str, Any]], after: Dict[str, Dict[str, Any]]) -> None:
        """The readings marked for stats.csv are the stats paths of slowcontrol.*."""
        if before.keys() == after.keys():
            return
        try:
            from ..routes.stats import stats_manager
        except Exception as e:
            logger.warning(f'slow control: stats.csv not updated: {e}')
            return
        for path in before.keys() - after.keys():
            stats_manager.remove_path(path)
        for path in after.keys() - before.keys():
            stats_manager.add_path(path, alias=after[path]['alias'], unit=after[path]['unit'])

    # ── Commands (operators) ────────────────────────────────────────────────
    def act(self, device_id: str, action: str, params: Dict[str, Any], who: str = '') -> Dict[str, Any]:
        device = self.get(device_id)
        if device is None:
            raise SlowControlError('No such device.', 404)
        rt = self.runtime.get(device_id)
        spec = self._specs(device).action(action)
        if spec is None:
            raise SlowControlError(f'{device["label"]} has no action "{str(action)[:30]}".', 404)
        try:
            values = check_params(spec, params or {})
        except DeviceRefused as e:
            raise SlowControlError(str(e))
        if not device['enabled']:
            raise SlowControlError(f'{device["label"]} is switched off here. Switch it on first.', 409)
        if self._stale(device) or rt is None or rt.driver is None:
            raise SlowControlError(f'{device["label"]} has not answered recently: nothing was sent.', 409)
        with transport.port_lock(device['port']):
            try:
                said = rt.driver.act(action, values)
            except DeviceRefused as e:
                result = {'ok': False, 'message': f'{device["label"]} refused: {e}'}
            except (DeviceError, OSError) as e:
                # Not retried: whether it arrived is unknown, and a second
                # start or stop is not what was asked.
                result = {'ok': False, 'message': f'{device["label"]} did not answer the command ({e}). '
                                                  'Check its state before trying again.'}
            else:
                result = {'ok': True, 'message': said}
        rt.last_action = {'action': action, 'label': spec.label, 'by': who, 'at': self.clock(), **result}
        return result

    # ── Finding devices ─────────────────────────────────────────────────────
    def ports(self, simulated: bool) -> List[Dict[str, Any]]:
        used = self._ports_in_use()
        out = []
        for p in transport.list_ports(simulated):
            p = dict(p)
            if p['port'] in used:
                p['in_use_by'] = used[p['port']]
            out.append(p)
        return out

    def _ports_in_use(self) -> Dict[str, str]:
        used = {d['port']: d['id'] for d in self.devices}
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
                [str(p) for p in ports if _PORT_NAME.match(str(p))]
            names = [n for n in names if n not in used]
            keys = [k for k in (drivers or list(registry.DRIVERS)) if registry.get(k)]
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
                    try:
                        link = transport.open_link(name, settings)
                    except DeviceError:
                        break                   # the port itself cannot be opened
                    try:
                        info = cls.probe(link)
                    except Exception as e:
                        logger.debug(f'slow control: probe {key} on {name}: {e}')
                        info = None
                    finally:
                        link.close()
                if info:
                    found.append({'port': name, 'driver': key, 'driver_label': cls.label,
                                  'model': info.get('model', ''), 'channels': info.get('channels'),
                                  'address': info.get('address'), 'info': info})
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


def _poll(raw) -> float:
    try:
        number = float(raw)
    except (TypeError, ValueError):
        raise SlowControlError('The read interval is a number of seconds.')
    if number != number or not MIN_POLL_S <= number <= MAX_POLL_S:
        raise SlowControlError(f'The read interval is from {MIN_POLL_S:g} to {MAX_POLL_S:g} s.')
    return number


def _current_monitor_ports() -> List[str]:
    """Serial ports the current monitors use, from conf/current.json, so
    discovery leaves them alone."""
    try:
        with open(os.path.join('conf', 'current.json'), encoding='utf-8') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        return []
    found: List[str] = []

    def walk(value, depth=0):
        if depth > 4:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                if isinstance(v, str) and 'port' in str(k).lower() and _PORT_NAME.match(v):
                    found.append(v)
                else:
                    walk(v, depth + 1)
        elif isinstance(value, list):
            for v in value:
                walk(v, depth + 1)
    walk(stored)
    return found


# ── The server's one manager ─────────────────────────────────────────────────

_manager: Optional[Manager] = None
_manager_lock = threading.Lock()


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
