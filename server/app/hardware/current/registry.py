"""
The current modules this installation can use, built in or added.

Every module is listed here with what the pages and the routes need to know
about it without knowing the instrument: its key (what conf/current.json
calls it), a label, whether it reports one current or a set of channels, and
its settings as a schema the Settings page can draw.

The built-in ones (none, TetrAMM, RBD 9103, the monitored Graphite value) are
the controllers in app/utils/, listed as they are: their device code is not
touched and their settings cards stay the hand-written ones.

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

import importlib.util
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .base import MAX_CHANNELS, CurrentModule, SettingField, stored_settings
from ...utils import instance

logger = logging.getLogger(__name__)

# How long a plug-in file may take to load before it is given up on.
PLUGIN_LOAD_TIMEOUT_S = 10.0

ENTRY_POINT_GROUP = 'webdaq.current_modules'
_KEY = re.compile(r'^[a-z][a-z0-9_]{0,31}$')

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
    # the simulated beam of hardware/current/simulated.py.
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


_lock = threading.RLock()
_builtins: Dict[str, ModuleInfo] = {}
_plugins: Dict[str, ModuleInfo] = {}
_unavailable: List[ModuleInfo] = []
_loaded = False


# ── the built-in modules ─────────────────────────────────────────────────────
# The controllers are imported when one is asked for, not here: listing the
# modules must not need pyserial.

def _no_current(settings: Dict[str, Any]):
    from ...utils.no_current import NoCurrentController
    return NoCurrentController()


def _tetramm(settings: Dict[str, Any]):
    from ...utils.tetramm import TetrAMMController
    return TetrAMMController(
        ip=settings.get("tetramm_ip", DEFAULT_TETRAMM_IP),
        port=settings.get("tetramm_port", 10001)
    )


def _rbd9103(settings: Dict[str, Any]):
    from ...utils.rbd9103 import RBD9103Controller
    return RBD9103Controller(
        port=settings.get("rbd9103_port", ""),
        baudrate=settings.get("rbd9103_baudrate", 57600),
        high_speed=settings.get("rbd9103_high_speed", False)
    )


def _graphite(settings: Dict[str, Any]):
    from ...utils.graphite_current import GraphiteCurrentController
    return GraphiteCurrentController(
        metric=settings.get("graphite_metric", ""),
        scale=settings.get("graphite_metric_scale", 1.0),
        poll_interval_s=settings.get("graphite_poll_interval_s", 1.0),
    )


def _register_builtins() -> None:
    # The schemas name what /current/module_settings takes for each of them.
    for info in (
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
    ):
        _builtins[info.key] = info


_register_builtins()


# ── plug-ins ─────────────────────────────────────────────────────────────────

def plugins_dir() -> str:
    """Where a laboratory puts its own current modules (created on first use)."""
    path = os.path.join(instance.instance_dir(), 'plugins', 'current')
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        logger.warning(f'The plug-in directory {path} could not be created: {e}')
    return path


def _refuse(name: str, source: str, reason: str) -> None:
    """List something that could not be offered, and say so once in the log."""
    logger.error(f'Current module {name!r} from {source} is not available: {reason}')
    _unavailable.append(ModuleInfo(key=name, label=name, source=source, available=False, error=reason))


def _info_from_class(module_class: Any, source: str) -> ModuleInfo:
    """What the registry needs, checked. ValueError says what the author got wrong."""
    if not (isinstance(module_class, type) and issubclass(module_class, CurrentModule)):
        raise ValueError('it is not a subclass of app.hardware.current.CurrentModule')
    name = module_class.__name__
    key = module_class.key
    if not isinstance(key, str) or not _KEY.match(key):
        raise ValueError(f'{name}.key must be lower-case letters, digits and "_" starting with a '
                         f'letter (at most 32), not {key!r}')
    if not isinstance(module_class.label, str) or not module_class.label.strip():
        raise ValueError(f'{name}.label is empty: it is what the Settings page shows')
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


def register(module_class: Any, source: str = 'registered in code') -> bool:
    """
    Offer a CurrentModule subclass. True when it is now available; otherwise it
    is listed as unavailable with the reason.
    """
    with _lock:
        name = getattr(module_class, 'key', None) or getattr(module_class, '__name__', 'plug-in')
        try:
            info = _info_from_class(module_class, source)
        except ValueError as e:
            _refuse(str(name), source, str(e))
            return False
        if info.key in _builtins:
            _refuse(info.key, source, f'"{info.key}" is the key of a built-in module; choose another')
            return False
        if info.key in _plugins:
            _refuse(info.key, source, f'"{info.key}" is already taken by the module from '
                                      f'{_plugins[info.key].source}')
            return False
        _plugins[info.key] = info
        logger.info(f'Current module "{info.key}" ({info.label}) available from {source}')
        return True


def _register_all(found: Any, name: str, source: str) -> None:
    """Whatever a plug-in handed over: one class, several, or a module of them."""
    if isinstance(found, type):
        classes = [found]
    elif isinstance(found, (list, tuple)):
        classes = list(found)
    else:
        classes = [value for value in vars(found).values()
                   if isinstance(value, type) and issubclass(value, CurrentModule)
                   and value is not CurrentModule
                   and value.__module__ == getattr(found, '__name__', None)]
    if not classes:
        _refuse(name, source, 'it defines no current module (a subclass of '
                              'app.hardware.current.CurrentModule)')
    for module_class in classes:
        register(module_class, source)


def _load_file(path: str) -> None:
    stem = os.path.splitext(os.path.basename(path))[0]
    # Its own name, so that two plug-ins, or a plug-in and a package called
    # the same, cannot be mistaken for each other.
    module_name = f'webdaq_current_plugin_{re.sub(r"[^0-9A-Za-z_]", "_", stem)}'
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError('not a Python file that can be loaded')
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module       # dataclasses and pickling look it up
        # In a thread, and not waited for beyond a limit: a plug-in that hangs
        # while being loaded (waiting for its instrument, say) would otherwise
        # keep the whole server from starting, whatever module is in use.
        logger.info(f'Loading the current-module plug-in {path}')
        failure = []

        def load():
            try:
                spec.loader.exec_module(module)
            except BaseException as e:               # noqa: BLE001 — reported below
                failure.append(e)

        loader = threading.Thread(target=load, name=f'load-plugin-{stem}', daemon=True)
        loader.start()
        loader.join(PLUGIN_LOAD_TIMEOUT_S)
        if loader.is_alive():
            sys.modules.pop(module_name, None)
            raise ImportError(f'it did not finish loading within {PLUGIN_LOAD_TIMEOUT_S:.0f} s '
                              f'(a plug-in must not wait for its instrument while it is being '
                              f'loaded: do that in connect())')
        if failure:
            sys.modules.pop(module_name, None)
            raise failure[0]
    except (Exception, SystemExit) as e:
        # Anything at all: a syntax error, a missing package, a sys.exit().
        _refuse(stem, path, f'{type(e).__name__}: {e}')
        return
    _register_all(module, stem, path)


def _load_entry_points() -> None:
    try:
        from importlib import metadata
        found = metadata.entry_points()
        # Python 3.10 and later select by group; before that it is a dict.
        points = (found.select(group=ENTRY_POINT_GROUP) if hasattr(found, 'select')
                  else found.get(ENTRY_POINT_GROUP, []))
    except Exception as e:
        logger.warning(f'Installed current-module plug-ins could not be listed: {e}')
        return
    for point in sorted(points, key=lambda p: p.name):
        source = f'the installed package entry point "{point.name}"'
        try:
            found_object = point.load()
        except (Exception, SystemExit) as e:
            _refuse(point.name, source, f'{type(e).__name__}: {e}')
            continue
        _register_all(found_object, point.name, source)


def load_plugins() -> None:
    """
    Look for plug-ins again, forgetting the ones found before.

    Done once by itself, at the first question. A file added later is picked up
    when the server is restarted — deliberately: code that measures the beam is
    not swapped under a running acquisition.
    """
    global _loaded
    with _lock:
        _plugins.clear()
        del _unavailable[:]
        _loaded = True
        # First, so that no plug-in can take its key.
        from .simulated import SimulatedBeamCurrent
        register(SimulatedBeamCurrent, 'built in (demo mode)')
        _load_entry_points()
        directory = plugins_dir()
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            names = []
        for name in names:
            # "_helpers.py" is a plug-in's own business, not a plug-in.
            if name.endswith('.py') and not name.startswith(('_', '.')):
                _load_file(os.path.join(directory, name))


def _ensure_loaded() -> None:
    if not _loaded:
        with _lock:
            if not _loaded:
                load_plugins()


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
    _ensure_loaded()
    if not isinstance(key, str):
        return None
    with _lock:
        info = _builtins.get(key) or _plugins.get(key)
    return info if _offered(info) else None


def modules() -> List[ModuleInfo]:
    """Everything there is to list: built in, added, and what could not be loaded."""
    _ensure_loaded()
    with _lock:
        found = (list(_builtins.values())
                 + sorted(_plugins.values(), key=lambda info: info.label.lower())
                 + list(_unavailable))
    return [info for info in found if _offered(info)]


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
    _ensure_loaded()
    with _lock:
        for info in _unavailable:
            if info.key == key:
                return info.error
        hidden = _plugins.get(key) if isinstance(key, str) else None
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
