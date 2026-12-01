"""
The digitizer drivers this installation can use, built in or added.

Three are built in: CAEN boards (through the caendaq module), the Struck
SIS3316, and the demo source. A laboratory's own driver is found in the same
two places as a current module (hardware/current/registry.py), with the same
loader (hardware/plugins.py):

* Python entry points of the group ``webdaq.daq_drivers``;
* ``*.py`` files in ``<installation directory>/plugins/daq/``.

A driver that cannot be loaded never stops the server. It is logged and
listed as unavailable with the reason, on Settings → Digitizer drivers and on
the System page. A board of a driver that is not there is kept in the board
list (its settings are not thrown away) and a run with it is refused with the
reason.

Which driver a board belongs to is the "driver" key of its entry in
conf/settings.json. Entries written before drivers existed have none: they are
CAEN boards, SIS3316 boards ("vendor": "sis3316") or simulated ones
("simulated": true), and are read as such.
"""

import logging
import os
import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .. import plugins as plugin_files
from ..current.base import SettingField
from .base import MAX_CHANNELS, DaqDriver

logger = logging.getLogger(__name__)

# How long a plug-in file may take to load before it is given up on.
PLUGIN_LOAD_TIMEOUT_S = 10.0

ENTRY_POINT_GROUP = 'webdaq.daq_drivers'
_KEY = re.compile(r'^[a-z][a-z0-9_]{0,31}$')

CAEN = 'caen'
SIS3316 = 'sis3316'
DEMO = 'demo'


@dataclass(frozen=True)
class DriverInfo:
    key: str
    label: str
    description: str = ''
    version: str = ''
    driver: Optional[DaqDriver] = None      # the one instance; None when unavailable
    builtin: bool = False
    source: str = 'built in'
    available: bool = True
    error: Optional[str] = None

    def describe(self) -> Dict[str, Any]:
        described: Dict[str, Any] = {
            'key': self.key, 'label': self.label, 'description': self.description or self.label,
            'version': self.version, 'builtin': self.builtin, 'source': self.source,
            'available': self.available, 'error': self.error,
        }
        driver = self.driver
        if driver is not None:
            described.update({
                'capabilities': driver.capabilities.describe(),
                'connection_schema': [f.to_dict() for f in driver.connection_schema],
                'board_schema': [f.to_dict() for f in driver.board_schema],
                'channel_schema': [f.to_dict() for f in driver.channel_schema],
                'data_formats': [f.describe() for f in driver.data_formats],
                'pages': list(driver.pages),
                # A built-in with pages of its own keeps its hand-written
                # "add a board" form too; anything else is drawn from the schemas.
                'generic': not driver.pages,
                'max_board_id': int(driver.max_board_id),
                'demo_only': bool(driver.capabilities.simulated),
            })
        return described


_lock = threading.RLock()
_builtins: Dict[str, DriverInfo] = {}
_plugins: Dict[str, DriverInfo] = {}
_unavailable: List[DriverInfo] = []
_seen_files: set = set()
_loaded = False


def plugins_dir() -> str:
    """Where a laboratory puts its own drivers (created on first use)."""
    return plugin_files.plugins_dir('daq')


def _refuse(name: str, source: str, reason: str) -> None:
    """List something that could not be offered, and say so once in the log."""
    logger.error(f'Digitizer driver {name!r} from {source} is not available: {reason}')
    _unavailable.append(DriverInfo(key=name, label=name, source=source, available=False, error=reason))


def _check_schema(name: str, what: str, schema: Any) -> None:
    schema = tuple(schema or ())
    if not all(isinstance(f, SettingField) for f in schema):
        raise ValueError(f'{name}.{what} must be a list of SettingField')
    keys = [f.key for f in schema]
    if len(set(keys)) != len(keys):
        raise ValueError(f'{name}.{what} names a setting twice')


