"""
Getting an experiment's records back after a disk failure or a mistake.

A backup is one zip archive of what cannot be measured again or would take
days to set up again, and is small:

    app.db            the run database (the logbook: every run, its labels and notes)
    conf/             every settings file of the experiment
    calib/            the calibrations
    logbook/          what is attached to the logbook's entries (the entries
                      themselves are in app.db)
    analysis/         the saved analyses (reports) of the Analysis page
    data/run<N>/      the small record files of each run: metadata.json,
                      roi.json, current.txt, stats.csv ... (RECORD_SUFFIXES,
                      up to RECORD_MAX_BYTES each)
    metrics.db        only when asked for ("include trends"): the built-in
                      store of rates and trends, see below
    manifest.json     what the archive is, and a SHA-256 of every file in it

The raw data (.caendat, .h5, .root) are NOT in it: they are thousands of times
larger than everything else together, and are copied by whatever the
laboratory uses for its data. An archive is what makes those files readable
as an experiment again: which run was what, with which settings.

The trends (metrics.db, services/metric_store.py) are left out unless a
backup made by hand asks for them. They are the one part of an experiment that
is large and changes every second — hundreds of megabytes at a hundred metrics
— so an archive with them could not be made every day, kept seven deep, or
skipped when nothing changed; and they are a convenience, not the record: what
a run's analysis needs of them is already in its own stats.csv and
current.txt, which every backup holds. When they are asked for, the archive
gets a consistent snapshot of the whole store (SQLite's own backup, as for the
run database), and restoring puts it back as metrics.db.

Archives are written to <working directory>/backups/. The server makes one
when it starts and one a day while it runs, and keeps the newest
KEEP_AUTOMATIC of those; an automatic backup that would be identical to the
last archive is not kept. Ones made by hand stay until someone removes them.
On the same schedule the accounts of the installation, its list of
experiments, its own settings (site.json, the logo) and its plug-in files
are copied to <installation directory>/backups/.

The logbook's attachments and the automatic archives. An attachment is
written once and never changes, and a logbook with photographs grows to
gigabytes: seven daily archives each holding every attachment would be seven
copies of all of them, written again every day. So an AUTOMATIC archive does
not hold the attachments; they are kept once, next to the archives, in

    backups/attachments/<first two characters>/<SHA-256 of the file>

and the archive's manifest lists them ("attachments_outside": name, SHA-256,
size). Each day only the attachments added since are copied. A file stays in
that folder for as long as an archive that is kept names it. Restoring an
automatic archive takes them from the folder next to it and checks each
against its SHA-256; an archive copied elsewhere without the folder restores
everything else and says which attachments are missing (only when asked to:
`restore --without-attachments`). A backup made BY HAND holds everything in
the one file, attachments included: that is the one to hand to someone or to
move to another computer.

Restoring is done from a terminal (scripts/backup.py), into a directory that
is empty or does not exist yet: never over an experiment, so a restore cannot
be the mistake that needs a restore.

Nothing here needs the application: the terminal command uses this module
without opening the hardware.
"""

import hashlib
import json
import logging
import os
import time
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from ..utils import instance
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

# Raised when a later version changes what an archive holds in a way an
# earlier restore would get wrong. 2: the archive may hold metrics.db, which a
# restore of format 1 refuses as "not part of an experiment". An archive
# without it is still written as format 1, so that an earlier WebDAQ reads it.
# 3: the logbook's attachments are next to the archive, not in it (automatic
# archives of an experiment that has attachments); an earlier restore would
# leave them out without a word.
FORMAT = 3
FORMAT_WITH_TRENDS = 2
FORMAT_WITHOUT_TRENDS = 1

# Where the automatic archives keep the logbook's attachments, in backups/.
ATTACHMENT_STORE = 'attachments'
_ATTACHMENT_INDEX = 'index.json'
_ATTACHMENT_PREFIX = 'logbook/attachments/'

# What counts as a record file of a run. Raw data never has one of these
# endings, and the size limit keeps out a text dump someone left in a run
# directory: a run's own records (metadata, ROIs, the current and the rates
# of a day-long run) are far below it.
RECORD_SUFFIXES = ('.json', '.csv', '.txt')
RECORD_MAX_BYTES = 5 * 1024 * 1024

# The settings files that hold a password or a token.
CREDENTIAL_FILES = ('elog_settings.json', 'telegram_settings.json', 'zulip_settings.json',
                    'grafana_settings.json', 'email_settings.json', 'webhook_settings.json',
                    # The access token of the data repository (services/deposits.py).
                    'repository_settings.json')

KEEP_AUTOMATIC = 7
AUTOMATIC_INTERVAL_S = 24 * 3600

DATABASE_MEMBER = 'app.db'
# The built-in store of rates and trends, when a backup includes it.
METRICS_MEMBER = 'metrics.db'
MANIFEST_MEMBER = 'manifest.json'

# backup-<UTC time>-<auto|manual>.zip. UTC, so the names sort in the order
# the archives were made whatever the clock did for summer time.
_NAME = re.compile(r'^backup-(\d{8}T\d{6}Z)-(auto|manual)\.zip$')
_ACCOUNTS_NAME = re.compile(r'^accounts-(\d{8}T\d{6}Z)\.db$')
_STAMP = '%Y%m%dT%H%M%SZ'
_SHA256 = re.compile(r'^[0-9a-f]{64}$')

# One archive at a time: the daily one and "Back up now" must not pick the
# same name or prune each other's unfinished file.
_lock = threading.Lock()


