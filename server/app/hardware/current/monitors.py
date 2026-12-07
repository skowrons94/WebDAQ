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
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import registry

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
    if module_type == 'rbd9103':
        port = str(s.get('rbd9103_port', '')).strip()
        return f'serial:{port}' if port else None
    for key, value in (s or {}).items():
        if 'port' in key.lower() and isinstance(value, str) and value.strip() \
                and (value.startswith('/dev/') or value.upper().startswith('COM')):
            return f'serial:{value.strip()}'
    return None


class _SimulatedMonitor:
    """A simulated reading for demo and test mode: part of the simulated beam
    (a collimator, a slit), with noise of its own."""

    def __init__(self, channels: int, fraction: float):
        self.channels = channels
        self.fraction = fraction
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
        values = [self._beam() * self.fraction * (1 + random.gauss(0, 0.02)) for _ in range(self.channels)]
        return values[0] if self.channels == 1 else {str(i): v for i, v in enumerate(values)}


def _build(module_type: str, s: Dict[str, Any], simulated: bool, index: int):
    """A controller for a monitor; never one that integrates charge."""
    if simulated or module_type == 'simulated':
        channels = 1 if registry.is_single_channel(module_type) else 4
        return _SimulatedMonitor(channels, fraction=0.05 + 0.05 * (index % 5))
    if module_type in ('tetramm', 'rbd9103', 'graphite'):
        ctrl = registry.create(module_type, s)
    else:
        ctrl = registry.create(module_type, registry.plugin_settings(module_type, s))
    # Its own readings are pushed here, under its own name: the controller's
    # built-in push uses the charge source's metric names.
    if hasattr(ctrl, 'carbon_target'):
        ctrl.carbon_target = None
    if module_type == 'tetramm' and hasattr(ctrl, 'set_charge_channel'):
        ctrl.set_charge_channel(s.get('tetramm_charge_channel', 0))
    return ctrl


class _Runtime:
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.controller = None
        self.error: Optional[str] = None
        self.reading: Any = None
        self.at: Optional[float] = None
        self.connected = False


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
            self._runtimes[config['id']] = runtime
        index = self.configs.index(config) if config in self.configs else 0

        def bring_up():
            try:
                ctrl = _build(config['module_type'], config.get('settings') or {}, self._simulated(), index)
                runtime.controller = ctrl
                ctrl.initialize()
                runtime.error = None
            except Exception as e:
                runtime.error = f'{type(e).__name__}: {e}'
                logger.warning(f"Current monitor {config.get('label')}: {runtime.error}")
        # Connecting can take seconds (a TetrAMM that is off): not on the request.
        threading.Thread(target=bring_up, name=f"monitor-{config['id']}", daemon=True).start()

    def stop(self, monitor_id: str) -> None:
        with self._lock:
            runtime = self._runtimes.pop(monitor_id, None)
        if runtime and runtime.controller is not None:
            try:
                if getattr(runtime.controller, 'is_acquiring', False):
                    runtime.controller.stop_acquisition()
                runtime.controller.disconnect()
            except Exception as e:
                logger.warning(f'Stopping current monitor {monitor_id}: {e}')

    def shutdown(self) -> None:
        self._stop.set()
        for monitor_id in list(self._runtimes):
            self.stop(monitor_id)

    # ── configuration ────────────────────────────────────────────────────────
    def get(self, monitor_id: str) -> Optional[Dict[str, Any]]:
        return next((c for c in self.configs if c.get('id') == monitor_id), None)

    def _new_id(self, taken: List[str]) -> str:
        n = 2
        while f'm{n}' in taken:
            n += 1
        return f'm{n}'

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
            raise MonitorError(registry.why_unavailable(module_type) or f'There is no current module "{module_type}".')
        mine = endpoint(module_type, s)
        for other_id, other_type, other_settings, other_label in others:
            if other_id == exclude:
                continue
            if slug(other_label) == slug(label):
                raise MonitorError(f'"{other_label}" is already a monitor: choose another label.', 409)
            if mine and endpoint(other_type, other_settings) == mine:
                raise MonitorError(f'{mine.split(":", 1)[1]} is already used by another monitor.', 409)
        return label

    def add(self, label: str, module_type: str, s: Dict[str, Any], taken_ids: List[str]) -> Dict[str, Any]:
        if len(self.configs) >= MAX_MONITORS:
            raise MonitorError(f'At most {MAX_MONITORS} monitors.')
        config = {'id': self._new_id(taken_ids), 'label': label, 'module_type': module_type,
                  'settings': s, 'enabled': True}
        self.configs.append(config)
        self._save()
        self._start(config)
        return config

    def update(self, monitor_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        config = self.get(monitor_id)
        if config is None:
            raise MonitorError('No such monitor.', 404)
        restart = False
        if 'label' in changes:
            config['label'] = changes['label']
        if 'settings' in changes:
            config['settings'] = changes['settings']
            restart = True
        if 'enabled' in changes:
            config['enabled'] = bool(changes['enabled'])
            restart = True
        self._save()
        if restart:
            self.stop(monitor_id)
            if config.get('enabled', True):
                self._start(config)
        return config

    def remove(self, monitor_id: str) -> Dict[str, Any]:
        config = self.get(monitor_id)
        if config is None:
            raise MonitorError('No such monitor.', 404)
        self.stop(monitor_id)
        self.configs.remove(config)
        self._save()
        return config

    def replace(self, old_id: str, new_config: Optional[Dict[str, Any]]) -> None:
        """Put `new_config` where `old_id` was (or just drop it): used when the
        charge source moves to a monitor and the old source becomes one."""
        config = self.get(old_id)
        index = self.configs.index(config) if config else len(self.configs)
        if config:
            self.stop(old_id)
            self.configs.remove(config)
        if new_config is not None:
            self.configs.insert(index, new_config)
        self._save()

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
        }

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
            runtime.reading, runtime.at = reading, time.time()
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
            reading = self._read_one(runtime)
            if reading is None:
                continue
            name = slug(runtime.config['label'])
            values = [reading] if not isinstance(reading, dict) else [reading[k] for k in sorted(reading, key=int)]
            if isinstance(reading, dict):
                points += [(f'current.{name}.ch{i}', v) for i, v in enumerate(values)]
            else:
                points.append((f'current.{name}', reading))
            rows.append((name, values))
        if points and not self._simulated():
            try:
                host, port = self._carbon_target()
                self._carbon.send(host, port, points, now)
            except Exception as e:
                logger.debug(f'Current monitors not pushed: {e}')
        if folder:
            for name, values in rows:
                self._append(folder, name, now - self._run_t0, values)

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
                channels = 1 if registry.is_single_channel(config['module_type']) else 4
                head = '\t'.join(f'Ch{i}(uA)' for i in range(channels))
                try:
                    with open(os.path.join(folder, self.file_name(config['label'])), 'w') as f:
                        f.write(f'### Start time: {stamp} ###\n')
                        f.write(f'# {config["label"]}\n')
                        f.write(f'# Time(s)\t{head}\n')
                except OSError as e:
                    logger.error(f'Could not start the log of monitor {config["label"]}: {e}')
            self._run_folder = folder
            self._run_t0 = time.time()

    def stop_run(self) -> None:
        with self._lock:
            self._run_folder = None

    def _append(self, folder: str, name: str, relative: float, values: List[float]) -> None:
        try:
            with open(os.path.join(folder, f'current_{name}.txt'), 'a') as f:
                f.write(f'{relative:.8e}\t' + ''.join(f'{v:.3e}\t' for v in values) + '\n')
        except OSError as e:
            logger.debug(f'Monitor {name}: not logged ({e})')