def _info_from_class(driver_class: Any, source: str, builtin: bool = False) -> DriverInfo:
    """What the registry needs, checked. ValueError says what the author got wrong."""
    if not (isinstance(driver_class, type) and issubclass(driver_class, DaqDriver)):
        raise ValueError('it is not a subclass of app.hardware.daq.DaqDriver')
    name = driver_class.__name__
    key = driver_class.key
    if not isinstance(key, str) or not _KEY.match(key):
        raise ValueError(f'{name}.key must be lower-case letters, digits and "_" starting with a '
                         f'letter (at most 32), not {key!r}')
    if not isinstance(driver_class.label, str) or not driver_class.label.strip():
        raise ValueError(f'{name}.label is empty: it is what the pages show')
    for what in ('connection_schema', 'board_schema', 'channel_schema'):
        _check_schema(name, what, getattr(driver_class, what))
    channels = driver_class.default_channels
    if not isinstance(channels, int) or isinstance(channels, bool) or not 1 <= channels <= MAX_CHANNELS:
        raise ValueError(f'{name}.default_channels must be between 1 and {MAX_CHANNELS}')
    for method in ('open', 'start', 'stop'):
        if getattr(driver_class, method) is getattr(DaqDriver, method):
            raise ValueError(f'{name} does not implement {method}() (derive from EventDriver to '
                             f'inherit the run lifecycle)')
    from .base import EventDriver
    if issubclass(driver_class, EventDriver) and driver_class.read is EventDriver.read:
        raise ValueError(f'{name} does not implement read(), so it has no events to deliver')
    # Made here, once: a driver is one object for all its boards. A constructor
    # must only set things up — the hardware is touched in probe() and open().
    try:
        driver = driver_class()
    except Exception as e:
        raise ValueError(f'{name}() could not be created: {type(e).__name__}: {e}')
    return DriverInfo(key=key, label=driver_class.label.strip(),
                      description=str(driver_class.description or '').strip(),
                      # The object's: a built-in reads it from its library when made.
                      version=str(driver.version or ''), driver=driver,
                      builtin=builtin, source=source)


def register(driver_class: Any, source: str = 'registered in code') -> bool:
    """Offer a DaqDriver subclass. True when it is now available; otherwise it
    is listed as unavailable with the reason."""
    with _lock:
        name = getattr(driver_class, 'key', None) or getattr(driver_class, '__name__', 'plug-in')
        try:
            info = _info_from_class(driver_class, source)
        except ValueError as e:
            _refuse(str(name), source, str(e))
            return False
        if info.key in _builtins:
            _refuse(info.key, source, f'"{info.key}" is the key of a built-in driver; choose another')
            return False
        if info.key in _plugins:
            _refuse(info.key, source, f'"{info.key}" is already taken by the driver from '
                                      f'{_plugins[info.key].source}')
            return False
        _plugins[info.key] = info
        logger.info(f'Digitizer driver "{info.key}" ({info.label}) available from {source}')
        return True


def _register_all(found: Any, name: str, source: str) -> None:
    """Whatever a plug-in handed over: one class, several, or a module of them."""
    from .base import EventDriver
    if isinstance(found, type):
        classes = [found]
    elif isinstance(found, (list, tuple)):
        classes = list(found)
    else:
        classes = [value for value in vars(found).values()
                   if isinstance(value, type) and issubclass(value, DaqDriver)
                   and value not in (DaqDriver, EventDriver)
                   and value.__module__ == getattr(found, '__name__', None)]
    if not classes:
        _refuse(name, source, 'it defines no driver (a subclass of app.hardware.daq.DaqDriver '
                              'or EventDriver)')
    for driver_class in classes:
        register(driver_class, source)


def _load_file(path: str) -> None:
    stem = os.path.splitext(os.path.basename(path))[0]
    _seen_files.add(os.path.basename(path))
    try:
        module = plugin_files.load_file(path, 'daq', PLUGIN_LOAD_TIMEOUT_S,
                                        'do that in probe() and connect()')
    except (Exception, SystemExit) as e:
        _refuse(stem, path, f'{type(e).__name__}: {e}')
        return
    _register_all(module, stem, path)


def _load_entry_points() -> None:
    for point in plugin_files.entry_points(ENTRY_POINT_GROUP, logger):
        source = f'the installed package entry point "{point.name}"'
        try:
            found = point.load()
        except (Exception, SystemExit) as e:
            _refuse(point.name, source, f'{type(e).__name__}: {e}')
            continue
        _register_all(found, point.name, source)


def _register_builtins() -> None:
    from . import builtin
    for driver_class in builtin.DRIVERS:
        try:
            info = _info_from_class(driver_class, 'built in', builtin=True)
        except ValueError as e:        # a mistake of ours; never the server's end
            logger.error(f'Built-in driver {driver_class.__name__} is not available: {e}')
            continue
        _builtins[info.key] = info


