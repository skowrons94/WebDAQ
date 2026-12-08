"""
The digitizer drivers this installation can use, built in or added.

Three are built in: CAEN boards (through the caendaq module), the Struck
SIS3316, and the demo source. A laboratory's own driver is found in the same
two places as a current module, with the same loader (core/plugins.py):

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
("simulated": true), and are read as such. board_kind() is the one place that
says which: everything else asks the board's driver.
"""

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from ...core import plugins as plugin_files
from ...core.fields import SettingField
from .base import MAX_CHANNELS, DaqDriver

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = 'webdaq.daq_drivers'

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
        raise ValueError('it is not a subclass of app.boards.drivers.DaqDriver')
    name = driver_class.__name__
    key = plugin_files.check_key(driver_class, 'the pages')
    for what in ('connection_schema', 'board_schema', 'channel_schema'):
        _check_schema(name, what, getattr(driver_class, what))
    channels = driver_class.default_channels
    if not isinstance(channels, int) or isinstance(channels, bool) or not 1 <= channels <= MAX_CHANNELS:
        raise ValueError(f'{name}.default_channels must be between 1 and {MAX_CHANNELS}')
    for method in ('open', 'start', 'stop'):
        if getattr(driver_class, method) is getattr(DaqDriver, method):
            raise ValueError(f'{name} does not implement {method}() (derive from EventDriver to '
                             f'inherit the run lifecycle)')
    from .events import EventDriver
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


def _is_driver_class(value: Any) -> bool:
    from .events import EventDriver
    return isinstance(value, type) and issubclass(value, DaqDriver) and value not in (DaqDriver, EventDriver)


def _register_builtins(registry: plugin_files.Registry) -> None:
    """The built-in drivers are made once and kept: they hold the boards."""
    if registry.builtins:
        return
    from .caen import CaenDriver
    from .demo import DemoDriver
    from .sis3316 import Sis3316Driver
    for driver_class in (CaenDriver, Sis3316Driver, DemoDriver):
        try:
            info = _info_from_class(driver_class, 'built in', builtin=True)
        except ValueError as e:        # a mistake of ours; never the server's end
            logger.error(f'Built-in driver {driver_class.__name__} is not available: {e}')
            continue
        registry.builtins[info.key] = info


_registry = plugin_files.Registry(
    'daq', ENTRY_POINT_GROUP, 'digitizer driver', logger, _info_from_class,
    lambda name, source, reason: DriverInfo(key=name, label=name, source=source, available=False, error=reason),
    _is_driver_class, 'it defines no driver (a subclass of app.boards.drivers.DaqDriver or EventDriver)',
    'do that in probe() and connect()', before_load=_register_builtins)

register = _registry.register
load_plugins = _registry.load
load_new_files = _registry.load_new_files
plugins_dir = _registry.directory
get = _registry.get
drivers = _registry.listing
unavailable = _registry.unavailable
why_unavailable = _registry.why_unavailable


def board_kind(board: Optional[Dict[str, Any]]) -> str:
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


def driver_for(board: Optional[Dict[str, Any]]) -> Optional[DaqDriver]:
    """The driver object of a board, or None when its driver is not there."""
    info = get(board_kind(board))
    return info.driver if info is not None else None


def missing_reason(board: Dict[str, Any]) -> str:
    """Why a board's driver cannot be used, in a sentence for the operator."""
    key = board_kind(board)
    reason = why_unavailable(key)
    if reason:
        return (f'Board {board.get("id")} needs the driver "{key}", which could not be loaded: '
                f'{reason}')
    return (f'Board {board.get("id")} needs the driver "{key}", which is not installed here. '
            f'Install it under Settings, Digitizer drivers, or remove the board.')


def describe_board(board: Dict[str, Any]) -> Dict[str, Any]:
    """What the pages need to know about a board's driver, next to the board."""
    key = board_kind(board)
    info = get(key)
    if info is None or info.driver is None:
        return {'driver': key, 'driver_label': key, 'driver_version': '', 'driver_available': False,
                'driver_error': missing_reason(board), 'pages': [], 'generic': True,
                'capabilities': None}
    return {'driver': key, 'driver_label': info.label, 'driver_version': info.version,
            'driver_available': True, 'driver_error': None, 'pages': list(info.driver.pages),
            'generic': not info.driver.pages,
            'capabilities': info.driver.capabilities.describe()}
