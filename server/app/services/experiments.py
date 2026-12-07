"""
The experiments of this installation, as the pages see them.

One server process serves one experiment — its working directory. The list of
the directories this installation knows, and the one the server opens next,
is experiment_choice.py (a file in the installation directory, read by main.py
before the application exists). This module is what Settings → Installation
shows and does with it:

* the list, each with its title, the dates of its first and last run, how
  many runs it has and how much disk its data take;
* a new experiment: a directory under the base folder, with the laboratory's
  template (services/site.py) as its first settings;
* an existing directory put on the list; archiving (hidden from the list,
  never deleted — nothing here removes anything from a disk);
* opening another one. The server does not re-point itself: it stops cleanly
  and starts again in the other directory (main.py says why), which it can
  only do where the way it was started allows — `switching()` says whether,
  and in words why not.
"""

import hashlib
import json
import logging
import os
import pathlib
import re
import sqlite3
import threading
import time
from contextlib import closing
from typing import Any, Callable, Dict, List, Optional

import experiment_choice as choice

logger = logging.getLogger(__name__)

MAX_NAME = 80
# How long one directory's size may take to add up before the page is told
# "at least this much": a year of raw data on a network disk is many files.
SIZE_BUDGET_S = 1.5
SIZE_CACHE_S = 600


class ExperimentError(ValueError):
    """A refusal with a message meant for the person at the screen."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ── Whether this server can be sent elsewhere ────────────────────────────────
# Set by main.py when it serves (configure). Until then — the tests, a `flask`
# command — nothing can restart anything.
_restart: Optional[Callable[[], None]] = None
_pinned: Optional[str] = 'not_serving'

PINNED = {
    'pinned': 'This server was started for this experiment only (--dir, or a service installed with '
              '--pin). To work on another experiment, install the service again for the other '
              'directory, or without --pin so that it can be switched here.',
    'no_directory': 'This server was started by hand in its directory. To switch experiments from '
                    'this page, run it as a service (standalone.py service install).',
    'database': 'The run database of this server is set from outside (DATABASE_URL), so it does not '
                'change with the experiment. Opening another experiment is switched off.',
    'unsupervised': 'On Windows the server can only restart itself when it was started with '
                    'standalone.py serve or as the service. It was started by hand.',
    'not_serving': 'This server cannot restart itself.',
}


def configure(restart: Optional[Callable[[], None]], pinned: Optional[str]) -> None:
    global _restart, _pinned
    _restart, _pinned = restart, (None if restart is not None else (pinned or 'not_serving'))


def switching() -> Dict[str, Any]:
    """{'possible', 'reason' (a word), 'message' (a sentence, when not possible)}."""
    if _restart is not None:
        return {'possible': True, 'reason': None, 'message': None}
    return {'possible': False, 'reason': _pinned, 'message': PINNED.get(_pinned, PINNED['not_serving'])}


# ── One experiment ───────────────────────────────────────────────────────────

def ident(directory: str) -> str:
    """What the pages call an entry: not the path, so that a request names
    something on the list and never a place on the disk."""
    return hashlib.sha256(choice.normalise(directory).encode('utf-8')).hexdigest()[:16]


def current_directory() -> str:
    return os.getcwd()


def _title(directory: str) -> str:
    """The title its people gave it (Settings → Experiment description)."""
    try:
        with open(os.path.join(directory, 'conf', 'experiment.json'), 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
        title = stored.get('title') if isinstance(stored, dict) else None
        return ' '.join(title.split())[:200] if isinstance(title, str) else ''
    except (OSError, ValueError):
        return ''


def _runs(directory: str) -> Dict[str, Any]:
    """How many runs its database holds, and when the first and last started.
    Read-only, and without the application: it is another experiment's file."""
    empty = {'runs': 0, 'first_run': None, 'last_run': None}
    database = os.path.join(directory, 'app.db')
    if not os.path.isfile(database):
        return empty
    try:
        # as_uri: a drive letter, a space or a '?' in the path, on any system.
        uri = pathlib.Path(os.path.abspath(database)).as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as con:
            count, first, last = con.execute(
                'SELECT COUNT(*), MIN(start_time), MAX(start_time) FROM run_metadata').fetchone()
        return {'runs': int(count or 0), 'first_run': first, 'last_run': last}
    except (sqlite3.Error, OSError, ValueError, TypeError):
        # No table yet (never started), or not a database: no runs to speak of.
        return empty


