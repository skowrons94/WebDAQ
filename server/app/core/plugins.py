"""
What every kind of plug-in has in common: finding, loading and listing them.

A current module (readers/current), a digitizer driver (boards/drivers) and a
slow-control driver (readers/slow_control) are found in the same two places —
Python entry points of an installed package, and ``*.py`` files in
``<installation directory>/plugins/<kind>/`` — and are loaded with the same
care: in a thread that is not waited for beyond a limit, and with every
failure turned into a reason that is listed, never into a server that does
not start. `Registry` is the list of one kind: the built-in ones, the added
ones and the ones that could not be loaded.

Installing a file from the Settings page is here too (`install_file`), so
there is one set of checks for every kind. A plug-in is code the server runs
with its own rights: only an administrator of the installation may add one,
and the page says so.
"""

import importlib.util
import logging
import os
import re
import sys
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..utils import instance

logger = logging.getLogger(__name__)

# The kinds there are, with what a person calls them.
KINDS = {'current': 'current module', 'daq': 'digitizer driver', 'slow_control': 'slow-control driver'}

# How long a plug-in file may take to load before it is given up on.
LOAD_TIMEOUT_S = 10.0
KEY = re.compile(r'^[a-z][a-z0-9_]{0,31}$')

# A plug-in is one source file; this is far more than any needs.
MAX_PLUGIN_BYTES = 1024 * 1024
_FILE_NAME = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,63}\.py$')


class PluginFileError(ValueError):
    """A refusal with a message meant for the person at the screen."""


def plugins_dir(kind: str) -> str:
    """Where a laboratory puts its own plug-ins of a kind (created on first use)."""
    path = os.path.join(instance.instance_dir(), 'plugins', kind)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        logger.warning(f'The plug-in directory {path} could not be created: {e}')
    return path


def plugin_files(kind: str) -> List[str]:
    """The files that are plug-ins, in the order they are loaded.
    "_helpers.py" is a plug-in's own business, not a plug-in."""
    directory = plugins_dir(kind)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    return [os.path.join(directory, name) for name in names
            if name.endswith('.py') and not name.startswith(('_', '.'))]


def load_file(path: str, kind: str, timeout_s: float, hint: str = '') -> Any:
    """
    The module a plug-in file defines. Raises (anything at all: a syntax
    error, a missing package, a sys.exit()) when it cannot be loaded.

    In a thread, and not waited for beyond `timeout_s`: a plug-in that hangs
    while being loaded (waiting for its instrument, say) would otherwise keep
    the whole server from starting.
    """
    stem = os.path.splitext(os.path.basename(path))[0]
    # Its own name, so that two plug-ins, or a plug-in and a package called
    # the same, cannot be mistaken for each other.
    module_name = f'webdaq_{kind}_plugin_{re.sub(r"[^0-9A-Za-z_]", "_", stem)}'
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError('not a Python file that can be loaded')
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module       # dataclasses and pickling look it up
    logger.info(f'Loading the {KINDS.get(kind, kind)} plug-in {path}')
    failure: List[BaseException] = []

    def load():
        try:
            spec.loader.exec_module(module)
        except BaseException as e:               # noqa: BLE001 — reported by the caller
            failure.append(e)

    loader = threading.Thread(target=load, name=f'load-plugin-{stem}', daemon=True)
    loader.start()
    loader.join(timeout_s)
    if loader.is_alive():
        sys.modules.pop(module_name, None)
        raise ImportError(f'it did not finish loading within {timeout_s:.0f} s '
                          f'(a plug-in must not wait for its instrument while it is being '
                          f'loaded{": " + hint if hint else ""})')
    if failure:
        sys.modules.pop(module_name, None)
        raise failure[0]
    return module


def entry_points(group: str, log: Any = None) -> List[Any]:
    """The installed entry points of a group, by name. A listing that fails
    is said in the asking registry's log, and is nobody's end."""
    try:
        from importlib import metadata
        found = metadata.entry_points()
        # Python 3.10 and later select by group; before that it is a dict.
        points = (found.select(group=group) if hasattr(found, 'select') else found.get(group, []))
    except Exception as e:
        (log or logger).warning(f'Installed plug-ins ({group}) could not be listed: {e}')
        return []
    return sorted(points, key=lambda p: p.name)