def load_plugins() -> None:
    """Look for drivers again, forgetting the plug-ins found before (the
    built-in ones are made once and kept: they hold the boards).

    Done once by itself, at the first question. A plug-in file that changed is
    picked up when the server is restarted — deliberately: code that takes data
    is not swapped under a running acquisition. A new file is another matter
    (load_new_files)."""
    global _loaded
    with _lock:
        if not _builtins:
            _register_builtins()
        _plugins.clear()
        del _unavailable[:]
        _seen_files.clear()
        _loaded = True
        _load_entry_points()
        for path in plugin_files.plugin_files('daq'):
            _load_file(path)


def load_new_files() -> List[str]:
    """Load the plug-in files that appeared since the last look (one installed
    from the Settings page) and return their names. A file already loaded is
    left alone even when it changed."""
    _ensure_loaded()
    loaded = []
    with _lock:
        for path in plugin_files.plugin_files('daq'):
            if os.path.basename(path) not in _seen_files:
                _load_file(path)
                loaded.append(os.path.basename(path))
    return loaded


def _ensure_loaded() -> None:
    if not _loaded:
        with _lock:
            if not _loaded:
                load_plugins()


# ── what the rest asks ───────────────────────────────────────────────────────

def get(key: Any) -> Optional[DriverInfo]:
    """An available driver, or None."""
    _ensure_loaded()
    if not isinstance(key, str):
        return None
    with _lock:
        return _builtins.get(key) or _plugins.get(key)


def drivers() -> List[DriverInfo]:
    """Everything there is to list: built in, added, and what could not be loaded."""
    _ensure_loaded()
    with _lock:
        return (list(_builtins.values())
                + sorted(_plugins.values(), key=lambda info: info.label.lower())
                + list(_unavailable))


def unavailable() -> List[DriverInfo]:
    _ensure_loaded()
    with _lock:
        return list(_unavailable)


def why_unavailable(key: Any) -> Optional[str]:
    """The reason a driver of this name cannot be used, for the person asking."""
    _ensure_loaded()
    with _lock:
        for info in _unavailable:
            if info.key == key:
                return info.error
    return None


def driver_key(board: Optional[Dict[str, Any]]) -> str:
    """Which driver a board of the list belongs to (see the module text for
    entries older than drivers)."""
    if not board:
        return CAEN
    key = board.get('driver')
    if isinstance(key, str) and key:
        return key
    if board.get('simulated') is True:
        return DEMO
    if str(board.get('vendor', '')).lower() == SIS3316:
        return SIS3316
    return CAEN


def is_plugin_board(board: Optional[Dict[str, Any]]) -> bool:
    """A board the core reaches only through the driver interface: every one
    that is not a CAEN or SIS3316 board."""
    return driver_key(board) not in (CAEN, SIS3316)


def driver_for(board: Optional[Dict[str, Any]]) -> Optional[DaqDriver]:
    """The driver object of a board, or None when its driver is not there."""
    info = get(driver_key(board))
    return info.driver if info is not None else None


def missing_reason(board: Dict[str, Any]) -> str:
    """Why a board's driver cannot be used, in a sentence for the operator."""
    key = driver_key(board)
    reason = why_unavailable(key)
    if reason:
        return (f'Board {board.get("id")} needs the driver "{key}", which could not be loaded: '
                f'{reason}')
    return (f'Board {board.get("id")} needs the driver "{key}", which is not installed here. '
            f'Install it under Settings, Digitizer drivers, or remove the board.')


def describe_board(board: Dict[str, Any]) -> Dict[str, Any]:
    """What the pages need to know about a board's driver, next to the board."""
    key = driver_key(board)
    info = get(key)
    if info is None or info.driver is None:
        return {'driver': key, 'driver_label': key, 'driver_version': '', 'driver_available': False,
                'driver_error': missing_reason(board), 'pages': [], 'generic': True,
                'capabilities': None}
    return {'driver': key, 'driver_label': info.label, 'driver_version': info.version,
            'driver_available': True, 'driver_error': None, 'pages': list(info.driver.pages),
            'generic': not info.driver.pages,
            'capabilities': info.driver.capabilities.describe()}
