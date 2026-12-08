"""
Exports: datasets written in the background, and the folder they are kept in.

Writing a dataset (services/dataset.py) can take an hour and tens of
gigabytes. So an export is a job: asked for, it is given a place in the queue
and written by one worker thread, one export at a time — two at once would
only compete for the same disk, and with a run for it. The page shows how
far it is and can stop it; closing the page changes nothing.

    exports/<id>/export.json     what was asked for, how far it is, what came of it
    exports/<id>/<name>.zip      the dataset (or <name>/, or one zip per run)

`exports/` is in the experiment's directory and is not part of its backups
(services/backup.py copies conf/, calib/, logbook/ and the run records): an
export is a copy, and can be made again.

Where else a dataset may be written is decided by whoever looks after the
computer, not by the page: the folders named in the installation's
`export_locations.json` or in WEBDAQ_EXPORT_LOCATIONS. The page sends the name
of one of them, never a path, and only an administrator of the experiment may
choose one. A dataset written there is not removed by the clean-up.

What protects the measurement:

* an export is refused when it would not leave RESERVE_BYTES free on the disk
  it is written to — data taking needs that room more;
* the run being taken is left out (its files are still growing);
* an export older than the experiment's `keep_days` is removed, with its
  folder, the next time anything looks at the list.

A server that stops in the middle leaves an export that says "building" and
never will be: it is marked as interrupted, and its half-written files
removed, when the next server looks.
"""

import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from . import crate_check, dataset
from ..utils import instance
from ..utils import conf_files
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

FOLDER = 'exports'
STATE_FILE = 'export.json'
SETTINGS_FILE = os.path.join('conf', 'export.json')
LOCATIONS_FILE = 'export_locations.json'
LOCATIONS_ENV = 'WEBDAQ_EXPORT_LOCATIONS'

# Left free on the disk an export is written to, whatever its size.
RESERVE_BYTES = 1024 ** 3
DEFAULT_KEEP_DAYS = 14
MAX_KEEP_DAYS = 3650
# Above this the page does not offer to download through the browser, which
# would hold the whole file in memory: the file is fetched from the folder, or
# with a script (the download route itself has no limit and resumes).
BROWSER_DOWNLOAD_MAX = 1024 ** 3
# How often a running job writes its progress to its file.
SAVE_EVERY_S = 2.0

FORMATS = ('zip', 'directory', 'split')
ACTIVE = ('waiting', 'building')
_ID = re.compile(r'^\d{8}T\d{6}Z-[0-9a-f]{6}$')

_lock = threading.RLock()
_jobs: Dict[str, 'Job'] = {}            # the jobs this process knows, by id
_queue: List[str] = []
_wake = threading.Condition(_lock)
_worker: Optional[threading.Thread] = None
_app = None


