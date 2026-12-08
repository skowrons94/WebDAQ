"""
What the two kinds of plug-in have in common: finding and loading them.

A current module (hardware/current) and a digitizer driver (boards/drivers) are
found in the same two places — Python entry points of an installed package,
and ``*.py`` files in ``<installation directory>/plugins/<kind>/`` — and are
loaded with the same care: in a thread that is not waited for beyond a limit,
and with every failure turned into a reason that is listed, never into a
server that does not start.

Installing a file from the Settings page is here too (`install_file`), so
there is one set of checks for both kinds. A plug-in is code the server runs
with its own rights: only an administrator of the installation may add one,
and the page says so.
"""

import importlib.util
import logging
import os
import re
import sys
import threading
from typing import Any, Dict, List, Tuple

from ..utils import instance

logger = logging.getLogger(__name__)

# The kinds there are, with what a person calls them.
KINDS = {'current': 'current module', 'daq': 'digitizer driver'}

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