class Registry:
    """
    The plug-ins of one kind, with the built-in ones beside them.

    `check(cls, source)` turns a class into the kind's info object (with
    `key`, `label`, `source`, `available`, `error`) or raises ValueError with
    what its author got wrong; `unavailable(name, source, reason)` makes the
    info of something that could not be offered. `defines(value)` says
    whether a value found in a file is a plug-in class of this kind, and
    `defines_none` is the reason given for a file without one. `before_load()`
    runs at each (re)load, before the plug-ins are looked for.

    Loaded once by itself, at the first question. A file that changed is
    picked up when the server is restarted — deliberately: code that measures
    or takes data is not swapped under a running acquisition. A new file is
    another matter (load_new_files).
    """

    def __init__(self, kind: str, group: str, noun: str, log: logging.Logger,
                 check: Callable[[Any, str], Any], unavailable: Callable[[str, str, str], Any],
                 defines: Callable[[Any], bool], defines_none: str, hint: str,
                 before_load: Optional[Callable[['Registry'], None]] = None):
        self.kind, self.group, self.noun, self.log = kind, group, noun, log
        self._check, self._unavailable, self._defines = check, unavailable, defines
        self._defines_none, self._hint, self._before_load = defines_none, hint, before_load
        self.lock = threading.RLock()
        self.builtins: Dict[str, Any] = {}
        self.plugins: Dict[str, Any] = {}
        self.refused: List[Any] = []
        self._seen_files: set = set()
        self._loaded = False

    def directory(self) -> str:
        return plugins_dir(self.kind)

    def _refuse(self, name: str, source: str, reason: str) -> None:
        """List something that could not be offered, and say so once in the log."""
        self.log.error(f'{self.noun[:1].upper()}{self.noun[1:]} {name!r} from {source} is not available: {reason}')
        self.refused.append(self._unavailable(name, source, reason))

    def register(self, cls: Any, source: str = 'registered in code') -> bool:
        """Offer a plug-in class. True when it is now available; otherwise it
        is listed as unavailable with the reason."""
        with self.lock:
            name = getattr(cls, 'key', None) or getattr(cls, '__name__', 'plug-in')
            try:
                info = self._check(cls, source)
            except ValueError as e:
                self._refuse(str(name), source, str(e))
                return False
            word = self.noun.split()[-1]
            if info.key in self.builtins:
                self._refuse(info.key, source, f'"{info.key}" is the key of a built-in {word}; choose another')
                return False
            if info.key in self.plugins:
                self._refuse(info.key, source, f'"{info.key}" is already taken by the {word} from '
                                               f'{self.plugins[info.key].source}')
                return False
            self.plugins[info.key] = info
            self.log.info(f'{self.noun[:1].upper()}{self.noun[1:]} "{info.key}" ({info.label}) '
                          f'available from {source}')
            return True

    def _register_all(self, found: Any, name: str, source: str) -> None:
        """Whatever a plug-in handed over: one class, several, or a module of them."""
        if isinstance(found, type):
            classes = [found]
        elif isinstance(found, (list, tuple)):
            classes = list(found)
        else:
            classes = [value for value in vars(found).values()
                       if self._defines(value) and value.__module__ == getattr(found, '__name__', None)]
        if not classes:
            self._refuse(name, source, self._defines_none)
        for cls in classes:
            self.register(cls, source)

    def _load_file(self, path: str) -> None:
        stem = os.path.splitext(os.path.basename(path))[0]
        self._seen_files.add(os.path.basename(path))
        try:
            module = load_file(path, self.kind, LOAD_TIMEOUT_S, self._hint)
        except (Exception, SystemExit) as e:
            # Anything at all: a syntax error, a missing package, a sys.exit().
            self._refuse(stem, path, f'{type(e).__name__}: {e}')
            return
        self._register_all(module, stem, path)

    def load(self) -> None:
        """Look for plug-ins again, forgetting the ones found before."""
        with self.lock:
            self.plugins.clear()
            del self.refused[:]
            self._seen_files.clear()
            self._loaded = True
            if self._before_load is not None:
                self._before_load(self)
            for point in entry_points(self.group, self.log):
                source = f'the installed package entry point "{point.name}"'
                try:
                    found = point.load()
                except (Exception, SystemExit) as e:
                    self._refuse(point.name, source, f'{type(e).__name__}: {e}')
                    continue
                self._register_all(found, point.name, source)
            for path in plugin_files(self.kind):
                self._load_file(path)

    def load_new_files(self) -> List[str]:
        """Load the plug-in files that appeared since the last look (one
        installed from the Settings page), and return their names. A file
        already loaded is left alone even when it changed."""
        self.ensure_loaded()
        loaded = []
        with self.lock:
            for path in plugin_files(self.kind):
                if os.path.basename(path) not in self._seen_files:
                    self._load_file(path)
                    loaded.append(os.path.basename(path))
        return loaded

    def ensure_loaded(self) -> None:
        if not self._loaded:
            with self.lock:
                if not self._loaded:
                    self.load()

    def get(self, key: Any) -> Any:
        """An available one, or None."""
        self.ensure_loaded()
        if not isinstance(key, str):
            return None
        with self.lock:
            return self.builtins.get(key) or self.plugins.get(key)

    def listing(self) -> List[Any]:
        """Everything there is to list: built in, added, and what could not be loaded."""
        self.ensure_loaded()
        with self.lock:
            return (list(self.builtins.values())
                    + sorted(self.plugins.values(), key=lambda info: info.label.lower())
                    + list(self.refused))

    def unavailable(self) -> List[Any]:
        self.ensure_loaded()
        with self.lock:
            return list(self.refused)

    def why_unavailable(self, key: Any) -> Optional[str]:
        """The reason one of this name cannot be used, for the person asking."""
        self.ensure_loaded()
        with self.lock:
            for info in self.refused:
                if info.key == key:
                    return info.error
        return None


