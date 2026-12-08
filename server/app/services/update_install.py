"""
Installing a release from inside the program (administrators of the installation).

services/updates.py only asks whether a newer release exists. This module is
the rest, and it never starts by itself: a person presses "Install", or chose a
time for it.

What happens, in order (each step can refuse, and nothing running is touched
before the last one):

    1. refused while a run is going, while another update is under way, and
       where this installation cannot update itself (see `capability`);
    2. the release's file for this kind of computer is downloaded, with the
       release's SHA256SUMS and, where there is one, SHA256SUMS.sig — or the
       files are the ones an administrator uploaded (a laboratory whose DAQ
       computer has no way out);
    3. the file is checked against the list, and the list against this
       installation's key where it has one (server/update_engine.py says what
       that does and does not prove);
    4. it is unpacked next to the version in use (versions/<new>);
    5. backups are made: the experiment's records, the accounts, the
       installation's settings (services/backup.py);
    6. the server writes down which version to switch to and stops itself,
       closing nothing that was not closed already: there is no run. Its
       supervisor points the installation at the new version and starts it.
       The database is brought to the new version's schema at that start
       (main.py `ensure_schema_current`, and the accounts in create_app);
    7. the supervisor — not the new version — decides whether it came up, and
       goes back to the version before when it did not. That version stays on
       disk afterwards for "Go back to version X".

Settings of the installation, in <installation directory>/updates.json:

    {"channel": "stable" | "prerelease",
     "pinned": null | "v6.1.0",          only this version is offered
     "health_minutes": 5,                how long a new version has to come up
     "schedule": null | {"version": "v6.1.0", "at": "2026-12-02T03:00", "by": "ana"},
     "schedule_result": null | {"version", "at", "result", "message"}}

Where an installation cannot update itself — a git checkout, a container, an
archive unpacked by hand — the page shows the commands instead.
"""

import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Callable, Dict, Optional

import update_engine as engine
import webdaq_version

from ..utils import instance
from ..utils.files import replace as replace_file
from . import site, updates

logger = logging.getLogger(__name__)

SETTINGS_FILE = 'updates.json'
DOWNLOADS = 'update-downloads'
CHANNELS = ('stable', 'prerelease')
MAX_DOWNLOAD_BYTES = 2 * 1024 ** 3
MAX_SMALL_FILE_BYTES = 1024 * 1024
DOWNLOAD_TIMEOUT_S = 30
SCHEDULE_TICK_S = 30
# A time that passed while the server was not running is not caught up on
# hours later, in the middle of a shift.
SCHEDULE_GRACE_S = 15 * 60
# Set by the supervisor that can switch versions (update_engine.Supervision).
SUPERVISOR_ENV = engine.SUPERVISOR_ENV


class UpdateRefused(Exception):
    """A refusal with a message for the page and an HTTP status."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.message, self.status = message, status


_lock = threading.RLock()
_job: Dict[str, Any] = {'state': 'idle', 'step': None, 'version': None, 'done': 0, 'total': None,
                        'message': None, 'by': None, 'at': None}
_restart: Optional[Callable[[], None]] = None
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def configure(restart: Optional[Callable[[], None]]) -> None:
    """main.py, when it serves: how this server stops itself to be started again."""
    global _restart
    _restart = restart


# ── Settings ─────────────────────────────────────────────────────────────────

def _settings_path() -> str:
    return os.path.join(instance.instance_dir(), SETTINGS_FILE)


def _clean_version(value) -> Optional[str]:
    if isinstance(value, str) and webdaq_version.SAFE.fullmatch(value.strip()) \
            and updates.parse_version(value.strip()) is not None:
        return value.strip()
    return None


def _clean_time(value) -> Optional[str]:
    """'2026-12-02T03:00', in the DAQ computer's own time."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip()[:16], '%Y-%m-%dT%H:%M').strftime('%Y-%m-%dT%H:%M')
    except ValueError:
        return None


