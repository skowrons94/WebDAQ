"""
Current monitors besides the one the charge is integrated from.

An experiment may read several currents: the beam on target, and collimator
or slit currents from more picoammeters (two RBD 9103 on two serial ports, a
second TetrAMM, a value from Graphite). Each one is a *monitor* with a label
the shift chooses. Exactly one of them is the **charge source**: the module
routes/current.py has always called `controller`, whose readings are
integrated into the run's charge and written to current.txt. Nothing about it
changes here.

The others are kept in conf/current.json under "monitors":

    {"id": "m2", "label": "Collimator left", "module_type": "rbd9103",
     "settings": {"rbd9103_port": "/dev/ttyUSB1", ...}, "enabled": true}

Their settings use the same names as the charge source's (tetramm_ip,
rbd9103_port, graphite_metric, ...), or a plug-in's own. Each has its own
controller, built through the registry. One thread reads them all once a
second: the readings are sent to Graphite as current.<label slug>[.chN]
and, during a run that saves data, appended to
data/run<N>/current_<label slug>.txt in the format of current.txt.
"""

import logging
import os
import random
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import registry
from ...utils.carbon import BUILTIN_HOST

logger = logging.getLogger(__name__)

POLL_S = 1.0

# The settings of each built-in module, by name in conf/current.json.
MODULE_KEYS: Dict[str, Tuple[str, ...]] = {
    'tetramm': ('tetramm_ip', 'tetramm_port', 'tetramm_charge_channel'),
    'rbd9103': ('rbd9103_port', 'rbd9103_baudrate', 'rbd9103_high_speed'),
    'graphite': ('graphite_metric', 'graphite_metric_scale', 'graphite_poll_interval_s'),
    'none': (),
}
DEFAULTS: Dict[str, Dict[str, Any]] = {
    'tetramm': {'tetramm_ip': registry.DEFAULT_TETRAMM_IP, 'tetramm_port': 10001, 'tetramm_charge_channel': 0},
    'rbd9103': {'rbd9103_port': '', 'rbd9103_baudrate': 57600, 'rbd9103_high_speed': False},
    'graphite': {'graphite_metric': '', 'graphite_metric_scale': 1.0, 'graphite_poll_interval_s': 1.0},
}
MAX_MONITORS = 16
MAX_LABEL = 40