_sizes: Dict[str, Any] = {}
_sizes_lock = threading.Lock()


def _size(directory: str, clock=time.monotonic) -> Dict[str, Any]:
    """Bytes under the directory, or — where adding them up takes too long —
    at least how many ('size_complete' false). Remembered for a while."""
    key = choice.normalise(directory)
    with _sizes_lock:
        known = _sizes.get(key)
        if known and clock() - known[0] < SIZE_CACHE_S:
            return known[1]
    total, complete, deadline = 0, True, clock() + SIZE_BUDGET_S
    pending = [directory]
    while pending:
        if clock() > deadline:
            complete = False
            break
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    result = {'size_bytes': total, 'size_complete': complete}
    with _sizes_lock:
        _sizes[key] = (clock(), result)
    return result


def describe(entry: Dict[str, Any], with_size: bool = True) -> Dict[str, Any]:
    directory = entry['directory']
    there = os.path.isdir(directory)
    body = {
        'id': ident(directory),
        'name': entry['name'],
        'directory': directory,
        'title': _title(directory) if there else '',
        'created': entry.get('created'),
        'last_opened': entry.get('last_opened'),
        'archived': bool(entry.get('archived')),
        'current': choice.same(directory, current_directory()),
        # A disk that is not mounted, a directory someone moved.
        'missing': not there,
        **(_runs(directory) if there else {'runs': 0, 'first_run': None, 'last_run': None}),
    }
    if with_size:
        body.update(_size(directory) if there else {'size_bytes': 0, 'size_complete': True})
    return body


def remember_current() -> Dict[str, Any]:
    """The experiment the server runs in is on the list, as opened now."""
    return choice.remember(current_directory())


def default_base() -> str:
    """Where new experiments go until someone says: WEBDAQ_EXPERIMENTS_DIR, or
    next to the experiment that is open."""
    explicit = os.environ.get('WEBDAQ_EXPERIMENTS_DIR')
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    return os.path.dirname(os.path.abspath(current_directory()))


def base_folder(state: Optional[Dict[str, Any]] = None) -> str:
    state = state if state is not None else choice.read()
    return state['base'] or default_base()


def listing() -> Dict[str, Any]:
    state = choice.read()
    if choice.find(state, current_directory()) is None:
        # A server that did not go through main.py's start (or a list that
        # was removed while it ran): the one it runs in is always shown.
        remember_current()
        state = choice.read()
    entries = [describe(entry) for entry in state['experiments']]
    # The open one first, then the most recently used.
    entries.sort(key=lambda e: (not e['current'], e['archived'], -(_when(e['last_opened']))))
    return {'experiments': entries, 'base': base_folder(state), 'base_is_default': not state['base'],
            'switching': switching(), 'current': current()}


def _when(text: Optional[str]) -> float:
    from datetime import datetime
    try:
        return datetime.fromisoformat(text).timestamp() if text else 0.0
    except (ValueError, TypeError):
        return 0.0


def current() -> Dict[str, Any]:
    """The experiment this server is running, for the header and for a page
    waiting for the server to come back in another one."""
    directory = current_directory()
    entry = choice.find(choice.read(), directory)
    name = entry['name'] if entry else (os.path.basename(directory.rstrip('/\\')) or directory)
    return {'id': ident(directory), 'name': name, 'title': _title(directory), 'directory': directory}


def _entry(state: Dict[str, Any], experiment_id) -> Dict[str, Any]:
    if isinstance(experiment_id, str):
        for entry in state['experiments']:
            if ident(entry['directory']) == experiment_id:
                return entry
    raise ExperimentError('No such experiment on the list.', 404)


# ── Changing the list ────────────────────────────────────────────────────────

def check_name(name) -> str:
    if not isinstance(name, str):
        raise ExperimentError('Give the experiment a name.')
    name = ' '.join(name.split())
    if not 1 <= len(name) <= MAX_NAME or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ExperimentError(f'A name is 1 to {MAX_NAME} characters.')
    return name


_RESERVED = {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}