def settings() -> Dict[str, Any]:
    """updates.json, cleaned: anything that is not what this module writes is the default."""
    try:
        with open(_settings_path(), 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    minutes = stored.get('health_minutes')
    out: Dict[str, Any] = {
        'channel': stored.get('channel') if stored.get('channel') in CHANNELS else 'stable',
        'pinned': _clean_version(stored.get('pinned')),
        'health_minutes': minutes if isinstance(minutes, int) and not isinstance(minutes, bool)
        and 1 <= minutes <= 60 else 5,
        'schedule': None, 'schedule_result': None,
    }
    schedule = stored.get('schedule')
    if isinstance(schedule, dict) and _clean_version(schedule.get('version')) and _clean_time(schedule.get('at')):
        out['schedule'] = {'version': _clean_version(schedule['version']), 'at': _clean_time(schedule['at']),
                           'by': str(schedule.get('by') or '')[:80] or None}
    result = stored.get('schedule_result')
    if isinstance(result, dict) and isinstance(result.get('message'), str):
        out['schedule_result'] = {'version': _clean_version(result.get('version')),
                                  'at': _clean_time(result.get('at')),
                                  'result': 'started' if result.get('result') == 'started' else 'not_installed',
                                  'message': result['message'][:500]}
    return out


def _write(new: Dict[str, Any]) -> None:
    path = _settings_path()
    fd, temporary = tempfile.mkstemp(prefix='.updates.', suffix='.tmp', dir=os.path.dirname(path))
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(new, f, indent=4, ensure_ascii=False)
        f.write('\n')
    replace_file(temporary, path)


def save_settings(changes: Any) -> Dict[str, Any]:
    if not isinstance(changes, dict):
        raise UpdateRefused('Send the settings to change.', 400)
    unknown = sorted(set(changes) - {'channel', 'pinned', 'health_minutes'})
    if unknown:
        raise UpdateRefused(f'Unknown setting: {", ".join(unknown)}.', 400)
    with _lock:
        new = settings()
        if 'channel' in changes:
            if changes['channel'] not in CHANNELS:
                raise UpdateRefused('The channel is "stable" or "prerelease".', 400)
            new['channel'] = changes['channel']
        if 'pinned' in changes:
            if changes['pinned'] in (None, ''):
                new['pinned'] = None
            elif _clean_version(changes['pinned']):
                new['pinned'] = _clean_version(changes['pinned'])
            else:
                raise UpdateRefused('A pinned version is written like a release: v6.1.0.', 400)
        if 'health_minutes' in changes:
            minutes = changes['health_minutes']
            if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= 60:
                raise UpdateRefused('The time a new version has to come up is 1 to 60 minutes.', 400)
            new['health_minutes'] = minutes
        _write(new)
        return new


# ── What this installation can do about updates ──────────────────────────────

def _root() -> Optional[str]:
    return engine.managed_root()


def _how(kind: str, version: Optional[str]) -> Dict[str, Any]:
    """For an installation that does not update itself: the sentence and the commands."""
    tag = version or '<version>'
    repository = site.load()['update_repository']
    if kind == 'checkout':
        return {'text': 'This installation is a git checkout: it is updated with git, on the DAQ '
                        'computer, and the server restarted afterwards.',
                'commands': ['git fetch --tags', f'git checkout {tag}', 'git submodule update --init',
                             'python scripts/standalone.py setup']}
    if kind == 'container':
        image = f'ghcr.io/{repository.lower()}:{tag}'
        return {'text': 'This server runs in a container: the update is the image of the new version. '
                        'The volumes keep the accounts and the experiments.',
                'commands': [f'docker pull {image}',
                             f'docker compose up -d      (with  image: {image}  in docker-compose.yml)']}
    return {'text': 'This is a release unpacked by hand: it is updated by unpacking the next one in its '
                    'place. Installed with the Windows installer or the Linux package, WebDAQ updates '
                    'itself from this page.',
            'commands': [f'{engine.artefact_name(tag)}   from the release page, with SHA256SUMS']}


def capability(version: Optional[str] = None) -> Dict[str, Any]:
    """Whether updates can be installed from the page, and what to do where they cannot."""
    kind = engine.kind()
    out: Dict[str, Any] = {'kind': kind, 'can_install': False, 'reason': None, 'how': None,
                           'platform': engine.platform_tag(),
                           'trust': 'signed' if engine.trusted_keys() else 'checksum'}
    if kind != 'managed':
        out['how'] = _how(kind, version)
        out['reason'] = out['how']['text']
        return out
    root = _root()
    allowed, blocked_by = engine.can_change_versions(root)
    command = 'webdaq' if os.name == 'nt' else os.path.join(root, 'bin', 'webdaq')
    if not allowed:
        # On Linux the program is root's (the server's account must not be able
        # to change what root runs): updates go through sudo.
        sudo = '' if os.name == 'nt' else 'sudo '
        out['reason'] = (f'The account the server runs as may not write {blocked_by}, so it cannot install '
                         f'a version. An administrator of the computer installs it instead: run the new '
                         f'installer, or  {sudo}{command} update --from <file>.')
    elif _restart is None or os.environ.get(SUPERVISOR_ENV) != '1':
        out['reason'] = ('Updates are installed through the service, which starts the new version and goes '
                         f'back when it does not come up. This server was started by hand: start it with  '
                         f'{command} service start , or update with  {command} update --from <file>.')
    else:
        out['can_install'] = True
    return out


def job() -> Dict[str, Any]:
    with _lock:
        return dict(_job)


def _target(status: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The release the page offers to install, where a check found one that is newer."""
    version = status.get('latest')
    if not version or status.get('comparison') != 'newer':
        return None
    files = updates.release_files(version)
    name = engine.artefact_name(version)
    return {'version': version, 'file': name, 'size': (files.get(name) or {}).get('size'),
            'downloadable': name in files and engine.SUMS_NAME in files,
            'signed': engine.SIGNATURE_NAME in files}


def describe(status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Everything the page shows about installing: added to updates.status()."""
    status = status if status is not None else updates.status()
    out = capability(status.get('latest'))
    out.update(settings=settings(), job=job(), target=_target(status), current=None, previous=None,
               staged=[], last=None, trial=None)
    root = _root()
    if root:
        try:
            here = engine.describe(root)
            out.update(current=here['current'], previous=here['previous'], last=here['last'],
                       trial=here['trial'])
            running = updates.parse_version(here['current'])
            # Unpacked and not in use: uploaded, or downloaded by an update that
            # then stopped. The version before is "go back" — unless it is the
            # newer one (somebody went back from it): then it can be installed
            # again like any other.
            def newer(version):
                return running is not None and (updates.parse_version(version) or ()) > running
            out['staged'] = [v['version'] for v in here['versions']
                             if v['version'] != here['current']
                             and (newer(v['version']) if running is not None or v['version'] == here['previous']
                                  else True)]
        except Exception as e:
            logger.debug(f'update install: {e}')
    return out


# ── The steps ────────────────────────────────────────────────────────────────

def _run_state():
    """(lock, whether a run is going) of this server's acquisition."""
    from ..runs import controller as run_controller, state as run_state
    return run_state.run_lock(), bool(run_state.is_running() or run_controller.caen_acq.is_running())


def _run_going() -> bool:
    return _run_state()[1]


def _set(**changes) -> None:
    with _lock:
        _job.update(changes)


def downloads_dir() -> str:
    path = os.path.join(instance.instance_dir(), DOWNLOADS)
    os.makedirs(path, exist_ok=True)
    return path


def _clear_downloads() -> None:
    shutil.rmtree(os.path.join(instance.instance_dir(), DOWNLOADS), ignore_errors=True)


def _download(url: str, destination: str, limit: int, progress: Optional[Callable[[int, Optional[int]], None]] = None) -> int:
    """Fetch one file of a release. Raises UpdateError with a sentence."""
    request = urllib.request.Request(url, headers={'User-Agent': updates.USER_AGENT})
    name = os.path.basename(destination)
    partial = destination + '.part'
    try:
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_S) as response:
            length = response.headers.get('Content-Length') if getattr(response, 'headers', None) else None
            total = int(length) if length and str(length).isdigit() else None
            if total is not None and total > limit:
                raise engine.UpdateError(f'{name} is larger than any release: it was not downloaded.')
            done = 0
            with open(partial, 'wb') as out:
                while True:
                    block = response.read(256 * 1024)
                    if not block:
                        break
                    done += len(block)
                    if done > limit:
                        raise engine.UpdateError(f'{name} is larger than any release: it was not downloaded.')
                    out.write(block)
                    if progress:
                        progress(done, total)
        if total is not None and done != total:
            raise engine.UpdateError(f'The download of {name} was interrupted ({done} of {total} bytes). '
                                     'Nothing was installed; try again.')
        replace_file(partial, destination)
        return done
    except engine.UpdateError:
        raise
    except urllib.error.HTTPError as e:
        raise engine.UpdateError(f'{name} could not be downloaded (HTTP {e.code}). Nothing was installed.')
    except Exception as e:
        # http.client.IncompleteRead, a timeout, a connection that was closed.
        raise engine.UpdateError(f'The download of {name} was interrupted ({type(e).__name__}). '
                                 'Nothing was installed; try again.')
    finally:
        try:
            os.unlink(partial)
        except OSError:
            pass


def _fetch_release(version: str) -> str:
    """Download and check the release's file for this computer; its path."""
    files = updates.release_files(version)
    name = engine.artefact_name(version)
    if name not in files or engine.SUMS_NAME not in files:
        raise engine.UpdateError(
            f'The release {version} has no file for this kind of computer ({name}) or no {engine.SUMS_NAME}: '
            'press "Check now" and try again, or install it from a file.')
    folder = downloads_dir()
    sums_path = os.path.join(folder, engine.SUMS_NAME)
    _set(step='downloading', done=0, total=files[name]['size'])
    _download(files[engine.SUMS_NAME]['url'], sums_path, MAX_SMALL_FILE_BYTES)
    signature = None
    if engine.SIGNATURE_NAME in files:
        signature_path = os.path.join(folder, engine.SIGNATURE_NAME)
        _download(files[engine.SIGNATURE_NAME]['url'], signature_path, MAX_SMALL_FILE_BYTES)
        with open(signature_path, 'rb') as f:
            signature = f.read()
    archive = os.path.join(folder, name)
    _download(files[name]['url'], archive, MAX_DOWNLOAD_BYTES,
              progress=lambda done, total: _set(done=done, total=total or files[name]['size']))
    _set(step='checking')
    with open(sums_path, 'rb') as f:
        engine.check_archive(archive, f.read(), signature)
    return archive


def _backups(database: Optional[str], directory: str) -> None:
    from . import backup
    backup.create(directory, database=database, kind='manual')
    backup.backup_accounts()
    backup.backup_installation_settings()
    backup.backup_experiment_list()


def _preconditions(version: Optional[str]) -> str:
    """Everything that refuses before anything is done. Returns the installation's root."""
    can = capability(version)
    if not can['can_install']:
        raise UpdateRefused(can['reason'])
    root = _root()
    here = engine.describe(root)
    if here['trial'] is not None or here['pending'] is not None:
        raise UpdateRefused('A change of version is under way: wait until it is decided.')
    if job()['state'] == 'working':
        raise UpdateRefused('An update is being installed already.')
    if _run_going():
        raise UpdateRefused('A run is going. Stop it first: installing an update restarts the DAQ server.')
    return root


def _switch_and_restart(root: str, version: str, kind: str, by: Optional[str]) -> None:
    """The last step, with the run lock held so that no run starts under it."""
    lock, _ = _run_state()
    if not lock.acquire(blocking=False):
        raise engine.UpdateError('A run is being started or stopped: nothing was changed. Try again.')
    try:
        if _run_going():
            raise engine.UpdateError('A run was started meanwhile: nothing was changed. The new version '
                                     'is unpacked and can be installed when the run is over.')
        restart = _restart
        if restart is None:
            raise engine.UpdateError('This server cannot restart itself.')
        engine.request_switch(root, version, kind=kind, requested_by=by,
                              timeout_s=settings()['health_minutes'] * 60)
        _set(step='restarting')
        logger.warning(f'Switching to version {version} (asked by {by}): the server restarts')
        try:
            restart()                    # does not return when it works
        except Exception:
            engine.cancel_pending(root)
            raise
    finally:
        try:
            lock.release()
        except RuntimeError:
            pass


def _install(root: str, version: str, by: Optional[str], database: Optional[str], directory: str,
             delay: float) -> None:
    try:
        time.sleep(delay)                # let the answer reach the page first
        if version not in {v['version'] for v in engine.installed_versions(root)}:
            archive = _fetch_release(version)
            _set(step='unpacking')
            engine.stage(archive, root, expected_version=version)
        _clear_downloads()
        _set(step='backing_up')
        _backups(database, directory)
        _switch_and_restart(root, version, 'update', by)
    except Exception as e:
        message = str(e) if isinstance(e, (engine.UpdateError, UpdateRefused)) else \
            f'The update could not be installed ({type(e).__name__}: {e}). Nothing was changed.'
        logger.error(f'update to {version}: {message}')
        _clear_downloads()
        _set(state='failed', step=None, message=message)


def start_install(version: Any, by: Optional[str], database: Optional[str] = None,
                  directory: Optional[str] = None, delay: float = 0.3, wait: bool = False) -> Dict[str, Any]:
    """Begin installing `version` in a thread of its own; the page follows `job()`."""
    version = _clean_version(version)
    if not version:
        raise UpdateRefused('Which version? Send the version to install.', 400)
    with _lock:
        root = _root()
        if root and engine.current_name(root) == version:
            raise UpdateRefused(f'Version {version} is the one in use.')
        root = _preconditions(version)
        staged = version in {v['version'] for v in engine.installed_versions(root)}
        if not staged:
            files = updates.release_files(version)
            if engine.artefact_name(version) not in files:
                raise UpdateRefused(f'Version {version} is not the release this installation last looked at. '
                                    'Press "Check now", or install it from a file.')
        _job.update(state='working', step='starting', version=version, done=0, total=None, message=None,
                    by=by, at=engine.now_text())
    worker = threading.Thread(target=_install, name='update-install', daemon=True,
                              args=(root, version, by, database, directory or os.getcwd(), delay))
    worker.start()
    if wait:
        worker.join()
    return job()


def receive_upload(save_archive: Callable[[str], None], filename: Any, sums: Optional[bytes],
                   signature: Optional[bytes]) -> Dict[str, Any]:
    """
    A release brought on a stick: the file, and the SHA256SUMS of its release.
    Checked and unpacked next to the version in use; installing it is the same
    step as for a downloaded one. `save_archive(path)` writes the upload there.
    """
    can = capability()
    if can['kind'] != 'managed':
        raise UpdateRefused(can['reason'])
    root = _root()
    allowed, blocked_by = engine.can_change_versions(root)
    if not allowed:
        raise UpdateRefused(can['reason'])
    if not isinstance(filename, str) or not re.fullmatch(r'webdaq-[A-Za-z0-9._+-]{1,80}\.(zip|tar\.gz)', filename):
        raise UpdateRefused(f'The file must keep the name it was published under, like '
                            f'{engine.artefact_name("v6.1.0")}.', 400)
    if not sums:
        raise UpdateRefused(f'Send the {engine.SUMS_NAME} file of the same release with it: without it '
                            'nothing says that the file is the one that was published.', 400)
    with _lock:
        if job()['state'] == 'working':
            raise UpdateRefused('An update is being installed already.')
        folder = downloads_dir()
        archive = os.path.join(folder, filename)
        try:
            save_archive(archive)
            engine.check_archive(archive, sums, signature)
            manifest = engine.stage(archive, root)
        except engine.UpdateError as e:
            raise UpdateRefused(str(e), 400)
        finally:
            _clear_downloads()
    return {'version': manifest['version'], 'trust': can['trust']}


def go_back(by: Optional[str]) -> Dict[str, Any]:
    """Switch to the version that was in use before the last update."""
    with _lock:
        root = _preconditions(None)
        previous = engine.describe(root)['previous']
        if not previous:
            raise UpdateRefused('There is no earlier version on this computer to go back to.')
        _job.update(state='working', step='starting', version=previous, done=0, total=None, message=None,
                    by=by, at=engine.now_text())

    def later():
        try:
            time.sleep(0.3)
            _switch_and_restart(root, previous, 'go_back', by)
        except Exception as e:
            _set(state='failed', step=None, message=str(e))
    threading.Thread(target=later, name='update-go-back', daemon=True).start()
    return {'version': previous}


# ── At a chosen time ─────────────────────────────────────────────────────────

def set_schedule(version: Any, at: Any, by: Optional[str], now: Optional[datetime] = None) -> Dict[str, Any]:
    version, at = _clean_version(version), _clean_time(at)
    if not version:
        raise UpdateRefused('Which version? Send the version to install.', 400)
    if not at:
        raise UpdateRefused('The time is written 2026-12-02T03:00, in the time of the DAQ computer.', 400)
    if datetime.strptime(at, '%Y-%m-%dT%H:%M') <= (now or datetime.now()):
        raise UpdateRefused('That time has passed.', 400)
    can = capability(version)
    if not can['can_install']:
        raise UpdateRefused(can['reason'])
    with _lock:
        new = settings()
        new['schedule'] = {'version': version, 'at': at, 'by': by}
        new['schedule_result'] = None
        _write(new)
        return new


def clear_schedule() -> Dict[str, Any]:
    with _lock:
        new = settings()
        new['schedule'] = None
        _write(new)
        return new


def _schedule_done(schedule: Dict[str, Any], result: str, message: str) -> None:
    with _lock:
        new = settings()
        new['schedule'] = None
        new['schedule_result'] = {'version': schedule['version'], 'at': schedule['at'],
                                  'result': result, 'message': message}
        _write(new)
    logger.warning(f'planned update to {schedule["version"]}: {message}')


def run_schedule(now: Optional[datetime] = None, database: Optional[str] = None,
                 wait: bool = False) -> Optional[str]:
    """One look at the plan: installs when its time has come. Returns what it
    did ('started', 'not_installed') or None when there was nothing to do."""
    schedule = settings()['schedule']
    if not schedule:
        return None
    now = now or datetime.now()
    due = datetime.strptime(schedule['at'], '%Y-%m-%dT%H:%M')
    if now < due:
        return None
    if (now - due).total_seconds() > SCHEDULE_GRACE_S:
        _schedule_done(schedule, 'not_installed', 'Not installed: the DAQ server was not running at the '
                                                  'time that was chosen.')
        return 'not_installed'
    try:
        if _run_going():
            raise UpdateRefused('a run was going at that time.')
        if updates.release_files(schedule['version']) == {} and site.load()['update_check']:
            updates.check()              # the plan was made earlier: look at the release again
        start_install(schedule['version'], by=schedule['by'] or 'the plan', database=database, wait=wait)
    except UpdateRefused as e:
        _schedule_done(schedule, 'not_installed', f'Not installed: {e.message[0].lower() + e.message[1:]}')
        return 'not_installed'
    _schedule_done(schedule, 'started', 'Started at the time that was chosen.')
    return 'started'


def _watch(database: Optional[str]) -> None:
    while not _stop.wait(SCHEDULE_TICK_S):
        try:
            run_schedule(database=database)
        except Exception as e:                      # never the server's problem
            logger.debug(f'planned update: {e}')


def start(database: Optional[str] = None) -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_watch, args=(database,), name='update-plan', daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