class MonitorError(ValueError):
    """A refusal meant for the person at the screen."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def slug(label: str) -> str:
    """'Collimator left' -> 'collimator_left': a Graphite path part and a file name."""
    text = re.sub(r'[^a-z0-9]+', '_', str(label or '').lower()).strip('_')
    return text[:40] or 'monitor'


def module_label(module_type: str) -> str:
    info = registry.get(module_type)
    return info.label if info else str(module_type)


def clean_settings(module_type: str, raw: Any) -> Dict[str, Any]:
    """A monitor's settings: the module's own names only, with defaults."""
    raw = raw if isinstance(raw, dict) else {}
    if module_type in DEFAULTS:
        out = dict(DEFAULTS[module_type])
        for key in MODULE_KEYS[module_type]:
            if key in raw and raw[key] is not None:
                out[key] = raw[key]
        try:
            if module_type == 'tetramm':
                out['tetramm_ip'] = str(out['tetramm_ip']).strip()
                out['tetramm_port'] = int(out['tetramm_port'])
                out['tetramm_charge_channel'] = int(out['tetramm_charge_channel'])
                if not out['tetramm_ip']:
                    raise MonitorError('Give the TetrAMM its IP address.')
                if not 1 <= out['tetramm_port'] <= 65535 or out['tetramm_charge_channel'] not in (0, 1, 2, 3):
                    raise MonitorError('The port is 1 to 65535 and the channel 0 to 3.')
            elif module_type == 'rbd9103':
                out['rbd9103_port'] = str(out['rbd9103_port']).strip()
                out['rbd9103_baudrate'] = int(out['rbd9103_baudrate'])
                out['rbd9103_high_speed'] = bool(out['rbd9103_high_speed'])
                if not out['rbd9103_port']:
                    raise MonitorError('Choose the serial port of the RBD 9103.')
            elif module_type == 'graphite':
                out['graphite_metric'] = str(out['graphite_metric']).strip()
                out['graphite_metric_scale'] = float(out['graphite_metric_scale'])
                out['graphite_poll_interval_s'] = max(0.2, float(out['graphite_poll_interval_s']))
                if not out['graphite_metric']:
                    raise MonitorError('Give the Graphite metric to read.')
        except (TypeError, ValueError) as e:
            if isinstance(e, MonitorError):
                raise
            raise MonitorError(f'A setting is not a number: {e}')
        return out
    info = registry.get(module_type)
    return registry.plugin_settings(module_type, raw) if info else {}


def endpoint(module_type: str, s: Dict[str, Any]) -> Optional[str]:
    """What the instrument is reached through: two monitors cannot share one."""
    if module_type == 'tetramm':
        return f"tcp:{str(s.get('tetramm_ip', '')).strip().lower()}:{s.get('tetramm_port', 10001)}"
    from ...utils.serial_ports import identity
    if module_type == 'rbd9103':
        port = str(s.get('rbd9103_port', '')).strip()
        # By the port it is, not the name it was given (a by-id link, com3).
        return f'serial:{identity(port)}' if port else None
    for key, value in (s or {}).items():
        if 'port' in key.lower() and isinstance(value, str) and value.strip() \
                and (value.startswith('/dev/') or value.upper().startswith('COM')):
            return f'serial:{identity(value)}'
    return None


class _SimulatedMonitor:
    """A simulated reading for demo and test mode: part of the simulated beam
    (a collimator, a slit), with noise of its own."""

    def __init__(self, channels: int, fraction: float, mean: Optional[float] = None):
        self.channels = channels
        self.fraction = fraction
        # A "Simulated beam current" monitor reads around its own setting.
        self.mean = mean
        self.is_acquiring = False
        self._connected = False

    def _beam(self) -> float:
        try:
            from ...services import demo, demo_source
            if demo.enabled():
                return demo_source.beam_current()
        except Exception:
            pass
        return 12.0

    def initialize(self):
        self._connected = self.is_acquiring = True

    def disconnect(self):
        self._connected = self.is_acquiring = False

    stop_acquisition = disconnect

    def is_connected(self):
        return self._connected

    def get_data(self):
        centre = self.mean if self.mean is not None else self._beam() * self.fraction
        values = [centre * (1 + random.gauss(0, 0.02)) for _ in range(self.channels)]
        return values[0] if self.channels == 1 else {str(i): v for i, v in enumerate(values)}


def _build(module_type: str, s: Dict[str, Any], simulated: bool, index: int):
    """A controller for a monitor; never one that integrates charge."""
    if simulated or module_type == 'simulated':
        channels = 1 if registry.is_single_channel(module_type) else 4
        mean = None
        if module_type == 'simulated':
            try:
                given = s.get('beam_current') if isinstance(s, dict) else None
                if given is None:
                    given = registry.plugin_settings(module_type, s).get('beam_current', 10.0)
                mean = float(given)
            except (TypeError, ValueError):
                mean = 10.0
        return _SimulatedMonitor(channels, fraction=0.05 + 0.05 * (index % 5), mean=mean)
    if module_type in ('tetramm', 'rbd9103', 'graphite'):
        ctrl = registry.create(module_type, s)
    else:
        ctrl = registry.create(module_type, registry.plugin_settings(module_type, s))
    # Its own readings are pushed here, under its own name: the controller's
    # built-in push uses the charge source's metric names.
    # (An empty host means "do not push": None would fall back to the
    # controller's own graphite_host and write the charge source's series.)
    if hasattr(ctrl, 'carbon_target'):
        ctrl.carbon_target = lambda: ('', 0)
    if module_type == 'tetramm' and hasattr(ctrl, 'set_charge_channel'):
        ctrl.set_charge_channel(s.get('tetramm_charge_channel', 0))
    return ctrl


def _source_label(source) -> str:
    """The charge source's label, from what routes/current.py hands over."""
    return str(source[4]) if len(source) > 4 and source[4] else module_label(source[1])


