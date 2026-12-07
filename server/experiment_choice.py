"""
The experiments this installation knows, and which one the server opens.

One server process serves one experiment: its working directory (app.db,
conf/, data/). The list of experiments, and the one chosen for the next start,
are kept in the installation's own directory:

    <installation directory>/experiments.json

    {"base":  "/data/experiments",        where "New experiment" makes directories
     "open":  "/data/experiments/c12",    the one the server starts in next
     "experiments": [
        {"directory": "/data/experiments/c12", "name": "c12",
         "created": "...", "last_opened": "...", "archived": false}, ...]}

This file is read by main.py *before* the application is imported — importing
it fixes where the run database is — so nothing here may import `app`, Flask or
anything but the standard library. app/services/experiments.py is the rest of
the story (what the pages see, creating one from the template); the service
installer (scripts/webdaq_deploy.py) uses this module too.

How the server is told where to start (main.py):

    --dir X           always X. The page cannot switch: someone pinned it.
    --open X          X now, and remembered as the choice (serve, lunadaq: the
                      person named a directory on the command line).
    --default-dir X   the remembered choice; X where there is none, or where
                      its directory is gone (the services: what starts with the
                      computer starts where the laboratory last worked).
"""

import json
import os
import tempfile
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

FILE_NAME = 'experiments.json'

# What a server that was asked to switch exits with where something restarts
# it (scripts/webdaq_deploy.py `supervise`, `standalone.py serve`): not 0,
# which means "stopped on purpose, stay stopped", and not a crash's 1, which
# is started again only after a pause. EX_TEMPFAIL: try again.
RESTART_EXIT_CODE = 75
# Set by whatever restarts the server on that code, so the server knows it
# can count on it.
SUPERVISED_ENV = 'WEBDAQ_SUPERVISED'

_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
_lock = threading.RLock()


def instance_dir() -> str:
    """The installation's own directory. The same rule as
    app/utils/instance.py, which cannot be imported here (see above); a test
    keeps the two in step."""
    path = os.environ.get('WEBDAQ_HOME') or os.path.join(_SERVER_DIR, 'instance')
    path = os.path.abspath(os.path.expanduser(path))
    os.makedirs(path, exist_ok=True)
    return path


def path() -> str:
    return os.path.join(instance_dir(), FILE_NAME)


def normalise(directory: str) -> str:
    """One spelling per directory: absolute, no trailing separator, links
    resolved, and on Windows one case (C:\\Data and c:\\data are one place)."""
    full = os.path.realpath(os.path.abspath(os.path.expanduser(directory)))
    return os.path.normcase(full) if os.name == 'nt' else full


def same(a: Optional[str], b: Optional[str]) -> bool:
    return bool(a) and bool(b) and normalise(a) == normalise(b)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _empty() -> Dict[str, Any]:
    return {'base': None, 'open': None, 'experiments': []}