class ExportError(ValueError):
    """A refusal with a message meant for the person at the screen."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def folder() -> str:
    return os.path.abspath(FOLDER)


def _job_dir(identifier: str) -> str:
    return os.path.join(folder(), identifier)


def _write_json(path: str, content: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.export.', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(content, f, indent=2, ensure_ascii=False)
            f.write('\n')
        replace_file(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, 'r', encoding='utf-8-sig') as f:
            content = json.load(f)
        return content if isinstance(content, dict) else None
    except (OSError, ValueError):
        return None


# ── Settings, and where else an export may go ────────────────────────────────

def keep_days() -> int:
    stored = conf_files.load_json(SETTINGS_FILE, {}, what='how long exports are kept')
    value = stored.get('keep_days') if isinstance(stored, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_KEEP_DAYS:
        return value
    return DEFAULT_KEEP_DAYS


def set_keep_days(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_KEEP_DAYS:
        raise ExportError(f'keep_days is a whole number of days, from 1 to {MAX_KEEP_DAYS}.')
    conf_files.save_json(SETTINGS_FILE, {'keep_days': value})
    return value


def locations() -> List[Dict[str, str]]:
    """
    The folders outside the experiment an export may be written to:
    [{'name', 'path'}]. From the installation's export_locations.json
    ({"locations": [{"name": "Archive disk", "path": "/mnt/archive/exports"}]})
    and from WEBDAQ_EXPORT_LOCATIONS (paths separated like PATH). Only folders
    that exist are offered.
    """
    found: List[Dict[str, str]] = []
    stored = _read_json(os.path.join(instance.instance_dir(), LOCATIONS_FILE)) or {}
    listed = stored.get('locations')
    for item in listed if isinstance(listed, list) else []:
        if isinstance(item, dict) and isinstance(item.get('path'), str) and item['path'].strip():
            name = item.get('name') if isinstance(item.get('name'), str) and item['name'].strip() else item['path']
            found.append({'name': name.strip()[:80], 'path': item['path'].strip()})
    for path in (os.environ.get(LOCATIONS_ENV) or '').split(os.pathsep):
        if path.strip():
            found.append({'name': path.strip(), 'path': path.strip()})
    out, seen = [], set()
    for item in found:
        path = os.path.abspath(os.path.expanduser(item['path']))
        if item['name'] in seen or not os.path.isdir(path):
            continue
        seen.add(item['name'])
        out.append({'name': item['name'], 'path': path})
    return out


def _location_path(name: Any) -> str:
    if not isinstance(name, str):
        raise ExportError('location is the name of one of the folders this installation allows.')
    for item in locations():
        if item['name'] == name:
            return item['path']
    raise ExportError(f'"{name}" is not a folder this installation allows exports to be written to. '
                      f'They are listed in {LOCATIONS_FILE} of the installation directory.')


def free_bytes(path: str) -> Optional[int]:
    """Free space where `path` is (or will be); None when it cannot be asked."""
    probe = os.path.abspath(path)
    while not os.path.isdir(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return None
        probe = parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def room(total_bytes: int, path: str) -> Dict[str, Any]:
    """Whether a dataset of this size fits where it would be written."""
    free = free_bytes(path)
    needed = total_bytes + RESERVE_BYTES
    return {'free_bytes': free, 'needed_bytes': needed, 'reserve_bytes': RESERVE_BYTES,
            'fits': free is None or free >= needed}


def _refuse_if_full(total_bytes: int, path: str) -> None:
    space = room(total_bytes, path)
    if not space['fits']:
        raise ExportError(
            f"Not enough room: the dataset is about {dataset._human_bytes(total_bytes)} and "
            f"{dataset._human_bytes(space['free_bytes'])} are free on the disk of {path}. "
            f"{dataset._human_bytes(RESERVE_BYTES)} are always left free for data taking. "
            f"Leave out the raw data, choose fewer runs, or remove old exports.", 507)


# ── A job ────────────────────────────────────────────────────────────────────

class Job:
    """One export: its record, and the switch that stops it."""

    def __init__(self, state: Dict[str, Any]):
        self.state = state
        self.cancel = threading.Event()
        self.done = threading.Event()
        self._saved = 0.0
        self._write_lock = threading.Lock()
        # Called with the finished state, in the worker thread and inside the
        # application: what a deposit does with its dataset.
        self.then: Optional[Callable[[Dict[str, Any]], None]] = None

    @property
    def id(self) -> str:
        return self.state['id']

    def save(self, force: bool = True) -> None:
        if not force and time.monotonic() - self._saved < SAVE_EVERY_S:
            return
        self._saved = time.monotonic()
        # One writer at a time, each with the state as it is when it writes:
        # an older snapshot can no longer land after a newer one.
        with self._write_lock:
            with _lock:
                snapshot = dict(self.state)
            try:
                _write_json(os.path.join(_job_dir(self.id), STATE_FILE), snapshot)
            except OSError as e:
                logger.error(f'The state of export {self.id} could not be written: {e}')

    def update(self, **fields) -> None:
        with _lock:
            self.state.update(fields)
        self.save(force=False)


def _new_id() -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


def _asked_by_admin() -> bool:
    """Whether the request being answered comes from an administrator of the
    experiment (True outside a request: the server itself)."""
    try:
        from ..utils.jwt_utils import experiment_role
        from flask import has_request_context
        return (not has_request_context()) or experiment_role() == 'admin'
    except Exception:
        return False


def public(state: Dict[str, Any]) -> Dict[str, Any]:
    """An export as the page is told about it: no paths of single files, and what may be done with it."""
    shown = {key: value for key, value in state.items() if key not in ('files', 'plan')}
    # Where an administrator wrote an export on the acquisition computer is
    # not everyone's business: the folder is shown to administrators only.
    if state.get('location') and not _asked_by_admin():
        shown.pop('directory', None)
        shown.pop('location', None)
        shown['elsewhere'] = True
    outputs = state.get('outputs') or []
    single_zip = state.get('status') == 'done' and len(outputs) == 1 and outputs[0]['name'].endswith('.zip')
    shown['downloadable'] = state.get('status') == 'done' and all(o['name'].endswith('.zip') for o in outputs)
    shown['browser_download'] = bool(single_zip and outputs[0]['bytes'] <= BROWSER_DOWNLOAD_MAX)
    shown['active'] = state.get('status') in ACTIVE
    return shown


def _expiry(state: Dict[str, Any]) -> Optional[str]:
    if state.get('location') or state.get('kind') == 'deposit':
        return None
    finished = state.get('finished') or state.get('created')
    try:
        moment = datetime.fromisoformat(finished)
    except (TypeError, ValueError):
        return None
    return (moment + timedelta(days=keep_days())).isoformat(timespec='seconds')


def create(selection: Any, contents: Any = None, fmt: Any = 'zip', compress: Any = False,
           location: Any = None, by: Optional[str] = None, meta: Optional[Dict[str, Any]] = None,
           kind: str = 'export', then: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    """
    Ask for an export. Checked, planned and given its place in the queue here;
    written by the worker. Needs the application (the plan reads the runs).
    """
    selection = dataset.clean_selection(selection)
    contents = dataset.clean_contents(contents)
    if fmt not in FORMATS:
        raise ExportError('format is zip (one archive), split (one archive per run) or directory.')
    if not isinstance(compress, bool):
        raise ExportError('compress is true or false.')
    target = _location_path(location) if location not in (None, '') else None
    planned = dataset.plan(selection, contents)
    identifier = _new_id()
    name = f"{dataset.slug(_dataset_title(meta))}-{identifier[:15].lower()}"
    where = target if target else _job_dir(identifier)
    cleanup()
    _refuse_if_full(planned['total_bytes'], where)
    state = {
        'id': identifier, 'kind': kind, 'name': name, 'status': 'waiting',
        'created': _now(), 'started': None, 'finished': None, 'by': by,
        'selection': selection, 'contents': contents, 'format': fmt, 'compress': compress,
        'location': location or None, 'directory': where,
        'description': planned['description'], 'runs': planned['run_numbers'],
        'skipped': planned['skipped'],
        'total_bytes': planned['total_bytes'], 'total_files': planned['total_files'],
        'done_bytes': 0, 'done_files': 0, 'current': None,
        'outputs': [], 'bytes': None, 'error': None, 'verified': None,
        'meta': meta or None,
    }
    job = Job(state)
    job.then = then
    os.makedirs(_job_dir(identifier), exist_ok=True)
    with _lock:
        _jobs[identifier] = job
        _queue.append(identifier)
        job.save()
        _ensure_worker()
        _wake.notify_all()
    return public(state)


def _dataset_title(meta: Optional[Dict[str, Any]]) -> str:
    if meta and meta.get('title'):
        return meta['title']
    try:
        from . import experiment_info
        title = experiment_info.load(create=False).get('title')
    except Exception:
        title = None
    return title or os.path.basename(os.getcwd()) or 'dataset'


def init_app(app) -> None:
    """Remember the application: the worker reads the run database through it."""
    global _app
    _app = app


def _ensure_worker() -> None:
    global _worker
    if _worker is not None and _worker.is_alive():
        return
    _worker = threading.Thread(target=_work, name='exports', daemon=True)
    _worker.start()


def _work() -> None:
    while True:
        with _lock:
            while not _queue:
                # Nothing to do: the thread ends, and the next export starts one.
                if not _wake.wait(timeout=30) and not _queue:
                    global _worker
                    _worker = None
                    return
            identifier = _queue.pop(0)
            job = _jobs.get(identifier)
        if job is None:
            continue
        try:
            if _app is not None:
                with _app.app_context():
                    _run(job)
            else:
                _run(job)
        except Exception:
            logger.exception('Export %s failed in an unexpected way', identifier)
        finally:
            job.done.set()


def _run(job: Job) -> None:
    state = job.state
    if job.cancel.is_set():
        job.update(status='cancelled', finished=_now())
        job.save()
        return
    job.update(status='building', started=_now())
    job.save()
    sink = None
    try:
        # Planned again: minutes may have passed in the queue.
        planned = dataset.plan(state['selection'], state['contents'])
        _refuse_if_full(planned['total_bytes'], state['directory'])
        job.update(total_bytes=planned['total_bytes'], total_files=planned['total_files'],
                   runs=planned['run_numbers'], skipped=planned['skipped'])
        os.makedirs(state['directory'], exist_ok=True)
        sink = dataset.SINKS[state['format']](state['directory'], state['name'])
        result = dataset.build(planned, sink, meta=state.get('meta'), compress_data=state['compress'],
                               report=lambda **fields: job.update(**fields), cancelled=job.cancel.is_set,
                               public=state.get('kind') == 'deposit')
        if job.cancel.is_set():
            raise dataset.Cancelled()
        paths = sink.finish()
        sink = None
        outputs = [{'name': os.path.basename(path), 'bytes': _size_of(path)} for path in paths]
        job.update(status='done', finished=_now(), outputs=outputs,
                   bytes=sum(o['bytes'] for o in outputs), n_files=len(result['files']),
                   content_bytes=result['bytes'], done_bytes=result['bytes'], total_bytes=result['bytes'],
                   done_files=len(result['files']), total_files=len(result['files']), current=None,
                   title=result['about']['title'], identifier=result['about']['identifier'],
                   doi=result['about']['doi'] or None, citation=result['citation'])
        job.update(expires=_expiry(state))
    except dataset.Cancelled:
        job.update(status='cancelled', finished=_now(), current=None)
    except (dataset.DatasetError, ExportError) as e:
        job.update(status='failed', finished=_now(), error=str(e), current=None)
    except OSError as e:
        import errno
        if e.errno == errno.ENOSPC:
            message = (f"The disk of {state['directory']} filled up while the dataset was being written. "
                       f"What was written has been removed.")
        else:
            message = f'The dataset could not be written: {e}.'
        job.update(status='failed', finished=_now(), error=message, current=None)
    except Exception as e:
        logger.exception('Export %s', job.id)
        job.update(status='failed', finished=_now(), error=f'The export stopped on an error: {e}', current=None)
    finally:
        if sink is not None:
            try:
                sink.abort()
            except Exception:
                logger.exception('The unfinished files of export %s could not be removed', job.id)
        job.save()
    if job.then is not None:
        try:
            job.then(dict(job.state))
        except Exception:
            logger.exception('What follows export %s failed', job.id)


def _size_of(path: str) -> int:
    if os.path.isdir(path):
        total = 0
        for root, _, names in os.walk(path):
            for name in names:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        return total
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


# ── Looking, stopping, removing ──────────────────────────────────────────────

def _load(identifier: str) -> Optional[Dict[str, Any]]:
    """The record of an export, from this process if it is working on it, else from its file."""
    with _lock:
        job = _jobs.get(identifier)
        if job is not None:
            return dict(job.state)
    state = _read_json(os.path.join(_job_dir(identifier), STATE_FILE))
    if state is None or state.get('id') != identifier:
        return None
    if state.get('status') in ACTIVE or state.get('verifying'):
        # Nobody is writing it: the server that was stopped before it finished.
        if state.get('status') in ACTIVE:
            state.update(status='interrupted', finished=_now(), current=None,
                         error='The server was stopped before this export was finished. Start it again.')
            _remove_outputs(state, partial=True)
        state['verifying'] = None
        try:
            _write_json(os.path.join(_job_dir(identifier), STATE_FILE), state)
        except OSError:
            pass
    return state


def get(identifier: Any) -> Dict[str, Any]:
    if not isinstance(identifier, str) or not _ID.match(identifier):
        raise ExportError('That is not the name of an export.', 404)
    state = _load(identifier)
    if state is None:
        raise ExportError('This export does not exist (any more).', 404)
    return state


def list_exports(kinds=('export',)) -> List[Dict[str, Any]]:
    """The exports of this experiment, newest first."""
    cleanup()
    try:
        names = sorted((name for name in os.listdir(folder()) if _ID.match(name)), reverse=True)
    except OSError:
        names = []
    found = []
    for name in names:
        state = _load(name)
        if state is not None and state.get('kind', 'export') in kinds:
            found.append(public(state))
    return found


def cancel(identifier: Any) -> Dict[str, Any]:
    state = get(identifier)
    with _lock:
        job = _jobs.get(state['id'])
    if job is None or state['status'] not in ACTIVE:
        raise ExportError('This export is not being written: there is nothing to stop.', 409)
    job.cancel.set()
    with _lock:
        if state['id'] in _queue:
            _queue.remove(state['id'])
            job.state.update(status='cancelled', finished=_now())
            job.done.set()
    job.save()
    return public(dict(job.state))


def _output_paths(state: Dict[str, Any]) -> List[str]:
    return [os.path.join(state['directory'], output['name']) for output in state.get('outputs') or []]


def _remove_outputs(state: Dict[str, Any], partial: bool = False) -> None:
    for path in _output_paths(state):
        shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else dataset._remove(path)
    if partial and state.get('directory') and state.get('name'):
        # What a build that never finished left: files and folders ending in .part.
        try:
            for name in os.listdir(state['directory']):
                if name.startswith(state['name']) and name.endswith('.part'):
                    path = os.path.join(state['directory'], name)
                    shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else dataset._remove(path)
        except OSError:
            pass


def delete(identifier: Any, even_kept: bool = True) -> None:
    """Remove an export and what it wrote — also what it wrote to another folder, when asked by a person."""
    state = get(identifier)
    with _lock:
        job = _jobs.get(state['id'])
        if job is not None and state['status'] in ACTIVE:
            raise ExportError('This export is still being written. Stop it first.', 409)
        if state.get('verifying'):
            raise ExportError('This export is being checked. Wait for the check to finish.', 409)
        _jobs.pop(state['id'], None)
    if even_kept or not state.get('location'):
        _remove_outputs(state, partial=True)
    shutil.rmtree(_job_dir(state['id']), ignore_errors=True)


def cleanup(now: Optional[datetime] = None) -> List[str]:
    """Remove the exports past their time. Never raises."""
    removed = []
    try:
        now = now or datetime.now(timezone.utc)
        limit = now - timedelta(days=keep_days())
        for name in sorted(os.listdir(folder())) if os.path.isdir(folder()) else []:
            if not _ID.match(name):
                continue
            with _lock:
                if name in _jobs and _jobs[name].state.get('status') in ACTIVE:
                    continue
            state = _read_json(os.path.join(_job_dir(name), STATE_FILE))
            if state is None or state.get('status') in ACTIVE or state.get('verifying'):
                continue
            # A deposit's dataset goes with the deposit, not by age.
            if state.get('kind') == 'deposit':
                continue
            try:
                finished = datetime.fromisoformat(state.get('finished') or state.get('created'))
            except (TypeError, ValueError):
                continue
            if finished < limit:
                try:
                    delete(name, even_kept=False)
                    removed.append(name)
                except ExportError:
                    pass
    except Exception:
        logger.exception('The old exports could not be cleaned up')
    if removed:
        logger.info(f"Exports removed after {keep_days()} days: {', '.join(removed)}")
    return removed


def output_path(identifier: Any, part: Optional[str] = None) -> str:
    """The file of a finished export to send: its zip, or the named one of several."""
    state = get(identifier)
    if state['status'] != 'done':
        raise ExportError('This export is not finished.', 409)
    outputs = state.get('outputs') or []
    if part is None:
        if len(outputs) != 1:
            raise ExportError('This export is several files: say which one (part=…).')
        chosen = outputs[0]
    else:
        chosen = next((o for o in outputs if o['name'] == part), None)
        if chosen is None:
            raise ExportError('This export has no file of that name.', 404)
    path = os.path.join(state['directory'], chosen['name'])
    if os.path.isdir(path):
        where = f': {path}' if _asked_by_admin() else ''
        raise ExportError(f'This export is a directory on the acquisition computer, not a file to download{where}')
    if not os.path.isfile(path):
        raise ExportError('The file of this export is gone from the disk.', 404)
    return path


def open_tree(state: Dict[str, Any]):
    paths = _output_paths(state)
    if not paths or not all(os.path.exists(path) for path in paths):
        raise ExportError('The files of this export are gone from the disk.', 404)
    return dataset.open_tree(paths)


# ── Checking ─────────────────────────────────────────────────────────────────

def verify(identifier: Any, wait: bool = False) -> Dict[str, Any]:
    """
    Read every file of a finished export again and compare it with what its
    crate says (services/crate_check.py). In the background: it reads
    everything that was written.
    """
    state = get(identifier)
    if state['status'] != 'done':
        raise ExportError('Only a finished export can be checked.', 409)
    with _lock:
        job = _jobs.get(state['id'])
        if job is None:
            job = _jobs[state['id']] = Job(state)
            job.done.set()
        if job.state.get('verifying'):
            raise ExportError('This export is being checked already.', 409)
        job.state['verifying'] = {'started': _now(), 'done_bytes': 0,
                                  'total_bytes': job.state.get('content_bytes') or 0}
    job.save()

    def run():
        checked = [0]

        def progress(count):
            checked[0] += count
            with _lock:
                if job.state.get('verifying'):
                    job.state['verifying']['done_bytes'] = checked[0]
        try:
            tree = open_tree(job.state)
            try:
                result = crate_check.check(tree, progress=progress)
            finally:
                tree.close()
            outcome = {'at': _now(), 'ok': result['ok'], 'problems': result['problems'][:50],
                       'files_checked': result['files_checked'], 'bytes_checked': result['bytes_checked']}
        except Exception as e:
            outcome = {'at': _now(), 'ok': False, 'problems': [f'The dataset could not be read: {e}'],
                       'files_checked': 0, 'bytes_checked': 0}
        with _lock:
            job.state['verified'] = outcome
            job.state['verifying'] = None
        job.save()

    thread = threading.Thread(target=run, name='export-check', daemon=True)
    thread.start()
    if wait:
        thread.join()
    return public(dict(job.state))


def in_hand(identifier: Any) -> bool:
    """Whether this process is still busy with an export: writing it, or with what follows it."""
    with _lock:
        job = _jobs.get(identifier)
    return job is not None and not job.done.is_set()


def wait(identifier: str, timeout: float = 60.0) -> Dict[str, Any]:
    """For tests and scripts in this process: until the export has ended."""
    with _lock:
        job = _jobs.get(identifier)
    if job is not None:
        job.done.wait(timeout)
    return get(identifier)