def sync_stats(before: List[Dict[str, Any]], after: List[Dict[str, Any]]) -> None:
    """Make the stats paths follow the monitors marked for stats.csv."""
    old = {m['metric']: m for m in before}
    new = {m['metric']: m for m in after}
    if old.keys() == new.keys():
        return
    try:
        from ...routes.stats import stats_manager
    except Exception as e:
        logger.warning(f'Current monitors: stats.csv not updated: {e}')
        return
    # In order (ch0 .. ch3), so stats.csv's columns are too.
    for path in sorted(old.keys() - new.keys()):
        stats_manager.remove_path(path)
    for path in [m['metric'] for m in after if m['metric'] not in old]:
        stats_manager.add_path(path, alias=new[path]['alias'], unit=new[path]['unit'])


class _Runtime:
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.controller = None
        self.error: Optional[str] = None
        self.reading: Any = None
        self.at: Optional[float] = None
        self.connected = False
        # Set by stop(): a connection still being made is closed as soon as
        # it is made, never left open for nobody.
        self.cancelled = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self._closed = False
        self._close_lock = threading.Lock()
        # The file this monitor logs to in the current run, fixed at its first
        # line: a relabel during a run does not split the log.
        self.run_file: Optional[str] = None

    def close(self) -> None:
        """Disconnect the controller, once."""
        with self._close_lock:
            if self._closed or self.controller is None:
                return
            self._closed = True
            ctrl = self.controller
        _disconnect(ctrl, self.config.get('label'))


def _disconnect(ctrl, label) -> None:
    try:
        if getattr(ctrl, 'is_acquiring', False):
            ctrl.stop_acquisition()
        ctrl.disconnect()
    except Exception as e:
        logger.warning(f"Stopping current monitor {label}: {e}")


