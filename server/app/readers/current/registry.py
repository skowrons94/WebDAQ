"""
The current modules this installation can use, built in or added.

Every module is listed here with what the pages and the routes need to know
about it without knowing the instrument: its key (what conf/current.json
calls it), a label, whether it reports one current or a set of channels, and
its settings as a schema the Settings page can draw.

The built-in ones (none, TetrAMM, RBD 9103, the monitored Graphite value) are
the modules beside this file; their settings cards stay the hand-written ones.

A laboratory's own module is found in two places, at the first question asked
after the server starts:

* Python entry points of the group ``webdaq.current_modules`` — for a module
  that is an installed package;
* ``*.py`` files in ``<installation directory>/plugins/current/`` — for one
  that is a single file. The installation directory is where the accounts
  live (app/utils/instance.py): it belongs to the installation, not to one
  measurement, and only someone who administers the machine can write there.
  That matters, because a plug-in is code the server runs.

A plug-in that cannot be loaded never stops the server. It is logged and
listed as unavailable, with the reason, so the person who put it there finds
out on the Settings page why it is not offered.
"""

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from ...core import plugins as plugin_files
from ...core.fields import SettingField, stored_settings
from .base import MAX_CHANNELS, CurrentModule

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = 'webdaq.current_modules'

# A usual out-of-the-box TetrAMM address, offered as a starting point; the
# laboratory's own is set under Settings → Current module.
DEFAULT_TETRAMM_IP = "192.168.0.10"


@dataclass(frozen=True)
class ModuleInfo:
    key: str
    label: str
    description: str = ''
    single_channel: bool = True
    schema: Tuple[SettingField, ...] = ()
    # Builds the controller. A plug-in is given its own settings; a built-in
    # the whole of conf/current.json, where its settings have always been.
    factory: Optional[Callable[[Dict[str, Any]], Any]] = None
    builtin: bool = False
    source: str = 'built in'
    available: bool = True
    error: Optional[str] = None
    # Offered only while the experiment is in demo mode (services/demo.py):
    # the simulated beam of simulated.py.
    demo_only: bool = False

    def describe(self) -> Dict[str, Any]:
        return {
            'key': self.key, 'label': self.label, 'description': self.description or self.label,
            'single_channel': self.single_channel, 'builtin': self.builtin,
            # A built-in keeps its hand-written settings card; anything else is
            # drawn from the schema.
            'generic_settings': not self.builtin,
            'schema': [field.to_dict() for field in self.schema],
            'source': self.source, 'available': self.available, 'error': self.error,
        }


# ── the built-in modules ─────────────────────────────────────────────────────
# The controllers are imported when one is asked for, not here: listing the
# modules must not need pyserial.

def _no_current(settings: Dict[str, Any]):
    from .none import NoCurrentController
    return NoCurrentController()


def _tetramm(settings: Dict[str, Any]):
    from .tetramm import TetrAMMController
    return TetrAMMController(
        ip=settings.get("tetramm_ip", DEFAULT_TETRAMM_IP),
        port=settings.get("tetramm_port", 10001)
    )


def _rbd9103(settings: Dict[str, Any]):
    from .rbd9103 import RBD9103Controller
    return RBD9103Controller(
        port=settings.get("rbd9103_port", ""),
        baudrate=settings.get("rbd9103_baudrate", 57600),
        high_speed=settings.get("rbd9103_high_speed", False)
    )


def _graphite(settings: Dict[str, Any]):
    from .graphite import GraphiteCurrentController
    return GraphiteCurrentController(
        metric=settings.get("graphite_metric", ""),
        scale=settings.get("graphite_metric_scale", 1.0),
        poll_interval_s=settings.get("graphite_poll_interval_s", 1.0),
    )


BUILTINS = (
    ModuleInfo('none', 'no current module',
               'None: this experiment measures no beam current',
               single_channel=True, factory=_no_current, builtin=True),
    ModuleInfo('tetramm', 'TetrAMM', 'TetrAMM (4-channel TCP/IP)',
               single_channel=False, factory=_tetramm, builtin=True, schema=(
                   SettingField('ip', 'IP address', 'text', DEFAULT_TETRAMM_IP),
                   SettingField('port', 'Port', 'number', 10001, minimum=1, maximum=65535),
                   SettingField('charge_channel', 'Charge channel', 'choice', '0',
                                choices=('0', '1', '2', '3'),
                                help='The channel read out as the beam current and integrated '
                                     'into the accumulated charge.'),
               )),
    ModuleInfo('rbd9103', 'RBD 9103', 'RBD 9103 (single-channel serial)',
               single_channel=True, factory=_rbd9103, builtin=True, schema=(
                   SettingField('port', 'Serial port', 'text', ''),
                   SettingField('baudrate', 'Baud rate', 'choice', '57600',
                                choices=('57600', '230400')),
                   SettingField('high_speed', 'High speed (10 samples per message)', 'boolean', False),
               )),
    ModuleInfo('graphite', 'Monitored value', 'Monitored value (Graphite metric)',
               single_channel=True, factory=_graphite, builtin=True, schema=(
                   SettingField('metric', 'Metric path', 'text', ''),
                   SettingField('scale', 'Scale to µA', 'number', 1.0),
                   SettingField('poll_interval_s', 'Poll interval', 'number', 1.0,
                                unit='s', minimum=0.2),
               )),
)