class BackupError(ValueError):
    """A refusal with a message meant for the person at the screen."""


class _SwitchedOff(Exception):
    """automatic(): the experiment asked for no daily archive."""


# ── Where things are ─────────────────────────────────────────────────────────

def backups_dir(directory: str = '.') -> str:
    return os.path.join(os.path.abspath(directory), 'backups')


def accounts_backups_dir() -> str:
    return os.path.join(instance.instance_dir(), 'backups')


def database_path(uri: Optional[str]) -> Optional[str]:
    """The file behind a sqlite:/// address; None for anything else."""
    if not isinstance(uri, str) or not uri.startswith('sqlite:///'):
        return None
    path = uri[len('sqlite:///'):].split('?', 1)[0]
    return None if path in ('', ':memory:') else path


def _private(path: str, mode: int) -> None:
    # An archive holds the logbook and bot passwords, the accounts copy the
    # password hashes: nobody else's to read. Windows has no such bits; there
    # the directory's own access rules apply.
    if os.name == 'posix':
        try:
            os.chmod(path, mode)
        except OSError as e:
            logger.warning(f'{path} could not be made private: {e}')


def _stamp_time(stamp: str) -> datetime:
    return datetime.strptime(stamp, _STAMP).replace(tzinfo=timezone.utc)


# ── Reading what goes in ─────────────────────────────────────────────────────

def _copy_database(source: str, destination: str) -> None:
    """
    A copy of an SQLite database that is a database, whatever is being
    written to the original meanwhile. Copying the file can catch it between
    two pages of one change; SQLite's own backup takes a consistent snapshot.
    """
    try:
        with closing(sqlite3.connect(source, timeout=30)) as original, \
                closing(sqlite3.connect(destination)) as copy:
            original.backup(copy)
    except sqlite3.Error as e:
        raise BackupError(f'The database {source} could not be copied: {e}.') from e


def _files_under(root: str) -> List[str]:
    """Every file below root, as paths relative to it with forward slashes."""
    found = []
    for folder, folders, names in os.walk(root):
        folders.sort()
        for name in sorted(names):
            path = os.path.join(folder, name)
            # Not links: what one points at is not part of the experiment.
            if os.path.isfile(path) and not os.path.islink(path):
                found.append(os.path.relpath(path, root).replace(os.sep, '/'))
    return found


def _is_run_directory(name: str) -> bool:
    return name.startswith('run')


def _sha256_of(stream) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(block)
    return digest.hexdigest()


def _add(archive: zipfile.ZipFile, path: str, member: str) -> Optional[Dict[str, Any]]:
    """Put one file in the archive; its checksum is of the bytes that went in."""
    digest = hashlib.sha256()
    size = 0
    try:
        source = open(path, 'rb')
    except OSError as e:
        # Removed or locked since it was listed (a settings file being
        # replaced): the archive says what it holds, and this is not in it.
        logger.warning(f'Backup: {path} could not be read and is left out ({e})')
        return None
    with source, archive.open(member, 'w') as target:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
            size += len(block)
            target.write(block)
    return {'sha256': digest.hexdigest(), 'size': size}


# ── The attachments of the automatic archives ────────────────────────────────

def attachment_store(folder: str) -> str:
    return os.path.join(folder, ATTACHMENT_STORE)


def _stored_attachment(folder: str, sha256: str) -> str:
    return os.path.join(attachment_store(folder), sha256[:2], sha256)