def folder_name(name: str) -> str:
    """
    The directory a name becomes: letters, digits, dots, dashes and
    underscores, anything else a dash — a name that is safe in a path, a
    shell and a web address on every system.
    """
    import unicodedata
    plain = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode('ascii')
    folder = re.sub(r'[^A-Za-z0-9._-]+', '-', plain).strip('-.')[:60].strip('-.')
    if not folder or folder.lower() in _RESERVED:
        raise ExperimentError('That name has no letters or digits a directory could be called by. '
                              'Use a name like "c12-alpha-2027".')
    return folder


def check_base(directory) -> str:
    if not isinstance(directory, str) or not directory.strip():
        raise ExperimentError('Give the folder new experiments are made in.')
    directory = os.path.expanduser(directory.strip())
    if not os.path.isabs(directory):
        raise ExperimentError('Give the folder with its whole path (for example /data/experiments).')
    directory = os.path.abspath(directory)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as e:
        raise ExperimentError(f'{directory} could not be made: {e.strerror or e}.')
    if not os.access(directory, os.W_OK | os.X_OK):
        raise ExperimentError(f'The server may not write to {directory}.')
    return directory


def set_base(directory) -> str:
    directory = check_base(directory)

    def apply(state):
        state['base'] = directory
    choice.change(apply)
    return directory


def create(name) -> Dict[str, Any]:
    """
    A new experiment: a directory under the base folder, laid out as the
    server lays one out, with the laboratory's template as its settings and
    the name as its title. Not opened: that is a separate step.
    """
    name = check_name(name)
    state = choice.read()
    base = check_base(base_folder(state))
    directory = os.path.join(base, folder_name(name))
    if any(e['name'].lower() == name.lower() and not e['archived'] for e in state['experiments']):
        raise ExperimentError(f'There is already an experiment called {name}.', 409)
    if os.path.lexists(directory):
        # Never into a directory that is there: it may be somebody's data.
        raise ExperimentError(f'{directory} already exists. Choose another name, or put that folder '
                              f'on the list with "Add an existing folder".', 409)
    try:
        os.makedirs(directory)
        for sub in ('conf', 'calib', 'data'):
            os.makedirs(os.path.join(directory, sub))
    except OSError as e:
        raise ExperimentError(f'{directory} could not be made: {e.strerror or e}.')
    from . import site
    conf = os.path.join(directory, 'conf')
    copied = site.apply_template(conf_dir=conf)
    try:
        # The name is its title until its people write a better one.
        with open(os.path.join(conf, 'experiment.json'), 'x', encoding='utf-8') as f:
            json.dump({'title': name}, f, indent=4, ensure_ascii=False)
            f.write('\n')
    except OSError as e:
        logger.warning(f'The title of the new experiment could not be written: {e}')
    entry = choice.remember(directory, name=name, opened=False)
    return {**describe(entry), 'template': copied}


def looks_like_an_experiment(directory: str) -> bool:
    return (os.path.isfile(os.path.join(directory, 'app.db'))
            or os.path.isfile(os.path.join(directory, 'conf', 'settings.json'))
            or os.path.isdir(os.path.join(directory, 'data')))


def _clearly_an_experiment(directory: str) -> bool:
    """Stricter than looks_like_an_experiment, for offering unasked: its own
    files (the run database, its settings or description), or a run folder.
    An empty data/ is any program's folder."""
    if (os.path.isfile(os.path.join(directory, 'app.db'))
            or os.path.isfile(os.path.join(directory, 'conf', 'settings.json'))
            or os.path.isfile(os.path.join(directory, 'conf', 'experiment.json'))):
        return True
    try:
        return any(re.fullmatch(r'run\d+', name) for name in os.listdir(os.path.join(directory, 'data')))
    except OSError:
        return False


MAX_SCANNED = 500
SCAN_BUDGET_S = 2.0