def read() -> Dict[str, Any]:
    """
    The file, cleaned: anything that is not what this module writes is left
    out rather than believed. A file that cannot be read is an empty list —
    the experiments themselves are directories and lose nothing by it; the
    server puts the one it runs in back at its next start.
    """
    try:
        # utf-8-sig: someone may have edited it with Notepad.
        with open(path(), 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        return _empty()
    if not isinstance(stored, dict):
        return _empty()
    state = _empty()
    if isinstance(stored.get('base'), str) and os.path.isabs(stored['base']):
        state['base'] = stored['base']
    if isinstance(stored.get('open'), str) and os.path.isabs(stored['open']):
        state['open'] = stored['open']
    seen = set()
    for entry in stored.get('experiments') if isinstance(stored.get('experiments'), list) else []:
        if not isinstance(entry, dict):
            continue
        directory = entry.get('directory')
        if not isinstance(directory, str) or not os.path.isabs(directory):
            continue
        key = normalise(directory)
        if key in seen:
            continue
        seen.add(key)
        name = entry.get('name')
        state['experiments'].append({
            'directory': directory,
            'name': name.strip()[:80] if isinstance(name, str) and name.strip()
            else (os.path.basename(directory.rstrip('/\\')) or directory),
            'created': entry.get('created') if isinstance(entry.get('created'), str) else None,
            'last_opened': entry.get('last_opened') if isinstance(entry.get('last_opened'), str) else None,
            'archived': entry.get('archived') is True,
        })
    return state


def write(state: Dict[str, Any]) -> None:
    """Whole, or not at all: a reader sees the old list or the new one."""
    target = path()
    fd, temp = tempfile.mkstemp(prefix='.experiments.', suffix='.tmp', dir=os.path.dirname(target))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(state, f, indent=4, ensure_ascii=False)
            f.write('\n')
        # As app/utils/files.py does (not importable here): on Windows the
        # move is refused while anything has the old file open, for an instant.
        deadline = time.monotonic() + 2.0
        while True:
            try:
                os.replace(temp, target)
                break
            except PermissionError:
                if os.name != 'nt' or time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def find(state: Dict[str, Any], directory: str) -> Optional[Dict[str, Any]]:
    wanted = normalise(directory)
    for entry in state['experiments']:
        if normalise(entry['directory']) == wanted:
            return entry
    return None


def change(function):
    """Read, let `function(state)` change it, write. One at a time in this
    process; between processes the last writer wins, which for a list edited
    by one administrator at a time is enough."""
    with _lock:
        state = read()
        result = function(state)
        write(state)
        return result


# ── Which one the server opens ───────────────────────────────────────────────

def chosen() -> Optional[str]:
    """The directory chosen for the next start, or None: nothing was chosen,
    or what was chosen is no longer there (a disk that is not mounted)."""
    directory = read()['open']
    return directory if directory and os.path.isdir(directory) else None


def choose(directory: str) -> str:
    """Make this the directory the server starts in next."""
    directory = os.path.abspath(os.path.expanduser(directory))

    def apply(state):
        state['open'] = directory
    change(apply)
    return directory


def remember(directory: str, name: Optional[str] = None, opened: bool = True) -> Dict[str, Any]:
    """
    Put a directory on the list (the server does it for the one it starts
    in), or note that it was opened again. An experiment that is opened is not
    archived any more: it is being used.
    """
    directory = os.path.abspath(os.path.expanduser(directory))

    def apply(state):
        entry = find(state, directory)
        if entry is None:
            entry = {'directory': directory,
                     'name': (name or '').strip()[:80] or os.path.basename(directory.rstrip('/\\')) or directory,
                     'created': _now(), 'last_opened': None, 'archived': False}
            state['experiments'].append(entry)
        if opened:
            entry['last_opened'] = _now()
            entry['archived'] = False
        return dict(entry)
    return change(apply)


def starting_directory(pinned: Optional[str] = None, opened: Optional[str] = None,
                       default: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Where a server given these options starts, and whether the page may send
    it elsewhere: {'directory', 'how': 'dir' | 'open' | 'default', 'fell_back'}.
    None where no option names a directory (the server runs where it stands).

    `fell_back`: the remembered choice, where it could not be used.
    """
    if pinned:
        return {'directory': os.path.abspath(os.path.expanduser(pinned)), 'how': 'dir', 'fell_back': None}
    if opened:
        return {'directory': choose(opened), 'how': 'open', 'fell_back': None}
    if default:
        remembered = read()['open']
        if remembered and os.path.isdir(remembered):
            return {'directory': remembered, 'how': 'default', 'fell_back': None}
        return {'directory': os.path.abspath(os.path.expanduser(default)), 'how': 'default',
                'fell_back': remembered}
    return None


def restart_arguments(argv: List[str]) -> List[str]:
    """
    The command line for the server that replaces this one after a switch:
    the same, except that "--open X" — start in X and remember it — becomes
    "--default-dir X", or the new server would go straight back to X, and
    "--demo" is dropped (it was for the first directory only).
    """
    result: List[str] = []
    for argument in argv:
        # --demo switched demo mode on in the first directory, once: it must
        # not follow the server into another experiment.
        if argument == '--demo':
            continue
        if argument == '--open':
            result.append('--default-dir')
        elif argument.startswith('--open='):
            result.append('--default-dir=' + argument[len('--open='):])
        else:
            result.append(argument)
    return result