def check_key(cls: Any, what: str) -> str:
    """A plug-in class's key and label, checked: ValueError says what is wrong."""
    name = cls.__name__
    key = cls.key
    if not isinstance(key, str) or not KEY.match(key):
        raise ValueError(f'{name}.key must be lower-case letters, digits and "_" starting with a '
                         f'letter (at most 32), not {key!r}')
    if not isinstance(cls.label, str) or not cls.label.strip():
        raise ValueError(f'{name}.label is empty: it is what {what} shows')
    return key


# ── installing from the Settings page ────────────────────────────────────────

def check_file(kind: str, name: Any, content: bytes) -> Tuple[str, str]:
    """(file name, source text) of an uploaded plug-in, or PluginFileError.

    The source is compiled, not run: a file that is not Python is refused
    here rather than listed as broken. Whether it defines a plug-in is found
    out when it is loaded.
    """
    if kind not in KINDS:
        raise PluginFileError('There is no such kind of plug-in.')
    name = os.path.basename(str(name or '').replace('\\', '/'))
    if not _FILE_NAME.match(name):
        raise PluginFileError('A plug-in is a Python file whose name is letters, digits and "_" '
                              'and ends in .py, for example my_digitizer.py.')
    if not content:
        raise PluginFileError('The file is empty.')
    if len(content) > MAX_PLUGIN_BYTES:
        raise PluginFileError('The file is larger than 1 MB: a plug-in is one source file.')
    try:
        source = content.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise PluginFileError('The file is not text (UTF-8).')
    try:
        compile(source, name, 'exec')
    except (SyntaxError, ValueError) as e:
        line = f' (line {e.lineno})' if getattr(e, 'lineno', None) else ''
        raise PluginFileError(f'The file is not valid Python{line}: {getattr(e, "msg", None) or e}')
    return name, source


def install_file(kind: str, name: Any, content: bytes, replace: bool = False) -> Dict[str, Any]:
    """Put an uploaded plug-in file into the installation's plug-in directory.

    Returns {'name', 'path', 'replaced'}. An existing file of that name is
    only overwritten when asked: its code may be taking data right now, and
    the copy in memory stays the one in use until the server is restarted.
    """
    name, source = check_file(kind, name, content)
    path = os.path.join(plugins_dir(kind), name)
    existed = os.path.exists(path)
    if existed and not replace:
        raise PluginFileError(f'There is already a plug-in file called {name}. Remove it first, '
                              f'or choose to replace it.')
    from ..utils.files import replace as replace_file
    temporary = path + '.tmp'
    try:
        with open(temporary, 'w', encoding='utf-8', newline='\n') as f:
            f.write(source)
        replace_file(temporary, path)
    except OSError as e:
        raise PluginFileError(f'The file could not be written to {os.path.dirname(path)}: {e}')
    logger.warning(f'Plug-in file {path} was {"replaced" if existed else "installed"} from the Settings page')
    return {'name': name, 'path': path, 'replaced': existed}


def remove_file(kind: str, name: Any) -> str:
    """Delete an installed plug-in file. The code already loaded keeps
    running until the server is restarted."""
    if kind not in KINDS:
        raise PluginFileError('There is no such kind of plug-in.')
    name = os.path.basename(str(name or '').replace('\\', '/'))
    if not _FILE_NAME.match(name):
        raise PluginFileError('That is not the name of a plug-in file.')
    path = os.path.join(plugins_dir(kind), name)
    if not os.path.isfile(path):
        raise PluginFileError(f'There is no plug-in file called {name}.')
    try:
        os.remove(path)
    except OSError as e:
        raise PluginFileError(f'{name} could not be removed: {e}')
    logger.warning(f'Plug-in file {path} was removed from the Settings page')
    return path