def discover(clock=time.monotonic) -> Dict[str, Any]:
    """
    The experiments in the base folder that are not on the list: each folder
    directly in it that looks like one (looks_like_an_experiment), with its
    title, runs and dates. Nothing is added: the list is offered, and a person
    adds what is theirs (a folder copied from elsewhere, or an old backup, is
    not an experiment of this installation until someone says so). Hidden
    folders are skipped; a slow disk stops the scan at SCAN_BUDGET_S and the
    answer says it is partial.
    """
    state = choice.read()
    base = base_folder(state)
    found: List[Dict[str, Any]] = []
    partial = False
    start = clock()
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return {'base': base, 'found': [], 'partial': False, 'readable': False}
    for i, name in enumerate(names):
        if i >= MAX_SCANNED or clock() - start > SCAN_BUDGET_S:
            partial = True
            break
        if name.startswith('.'):
            continue
        directory = os.path.join(base, name)
        try:
            if not os.path.isdir(directory) or not _clearly_an_experiment(directory):
                continue
        except OSError:
            continue
        if choice.find(state, directory) is not None or choice.same(directory, current_directory()):
            continue
        found.append({'directory': directory, 'name': name, 'title': _title(directory), **_runs(directory)})
    found.sort(key=lambda e: e.get('last_run') or '', reverse=True)
    return {'base': base, 'found': found, 'partial': partial, 'readable': True}


def add_existing(directory, name=None) -> Dict[str, Any]:
    """Put a directory that already holds an experiment on the list."""
    if not isinstance(directory, str) or not directory.strip():
        raise ExperimentError('Give the folder of the experiment.')
    directory = os.path.expanduser(directory.strip())
    if not os.path.isabs(directory):
        raise ExperimentError('Give the folder with its whole path.')
    directory = os.path.abspath(directory)
    if not os.path.isdir(directory):
        raise ExperimentError(f'There is no folder {directory} on the DAQ computer.', 404)
    if not looks_like_an_experiment(directory):
        raise ExperimentError(f'{directory} does not look like an experiment: it has no app.db, no '
                              f'conf/settings.json and no data/. For a new one use "New experiment".')
    if name is not None:
        name = check_name(name)
    state = choice.read()
    if choice.find(state, directory) is not None:
        raise ExperimentError('That folder is already on the list.', 409)
    return describe(choice.remember(directory, name=name, opened=False))


def set_archived(experiment_id, archived: bool) -> Dict[str, Any]:
    if not isinstance(archived, bool):
        raise ExperimentError("'archived' is true or false.")

    def apply(state):
        entry = _entry(state, experiment_id)
        if archived and choice.same(entry['directory'], current_directory()):
            raise ExperimentError('This is the experiment that is open. Open another one first.', 409)
        entry['archived'] = archived
        return dict(entry)
    return describe(choice.change(apply))


def rename(experiment_id, name) -> Dict[str, Any]:
    name = check_name(name)

    def apply(state):
        entry = _entry(state, experiment_id)
        entry['name'] = name
        return dict(entry)
    return describe(choice.change(apply))


def prepare_open(experiment_id, run_going: bool) -> Dict[str, Any]:
    """
    Everything that can refuse, before anything is changed. Returns the entry
    to open.
    """
    state = choice.read()
    entry = _entry(state, experiment_id)
    if choice.same(entry['directory'], current_directory()):
        raise ExperimentError('This experiment is already open.', 409)
    can = switching()
    if not can['possible']:
        raise ExperimentError(can['message'], 409)
    if run_going:
        raise ExperimentError('A run is going. Stop it first: opening another experiment restarts '
                              'the DAQ server.', 409)
    if entry['archived']:
        raise ExperimentError('This experiment is archived. Take it out of the archive first.', 409)
    if not os.path.isdir(entry['directory']):
        raise ExperimentError(f"{entry['directory']} is not there (a disk that is not mounted?).", 409)
    return entry


def open_experiment(entry: Dict[str, Any], delay: float = 0.5,
                    on_failure: Optional[Callable[[], None]] = None) -> None:
    """Remember the choice, and restart into it once the answer is on its way.
    `on_failure` is called if the restart could not even begin."""
    restart = _restart
    if restart is None:
        raise ExperimentError(switching()['message'], 409)
    staying = current_directory()
    choice.choose(entry['directory'])

    def later():
        time.sleep(delay)
        try:
            restart()
        except Exception as e:
            logger.error(f'The server could not restart in {entry["directory"]}: {e}')
            # Still here, and still this experiment's server: the next start
            # must not land somewhere nobody is looking.
            try:
                choice.choose(staying)
            except Exception:
                pass
            if on_failure is not None:
                on_failure()
    threading.Thread(target=later, name='open-experiment', daemon=True).start()