def _read_attachment_index(folder: str) -> Dict[str, Any]:
    """{member: [size, mtime_ns, sha256]}: what was copied before, so that an
    unchanged attachment is not read again every day. Only a short cut: a
    missing or damaged index means every file is read once more."""
    try:
        with open(os.path.join(attachment_store(folder), _ATTACHMENT_INDEX), 'r', encoding='utf-8') as f:
            index = json.load(f)
        return index if isinstance(index, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_attachment_index(folder: str, index: Dict[str, Any]) -> None:
    store = attachment_store(folder)
    try:
        os.makedirs(store, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.index.', suffix='.tmp', dir=store)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(index, f)
        replace_file(temp, os.path.join(store, _ATTACHMENT_INDEX))
    except OSError as e:
        logger.warning(f'Backup: the index of {store} could not be written ({e}); it is rebuilt next time')


def _keep_attachment(folder: str, path: str, member: str, index: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Make sure one attachment is in the store, and say what it is.

    Copied only when it is not there yet: by name, size and time first (the
    index), by content otherwise. The checksum is of the bytes that were copied.
    """
    try:
        status = os.stat(path)
    except OSError as e:
        logger.warning(f'Backup: {path} could not be read and is left out ({e})')
        return None
    known = index.get(member)
    if (isinstance(known, list) and len(known) == 3 and known[0] == status.st_size
            and known[1] == status.st_mtime_ns and isinstance(known[2], str) and _SHA256.match(known[2])):
        try:
            if os.path.getsize(_stored_attachment(folder, known[2])) == status.st_size:
                return {'sha256': known[2], 'size': status.st_size}
        except OSError:
            pass                      # gone from the store: copied again below
    store = attachment_store(folder)
    digest = hashlib.sha256()
    size = 0
    temp = None
    try:
        os.makedirs(store, exist_ok=True)
        _private(store, 0o700)
        fd, temp = tempfile.mkstemp(prefix='.attachment.', suffix='.tmp', dir=store)
        with open(path, 'rb') as source, os.fdopen(fd, 'wb') as out:
            for block in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(block)
                size += len(block)
                out.write(block)
        sha256 = digest.hexdigest()
        target = _stored_attachment(folder, sha256)
        if not (os.path.isfile(target) and os.path.getsize(target) == size):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            _private(temp, 0o600)
            replace_file(temp, target)
            temp = None
    except OSError as e:
        logger.warning(f'Backup: {path} could not be copied to {store} and is left out ({e})')
        return None
    finally:
        if temp:
            try:
                os.unlink(temp)
            except OSError:
                pass
    index[member] = [size, status.st_mtime_ns, sha256]
    return {'sha256': sha256, 'size': size}


def _outside(manifest: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The attachments an archive keeps next to itself: {member: {sha256, size}}."""
    listed = manifest.get('attachments_outside')
    return listed if isinstance(listed, dict) else {}


def prune_attachment_store(folder: str) -> List[str]:
    """
    Remove from the store what no archive in the folder names any more.
    Nothing is removed while one of the archives cannot be read: what it
    needs is then not known.
    """
    store = attachment_store(folder)
    if not os.path.isdir(store):
        return []
    needed = set()
    for name in _names(folder):
        try:
            manifest = _read_manifest(os.path.join(folder, name))
        except BackupError:
            return []
        needed.update(entry.get('sha256') for entry in _outside(manifest).values() if isinstance(entry, dict))
    removed = []
    for sub in sorted(os.listdir(store)):
        directory = os.path.join(store, sub)
        if not os.path.isdir(directory):
            continue
        for name in sorted(os.listdir(directory)):
            if _SHA256.match(name) and name not in needed:
                try:
                    os.unlink(os.path.join(directory, name))
                    removed.append(name)
                except OSError as e:
                    logger.warning(f'The stored attachment {name} could not be removed: {e}')
        try:
            os.rmdir(directory)          # only when it is empty now
        except OSError:
            pass
    return removed


def _webdaq_version() -> str:
    try:
        from .caen_acquisition import _webdaq_version as version
        return version()
    except Exception:
        return 'unknown'


# ── Making an archive ────────────────────────────────────────────────────────

def _free_name(folder: str, pattern, template: str) -> str:
    """
    A name for now that sorts after every file already there. Two made in the
    same second (an impatient double click), or a clock that was set back:
    the new one is named a second after the newest rather than replacing it
    or sorting before it — "the newest" is read from the names everywhere.
    """
    moment = datetime.now(timezone.utc).replace(microsecond=0)
    try:
        stamps = [pattern.match(name).group(1) for name in os.listdir(folder) if pattern.match(name)]
    except OSError:
        stamps = []
    if stamps:
        moment = max(moment, _stamp_time(max(stamps)) + timedelta(seconds=1))
    return template.format(moment.strftime(_STAMP))


def _contents(manifest: Dict[str, Any]) -> Dict[str, str]:
    """What an archive holds, reduced to what makes two archives the same.
    An attachment counts the same in the archive or next to it."""
    return {name: entry.get('sha256')
            for name, entry in {**manifest.get('files', {}), **_outside(manifest)}.items()
            if isinstance(entry, dict)}


def _copy_metrics(directory: str, destination: str) -> bool:
    """A consistent copy of the experiment's metrics.db; False when it has none."""
    from . import metric_store
    source = os.path.join(directory, metric_store.FILE_NAME)
    if not os.path.isfile(source):
        return False
    try:
        # What this server still holds in memory belongs in the copy.
        store = metric_store._store
        if store is not None and store.path == os.path.abspath(source):
            store.flush(timeout=10)
        return metric_store.snapshot_file(source, destination)
    except sqlite3.Error as e:
        raise BackupError(f'The trends ({source}) could not be copied: {e}.') from e


def create(directory: str = '.', database: Optional[str] = None, with_credentials: bool = True,
           kind: str = 'manual', skip_unchanged: bool = False,
           with_trends: bool = False) -> Optional[Dict[str, Any]]:
    """
    Write an archive of the experiment in `directory` to its backups/.

    database: the run database file; <directory>/app.db where none is given.
    with_credentials=False leaves out the settings files that hold a password
    or a token (CREDENTIAL_FILES), for an archive that is handed to someone.
    skip_unchanged: return None, and write nothing, when the newest archive
    already holds exactly this.
    with_trends=True adds the built-in store of rates and trends (metrics.db),
    which can be hundreds of megabytes; see the top of this file.
    An automatic archive (kind='auto') keeps the logbook's attachments next
    to itself instead of in itself: see the top of this file.
    """
    if kind not in ('auto', 'manual'):
        raise BackupError('A backup is automatic or manual.')
    if not isinstance(with_credentials, bool):
        raise BackupError('with_credentials is true or false.')
    if not isinstance(with_trends, bool):
        raise BackupError('with_trends is true or false.')
    directory = os.path.abspath(directory)
    if not os.path.isdir(directory):
        raise BackupError(f'{directory} is not a directory.')
    database = os.path.abspath(database) if database else os.path.join(directory, DATABASE_MEMBER)
    folder = backups_dir(directory)

    with _lock:
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            raise BackupError(f'{folder} could not be created: {e}.') from e
        fd, temp = tempfile.mkstemp(prefix='.backup.', suffix='.tmp', dir=folder)
        os.close(fd)
        database_copy = temp + '.db'
        metrics_copy = temp + '.metrics.db'
        try:
            files: Dict[str, Dict[str, Any]] = {}
            # The logbook's attachments of an automatic archive: kept once,
            # in backups/attachments/, and only listed here.
            outside: Dict[str, Dict[str, Any]] = {}
            seen_index: Dict[str, Any] = {}
            index = _read_attachment_index(folder) if kind == 'auto' else {}
            left_out: List[str] = []
            too_large: List[str] = []
            runs = set()
            with zipfile.ZipFile(temp, 'w', zipfile.ZIP_DEFLATED) as archive:
                has_database = os.path.isfile(database)
                if has_database:
                    _copy_database(database, database_copy)
                    files[DATABASE_MEMBER] = _add(archive, database_copy, DATABASE_MEMBER)

                has_trends = with_trends and _copy_metrics(directory, metrics_copy)
                if has_trends:
                    files[METRICS_MEMBER] = _add(archive, metrics_copy, METRICS_MEMBER)

                for part in ('conf', 'calib', 'logbook', 'analysis'):
                    root = os.path.join(directory, part)
                    for relative in _files_under(root):
                        if part == 'conf' and not with_credentials and relative in CREDENTIAL_FILES:
                            left_out.append(relative)
                            continue
                        # Temporary files of a settings file being written.
                        if relative.endswith('.tmp'):
                            continue
                        member = f'{part}/{relative}'
                        if kind == 'auto' and member.startswith(_ATTACHMENT_PREFIX):
                            entry = _keep_attachment(folder, os.path.join(root, relative), member, index)
                            if entry:
                                outside[member] = entry
                                seen_index[member] = index[member] if member in index else None
                            continue
                        entry = _add(archive, os.path.join(root, relative), f'{part}/{relative}')
                        if entry:
                            files[f'{part}/{relative}'] = entry

                data = os.path.join(directory, 'data')
                for run in sorted(os.listdir(data)) if os.path.isdir(data) else []:
                    run_dir = os.path.join(data, run)
                    if not _is_run_directory(run) or not os.path.isdir(run_dir):
                        continue
                    for relative in _files_under(run_dir):
                        if not relative.lower().endswith(RECORD_SUFFIXES):
                            continue
                        path = os.path.join(run_dir, relative)
                        try:
                            size = os.path.getsize(path)
                        except OSError:
                            continue
                        member = f'data/{run}/{relative}'
                        if size > RECORD_MAX_BYTES:
                            too_large.append(member)
                            continue
                        entry = _add(archive, path, member)
                        if entry:
                            files[member] = entry
                            runs.add(run)

                manifest = {
                    'format': (FORMAT if outside else FORMAT_WITH_TRENDS if has_trends
                               else FORMAT_WITHOUT_TRENDS),
                    'created': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    'webdaq_version': _webdaq_version(),
                    'experiment': os.path.basename(directory),
                    'kind': kind,
                    'includes_credentials': with_credentials,
                    'credentials_left_out': left_out,
                    # The built-in store of rates and trends: in it or not.
                    'includes_trends': bool(has_trends),
                    'included': {
                        'database': has_database,
                        'conf': sum(1 for name in files if name.startswith('conf/')),
                        'calib': sum(1 for name in files if name.startswith('calib/')),
                        'logbook': sum(1 for name in files if name.startswith('logbook/')) + len(outside),
                        'analysis_reports': sum(1 for name in files if name.startswith('analysis/reports/')),
                        'runs': len(runs),
                        'run_files': sum(1 for name in files if name.startswith('data/')),
                    },
                    'raw_data': False,
                    'record_suffixes': list(RECORD_SUFFIXES),
                    'record_max_bytes': RECORD_MAX_BYTES,
                    # Said, so that a record file that outgrew the limit is
                    # not believed to be safe.
                    'records_too_large': too_large,
                    'files': files,
                }
                if outside:
                    # Not in this file: in <this archive's folder>/attachments/,
                    # each under its SHA-256.
                    manifest['attachments_outside'] = outside
                    manifest['attachment_store'] = ATTACHMENT_STORE
                archive.writestr(MANIFEST_MEMBER, json.dumps(manifest, indent=2, ensure_ascii=False))

            if kind == 'auto':
                _write_attachment_index(folder, {member: value for member, value in seen_index.items() if value})
            if skip_unchanged:
                last = _newest_manifest(folder)
                # Only against a complete one: an archive made without the
                # passwords does not stand in for one with them.
                if (last is not None and last.get('includes_credentials') is True
                        and _contents(last) == _contents(manifest)):
                    return None

            name = _free_name(folder, _NAME, 'backup-{}-' + kind + '.zip')
            _private(temp, 0o600)
            replace_file(temp, os.path.join(folder, name))
            return _describe(folder, name, manifest)
        except OSError as e:
            raise BackupError(f'The backup could not be written to {folder}: {e}.') from e
        finally:
            for leftover in (temp, database_copy, metrics_copy):
                try:
                    os.unlink(leftover)
                except OSError:
                    pass


# ── Listing, removing ────────────────────────────────────────────────────────

def _read_manifest(path: str) -> Dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read(MANIFEST_MEMBER).decode('utf-8'))
    except FileNotFoundError:
        raise BackupError(f'There is no archive {path}.')
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile,
            NotImplementedError, RuntimeError) as e:
        raise BackupError(f'{os.path.basename(path)} is not a WebDAQ backup, or is damaged ({e}).') from e
    if not isinstance(manifest, dict) or not isinstance(manifest.get('files'), dict):
        raise BackupError(f'{os.path.basename(path)} is not a WebDAQ backup: its manifest is not one.')
    return manifest


def _names(folder: str) -> List[str]:
    """The archives in a folder, oldest first."""
    try:
        return sorted(name for name in os.listdir(folder) if _NAME.match(name))
    except OSError:
        return []


def _newest_manifest(folder: str) -> Optional[Dict[str, Any]]:
    names = _names(folder)
    if not names:
        return None
    try:
        return _read_manifest(os.path.join(folder, names[-1]))
    except BackupError:
        return None


def _describe(folder: str, name: str, manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    stamp, kind = _NAME.match(name).groups()
    path = os.path.join(folder, name)
    if manifest is None:
        try:
            manifest = _read_manifest(path)
        except BackupError:
            manifest = None
    included = manifest.get('included') if manifest else None
    return {
        'name': name,
        'kind': kind,
        'created': _stamp_time(stamp).isoformat(timespec='seconds'),
        'size': os.path.getsize(path) if os.path.exists(path) else 0,
        # None: the archive cannot be read. Listed all the same, so that it
        # is seen and not mistaken for a good one.
        'readable': manifest is not None,
        'includes_credentials': manifest.get('includes_credentials') if manifest else None,
        'includes_trends': bool(manifest.get('includes_trends')) if manifest else None,
        'webdaq_version': manifest.get('webdaq_version') if manifest else None,
        'included': included if isinstance(included, dict) else None,
        # How many of the logbook's attachments are kept next to the archive
        # (backups/attachments/) rather than in it: an automatic archive.
        'attachments_outside': len(_outside(manifest)) if manifest else 0,
    }


def list_backups(directory: str = '.') -> List[Dict[str, Any]]:
    """The archives of this experiment, newest first."""
    folder = backups_dir(directory)
    return [_describe(folder, name) for name in reversed(_names(folder))]


def path_of(name: Any, directory: str = '.') -> str:
    """The file of an archive named as in the list; refuses anything else."""
    if not isinstance(name, str) or not _NAME.match(name):
        raise BackupError('That is not the name of a backup.')
    path = os.path.join(backups_dir(directory), name)
    if not os.path.isfile(path):
        raise BackupNotFound(f'There is no backup called {name}.')
    return path


class BackupNotFound(BackupError):
    """Named properly, but not there (any more)."""


def delete(name: Any, directory: str = '.') -> None:
    """Remove a backup made by hand. The automatic ones are the safety net
    nobody thinks about: they go by age, not by a click."""
    path = path_of(name, directory)
    if _NAME.match(name).group(2) != 'manual':
        raise BackupError('Automatic backups are not removed by hand: the newest '
                          f'{KEEP_AUTOMATIC} are kept, and older ones go by themselves.')
    with _lock:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            raise BackupError(f'{name} could not be removed: {e}.') from e


def _prune(folder: str, pattern, keep: int) -> List[str]:
    """Remove all but the newest `keep` files whose names match."""
    try:
        names = sorted(name for name in os.listdir(folder) if pattern(name))
    except OSError:
        return []
    removed = []
    for name in names[:-keep] if keep > 0 else names:
        try:
            os.unlink(os.path.join(folder, name))
            removed.append(name)
        except OSError as e:
            logger.warning(f'The old backup {name} could not be removed: {e}')
    return removed


def _is_automatic(name: str) -> bool:
    match = _NAME.match(name)
    return bool(match) and match.group(2) == 'auto'


# ── Checking and restoring ───────────────────────────────────────────────────

def _checked_member(name: Any) -> List[str]:
    """
    The parts of a member name that may be written below the restore
    directory. An archive is a file from somewhere else by the time it is
    restored: a name such as ../../home/x/.ssh/authorized_keys must not be
    followed out of the directory ("zip slip").
    """
    if not isinstance(name, str) or not name or '\\' in name or '\x00' in name:
        raise BackupError(f'The archive names a file that cannot be restored safely: {name!r}.')
    parts = name.split('/')
    if (name.startswith('/') or any(part in ('', '.', '..') for part in parts)
            or any(':' in part for part in parts)):
        raise BackupError(f'The archive names a file outside the experiment: {name!r}.')
    inside = (name in (DATABASE_MEMBER, METRICS_MEMBER)
              or (parts[0] in ('conf', 'calib', 'logbook', 'analysis') and len(parts) >= 2)
              or (parts[0] == 'data' and len(parts) >= 3))
    if not inside:
        raise BackupError(f'The archive holds something that is not part of an experiment: {name!r}.')
    return parts


def missing_attachments(archive_path: str, manifest: Dict[str, Any]) -> List[str]:
    """
    The attachments an automatic archive lists that are not, or not intact,
    in the folder next to it (attachments/). Also checks that what the
    manifest says of them can be restored safely.
    """
    folder = os.path.dirname(os.path.abspath(archive_path))
    missing = []
    for name, entry in _outside(manifest).items():
        parts = _checked_member(name)
        if not name.startswith(_ATTACHMENT_PREFIX) or len(parts) < 3:
            raise BackupError(f'The manifest lists {name!r} as an attachment, which it is not.')
        expected = entry.get('sha256') if isinstance(entry, dict) else None
        if not isinstance(expected, str) or not _SHA256.match(expected):
            raise BackupError(f'The manifest has no checksum for {name}.')
        try:
            with open(_stored_attachment(folder, expected), 'rb') as stream:
                intact = _sha256_of(stream) == expected
        except OSError:
            intact = False
        if not intact:
            missing.append(name)
    return missing


def _missing_message(archive_path: str, missing: List[str], total: int) -> str:
    folder = os.path.join(os.path.dirname(os.path.abspath(archive_path)), ATTACHMENT_STORE)
    return (f'{len(missing)} of the {total} logbook attachments of this automatic backup are not in '
            f'{folder}, where automatic backups keep them (first: {missing[0]}). Copy that folder next '
            f'to the archive, or restore everything else with --without-attachments.')


def verify(archive_path: str, without_attachments: bool = False) -> Dict[str, Any]:
    """
    Check an archive against its manifest: every file listed is there, is
    what its SHA-256 says, and nothing is there that is not listed. For an
    automatic archive also the attachments it keeps next to itself, unless
    without_attachments. Returns the manifest.
    """
    manifest = _read_manifest(archive_path)
    version = manifest.get('format')
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise BackupError('The archive does not say which format it is.')
    if version > FORMAT:
        raise BackupError(f'This archive was made by a later WebDAQ (format {version}); '
                          f'this one reads up to format {FORMAT}. Restore it with that version.')
    listed = manifest['files']
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = [info.filename for info in archive.infolist() if not info.is_dir()]
            if len(members) != len(set(members)):
                raise BackupError('The archive holds the same file twice.')
            extra = sorted(set(members) - set(listed) - {MANIFEST_MEMBER})
            if extra:
                raise BackupError(f'The archive holds files its manifest does not list: {", ".join(extra[:5])}.')
            for name, entry in listed.items():
                _checked_member(name)
                expected = entry.get('sha256') if isinstance(entry, dict) else None
                if not isinstance(expected, str) or not _SHA256.match(expected):
                    raise BackupError(f'The manifest has no checksum for {name}.')
                if name not in members:
                    raise BackupError(f'{name} is listed in the manifest but missing from the archive.')
                with archive.open(name) as stream:
                    if _sha256_of(stream) != expected:
                        raise BackupError(f'{name} is not what the manifest says (checksum differs): '
                                          f'the archive is damaged or was changed.')
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError,
            EOFError) as e:
        # A member that does not decompress, a wrong CRC, an encrypted entry.
        raise BackupError(f'{os.path.basename(archive_path)} is damaged ({e}).') from e
    if set(_outside(manifest)) & set(listed):
        raise BackupError('The manifest lists an attachment both in the archive and next to it.')
    missing = missing_attachments(archive_path, manifest)
    if missing and not without_attachments:
        raise BackupError(_missing_message(archive_path, missing, len(_outside(manifest))))
    return manifest


def restore(archive_path: str, directory: str, without_attachments: bool = False) -> Dict[str, Any]:
    """
    Unpack an archive as a new experiment directory.

    Only into a directory that does not exist or is empty. Restoring over an
    experiment would replace its logbook and settings with older ones and
    leave the runs taken since without their records; to go back, restore
    next to it and move what is needed.

    The restored experiment is not running, whatever the server was doing
    when the archive was made.

    An automatic archive's attachments come from the folder next to it.
    without_attachments=True restores the rest when some of them are not
    there; the result says which ('attachments_missing').
    """
    if not isinstance(directory, str) or not directory.strip():
        raise BackupError('Say where to restore to: a directory that does not exist yet.')
    directory = os.path.abspath(os.path.expanduser(directory))
    if os.path.lexists(directory):
        if not os.path.isdir(directory):
            raise BackupError(f'{directory} exists and is not a directory.')
        try:
            occupied = bool(os.listdir(directory))
        except OSError as e:
            raise BackupError(f'{directory} cannot be read: {e}.') from e
        if occupied:
            raise BackupError(f'{directory} is not empty. A backup is restored only into a new or '
                              f'empty directory, so that nothing can be overwritten.')
        existed = True
    else:
        existed = False

    # Before anything is written: a damaged archive leaves nothing behind.
    manifest = verify(archive_path, without_attachments=without_attachments)
    missing = missing_attachments(archive_path, manifest) if _outside(manifest) else []
    store = os.path.dirname(os.path.abspath(archive_path))
    restored_attachments = 0

    try:
        os.makedirs(directory, exist_ok=True)
        with zipfile.ZipFile(archive_path) as archive:
            for name, entry in manifest['files'].items():
                target = os.path.join(directory, *_checked_member(name))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                digest = hashlib.sha256()
                with archive.open(name) as source, open(target, 'wb') as out:
                    for block in iter(lambda: source.read(1024 * 1024), b''):
                        digest.update(block)
                        out.write(block)
                # Again, on what was actually written.
                if digest.hexdigest() != entry['sha256']:
                    raise BackupError(f'{name} changed while it was being restored.')
        for name, entry in _outside(manifest).items():
            if name in missing:
                continue
            target = os.path.join(directory, *_checked_member(name))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            digest = hashlib.sha256()
            with open(_stored_attachment(store, entry['sha256']), 'rb') as source, open(target, 'wb') as out:
                for block in iter(lambda: source.read(1024 * 1024), b''):
                    digest.update(block)
                    out.write(block)
            if digest.hexdigest() != entry['sha256']:
                raise BackupError(f'{name} changed while it was being restored.')
            restored_attachments += 1
        for part in ('conf', 'calib', 'data'):
            os.makedirs(os.path.join(directory, part), exist_ok=True)
        _mark_not_running(os.path.join(directory, 'conf', 'settings.json'))
    except Exception as e:
        # Half an experiment is worse than none: it would look restored.
        if existed:
            for name in os.listdir(directory):
                path = os.path.join(directory, name)
                shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.unlink(path)
        else:
            shutil.rmtree(directory, ignore_errors=True)
        if isinstance(e, BackupError):
            raise
        if isinstance(e, (OSError, zipfile.BadZipFile, EOFError)):
            raise BackupError(f'The backup could not be restored to {directory}: {e}.') from e
        raise
    return {'directory': directory, 'manifest': manifest,
            'files': len(manifest['files']) + restored_attachments,
            'attachments_missing': missing}


def _mark_not_running(settings_path: str) -> None:
    """An archive made during a run says 'running'; the restored copy is not."""
    try:
        with open(settings_path, 'r', encoding='utf-8') as f:
            settings = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(settings, dict) or settings.get('running') is False:
        return
    settings['running'] = False
    temp = settings_path + '.tmp'
    with open(temp, 'w', encoding='utf-8') as f:
        json.dump(settings, f, indent=4)
    replace_file(temp, settings_path)


# ── The accounts ─────────────────────────────────────────────────────────────

def backup_accounts(keep: int = KEEP_AUTOMATIC) -> Optional[str]:
    """
    Copy the installation's accounts database next to it, in backups/.

    Returns the copy's path, or None where there was nothing to do: no
    accounts database in a file, or nothing changed since the last copy.
    The session key is not copied: losing it only logs everyone out.
    """
    source = database_path(instance.accounts_database_uri())
    if not source or not os.path.isfile(source):
        return None
    folder = accounts_backups_dir()
    with _lock:
        os.makedirs(folder, exist_ok=True)
        _private(folder, 0o700)
        fd, temp = tempfile.mkstemp(prefix='.accounts.', suffix='.tmp', dir=folder)
        os.close(fd)
        try:
            _private(temp, 0o600)
            _copy_database(source, temp)
            existing = sorted(name for name in os.listdir(folder) if _ACCOUNTS_NAME.match(name))
            if existing:
                with open(temp, 'rb') as new, open(os.path.join(folder, existing[-1]), 'rb') as last:
                    if _sha256_of(new) == _sha256_of(last):
                        return None
            target = os.path.join(folder, _free_name(folder, _ACCOUNTS_NAME, 'accounts-{}.db'))
            replace_file(temp, target)
            _prune(folder, lambda name: bool(_ACCOUNTS_NAME.match(name)), keep)
            return target
        finally:
            try:
                os.unlink(temp)
            except OSError:
                pass


_EXPERIMENTS_NAME = re.compile(r'^experiments-(\d{8}T\d{6}Z)\.json$')


def backup_experiment_list(keep: int = KEEP_AUTOMATIC) -> Optional[str]:
    """
    Copy the installation's list of experiments (experiments.json: which
    directories it knows, which are archived) next to the accounts' copies.
    The experiments themselves are directories with backups of their own; the
    list is what says where they all are. None where there is no list, or it
    has not changed since the last copy.
    """
    source = os.path.join(instance.instance_dir(), 'experiments.json')
    if not os.path.isfile(source):
        return None
    folder = accounts_backups_dir()
    with _lock:
        os.makedirs(folder, exist_ok=True)
        _private(folder, 0o700)
        with open(source, 'rb') as f:
            content = f.read()
        existing = sorted(name for name in os.listdir(folder) if _EXPERIMENTS_NAME.match(name))
        if existing:
            with open(os.path.join(folder, existing[-1]), 'rb') as last:
                if last.read() == content:
                    return None
        fd, temp = tempfile.mkstemp(prefix='.experiments.', suffix='.tmp', dir=folder)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(content)
            target = os.path.join(folder, _free_name(folder, _EXPERIMENTS_NAME, 'experiments-{}.json'))
            replace_file(temp, target)
            _prune(folder, lambda name: bool(_EXPERIMENTS_NAME.match(name)), keep)
            return target
        finally:
            try:
                os.unlink(temp)
            except OSError:
                pass


def backup_installation_settings(keep: int = KEEP_AUTOMATIC) -> List[str]:
    """
    Copy the installation's own settings (site.json: its name, modules, how
    times are shown; updates.json: how it is updated), its logo and its plug-in
    files (plugins/daq/*.py and plugins/current/*.py, as
    plugin-<kind>-<name>-<time>.py) next to the accounts' copies, each when it
    changed since its last copy.
    """
    home = instance.instance_dir()
    folder = accounts_backups_dir()
    made = []
    try:
        names = sorted(os.listdir(home))
    except OSError:
        return made
    sources = []
    for name in names:
        stem, extension = os.path.splitext(name)
        if name in ('site.json', 'updates.json') or stem == 'site-logo':
            sources.append((os.path.join(home, name), stem, extension))
    # The laboratory's own plug-ins (app/hardware/plugins.py): the experiments
    # of this installation cannot take data without the drivers they name.
    try:
        from ..hardware import plugins
        for kind in sorted(plugins.KINDS):
            for path in plugins.plugin_files(kind):
                stem = os.path.splitext(os.path.basename(path))[0]
                sources.append((path, f'plugin-{kind}-{stem}', '.py'))
    except Exception as e:
        logger.error(f'The plug-in files could not be listed for the backup: {e}')
    for source, stem, extension in sources:
        if not os.path.isfile(source) or not re.fullmatch(r'\.[a-z0-9]{1,5}', extension):
            continue
        pattern = re.compile(r'^' + re.escape(stem) + r'-(\d{8}T\d{6}Z)' + re.escape(extension) + r'$')
        with _lock:
            os.makedirs(folder, exist_ok=True)
            _private(folder, 0o700)
            with open(source, 'rb') as f:
                content = f.read()
            existing = sorted(n for n in os.listdir(folder) if pattern.match(n))
            if existing:
                with open(os.path.join(folder, existing[-1]), 'rb') as last:
                    if last.read() == content:
                        continue
            fd, temp = tempfile.mkstemp(prefix='.site.', suffix='.tmp', dir=folder)
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(content)
                target = os.path.join(folder, _free_name(folder, pattern, stem + '-{}' + extension))
                replace_file(temp, target)
                _prune(folder, lambda n, pattern=pattern: bool(pattern.match(n)), keep)
                made.append(target)
            finally:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
    return made


# ── On a schedule ────────────────────────────────────────────────────────────

# How the last automatic backup of this process went, for the System page
# (services/diagnostics.py): 'written', 'unchanged' (nothing new to archive),
# 'off' or 'failed'. None until the first one was tried.
_last_automatic: Optional[Dict[str, Any]] = None


def _note_automatic(result: str, error: Optional[str] = None) -> None:
    global _last_automatic
    _last_automatic = {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                       'result': result, 'error': error}


def last_automatic() -> Optional[Dict[str, Any]]:
    return dict(_last_automatic) if _last_automatic else None


def automatic(directory: str = '.', database: Optional[str] = None) -> Dict[str, Any]:
    """
    What the server does at start and once a day: an archive of the
    experiment unless nothing changed, the newest KEEP_AUTOMATIC kept, and a
    copy of the accounts. Never raises: a backup that cannot be made is said
    in the log and must not stop a measurement.
    """
    done: Dict[str, Any] = {'backup': None, 'removed': [], 'accounts': None, 'experiments': None}
    try:
        if not automatic_enabled(directory):
            logger.info('Backup: the automatic backups of this experiment are switched off')
            raise _SwitchedOff()
        made = create(directory, database=database, kind='auto', skip_unchanged=True)
        if made:
            done['backup'] = made['name']
            logger.info(f"Backup written: {os.path.join(backups_dir(directory), made['name'])}")
        else:
            logger.info('Backup: nothing changed since the last one')
        _note_automatic('written' if made else 'unchanged')
        with _lock:
            done['removed'] = _prune(backups_dir(directory), _is_automatic, KEEP_AUTOMATIC)
            # And the attachments only the removed archives still named.
            prune_attachment_store(backups_dir(directory))
    except _SwitchedOff:
        _note_automatic('off')
    except Exception as e:
        logger.error(f'The automatic backup of the experiment failed: {e}')
        _note_automatic('failed', str(e))
    try:
        done['accounts'] = backup_accounts()
    except Exception as e:
        logger.error(f'The accounts could not be backed up: {e}')
    try:
        done['experiments'] = backup_experiment_list()
    except Exception as e:
        logger.error(f'The list of experiments could not be backed up: {e}')
    try:
        done['installation'] = backup_installation_settings()
    except Exception as e:
        logger.error(f'The settings of the installation could not be backed up: {e}')
    return done


# ── Whether the daily backup is made ─────────────────────────────────────────
# On unless the experiment says otherwise (conf/backup.json, set from the
# setup guide or Settings → Backups). Off stops the archives of the
# experiment only: the accounts of the installation are still copied, and
# "Back up now" still works.

def _settings_path(directory: str = '.') -> str:
    return os.path.join(directory, 'conf', 'backup.json')


def automatic_enabled(directory: str = '.') -> bool:
    try:
        with open(_settings_path(directory), 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
        return not (isinstance(stored, dict) and stored.get('automatic') is False)
    except FileNotFoundError:
        return True
    except (OSError, ValueError) as e:
        logger.error(f'{_settings_path(directory)} could not be read ({e}); automatic backups stay on')
        return True


def set_automatic(value: Any, directory: str = '.') -> bool:
    if not isinstance(value, bool):
        raise BackupError('automatic is true or false.')
    path = _settings_path(directory)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.backup.', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump({'automatic': value}, f, indent=4)
            f.write('\n')
        replace_file(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return value


_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def _newest_automatic_age(directory: str) -> float:
    """Seconds since the newest automatic backup was written (inf for none)."""
    folder = backups_dir(directory)
    try:
        times = [os.path.getmtime(os.path.join(folder, n)) for n in os.listdir(folder) if _is_automatic(n)]
    except OSError:
        return float('inf')
    return time.time() - max(times) if times else float('inf')


def start_automatic(directory: str = '.', database: Optional[str] = None,
                    interval_s: float = AUTOMATIC_INTERVAL_S) -> threading.Thread:
    """
    Back up now and then once every interval, in the background.

    Called by main.py when the server starts serving — not by create_app, so
    tests and `flask` commands back nothing up. The first one is made in the
    thread too: the start does not wait for it.
    """
    global _thread
    if _thread is not None and _thread.is_alive():
        return _thread
    # The server never changes directory, but say where now, not in a day.
    directory = os.path.abspath(directory)
    _stop.clear()

    def loop():
        # A server restarted again and again (a crash loop, a power that comes
        # and goes) must not make a full backup each time: the start skips its
        # backup when an automatic one is less than an hour old.
        if _newest_automatic_age(directory) >= 3600:
            automatic(directory, database)
        while True:
            if _stop.wait(interval_s):
                return
            automatic(directory, database)

    _thread = threading.Thread(target=loop, name='backup', daemon=True)
    _thread.start()
    return _thread


def stop_automatic() -> None:
    _stop.set()