class Monitors:
    """The monitors besides the charge source. `configs` is the list in
    conf/current.json, changed in place; `save` writes the file."""

    def __init__(self, configs: List[Dict[str, Any]], save: Callable[[], None],
                 simulated: Callable[[], bool], carbon_target: Callable[[], Tuple[str, int]]):
        self.configs = configs
        self._save = save
        self._simulated = simulated
        self._carbon_target = carbon_target
        self._lock = threading.RLock()
        self._runtimes: Dict[str, _Runtime] = {}
        self._run_folder: Optional[str] = None
        self._run_t0 = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        from ...utils.carbon import CarbonPusher
        self._carbon = CarbonPusher('current-monitors')
        # Set by routes/current.py: () -> (id, module_type, settings, reading)
        # of the charge source, so an alert rule on a monitor keeps working
        # after that monitor has become the charge source, and the ports in
        # use include the charge source's.
        self.charge_source: Optional[Callable[[], Tuple[str, str, Dict[str, Any], Any]]] = None
        global _instance
        _instance = self

    # ── lifecycle ────────────────────────────────────────────────────────────
    def start_all(self) -> None:
        for config in list(self.configs):
            if config.get('enabled', True):
                self._start(config)
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name='current-monitors', daemon=True)
            self._thread.start()

    def _start(self, config: Dict[str, Any]) -> None:
        runtime = _Runtime(config)
        with self._lock:
            old = self._runtimes.get(config['id'])
            self._runtimes[config['id']] = runtime
            index = self.configs.index(config) if config in self.configs else 0
        if old is not None and old is not runtime:
            runtime.run_file = old.run_file     # the run's log stays one file
            self._finish(old)

        def bring_up():
            ctrl = None
            try:
                ctrl = _build(config['module_type'], config.get('settings') or {}, self._simulated(), index)
                if runtime.cancelled.is_set():
                    return
                runtime.controller = ctrl
                ctrl.initialize()
                runtime.error = None
            except Exception as e:
                runtime.error = f'{type(e).__name__}: {e}'
                logger.warning(f"Current monitor {config.get('label')}: {runtime.error}")
            # Stopped while it was connecting: close what was just opened,
            # here and directly. stop() may already have run close() while
            # initialize() was still opening the port, which then did nothing.
            if runtime.cancelled.is_set() and ctrl is not None:
                with runtime._close_lock:
                    closed_before = runtime._closed
                if closed_before:
                    _disconnect(ctrl, config.get('label'))      # close() came too early
                else:
                    runtime.close()
        # Connecting can take seconds (a TetrAMM that is off): not on the request.
        runtime.thread = threading.Thread(target=bring_up, name=f"monitor-{config['id']}", daemon=True)
        runtime.thread.start()

    STOP_WAIT_S = 10.0

    def _finish(self, runtime: _Runtime) -> None:
        """Stop one runtime: no connection of it is left open, also one still being made."""
        runtime.cancelled.set()
        if runtime.thread is not None and runtime.thread is not threading.current_thread():
            runtime.thread.join(self.STOP_WAIT_S)
            if runtime.thread.is_alive():
                logger.warning(f"Current monitor {runtime.config.get('label')}: still connecting after "
                               f"{self.STOP_WAIT_S:.0f} s; it is closed when it gets there.")
        runtime.close()

    def stop(self, monitor_id: str) -> None:
        with self._lock:
            runtime = self._runtimes.pop(monitor_id, None)
        if runtime is not None:
            self._finish(runtime)

    def shutdown(self) -> None:
        self._stop.set()
        for monitor_id in list(self._runtimes):
            self.stop(monitor_id)

    # ── configuration ────────────────────────────────────────────────────────
    def get(self, monitor_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return next((c for c in self.configs if c.get('id') == monitor_id), None)

    def _new_id(self, taken: List[str]) -> str:
        """An id never given before: an alert rule on a removed monitor must
        not start watching the next one added."""
        taken = set(taken) | {c.get('id') for c in self.configs}
        while True:
            candidate = f'm{uuid.uuid4().hex[:8]}'
            if candidate not in taken:
                return candidate

    def check(self, label: str, module_type: str, s: Dict[str, Any],
              others: List[Tuple[str, str, Dict[str, Any], str]], exclude: Optional[str] = None) -> str:
        """The label, checked; refuses a second monitor on the same port or
        address, or with a label that names the same file and Graphite path.
        `others`: (id, module_type, settings, label) of every monitor,
        the charge source included."""
        label = ' '.join(str(label or '').split())[:MAX_LABEL]
        if not label:
            raise MonitorError('Give the monitor a label, e.g. "Collimator left".')
        if module_type == 'none' or registry.get(module_type) is None:
            reason = registry.why_unavailable(module_type)
            # (The reason is written to follow "cannot be used: "; alone it starts a sentence.)
            raise MonitorError(f'{reason[:1].upper()}{reason[1:]}' if reason
                               else f'There is no current module "{module_type}".')
        mine = endpoint(module_type, s)
        for other_id, other_type, other_settings, other_label in others:
            if other_id == exclude:
                continue
            if slug(other_label) == slug(label):
                raise MonitorError(f'"{other_label}" is already a monitor: choose another label.', 409)
            if mine and endpoint(other_type, other_settings) == mine:
                raise MonitorError(f'{mine.split(":", 1)[1]} is already used by another monitor.', 409)
        if mine and mine.startswith('serial:'):
            owner = slow_control_port_owner(mine.split(':', 1)[1])
            if owner:
                raise MonitorError(f'{mine.split(":", 1)[1]} is used by the slow-control device '
                                   f'"{owner}".', 409)
        return label

    def add(self, label: str, module_type: str, s: Dict[str, Any], taken_ids: List[str]) -> Dict[str, Any]:
        with self._lock:
            if len(self.configs) >= MAX_MONITORS:
                raise MonitorError(f'At most {MAX_MONITORS} monitors.')
            config = {'id': self._new_id(taken_ids), 'label': label, 'module_type': module_type,
                      'settings': s, 'enabled': True}
            self.configs.append(config)
            self._save()
        self._start(config)
        return config

    def update(self, monitor_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            config = self.get(monitor_id)
            if config is None:
                raise MonitorError('No such monitor.', 404)
            config_before = dict(config)
            restart = False
            if 'label' in changes:
                config['label'] = changes['label']
            if 'settings' in changes:
                restart = restart or changes['settings'] != config.get('settings')
                config['settings'] = changes['settings']
            if 'enabled' in changes:
                restart = restart or bool(changes['enabled']) != bool(config.get('enabled', True))
                config['enabled'] = bool(changes['enabled'])
            before = self.stats_paths(config_before)
            if 'stats' in changes:
                config['stats'] = bool(changes['stats'])
            self._save()
        sync_stats(before, self.stats_paths(config))
        if restart:
            with self._lock:
                previous = self._runtimes.get(monitor_id)
            run_file = previous.run_file if previous else None
            self.stop(monitor_id)
            if config.get('enabled', True):
                self._start(config)
                with self._lock:
                    if monitor_id in self._runtimes:
                        self._runtimes[monitor_id].run_file = run_file
        return config

    def remove(self, monitor_id: str) -> Dict[str, Any]:
        config = self.get(monitor_id)
        if config is None:
            raise MonitorError('No such monitor.', 404)
        self.stop(monitor_id)
        with self._lock:
            if config in self.configs:
                self.configs.remove(config)
            self._save()
        sync_stats(self.stats_paths(config), [])
        return config

    def replace(self, old_id: str, new_config: Optional[Dict[str, Any]]) -> None:
        """Put `new_config` where `old_id` was (or just drop it): used when the
        charge source moves to a monitor and the old source becomes one."""
        config = self.get(old_id)
        if config:
            self.stop(old_id)
        with self._lock:
            index = self.configs.index(config) if config in self.configs else len(self.configs)
            if config in self.configs:
                self.configs.remove(config)
            if new_config is not None:
                self.configs.insert(index, new_config)
            self._save()
        # The charge source is in stats.csv on its own: a monitor that becomes
        # it leaves the list; one that stops being it starts without.
        sync_stats(self.stats_paths(config) if config else [],
                   self.stats_paths(new_config) if new_config else [])

    # ── readings ─────────────────────────────────────────────────────────────
    def view(self, config: Dict[str, Any]) -> Dict[str, Any]:
        runtime = self._runtimes.get(config['id'])
        return {
            'id': config['id'], 'label': config['label'], 'module_type': config['module_type'],
            'module_label': module_label(config['module_type']),
            'settings': config.get('settings') or {}, 'enabled': config.get('enabled', True),
            'connected': bool(runtime and runtime.connected),
            'reading': runtime.reading if runtime else None,
            'at': runtime.at if runtime else None,
            'error': runtime.error if runtime else None,
            'unit': 'µA', 'is_charge_source': False, 'slug': slug(config['label']),
            'stats': bool(config.get('stats')),
        }

    # ── stats.csv ────────────────────────────────────────────────────────────
    @staticmethod
    def stats_paths(config: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The stored values a monitor marked for stats.csv puts there."""
        if not config or not config.get('stats'):
            return []
        name = slug(config['label'])
        if registry.is_single_channel(config['module_type']):
            return [{'metric': f'current.{name}', 'alias': config['label'], 'unit': 'µA'}]
        return [{'metric': f'current.{name}.ch{i}', 'alias': f"{config['label']} ch{i}", 'unit': 'µA'}
                for i in range(4)]

    def latest(self, monitor_id: str, channel: Optional[int] = None,
               max_age_s: float = 10.0) -> Optional[Tuple[float, float]]:
        """(µA, time) of a monitor's last reading, for the alert rules; None
        while it has not answered lately (which is "do not know"). A monitor
        with channels gives the one asked for, or their sum."""
        runtime = self._runtimes.get(monitor_id)
        if runtime is None:
            # The monitor may have become the charge source since the rule
            # was made: it keeps its id there.
            source = self._charge_source()
            if source is None or source[0] != monitor_id or source[3] is None:
                return None
            reading = source[3]
            at = source[5] if len(source) > 5 and isinstance(source[5], (int, float)) else time.time()
            if time.time() - at > max_age_s:
                return None
        elif not runtime.connected or runtime.at is None or time.time() - runtime.at > max_age_s:
            return None
        else:
            reading, at = runtime.reading, runtime.at
        if isinstance(reading, dict):
            if channel is None:
                return float(sum(reading.values())), at
            value = reading.get(str(channel))
            return (float(value), at) if value is not None else None
        if reading is None:
            return None
        return float(reading), at

    def _charge_source(self):
        try:
            return self.charge_source() if self.charge_source else None
        except Exception as e:
            logger.debug(f'Charge source not read: {e}')
            return None

    def endpoints(self) -> set:
        """Every port or address in use by a monitor or the charge source."""
        with self._lock:
            used = [(c['module_type'], c.get('settings') or {}) for c in self.configs]
        source = self._charge_source()
        if source is not None:
            used.append((source[1], source[2] or {}))
        out = set()
        for module_type, s in used:
            point = endpoint(module_type, s)
            if point:
                out.add(point.split(':', 1)[1])
        return out

    def _read_one(self, runtime: _Runtime):
        ctrl = runtime.controller
        if ctrl is None:
            runtime.connected = False
            return None
        try:
            runtime.connected = bool(ctrl.is_connected())
            if not runtime.connected:
                return None
            data = ctrl.get_data()
            if isinstance(data, dict):
                reading = {str(k): float(v) for k, v in data.items()}
            elif data is None:
                return None
            else:
                reading = float(data)
            runtime.reading = reading
            # When the instrument took it, where it says: an acquisition that
            # died while the connection stays up must not look live.
            runtime.at = sample_time(ctrl)
            runtime.error = None
            return reading
        except Exception as e:
            runtime.error = f'{type(e).__name__}: {e}'
            return None

    def _loop(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self.poll()
            except Exception as e:
                logger.warning(f'Current monitors: {e}')

    def poll(self) -> None:
        now = time.time()
        points = []
        rows = []
        with self._lock:
            runtimes = list(self._runtimes.values())
            folder = self._run_folder
        for runtime in runtimes:
            # One monitor that misbehaves (a plug-in's odd answer) costs its
            # own reading, never the others'.
            try:
                reading = self._read_one(runtime)
                if reading is None:
                    continue
                name = slug(runtime.config['label'])
                # The run's file is the one the monitor started it with.
                file_name = runtime.run_file or self.file_name(runtime.config['label'])
                if folder:
                    runtime.run_file = file_name
                if isinstance(reading, dict):
                    keys = channel_keys(reading)
                    values = [reading[k] for k in keys]
                    # Named by the instrument's own channel: "0" -> ch0, "left" -> left.
                    points += [(f'current.{name}.{channel_name(k)}', reading[k]) for k in keys]
                else:
                    values = [reading]
                    points.append((f'current.{name}', reading))
                rows.append((runtime, file_name, values))
            except Exception as e:
                runtime.error = f'{type(e).__name__}: {e}'
                logger.debug(f"Current monitor {runtime.config.get('label')}: {runtime.error}")
        if points:
            try:
                host, port = self._carbon_target()
                # Simulated readings go to WebDAQ's own store only, never to a
                # real Graphite server.
                if not self._simulated() or host == BUILTIN_HOST:
                    self._carbon.send(host, port, points, now)
            except Exception as e:
                logger.debug(f'Current monitors not pushed: {e}')
        if folder:
            for runtime, file_name, values in rows:
                self._append(folder, file_name, now - self._run_t0, values, runtime.config['label'])

    # ── run files ────────────────────────────────────────────────────────────
    @staticmethod
    def file_name(label: str) -> str:
        return f'current_{slug(label)}.txt'

    def start_run(self, folder: str) -> None:
        """Begin writing each monitor's readings into the run directory."""
        os.makedirs(folder, exist_ok=True)
        stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')
        with self._lock:
            for config in self.configs:
                if not config.get('enabled', True):
                    continue
                runtime = self._runtimes.get(config['id'])
                file_name = self.file_name(config['label'])
                if runtime is not None:
                    runtime.run_file = file_name
                self._write_head(os.path.join(folder, file_name), config, stamp)
            self._run_folder = folder
            self._run_t0 = time.time()
        # Which monitor current.txt is: the run page names it so.
        source = self._charge_source()
        if source is not None:
            try:
                import json
                with open(os.path.join(folder, 'current_source.json'), 'w') as f:
                    json.dump({'label': _source_label(source), 'module_type': source[1]}, f)
            except OSError as e:
                logger.debug(f'current_source.json not written: {e}')

    def stop_run(self) -> None:
        with self._lock:
            self._run_folder = None
            for runtime in self._runtimes.values():
                runtime.run_file = None

    @staticmethod
    def _write_head(path: str, config: Dict[str, Any], stamp: str) -> None:
        channels = 1 if registry.is_single_channel(config['module_type']) else 4
        head = '\t'.join(f'Ch{i}(uA)' for i in range(channels))
        try:
            with open(path, 'w') as f:
                f.write(f'### Start time: {stamp} ###\n')
                f.write(f'# {config["label"]}\n')
                f.write(f'# Time(s)\t{head}\n')
        except OSError as e:
            logger.error(f'Could not start the log of monitor {config["label"]}: {e}')

    def _append(self, folder: str, file_name: str, relative: float, values: List[float],
                label: str = '') -> None:
        path = os.path.join(folder, file_name)
        # A monitor added during the run: its file starts with the same header,
        # with the run's start time (its times count from there).
        if not os.path.exists(path):
            config = {'label': label or file_name, 'module_type': 'rbd9103' if len(values) == 1 else 'tetramm'}
            stamp = datetime.fromtimestamp(self._run_t0).strftime('%Y-%m-%d %H:%M:%S.%f')
            self._write_head(path, config, stamp)
        try:
            with open(path, 'a') as f:
                f.write(f'{relative:.8e}\t' + ''.join(f'{v:.3e}\t' for v in values) + '\n')
        except OSError as e:
            logger.debug(f'Monitor {file_name}: not logged ({e})')


def channel_keys(reading: Dict[str, Any]) -> List[str]:
    """A reading's channels in order: numbers by value (0, 1, … 10), then the
    others by name."""
    numeric = sorted((k for k in reading if str(k).lstrip('-').isdigit()), key=lambda k: int(k))
    other = sorted(k for k in reading if not str(k).lstrip('-').isdigit())
    return numeric + other


def channel_name(key) -> str:
    """The Graphite name of a channel: ch0 for "0", the slug of anything else."""
    text = str(key)
    return f'ch{text}' if text.lstrip('-').isdigit() else (slug(text) or 'ch')


def sample_time(ctrl) -> float:
    """When the controller's last value was taken (its own time stamps), or
    now when it keeps none."""
    last = getattr(ctrl, 'last_sample_time', None)
    if isinstance(last, (int, float)) and last > 1e9:
        return float(last)
    for name in ('times', 'time_stamps', 'timestamps'):
        stamps = getattr(ctrl, name, None)
        try:
            if stamps is not None and len(stamps):
                last = float(stamps[-1])
                # Seconds since the epoch: anything else (a relative clock) is not usable.
                if last > 1e9:
                    return last
        except (TypeError, ValueError, IndexError):
            continue
    return time.time()


def slow_control_port_owner(port_identity: str) -> Optional[str]:
    """The slow-control device on this port, by name; None when it is free."""
    try:
        from ...services import slow_control
    except Exception:
        return None
    return slow_control.ports_in_use().get(port_identity)


# The Monitors of this server (there is one), for ports_in_use().
_instance: Optional['Monitors'] = None


def ports_in_use() -> set:
    """The serial ports and network addresses ("host:port") the current
    monitors and the charge source use, so that slow control leaves them alone."""
    return _instance.endpoints() if _instance is not None else set()
