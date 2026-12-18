"""
The slow-control drivers this server knows, by key: the built-in ones and a
laboratory's own, found as the other plug-ins are (core/plugins.py):

* Python entry points of the group ``webdaq.slow_control_drivers``;
* ``*.py`` files in ``<installation directory>/plugins/slow_control/``.

A driver is a subclass of app.readers.slow_control.base.Driver.
"""

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Type

from ...core import plugins as plugin_files
from .base import Driver
from .edwards import NEXT, NXDS
from .leybold_cryo import CoolDrive
from .ni_cdaq import NiCDaq
from .pfeiffer_gauge import TPG256, TPG36x
from .pfeiffer_turbo import HiPace

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = 'webdaq.slow_control_drivers'

# Probe order matters on a port of unknown kind: the TPG 36x answers AYT,
# which tells it from the MaxiGauge.
BUILTINS = (TPG36x, TPG256, NXDS, NEXT, HiPace, CoolDrive, NiCDaq)


@dataclass(frozen=True)
class DriverInfo:
    key: str
    label: str
    cls: Optional[Type[Driver]] = None
    builtin: bool = False
    source: str = 'built in'
    available: bool = True
    error: Optional[str] = None


def _info_from_class(cls: Any, source: str, builtin: bool = False) -> DriverInfo:
    """What the registry needs, checked. ValueError says what the author got wrong."""
    if not (isinstance(cls, type) and issubclass(cls, Driver)):
        raise ValueError('it is not a subclass of app.readers.slow_control.base.Driver')
    key = plugin_files.check_key(cls, 'the pages')
    for method in ('probe', 'readings', 'read'):
        if getattr(cls, method) is getattr(Driver, method):
            raise ValueError(f'{cls.__name__} does not implement {method}()')
    return DriverInfo(key=key, label=cls.label.strip(), cls=cls, builtin=builtin, source=source)


def _before_load(registry: plugin_files.Registry) -> None:
    if not registry.builtins:
        registry.builtins.update((cls.key, _info_from_class(cls, 'built in', builtin=True)) for cls in BUILTINS)


_registry = plugin_files.Registry(
    'slow_control', ENTRY_POINT_GROUP, 'slow-control driver', logger, _info_from_class,
    lambda name, source, reason: DriverInfo(key=name, label=name, source=source, available=False, error=reason),
    lambda value: isinstance(value, type) and issubclass(value, Driver) and value is not Driver,
    'it defines no slow-control driver (a subclass of app.readers.slow_control.base.Driver)',
    'do that in probe() and read()', before_load=_before_load)

load_plugins = _registry.load
load_new_files = _registry.load_new_files
plugins_dir = _registry.directory
listing = _registry.listing


def get(key: Any) -> Optional[Type[Driver]]:
    info = _registry.get(key)
    return info.cls if info is not None else None


def drivers() -> Dict[str, Type[Driver]]:
    """The available drivers by key, the built-in ones first, in probe order."""
    return {info.key: info.cls for info in _registry.listing() if info.available}


def describe() -> List[dict]:
    return [cls.describe() for cls in drivers().values()]