# ── plug-ins ─────────────────────────────────────────────────────────────────

def _info_from_class(module_class: Any, source: str) -> ModuleInfo:
    """What the registry needs, checked. ValueError says what the author got wrong."""
    if not (isinstance(module_class, type) and issubclass(module_class, CurrentModule)):
        raise ValueError('it is not a subclass of app.hardware.current.CurrentModule')
    name = module_class.__name__
    key = plugin_files.check_key(module_class, 'the Settings page')
    if module_class.read is CurrentModule.read and module_class.acquire is CurrentModule.acquire:
        raise ValueError(f'{name} implements neither read() nor acquire(), so it has nothing to measure with')
    schema = tuple(module_class.settings_schema or ())
    if not all(isinstance(field, SettingField) for field in schema):
        raise ValueError(f'{name}.settings_schema must be a list of SettingField')
    keys = [field.key for field in schema]
    if len(set(keys)) != len(keys):
        raise ValueError(f'{name}.settings_schema names a setting twice')
    single = bool(module_class.single_channel)
    if not single:
        channels = module_class.channels
        if not isinstance(channels, int) or isinstance(channels, bool) or not 1 <= channels <= MAX_CHANNELS:
            raise ValueError(f'{name}.channels must be between 1 and {MAX_CHANNELS}')
    return ModuleInfo(
        key=key, label=module_class.label.strip(),
        description=str(module_class.description or '').strip(),
        single_channel=single, schema=schema,
        factory=lambda settings, _class=module_class: _class(settings),
        builtin=False, source=source,
        demo_only=bool(getattr(module_class, 'demo_only', False)))


def _before_load(registry: plugin_files.Registry) -> None:
    if not registry.builtins:
        registry.builtins.update((info.key, info) for info in BUILTINS)
    # First, so that no plug-in can take its key.
    from .simulated import SimulatedBeamCurrent
    registry.register(SimulatedBeamCurrent, 'built in (demo mode)')


_registry = plugin_files.Registry(
    'current', ENTRY_POINT_GROUP, 'current module', logger, _info_from_class,
    lambda name, source, reason: ModuleInfo(key=name, label=name, source=source, available=False, error=reason),
    lambda value: isinstance(value, type) and issubclass(value, CurrentModule) and value is not CurrentModule,
    'it defines no current module (a subclass of app.hardware.current.CurrentModule)',
    'do that in connect()', before_load=_before_load)

register = _registry.register
load_plugins = _registry.load
load_new_files = _registry.load_new_files
plugins_dir = _registry.directory


# ── what the routes ask ──────────────────────────────────────────────────────

def _offered(info: Optional[ModuleInfo]) -> bool:
    """A demo-only module exists only while the experiment is in demo mode:
    outside it, it is not listed and cannot be chosen."""
    if info is None or not info.demo_only:
        return info is not None
    from ...services import demo
    return demo.enabled()


def get(key: Any) -> Optional[ModuleInfo]:
    """An available module, or None."""
    info = _registry.get(key)
    return info if _offered(info) else None


def modules() -> List[ModuleInfo]:
    """Everything there is to list: built in, added, and what could not be loaded."""
    return [info for info in _registry.listing() if _offered(info)]


def keys() -> List[str]:
    """The keys that can be chosen."""
    return [info.key for info in modules() if info.available]


def is_plugin(key: Any) -> bool:
    info = get(key)
    return info is not None and not info.builtin


def is_single_channel(key: Any) -> bool:
    """
    Whether a module reports one current rather than a set of channels.

    A key nobody knows (a plug-in that was removed) counts as single: nothing
    measures in its place, and "nothing" answers in the single-channel shape.
    """
    info = get(key)
    return True if info is None else info.single_channel


def why_unavailable(key: Any) -> Optional[str]:
    """The reason a module of this name cannot be used, for the person asking."""
    reason = _registry.why_unavailable(key)
    if reason:
        return reason
    hidden = _registry.plugins.get(key) if isinstance(key, str) else None
    if hidden is not None and not _offered(hidden):
        return 'it is only offered in demo mode (Settings, Demo mode).'
    return None


def plugin_settings(key: str, stored: Any) -> Dict[str, Any]:
    """A plug-in's settings from what conf/current.json holds for it."""
    info = get(key)
    return stored_settings(info.schema if info else (), stored)


def create(key: str, settings: Dict[str, Any]) -> Any:
    """
    A new controller of this module. `settings` is the plug-in's own settings
    (see plugin_settings), or all of conf/current.json for a built-in.
    """
    info = get(key)
    if info is None or info.factory is None:
        raise KeyError(why_unavailable(key) or f'There is no current module called "{key}".')
    return info.factory(settings)
