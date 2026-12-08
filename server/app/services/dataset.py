"""
A dataset: a selection of runs made into something that can leave the laboratory.

A run directory describes one run. What is handed to a collaborator, kept on
an archive disk or deposited in a repository is several runs together, and it
has to say of itself what it is. A dataset is a directory (or a zip of it)
laid out like this:

    ro-crate-metadata.json   the dataset as an RO-Crate 1.1: the experiment,
                             its people and licence, every run as a nested
                             dataset, every file with its size and SHA-256
    README.md                the same for a person: what the experiment is, the
                             table of runs, the layout, how to read the files,
                             the licence, how to cite
    runs.csv, runs.json      the run table with every run parameter
    manifest-sha256.txt      the checksums once more, as `sha256sum -c` reads them
    verify.py                checks every file against the crate; needs only Python
    logbook/                 the logbook entries about these runs, and what
                             is attached to them
    runs/run<N>/             the run's files, its metadata.json and its own
                             ro-crate-metadata.json, and report.md

What goes in is chosen (CONTENTS): the raw data are most of the bytes and are
not always wanted. Files are copied in pieces and hashed as they go, so a
data file of any size never sits in memory and the checksum is of the bytes
that were written. The run's metadata.json and crate are written anew from
the database rather than copied: they then list exactly the files that are in
the dataset, with their checksums, and can carry a DOI the run directory does
not have yet (services/deposits.py).

This module plans and writes; the background job, the folder and the clean-up
are services/exports.py. `plan` and `build` need the application's database.
"""

import csv
import hashlib
import io
import json
import logging
import os
import re
import shutil
import time
import zipfile
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

from . import citation, experiment_info, ro_crate
from ..runs import files as runfiles, convert as run_convert
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

FORMAT = 'webdaq-dataset'
FORMAT_VERSION = 1

CRATE = 'ro-crate-metadata.json'
README = 'README.md'
RUN_TABLE_CSV = 'runs.csv'
RUN_TABLE_JSON = 'runs.json'
MANIFEST = 'manifest-sha256.txt'
VERIFY_SCRIPT = 'verify.py'
RUNS_DIR = 'runs'
LOGBOOK_DIR = 'logbook'
REPORT = 'report.md'


def _markdown_report(number: int, text: str) -> str:
    """The run report as Markdown: its underlined title becomes the heading."""
    lines = text.strip().splitlines()
    if len(lines) > 1 and lines[1] and set(lines[1]) == {'='}:
        title, lines = lines[0], lines[2:]
    else:
        title = f'Run {number}'
    return f'# {title}\n\n' + '\n'.join(lines).strip() + '\n'

# RO-Crate 1.1's vocabulary has no term for a checksum; this is the one the
# Workflow Run crates use, declared in the document's own context so that the
# file is valid JSON-LD without anything being fetched.
SHA256_TERM = 'https://w3id.org/ro/terms/workflow-run#sha256'
CONTEXT = [ro_crate.CONTEXT, {'sha256': SHA256_TERM}]

# Read and written a piece at a time.
CHUNK = 1024 * 1024

# What can be chosen, in the order the dialog shows it.
CONTENTS: List[Dict[str, Any]] = [
    {'key': 'raw', 'label': 'Raw data files', 'default': True,
     'description': 'The data as the acquisition wrote them (.caendat, .h5, .wdlm, .wdqc). Most of the size.'},
    {'key': 'converted', 'label': 'Converted files', 'default': False,
     'description': 'The ROOT file of each run that has been converted.'},
    {'key': 'metadata', 'label': 'Run records', 'default': True,
     'description': 'metadata.json and ro-crate-metadata.json of each run: times, parameters, '
                    'notes, boards, software.'},
    {'key': 'calibration', 'label': 'Calibration', 'default': True,
     'description': 'The energy calibration of each board, and every change made during the run.'},
    {'key': 'configuration', 'label': 'Board configuration', 'default': True,
     'description': 'The registers each board ran with, the histogram and coincidence settings, '
                    'the regions of interest.'},
    {'key': 'monitoring', 'label': 'Beam current and statistics', 'default': True,
     'description': 'current.txt, stats.csv and roi_history.csv: the beam, the monitored quantities '
                    'and the ROI counts during the run.'},
    {'key': 'logbook', 'label': 'Logbook entries', 'default': True,
     'description': 'What was written in the logbook about these runs, with the attachments.'},
    {'key': 'report', 'label': 'Run report', 'default': True,
     'description': 'A summary of each run to read: conditions, charge, regions of interest.'},
]
CONTENT_KEYS = tuple(item['key'] for item in CONTENTS)
DEFAULT_CONTENTS = tuple(item['key'] for item in CONTENTS if item['default'])

# Already dense, and the bulk of the bytes: stored as they are unless asked
# otherwise, so that an export does not take the processor from a run.
_STORED_SUFFIXES = ('.caendat', '.h5', '.wdlm', '.wdqc', '.root', '.zip', '.gz', '.png', '.jpg', '.jpeg', '.pdf')

MAX_RUNS = 100000

_SLUG = re.compile(r'[^a-z0-9]+')


class DatasetError(ValueError):
    """A refusal with a message meant for the person at the screen."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class Cancelled(Exception):
    """The person asked for the export to stop."""


def slug(text: Any, limit: int = 48) -> str:
    return (_SLUG.sub('-', str(text or '').lower()).strip('-')[:limit].strip('-')) or 'dataset'


# ── What a file of a run is ──────────────────────────────────────────────────

_MONITOR_LOG = re.compile(r'^current_[A-Za-z0-9_.-]+\.txt$')


def classify(name: str) -> Optional[str]:
    """
    Which choice a file of a run directory belongs to; None for what is never
    copied: the two record files (written anew), temporary and hidden files,
    and anything the acquisition did not write.
    """
    lower = name.lower()
    if name.startswith('.') or lower.endswith(('.tmp', '.part')):
        return None
    if name in (runfiles.METADATA_FILE, runfiles.CRATE_FILE):
        return None
    if runfiles.is_raw_data(name):
        return 'raw'
    if lower.endswith('.root'):
        return 'converted'
    if lower.endswith('.cal') or name == 'calib_history.jsonl':
        return 'calibration'
    if (name in (runfiles.CURRENT_FILE, runfiles.STATS_FILE, runfiles.ROI_HISTORY_FILE)
            or name.startswith('stats.csv.part') or _MONITOR_LOG.match(name)):
        # current_<label>.txt: the log of another current monitor, written by
        # the acquisition like current.txt.
        return 'monitoring'
    if lower.endswith(('.json', '.jsonl')):
        return 'configuration'
    return None


_ROLES = {'raw': 'raw-data', 'converted': 'root', 'configuration': 'board-configuration'}


def _role(name: str, category: str) -> str:
    if category == 'monitoring':
        return 'beam-current' if (name == runfiles.CURRENT_FILE or _MONITOR_LOG.match(name)) else 'statistics'
    return _ROLES.get(category, 'other')


# ── Which runs ───────────────────────────────────────────────────────────────

def _moment(value: Any, what: str, end_of_day: bool = False) -> Optional[datetime]:
    """A day (2026-03-14) or a time (2026-03-14T08:00), on the acquisition computer's clock."""
    if value in (None, ''):
        return None
    if not isinstance(value, str):
        raise DatasetError(f'{what} is a date, like 2026-03-14.')
    text = value.strip()
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            day = datetime.strptime(text, '%Y-%m-%d')
            return day + timedelta(days=1) - timedelta(microseconds=1) if end_of_day else day
        moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        raise DatasetError(f'{what} is a date, like 2026-03-14.')
    if moment.tzinfo is not None:
        # Run times are kept as the local clock showed them.
        moment = moment.astimezone().replace(tzinfo=None)
    return moment


def _words(value: Any, what: str) -> List[str]:
    if value in (None, ''):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value) or len(value) > 100:
        raise DatasetError(f'{what} is a list of names.')
    return [item.strip() for item in value if item.strip()]


def clean_selection(raw: Any) -> Dict[str, Any]:
    """
    Which runs, as it is kept with the export:

        {"runs": [41, 42]}                      these
        {"filter": {"from": …, "to": …,         the runs started in the range,
                    "run_types": […],           of these types,
                    "flags": […]}}              with these quality flags
        {"all": true}                           every run

    A filter with nothing in it is every run too, and is refused as a way of
    saying so: "all" has to be meant.
    """
    if not isinstance(raw, dict):
        raise DatasetError('Say which runs: {"runs": [numbers]}, {"filter": {...}} or {"all": true}.')
    if raw.get('runs') is not None:
        runs = raw['runs']
        if (not isinstance(runs, list) or not runs or len(runs) > MAX_RUNS
                or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in runs)):
            raise DatasetError('runs is a list of run numbers, and not an empty one.')
        return {'runs': sorted(set(runs))}
    if raw.get('filter') is not None:
        given = raw['filter']
        if not isinstance(given, dict):
            raise DatasetError('filter is an object: from, to, run_types, flags.')
        since = _moment(given.get('from'), 'from')
        until = _moment(given.get('to'), 'to', end_of_day=True)
        if since and until and since > until:
            raise DatasetError('The range ends before it starts.')
        chosen = {
            'from': since.isoformat() if since else None,
            'to': until.isoformat() if until else None,
            'run_types': _words(given.get('run_types'), 'run_types'),
            'flags': _words(given.get('flags'), 'flags'),
        }
        if not any(chosen.values()):
            raise DatasetError('The filter is empty. Give a range, a run type or a flag, or ask for all runs.')
        return {'filter': chosen}
    if raw.get('all') is True:
        return {'all': True}
    raise DatasetError('Say which runs: {"runs": [numbers]}, {"filter": {...}} or {"all": true}.')


def select_runs(selection: Dict[str, Any]) -> List[Any]:
    """The run records of a cleaned selection, by run number."""
    from ..models.run_metadata import RunMetadata
    query = RunMetadata.query
    if 'runs' in selection:
        wanted = selection['runs']
        found = []
        # In pieces: SQLite takes a limited number of values in one question.
        for start in range(0, len(wanted), 500):
            found += query.filter(RunMetadata.run_number.in_(wanted[start:start + 500])).all()
        missing = sorted(set(wanted) - {run.run_number for run in found})
        if missing:
            shown = ', '.join(str(n) for n in missing[:10]) + ('…' if len(missing) > 10 else '')
            raise DatasetError(f"There is no run {shown}." if len(missing) == 1
                               else f'These runs do not exist: {shown}.', 404)
        return sorted(found, key=lambda run: run.run_number)
    if 'filter' in selection:
        chosen = selection['filter']
        if chosen.get('from'):
            query = query.filter(RunMetadata.start_time >= datetime.fromisoformat(chosen['from']))
        if chosen.get('to'):
            query = query.filter(RunMetadata.start_time <= datetime.fromisoformat(chosen['to']))
        if chosen.get('run_types'):
            query = query.filter(RunMetadata.run_type.in_(chosen['run_types']))
        if chosen.get('flags'):
            flags = chosen['flags']
            condition = RunMetadata.flag.in_(flags)
            if 'unknown' in flags:
                # A run nobody flagged has no flag at all in older records.
                condition = condition | RunMetadata.flag.is_(None)
            query = query.filter(condition)
    return query.order_by(RunMetadata.run_number.asc()).all()


def describe_selection(selection: Dict[str, Any], count: int) -> str:
    """The selection in words, for the list of exports and the README."""
    plural = 'run' if count == 1 else 'runs'
    if 'runs' in selection:
        numbers = selection['runs']
        if len(numbers) <= 6:
            return f"{plural} {', '.join(str(n) for n in numbers)}"
        return f'{count} chosen runs ({numbers[0]} to {numbers[-1]})'
    if 'filter' in selection:
        chosen = selection['filter']
        parts = []
        if chosen.get('from') or chosen.get('to'):
            parts.append(f"started {chosen.get('from', '')[:10] if chosen.get('from') else 'the beginning'}"
                         f" to {chosen.get('to', '')[:10] if chosen.get('to') else 'now'}")
        if chosen.get('run_types'):
            parts.append('type ' + ', '.join(chosen['run_types']))
        if chosen.get('flags'):
            parts.append('flag ' + ', '.join(chosen['flags']))
        return f"{count} {plural}: " + '; '.join(parts)
    return f'all {count} {plural}'


def running_run() -> Optional[int]:
    """The run being taken now, whose files are still being written; None when idle."""
    try:
        from ..boards.manager import _manager as manager      # never made here
        if manager is not None:
            return int(manager.get_run_number()) if manager.is_running() else None
    except Exception:
        pass
    from ..utils import conf_files
    # Read only: the DAQ manager repairs this file at its own start.
    settings = conf_files.peek(os.path.join('conf', 'settings.json'), {},
                               validate=lambda d: None if isinstance(d, dict) else 'not an object')
    try:
        return int(settings['run']) if settings.get('running') else None
    except (ValueError, KeyError, TypeError):
        return None


def clean_contents(raw: Any) -> List[str]:
    if raw is None:
        return list(DEFAULT_CONTENTS)
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise DatasetError('contents is a list of: ' + ', '.join(CONTENT_KEYS) + '.')
    unknown = sorted(set(raw) - set(CONTENT_KEYS))
    if unknown:
        raise DatasetError(f"{', '.join(unknown)}: not something a dataset can hold. "
                           f"Choose from {', '.join(CONTENT_KEYS)}.")
    if not raw:
        raise DatasetError('Choose at least one thing to put in the dataset.')
    return [key for key in CONTENT_KEYS if key in raw]


# ── The plan ─────────────────────────────────────────────────────────────────
# What would be written, and how large, without writing anything: what the
# dialog shows before the export starts, and what the export then follows.

# What the written files of a run come to, roughly, before they exist.
_RECORD_ESTIMATE = 12 * 1024
_REPORT_ESTIMATE = 3 * 1024


def _converting(run_number: int) -> bool:
    try:
        return run_convert.get_conversion_manager().converting(run_number)
    except Exception:
        return False


def plan(selection: Dict[str, Any], contents: List[str]) -> Dict[str, Any]:
    from .. import logbook
    runs = select_runs(selection)
    if not runs:
        raise DatasetError('No run matches. Nothing to export.', 404)
    busy = running_run()
    by_content = {key: {'files': 0, 'bytes': 0} for key in CONTENT_KEYS}
    planned_runs = []
    left_out = 0
    skipped: List[Dict[str, Any]] = []
    for run in runs:
        number = run.run_number
        if busy is not None and number == busy:
            # Its files are still growing: a copy would be of half a run.
            skipped.append({'run_number': number, 'reason': 'still being taken'})
            continue
        directory = runfiles.run_dir(number)
        files = []
        try:
            names = sorted(os.listdir(directory)) if os.path.isdir(directory) else []
        except OSError:
            names = []
        # A ROOT file being written now is left out: copied half-written, it
        # would pass its own checksum and be wrong.
        converting = _converting(number)
        if converting and 'converted' in contents:
            skipped.append({'run_number': number, 'reason': 'ROOT file being converted, left out'})
        for name in names:
            path = os.path.join(directory, name)
            if not os.path.isfile(path) or os.path.islink(path):
                continue
            category = classify(name)
            if category == 'converted' and converting:
                continue
            if category is None:
                if (name not in (runfiles.METADATA_FILE, runfiles.CRATE_FILE) and not name.startswith('.')
                        and not name.lower().endswith(('.tmp', '.part'))):
                    left_out += 1
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            by_content[category]['files'] += 1
            by_content[category]['bytes'] += size
            if category in contents:
                files.append({'name': name, 'path': path, 'bytes': size, 'category': category})
        by_content['metadata']['files'] += 2
        by_content['metadata']['bytes'] += _RECORD_ESTIMATE
        by_content['report']['files'] += 1
        by_content['report']['bytes'] += _REPORT_ESTIMATE
        planned_runs.append({'run_number': number, 'files': files,
                             'bytes': sum(item['bytes'] for item in files),
                             'has_directory': os.path.isdir(directory)})
    if not planned_runs:
        raise DatasetError(f'Run {busy} is still being taken. Stop it first, or choose other runs.', 409)

    numbers = [item['run_number'] for item in planned_runs]
    attachments = []
    entries = 0
    try:
        for entry in _log_entries(numbers):
            entries += 1
            for attachment in entry.get('attachments') or []:
                path = os.path.join(logbook.attachment_dir(entry['id']), logbook.safe_name(attachment['name']))
                if os.path.isfile(path):
                    attachments.append({'entry': entry['id'], 'name': logbook.safe_name(attachment['name']),
                                        'path': path, 'bytes': os.path.getsize(path)})
    except Exception:
        logger.exception('The logbook entries of the chosen runs could not be read')
    by_content['logbook']['files'] = len(attachments) + (2 if entries else 0)
    by_content['logbook']['bytes'] = sum(item['bytes'] for item in attachments) + entries * 600

    total = sum(by_content[key]['bytes'] for key in contents)
    n_files = sum(by_content[key]['files'] for key in contents)
    return {
        'selection': selection,
        'contents': contents,
        'runs': planned_runs,
        'run_numbers': numbers,
        'skipped': skipped,
        'attachments': attachments if 'logbook' in contents else [],
        'log_entries': entries,
        'by_content': by_content,
        # Files of run directories that are no kind of file a dataset holds.
        'left_out': left_out,
        'total_bytes': total,
        'total_files': n_files + 6,
        'description': describe_selection(selection, len(numbers)),
    }


def _log_entries(numbers: List[int], revisions: bool = True) -> List[Dict[str, Any]]:
    """The logbook entries about these runs, oldest first, as the logbook's own export gives them.
    `revisions=False` (a deposit, made public): without the text an entry had
    before an edit — what was edited out stays out."""
    from .. import logbook
    from . import logbook_types
    from ..models.log_entry import LogEntry
    types = logbook_types.load_types()
    found = []
    for start in range(0, len(numbers), 500):
        found += LogEntry.query.filter(LogEntry.run_number.in_(numbers[start:start + 500])).all()
    found.sort(key=lambda entry: (entry.created_at, entry.id))
    return [logbook.serialise(entry, types, revisions=revisions) for entry in found]


# ── Where it is written ──────────────────────────────────────────────────────

class _Hashed:
    """What was written through it: how many bytes, and their SHA-256."""

    def __init__(self, target):
        self._target = target
        self._digest = hashlib.sha256()
        self.size = 0

    def write(self, block: bytes) -> None:
        self._target.write(block)
        self._digest.update(block)
        self.size += len(block)

    @property
    def sha256(self) -> str:
        return self._digest.hexdigest()


class DirectorySink:
    """The dataset as a directory. Written beside its final name and moved there when whole."""

    kind = 'directory'

    def __init__(self, folder: str, name: str):
        self.folder, self.name = folder, name
        self.final = os.path.join(folder, name)
        self.root = self.final + '.part'
        if os.path.lexists(self.final) or os.path.lexists(self.root):
            raise DatasetError(f'{self.final} exists already.', 409)
        os.makedirs(self.root)

    def open(self, member: str, compress: bool = True, mtime: Optional[float] = None):
        path = os.path.join(self.root, *member.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return open(path, 'wb')

    def finish(self) -> List[str]:
        replace_file(self.root, self.final)
        return [self.final]

    def abort(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def _zip_info(member: str, compress: bool, mtime: Optional[float]) -> zipfile.ZipInfo:
    moment = time.localtime(mtime if mtime is not None else time.time())[:6]
    # The zip format begins in 1980.
    info = zipfile.ZipInfo(member, date_time=max(moment, (1980, 1, 1, 0, 0, 0)))
    info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    info.external_attr = 0o644 << 16
    return info


class ZipSink:
    """
    The dataset as one zip, everything under a folder of the dataset's name.
    Zip64 throughout: a data file, or the archive, may be larger than 4 GB.
    """

    kind = 'zip'

    def __init__(self, folder: str, name: str):
        self.name = name
        self.final = os.path.join(folder, f'{name}.zip')
        self.temp = self.final + '.part'
        if os.path.lexists(self.final):
            raise DatasetError(f'{self.final} exists already.', 409)
        self._archive = zipfile.ZipFile(self.temp, 'w', zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=6)

    def open(self, member: str, compress: bool = True, mtime: Optional[float] = None):
        return self._archive.open(_zip_info(f'{self.name}/{member}', compress, mtime), 'w', force_zip64=True)

    def finish(self) -> List[str]:
        self._archive.close()
        replace_file(self.temp, self.final)
        return [self.final]

    def abort(self) -> None:
        try:
            self._archive.close()
        except Exception:
            pass
        _remove(self.temp)


class SplitZipSink:
    """
    One zip per run, and one for everything that describes them — what a
    repository is sent, so that an upload interrupted at run 40 of 60 goes on
    from there. Every part holds the same top folder: unpacked into one
    place they are the dataset again.
    """

    kind = 'split'
    DESCRIPTION = 'description'

    def __init__(self, folder: str, name: str):
        self.folder, self.name = folder, name
        self._archives: Dict[str, zipfile.ZipFile] = {}
        self._order: List[str] = []

    def part_of(self, member: str) -> str:
        pieces = member.split('/')
        if pieces[0] == RUNS_DIR and len(pieces) > 2:
            return pieces[1]
        return self.DESCRIPTION

    def _path(self, part: str) -> str:
        return os.path.join(self.folder, f'{self.name}-{part}.zip')

    def open(self, member: str, compress: bool = True, mtime: Optional[float] = None):
        part = self.part_of(member)
        archive = self._archives.get(part)
        if archive is None:
            path = self._path(part)
            if os.path.lexists(path):
                raise DatasetError(f'{path} exists already.', 409)
            archive = zipfile.ZipFile(path + '.part', 'w', zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=6)
            self._archives[part] = archive
            self._order.append(part)
        return archive.open(_zip_info(f'{self.name}/{member}', compress, mtime), 'w', force_zip64=True)

    def finish(self) -> List[str]:
        paths = []
        # The description first: it is what a reader opens first.
        for part in sorted(self._order, key=lambda p: (p != self.DESCRIPTION, self._order.index(p))):
            self._archives[part].close()
            replace_file(self._path(part) + '.part', self._path(part))
            paths.append(self._path(part))
        return paths

    def abort(self) -> None:
        for part, archive in self._archives.items():
            try:
                archive.close()
            except Exception:
                pass
            _remove(self._path(part) + '.part')
            _remove(self._path(part))


SINKS = {'zip': ZipSink, 'split': SplitZipSink, 'directory': DirectorySink}


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


# ── Reading a dataset back ───────────────────────────────────────────────────
# One way of reading for a directory and for zips, used by the checks
# (services/crate_check.py) and by what uploads single files of it.

class DirectoryTree:
    def __init__(self, root: str):
        self.root = root

    def _path(self, member: str) -> str:
        return os.path.join(self.root, *member.split('/'))

    def names(self) -> List[str]:
        found = []
        for folder, folders, files in os.walk(self.root):
            folders.sort()
            for name in sorted(files):
                found.append(os.path.relpath(os.path.join(folder, name), self.root).replace(os.sep, '/'))
        return found

    def exists(self, member: str) -> bool:
        return os.path.isfile(self._path(member))

    def is_dir(self, member: str) -> bool:
        return os.path.isdir(self._path(member.rstrip('/')))

    def size(self, member: str) -> int:
        return os.path.getsize(self._path(member))

    def open(self, member: str):
        return open(self._path(member), 'rb')

    def close(self) -> None:
        pass


class ZipTree:
    """One zip or the parts of a split dataset, read as the one directory they unpack to."""

    def __init__(self, paths: Iterable[str]):
        self._archives = [zipfile.ZipFile(path) for path in paths]
        self._members: Dict[str, Tuple[zipfile.ZipFile, zipfile.ZipInfo]] = {}
        for archive in self._archives:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                # Without the top folder, which is the dataset's name.
                _, _, inside = info.filename.partition('/')
                self._members[inside] = (archive, info)

    def names(self) -> List[str]:
        return sorted(self._members)

    def exists(self, member: str) -> bool:
        return member in self._members

    def is_dir(self, member: str) -> bool:
        prefix = member.rstrip('/') + '/'
        return any(name.startswith(prefix) for name in self._members)

    def size(self, member: str) -> int:
        return self._members[member][1].file_size

    def open(self, member: str):
        archive, info = self._members[member]
        return archive.open(info)

    def close(self) -> None:
        for archive in self._archives:
            archive.close()


def open_tree(paths: List[str]):
    """The dataset behind an export's outputs: a directory, or its zip(s)."""
    if len(paths) == 1 and os.path.isdir(paths[0]):
        return DirectoryTree(paths[0])
    return ZipTree(paths)


# ── The run table ────────────────────────────────────────────────────────────

FIXED_COLUMNS: List[Dict[str, str]] = [
    {'key': 'run_number', 'label': 'Run', 'description': 'The run number in this experiment'},
    {'key': 'identifier', 'label': 'Identifier', 'description': 'The permanent identifier of the run'},
    {'key': 'doi', 'label': 'DOI', 'description': 'The DOI of the deposited dataset the run is part of, if any'},
    {'key': 'start_time', 'label': 'Start', 'unit': 'ISO 8601, local time of the acquisition computer'},
    {'key': 'stop_time', 'label': 'Stop', 'unit': 'ISO 8601, local time of the acquisition computer'},
    {'key': 'duration_s', 'label': 'Duration', 'unit': 's'},
    {'key': 'run_type', 'label': 'Run type'},
    {'key': 'name', 'label': 'Run name'},
    {'key': 'accumulated_charge_uC', 'label': 'Accumulated charge', 'unit': 'uC',
     'description': 'Beam charge collected on target during the run'},
    {'key': 'flag', 'label': 'Quality flag', 'description': 'good, bad or unknown'},
    {'key': 'simulated', 'label': 'Simulated',
     'description': 'true for a run of demo or test mode: no hardware was read'},
    {'key': 'started_by', 'label': 'Started by'},
    {'key': 'stopped_by', 'label': 'Stopped by'},
    {'key': 'synchronisation', 'label': 'Board synchronisation'},
]
TRAILING_COLUMNS: List[Dict[str, str]] = [
    {'key': 'notes', 'label': 'Notes'},
]


def table_row(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """One run of the table, from its metadata.json content. Parameters under 'parameters'."""
    return {
        'run_number': snapshot.get('Run Number'),
        'identifier': snapshot.get('Identifier'),
        'doi': snapshot.get('DOI'),
        'start_time': snapshot.get('Start Time'),
        'stop_time': snapshot.get('Stop Time'),
        'duration_s': snapshot.get('Duration (s)'),
        'run_type': snapshot.get('Run Type'),
        'name': snapshot.get('Target Name'),
        'accumulated_charge_uC': snapshot.get('Accumulated Charge'),
        'flag': snapshot.get('Flag') or 'unknown',
        'simulated': bool(snapshot.get('Simulated')),
        'started_by': snapshot.get('User'),
        'stopped_by': snapshot.get('Stopped By'),
        'synchronisation': (snapshot.get('Acquisition') or {}).get('Synchronisation'),
        'notes': snapshot.get('Notes'),
        'parameters': {p['Key']: p for p in snapshot.get('Parameters') or [] if p.get('Key')},
    }


def parameter_columns(rows: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Every parameter any of the runs recorded, each with the definition it was first entered under."""
    columns: Dict[str, Dict[str, str]] = {}
    taken = {column['key'] for column in FIXED_COLUMNS + TRAILING_COLUMNS}
    for row in rows:
        for key, parameter in row['parameters'].items():
            if key in columns:
                continue
            column = {'key': key if key not in taken else f'parameter_{key}', 'parameter': key,
                      'label': parameter.get('Label') or key}
            for source, name in (('Unit', 'unit'), ('Description', 'description'), ('Term', 'term')):
                if parameter.get(source):
                    column[name] = parameter[source]
            columns[key] = column
    return list(columns.values())


def run_table(rows: List[Dict[str, Any]], extra: Optional[List[Dict[str, str]]] = None
              ) -> Tuple[List[Dict[str, str]], List[List[Any]]]:
    """(columns, lines): the table with one column per parameter, between the fixed ones and the notes."""
    parameters = parameter_columns(rows)
    columns = FIXED_COLUMNS + parameters + TRAILING_COLUMNS + (extra or [])
    lines = []
    for row in rows:
        line = []
        for column in columns:
            if 'parameter' in column:
                value = (row['parameters'].get(column['parameter']) or {}).get('Value')
            else:
                value = row.get(column['key'])
            line.append(value)
        lines.append(line)
    return columns, lines


def _cell(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    text = str(value)
    # A spreadsheet runs a cell that starts like a formula. Notes are free
    # text: one that does is kept as text by the apostrophe in front.
    if isinstance(value, str) and text[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + text
    return text


def table_csv(columns: List[Dict[str, str]], lines: List[List[Any]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow([column['key'] for column in columns])
    for line in lines:
        writer.writerow([_cell(value) for value in line])
    return out.getvalue()


def table_json(columns: List[Dict[str, str]], rows: List[Dict[str, Any]],
               experiment: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'format': 'webdaq-run-table', 'version': 1,
        'experiment': experiment,
        'columns': [{k: v for k, v in column.items() if k != 'parameter'} for column in columns],
        'runs': [{**{k: v for k, v in row.items() if k != 'parameters'},
                  'parameters': list(row['parameters'].values())} for row in rows],
    }


def snapshots(runs: List[Any]) -> List[Dict[str, Any]]:
    """The metadata.json content of each run, from the database (and what its directory holds)."""
    from .run_metadata_snapshot import build_run_metadata_snapshot
    experiment_info.ensure_run_identifiers(runs)
    return [build_run_metadata_snapshot(run) for run in runs]


# ── Describing the dataset ───────────────────────────────────────────────────

def describe(meta: Optional[Dict[str, Any]], experiment: Dict[str, Any], count: int,
             selection_text: str) -> Dict[str, Any]:
    """
    What the dataset says of itself: what was entered for it (a deposit's
    form), and the experiment's description for everything that was not.
    """
    meta = dict(meta or {})
    title = meta.get('title') or experiment.get('Title')
    if not title:
        title = f'Data of {count} run' + ('' if count == 1 else 's')
    return {
        'identifier': meta.get('identifier') or experiment_info.urn(experiment_info.mint()),
        'title': title,
        'description': meta.get('description') or experiment.get('Description') or '',
        'creators': meta.get('creators') or experiment.get('Creators') or [],
        'license': meta.get('license') if meta.get('license') is not None else (experiment.get('License') or ''),
        'keywords': meta.get('keywords') or experiment.get('Keywords') or [],
        'funding': experiment.get('Funding') or [],
        'facility': experiment.get('Facility') or '',
        'doi': meta.get('doi') or '',
        'version': meta.get('version') or '',
        'publisher': meta.get('publisher') or '',
        'publication_date': meta.get('publication_date') or datetime.now().date().isoformat(),
        'selection': selection_text,
    }


def dataset_citation(about: Dict[str, Any]) -> str:
    return citation.text(about['title'], about['creators'], citation.year_of(about['publication_date']),
                         publisher=about['publisher'] or about['facility'] or None,
                         doi=about['doi'] or None, identifier=about['identifier'],
                         version=about['version'] or None)


def _license_text(value: str) -> str:
    details = experiment_info.license_details(value)
    if details:
        named = f"{details['name']} ({details['id']})" if details['id'] else details['name']
        return f"{named}: <{details['url']}>"
    return value or ro_crate.NO_LICENSE


def _human_bytes(count: int) -> str:
    value = float(count)
    for unit in ('B', 'kB', 'MB', 'GB', 'TB'):
        if value < 1024 or unit == 'TB':
            return f'{int(value)} {unit}' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024
    return f'{count} B'


def _md(value: Any) -> str:
    """A table cell: one line, with the bar that would end the cell written as text."""
    if value is None or value == '':
        return ''
    if isinstance(value, float):
        value = f'{value:.6g}'
    return ' '.join(str(value).split()).replace('|', '\\|')


_HOW_TO_READ = (
    ('raw', '.caendat',
     '`run_<N>_<part>.caendat` — the raw list-mode data of the CAEN digitizers: a small header '
     'naming the boards (sampling period, time-tag period, DPP firmware, channel count), followed '
     'by the event aggregates exactly as the boards produced them, all boards in one stream. '
     'There is no trailer, so a file cut short is readable up to where it stops. WebDAQ converts '
     'these files to ROOT with the RUReader program; the format is described in WebDAQ\'s '
     'documentation under "Run data and conversion".'),
    ('raw', '.h5',
     '`*.h5` — the data of Struck SIS3316 boards, in HDF5: open with h5py, HDFView or any HDF5 library.'),
    ('raw', '.wdlm',
     '`run_<N>_<board>_<id>.wdlm` — list-mode events of a board read through a WebDAQ driver '
     '(also the simulated board of demo mode): the text line `WDLM1`, one line of JSON describing '
     'the records, then 16-byte little-endian records until the end of the file — uint64 time '
     'stamp in ns, uint16 channel, uint16 flags (bit 0 pile-up, bit 1 saturated), uint32 energy '
     'in ADC channels. With numpy: skip the two lines, then `numpy.fromfile(f, dtype=[("timestamp", '
     '"<u8"), ("channel", "<u2"), ("flags", "<u2"), ("energy", "<u4")])`.'),
    ('raw', '.wdqc',
     '`run_<N>_coinc.wdqc` — the hits that made the run\'s coincidences, grouped into events (the '
     'Coincidences page, gates with "Write to file"): the text line `WDQC1`, one line of JSON naming '
     'the boards, the gates, the time offsets and the calibrations, then 32-byte little-endian '
     'records, one per hit — uint64 event, int64 time stamp in ps, float32 energy in keV (NaN '
     'without a calibration), uint16 energy in ADC channels, uint16 PSD short charge, uint16 gate '
     'bits, uint8 board index, uint8 channel, uint8 flags, 3 bytes of zero. The hits of one event '
     'are consecutive and share its number. A run saved with "coincidences only" has no other '
     'event file.'),
    ('converted', '.root',
     '`run<N>.root` — the run converted to ROOT (open with ROOT or uproot). Besides the events it '
     'holds the run record, the configuration files, the beam current and the monitored quantities.'),
    ('monitoring', 'current.txt',
     '`current.txt` — the beam current: a line with the start time, a line naming the columns, then '
     'one row per sample: time in seconds since the start of the log, and the current of each '
     'channel in microampere, separated by tabs.'),
    ('monitoring', 'stats.csv',
     '`stats.csv` — the monitored quantities sampled during the run. The lines starting with `#` '
     'name each column, its unit and where it was read from; then one row per sample.'),
    ('monitoring', 'roi_history.csv',
     '`roi_history.csv` — the counts in each region of interest during the run, every 10 s: time in '
     'seconds since the start, the beam charge accumulated so far in microcoulomb (empty without a '
     'current module), then one column per region. The lines starting with `#` describe each column: '
     'its histogram and region, the window, and the times it was recorded.'),
    ('configuration', '.json',
     '`<board>_<id>.json` — every register a digitizer ran with. `histograms.json`, '
     '`coincidences.json` and `roi.json` are the histogram ranges, the coincidence gates and the '
     'regions of interest (with their counts) in force; the `*_history.jsonl` files have one line '
     'for each change made during the run.'),
    ('calibration', '.cal',
     '`<board>_<id>.cal` — the energy calibration of a board, one line per channel: offset and '
     'slope (energy = offset + slope × channel). `calib_history.jsonl` lists each change made '
     'during the run.'),
)


def readme(about: Dict[str, Any], rows: List[Dict[str, Any]], run_files: Dict[int, List[Dict[str, Any]]],
           contents: List[str], has_logbook: bool, skipped: List[Dict[str, Any]],
           experiment: Dict[str, Any]) -> str:
    lines = [f"# {about['title']}", '']
    if any(row['simulated'] for row in rows):
        which = 'All' if all(row['simulated'] for row in rows) else 'Some'
        lines += [f'**SIMULATED DATA.** {which} of these runs were taken in demo or test mode: no '
                  'hardware was read, and they are not measured data (column `simulated` of the run table).', '']
    if about['description']:
        lines += [about['description'].strip(), '']
    facts = []
    if about['creators']:
        people = []
        for creator in about['creators']:
            person = creator.get('name', '')
            extra = [creator.get('affiliation'),
                     f"ORCID {creator['orcid']}" if creator.get('orcid') else None]
            extra = [item for item in extra if item]
            people.append(person + (f" ({', '.join(extra)})" if extra else ''))
        facts.append('Creators: ' + '; '.join(people))
    if about['facility']:
        facts.append(f"Facility: {about['facility']}")
    if about['keywords']:
        facts.append('Keywords: ' + ', '.join(about['keywords']))
    for line in about['funding']:
        facts.append(f'Funding: {line}')
    facts.append(f"Identifier of this dataset: {about['identifier']}")
    if about['doi']:
        facts.append(f"DOI: <{citation.doi_address(about['doi'])}>")
    if experiment.get('Identifier'):
        facts.append(f"Identifier of the experiment: {experiment['Identifier']}")
    if about['version']:
        facts.append(f"Version: {about['version']}")
    total = sum(item['bytes'] for files in run_files.values() for item in files)
    facts.append(f"Holds: {about['selection']}; {_human_bytes(total)} in the run directories")
    facts.append(f"Written: {datetime.now().astimezone().isoformat(timespec='seconds')} by WebDAQ "
                 f"{_webdaq_version()}")
    lines += [f'- {fact}' for fact in facts] + ['']

    lines += ['## Licence', '', _license_text(about['license']), '']
    lines += ['## How to cite', '', dataset_citation(about), '']
    if not about['doi']:
        lines += ['These data have no DOI. The identifier above names them without saying where they '
                  'can be found; cite the DOI instead once they are deposited in a repository.', '']

    columns, table = run_table(rows)
    shown = [c for c in columns if c['key'] in ('run_number', 'start_time', 'duration_s', 'run_type', 'name',
                                                'accumulated_charge_uC', 'flag') or 'parameter' in c]
    index = [columns.index(c) for c in shown]

    def heading(column):
        unit = column.get('unit')
        return column['label'] + (f' ({unit})' if unit and not unit.startswith('ISO') else '')

    lines += ['## The runs', '',
              '| ' + ' | '.join(heading(c) for c in shown) + ' | Files | Size |',
              '|' + '---|' * (len(shown) + 2)]
    for row, line in zip(rows, table):
        files = run_files.get(row['run_number'], [])
        cells = [_md(line[i]) for i in index]
        cells += [str(len(files)), _human_bytes(sum(item['bytes'] for item in files))]
        lines.append('| ' + ' | '.join(cells) + ' |')
    lines += ['', f'The same table with every column is `{RUN_TABLE_CSV}` (and `{RUN_TABLE_JSON}`, where each '
              'parameter comes with its definition). Its columns:', '']
    for column in columns:
        about_column = column['label']
        if column.get('unit'):
            about_column += f", in {column['unit']}"
        if column.get('description'):
            about_column += f" — {column['description']}"
        if column.get('term'):
            about_column += f" (<{column['term']}>)"
        lines.append(f"- `{column['key']}`: {about_column}")
    lines.append('')
    for item in skipped:
        lines.append(f"Run {item['run_number']} was chosen but is not in this dataset: it was "
                     f"{item['reason']} when the dataset was written.")
    if skipped:
        lines.append('')

    lines += ['## How the files are laid out', '', '```',
              f'{CRATE:<25}this dataset described for programs (RO-Crate 1.1): every run and file',
              f'{README:<25}this file',
              f'{RUN_TABLE_CSV + ", " + RUN_TABLE_JSON:<25}the run table',
              f'{MANIFEST:<25}the SHA-256 of every file',
              f'{VERIFY_SCRIPT:<25}checks every file against its checksum']
    if has_logbook:
        lines += [f'{LOGBOOK_DIR + "/":<25}the logbook entries about these runs (logbook.md to read, '
                  'logbook.json for programs), and their attachments']
    lines += [f'{RUNS_DIR + "/run<N>/":<25}one directory per run', '```', '']
    chosen = [item['label'].lower() for item in CONTENTS if item['key'] in contents]
    absent = [item['label'].lower() for item in CONTENTS if item['key'] not in contents]
    lines += ['This dataset was written with: ' + ', '.join(chosen) + '.'
              + (f" Left out on purpose: {', '.join(absent)}." if absent else ''), '']
    if 'metadata' in contents:
        lines += ['In each run directory, `metadata.json` is the run\'s record (times, parameters with '
                  'their units, notes, the boards with their serial numbers and firmware, the software '
                  'versions, and the files of the run that are and are not in this dataset) and '
                  '`ro-crate-metadata.json` says the same in the vocabulary of schema.org.', '']
    if 'report' in contents:
        lines += [f'`{REPORT}` in each run directory is a summary of the run to read.', '']

    names = {item['name'] for files in run_files.values() for item in files}
    reading = [text for category, mark, text in _HOW_TO_READ
               if any(name.endswith(mark) or name == mark for name in names)]
    if reading:
        lines += ['## How to read the files', ''] + [f'- {text}' for text in reading] + ['']

    lines += ['## Checking that the files are whole', '',
              'Every file is listed with its size and SHA-256. To check a copy, in this directory:', '',
              '```', f'python {VERIFY_SCRIPT}', '```', '',
              f'or, without Python, `sha256sum -c {MANIFEST}`. A dataset that came as several zip files '
              'is checked after unpacking all of them into the same place.', '']
    return '\n'.join(lines)


def _webdaq_version() -> str:
    try:
        from ..boards import webdaq_version as version
        return version()
    except Exception:
        return 'unknown'


# ── The crate ────────────────────────────────────────────────────────────────

_FILE_DESCRIPTIONS = {
    README: 'What this dataset is, for a person: the experiment, the runs, the layout, the licence, how to cite',
    RUN_TABLE_CSV: 'The run table: one line per run with every run parameter',
    RUN_TABLE_JSON: 'The run table with the definition of every column and parameter',
    MANIFEST: 'The SHA-256 of every file of the dataset, as sha256sum reads it. It lists this '
              'description, so its own checksum cannot be stated here',
    VERIFY_SCRIPT: 'A program that checks every file against the checksums in this description',
    f'{LOGBOOK_DIR}/logbook.md': 'The logbook entries about these runs, to read',
    f'{LOGBOOK_DIR}/logbook.json': 'The logbook entries about these runs, with every earlier version of an edited entry',
}


def _file_entity(member: str, written: Dict[str, Any], description: Optional[str] = None) -> Dict[str, Any]:
    name = member.rsplit('/', 1)[-1]
    entity: Dict[str, Any] = {
        '@id': quote(member), '@type': 'File', 'name': name,
        'encodingFormat': 'text/markdown' if name.endswith('.md') else
                          'text/x-python' if name.endswith('.py') else ro_crate._encoding_format(name),
        'description': description or _FILE_DESCRIPTIONS.get(member) or
        ro_crate._file_description(name, written.get('role')),
    }
    if written.get('bytes') is not None:
        entity['contentSize'] = str(written['bytes'])
    if written.get('sha256'):
        entity['sha256'] = written['sha256']
    return entity


def _instruments(graph, snapshot: Dict[str, Any]) -> List[Dict[str, str]]:
    """The boards and programs of a run; the same board in two runs is one entity."""
    references = []
    acquisition = snapshot.get('Acquisition') or {}
    for n, board in enumerate(acquisition.get('Boards') or []):
        if not isinstance(board, dict):
            continue
        model = board.get('model_name') or board.get('model') or board.get('configured_name')
        name = board.get('configured_name') or model or f'Board {n}'
        serial = board.get('serial_number')
        key = f'{model}-{serial}' if serial is not None else f"{name}-{board.get('board_id', n)}"
        entity: Dict[str, Any] = {
            '@id': f'#board-{ro_crate._slug(key)}', '@type': 'IndividualProduct',
            'name': f'Digitizer {name}',
            'model': str(model) if model is not None else None,
            'serialNumber': str(serial) if serial is not None else None,
            'manufacturer': board.get('vendor'),
        }
        if board.get('driver'):
            # Which driver read it, and its version: part of what the instrument was.
            entity['description'] = (f"Read through the WebDAQ driver "
                                     f"{board.get('driver_label') or board['driver']} "
                                     f"(\"{board['driver']}\", version {board.get('driver_version') or 'unknown'})")
        references.append(graph.add(entity))
    software = acquisition.get('Software') or {}
    for key, name in ro_crate._SOFTWARE_NAMES.items():
        version = software.get(key) or software.get(name)
        if version:
            references.append(graph.add({
                '@id': f'#software-{key}-{ro_crate._slug(version)}', '@type': 'SoftwareApplication',
                'name': name, 'softwareVersion': str(version), 'version': str(version)}))
    return references


def build_crate(about: Dict[str, Any], experiment: Dict[str, Any], run_snapshots: List[Dict[str, Any]],
                written: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """
    The dataset's ro-crate-metadata.json.

    written: every file of the dataset by its path in it → {'bytes', 'sha256',
    'role'}; the checksum manifest, which is written after this, with its size
    only.
    """
    graph = ro_crate._Graph()
    graph.add({'@id': CRATE, '@type': 'CreativeWork',
               'conformsTo': {'@id': ro_crate.SPECIFICATION}, 'about': {'@id': './'}})
    graph.add({'@id': './', '@type': 'Dataset'})
    graph.add({'@id': ro_crate.SPECIFICATION, '@type': 'CreativeWork',
               'name': 'RO-Crate Metadata Specification 1.1', 'version': '1.1'})

    creators = ro_crate._creators(graph, about['creators'])
    license = ro_crate._license(graph, about['license'])
    experiment_creators = ro_crate._creators(graph, experiment.get('Creators') or [])
    part_of = graph.add({
        '@id': experiment.get('Identifier') or '#experiment', '@type': 'Collection',
        'name': experiment.get('Title') or 'Experiment without a title',
        'description': experiment.get('Description'),
        'identifier': ro_crate._identifiers(experiment.get('Identifier'),
                                            citation.doi_address(experiment.get('DOI'))),
        'creator': experiment_creators,
        'license': ro_crate._license(graph, experiment.get('License')),
        'hasPart': [{'@id': './'}],
    })
    starts = sorted(s['Start Time'] for s in run_snapshots if s.get('Start Time'))
    stops = sorted(s['Stop Time'] for s in run_snapshots if s.get('Stop Time'))

    parts: List[Dict[str, str]] = []
    top = sorted(member for member in written if not member.startswith(RUNS_DIR + '/'))
    for member in top:
        parts.append(graph.add(_file_entity(member, written[member])))

    actions = []
    for snapshot in run_snapshots:
        number = snapshot.get('Run Number')
        prefix = f'{RUNS_DIR}/run{number}/'
        members = sorted(member for member in written if member.startswith(prefix))
        if not members:
            # Nothing of this run was written: it is a line of the run table only.
            continue
        files = [graph.add(_file_entity(member, written[member],
                                        'A summary of the run to read' if member.endswith('/' + REPORT) else None))
                 for member in members]
        variables = []
        for parameter in snapshot.get('Parameters') or []:
            key = parameter.get('Key')
            if not key or parameter.get('Value') is None:
                continue
            variables.append(graph.add(ro_crate._property(
                f'#run{number}-parameter-{ro_crate._slug(key)}', parameter.get('Label') or key,
                parameter['Value'], unit=parameter.get('Unit'), description=parameter.get('Description'),
                term=parameter.get('Term'), key=key)))
        for name, label, value, unit in (('charge', 'Accumulated charge', snapshot.get('Accumulated Charge'), 'uC'),
                                         ('duration', 'Duration', snapshot.get('Duration (s)'), 's')):
            if value is not None:
                variables.append(graph.add(ro_crate._property(f'#run{number}-{name}', label, value, unit=unit)))
        start, stop = snapshot.get('Start Time'), snapshot.get('Stop Time')
        name = f'Run {number}' + (f" — {snapshot['Target Name']}" if snapshot.get('Target Name') else '')
        run_entity: Dict[str, Any] = {
            '@id': prefix, '@type': 'Dataset', 'name': name,
            'identifier': ro_crate._identifiers(snapshot.get('Identifier'),
                                                citation.doi_address(snapshot.get('DOI'))),
            'description': ro_crate._description(snapshot, experiment),
            'dateCreated': start,
            'temporalCoverage': f"{start}/{stop or '..'}" if start else None,
            'hasPart': files,
            'variableMeasured': variables,
        }
        instruments = _instruments(graph, snapshot)
        if instruments or snapshot.get('User'):
            action: Dict[str, Any] = {
                '@id': f'#run{number}-acquisition', '@type': 'CreateAction',
                'name': f'Acquisition of run {number}', 'startTime': start, 'endTime': stop,
                'instrument': instruments, 'result': {'@id': prefix}}
            if snapshot.get('User'):
                action['agent'] = graph.add({
                    '@id': f"#operator-{ro_crate._slug(snapshot['User'])}", '@type': 'Person',
                    'name': snapshot['User'], 'description': 'The WebDAQ account that started the run'})
            actions.append(graph.add(action))
            run_entity['mentions'] = [{'@id': f'#run{number}-acquisition'}]
        parts.append(graph.add(run_entity))

    description = about['description'] or f"Data of the experiment \"{about['title']}\", taken with WebDAQ."
    if any(s.get('Simulated') for s in run_snapshots):
        description = ('SIMULATED DATA: runs of this dataset were taken in demo or test mode; no hardware '
                       'was read. ' + description)
    root: Dict[str, Any] = {
        '@id': './',
        'identifier': ro_crate._identifiers(about['identifier'], citation.doi_address(about['doi'])),
        'name': about['title'],
        'description': description + f"\n\nHolds {about['selection']}.",
        'datePublished': about['publication_date'],
        'dateCreated': datetime.now().astimezone().isoformat(timespec='seconds'),
        'temporalCoverage': f"{starts[0]}/{stops[-1] if stops else '..'}" if starts else None,
        'creator': creators,
        'license': license,
        'keywords': ', '.join(about['keywords']),
        'version': about['version'] or None,
        'isPartOf': part_of,
        'hasPart': parts,
        'mentions': actions,
    }
    if about['publisher'] or about['facility']:
        root['publisher'] = ro_crate._organization(graph, about['publisher'] or about['facility'])
    if about['facility']:
        graph.add({'@id': part_of['@id'], 'sourceOrganization': ro_crate._organization(graph, about['facility'])})
    if about['doi']:
        # How the dataset is cited, as the record the DOI leads to.
        root['citation'] = graph.add({'@id': citation.doi_address(about['doi']), '@type': 'CreativeWork',
                                      'name': dataset_citation(about)})
    ro_crate._funding(graph, about['funding'], [{'@id': './'}, part_of])
    graph.add(root)
    return {'@context': CONTEXT, '@graph': graph.entities()}


def with_checksums(document: Dict[str, Any], written: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """A run's own crate (ro_crate.build), with the size and SHA-256 of each file that was copied."""
    for entity in document.get('@graph', []):
        types = entity.get('@type')
        if types != 'File' and not (isinstance(types, list) and 'File' in types):
            continue
        known = written.get(entity.get('name'))
        if known:
            entity['contentSize'] = str(known['bytes'])
            entity['sha256'] = known['sha256']
    document['@context'] = CONTEXT
    return document


# ── The program that checks a copy ───────────────────────────────────────────
# Written into every dataset. It must run where nothing is installed: the
# standard library only, and nothing newer than Python 3.6.

VERIFY_SOURCE = r'''#!/usr/bin/env python3
"""
Check that every file of this dataset is whole.

    python verify.py            in the dataset's directory
    python verify.py <folder>   a dataset somewhere else

Reads ro-crate-metadata.json, which lists every file with its size and its
SHA-256, and compares each file with it. Files that are not listed are named
too. Needs only Python 3.6 or later; nothing is installed or changed.
"""
import hashlib
import json
import os
import sys
from urllib.parse import unquote

CRATE = "ro-crate-metadata.json"
# Not listed in the crate: the crate itself, and nothing else.
UNLISTED = {CRATE}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def is_file(entity):
    kinds = entity.get("@type")
    return kinds == "File" or (isinstance(kinds, list) and "File" in kinds)


def main(argv):
    root = argv[1] if len(argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(root, CRATE), encoding="utf-8") as stream:
            crate = json.load(stream)
    except (OSError, ValueError) as error:
        print("Cannot read %s in %s: %s" % (CRATE, root, error))
        return 2
    listed = [e for e in crate.get("@graph", []) if isinstance(e, dict) and is_file(e)
              and "://" not in e.get("@id", "") and not e.get("@id", "").startswith("#")]
    problems = []
    checked = 0
    seen = set()
    for entity in listed:
        member = unquote(entity["@id"])
        seen.add(member)
        path = os.path.join(root, *member.split("/"))
        if not os.path.isfile(path):
            problems.append("%s: missing" % member)
            continue
        size = entity.get("contentSize")
        if size is not None and str(os.path.getsize(path)) != str(size):
            problems.append("%s: %d bytes, should be %s" % (member, os.path.getsize(path), size))
            continue
        expected = entity.get("sha256")
        if expected:
            if sha256(path) != expected:
                problems.append("%s: its content is not what was written (SHA-256 differs)" % member)
                continue
            checked += 1
    extra = []
    for folder, folders, names in os.walk(root):
        folders.sort()
        for name in sorted(names):
            member = os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/")
            if member not in seen and member not in UNLISTED and not name.endswith(".pyc") \
                    and "__pycache__" not in member:
                extra.append(member)
    for line in problems:
        print("PROBLEM  " + line)
    for member in extra:
        print("NOT LISTED  " + member)
    print("%d files listed, %d checked against their SHA-256, %d problem(s), %d file(s) not listed."
          % (len(listed), checked, len(problems), len(extra)))
    if problems:
        print("This copy of the dataset is NOT whole.")
        return 1
    print("Every listed file is whole.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''


# ── Writing ──────────────────────────────────────────────────────────────────

class _Progress:
    """Tells the job how far the writing is, and stops it when asked to."""

    def __init__(self, report: Optional[Callable[..., None]], cancelled: Optional[Callable[[], bool]]):
        self._report = report
        self._cancelled = cancelled
        self.bytes = 0
        self.files = 0

    def check(self) -> None:
        if self._cancelled is not None and self._cancelled():
            raise Cancelled()

    def advance(self, count: int) -> None:
        self.bytes += count
        if self._report:
            self._report(done_bytes=self.bytes, done_files=self.files)

    def file_done(self, member: str) -> None:
        self.files += 1
        if self._report:
            self._report(done_bytes=self.bytes, done_files=self.files, current=member)


def _copy(sink, member: str, path: str, compress: bool, progress: _Progress) -> Dict[str, Any]:
    """One file into the dataset, a piece at a time. Returns its size and SHA-256 as written."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    with open(path, 'rb') as source, sink.open(member, compress=compress, mtime=mtime) as target:
        hashed = _Hashed(target)
        while True:
            progress.check()
            block = source.read(CHUNK)
            if not block:
                break
            hashed.write(block)
            progress.advance(len(block))
    progress.file_done(member)
    return {'bytes': hashed.size, 'sha256': hashed.sha256}


def _put(sink, member: str, content: Any, progress: _Progress) -> Dict[str, Any]:
    """A file written here (text, or something to be written as JSON) into the dataset."""
    if not isinstance(content, (bytes, str)):
        content = json.dumps(content, indent=2, ensure_ascii=False) + '\n'
    data = content.encode('utf-8') if isinstance(content, str) else content
    progress.check()
    with sink.open(member, compress=True) as target:
        target.write(data)
    progress.advance(len(data))
    progress.file_done(member)
    return {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def _exported_snapshot(snapshot: Dict[str, Any], copied: List[Dict[str, Any]], about: Dict[str, Any],
                       with_records: bool) -> Dict[str, Any]:
    """
    A run's metadata.json as it goes into the dataset: its files are the ones
    that were copied, the others are named as not being here, and the DOI is
    the dataset's where it has one.
    """
    snapshot = json.loads(json.dumps(snapshot, default=str))
    names = {item['name'] for item in copied}
    files = snapshot.get('Files') or {}
    absent = sorted(item['Name'] for item in files.get('Manifest') or [] if item.get('Name') not in names)
    by_role: Dict[str, List[str]] = {}
    manifest = []
    for item in copied:
        role = item['role']
        by_role.setdefault(role, []).append(item['name'])
        manifest.append({'Name': item['name'], 'Role': role, 'Bytes': item['bytes'], 'SHA-256': item['sha256']})
    snapshot['Files'] = {
        'Data': by_role.get('raw-data', []),
        'Board Configuration': by_role.get('board-configuration', []),
        'Current': by_role.get('beam-current', []),
        'Statistics': by_role.get('statistics', []),
        'ROOT': by_role.get('root', []),
        'Other': by_role.get('other', []),
        'Metadata': runfiles.METADATA_FILE if with_records else None,
        'RO-Crate': runfiles.CRATE_FILE if with_records else None,
        'Total Artifact Bytes': sum(item['bytes'] for item in copied),
        'Manifest': manifest,
        # Files of the run that exist where the data were taken and were not
        # chosen for this dataset.
        'Not In This Dataset': absent,
    }
    if about['doi']:
        snapshot['DOI'] = about['doi']
        snapshot['Citation'] = dataset_citation(about)
    snapshot['Dataset'] = {'Identifier': about['identifier'], 'Title': about['title']}
    return snapshot


def build(planned: Dict[str, Any], sink, meta: Optional[Dict[str, Any]] = None, compress_data: bool = False,
          report: Optional[Callable[..., None]] = None,
          cancelled: Optional[Callable[[], bool]] = None, public: bool = False) -> Dict[str, Any]:
    """
    Write the planned dataset into `sink`. Returns what it wrote:
    {'about', 'files': {path: {bytes, sha256}}, 'bytes', 'runs'}.

    The sink is not finished here: the caller does, once it has decided that
    what was written stays (and aborts it otherwise).
    """
    from .. import logbook
    from ..logbook import run_report
    progress = _Progress(report, cancelled)
    contents = planned['contents']
    numbers = planned['run_numbers']
    records = {run.run_number: run for run in select_runs({'runs': numbers})} if numbers else {}
    runs = [records[n] for n in numbers if n in records]
    experiment = experiment_info.summary()
    about = describe(meta, experiment, len(runs), planned['description'])
    written: Dict[str, Dict[str, Any]] = {}
    run_files: Dict[int, List[Dict[str, Any]]] = {}
    exported_snapshots = []

    planned_by_run = {item['run_number']: item for item in planned['runs']}
    for run, snapshot in zip(runs, snapshots(runs)):
        number = run.run_number
        prefix = f'{RUNS_DIR}/run{number}/'
        copied = []
        for item in planned_by_run[number]['files']:
            # A conversion started after the plan was made would hand over a
            # ROOT file still being written: left out, as at planning.
            if item.get('category') == 'converted' and _converting(number):
                logger.warning('Export: %s is being converted now and is left out', item['path'])
                continue
            compress = compress_data or not item['name'].lower().endswith(_STORED_SUFFIXES)
            try:
                result = _copy(sink, prefix + item['name'], item['path'], compress, progress)
            except FileNotFoundError:
                # Removed since the plan was made: the dataset says what it holds.
                logger.warning('Export: %s is gone and is left out', item['path'])
                continue
            entry = {'name': item['name'], 'role': _role(item['name'], item['category']), **result}
            written[prefix + item['name']] = entry
            copied.append(entry)
        if 'report' in contents:
            try:
                text = run_report.build_draft(number)['text']
                result = _put(sink, prefix + REPORT, _markdown_report(number, text), progress)
                written[prefix + REPORT] = {'role': 'other', **result}
                copied.append({'name': REPORT, 'role': 'other', **result})
            except Cancelled:
                raise
            except Exception:
                logger.exception('The report of run %s could not be written', number)
        exported = _exported_snapshot(snapshot, copied, about, 'metadata' in contents)
        if 'metadata' in contents:
            result = _put(sink, prefix + runfiles.METADATA_FILE, json.dumps(
                exported, indent=4, ensure_ascii=False) + '\n', progress)
            written[prefix + runfiles.METADATA_FILE] = {'role': 'metadata', **result}
            in_crate = {item['name']: item for item in copied}
            in_crate[runfiles.METADATA_FILE] = result
            # The run's crate lists what metadata.json lists, plus that file.
            document = with_checksums(ro_crate.build(exported), in_crate)
            result = _put(sink, prefix + runfiles.CRATE_FILE, document, progress)
            written[prefix + runfiles.CRATE_FILE] = {'role': 'metadata', **result}
        run_files[number] = copied
        exported_snapshots.append(exported)

    has_logbook = False
    if 'logbook' in contents:
        entries = _log_entries(numbers, revisions=not public)
        if entries:
            has_logbook = True
            data = {
                'format': logbook.EXPORT_FORMAT, 'version': logbook.EXPORT_VERSION,
                'exported': logbook.iso_utc(logbook.utcnow()), 'times': 'UTC (ISO 8601)',
                'experiment': experiment, 'range': {'from': None, 'to': None},
                'about_runs': numbers,
                'entries': entries,
                'runs': [logbook._run(run) for run in runs],
            }
            written[f'{LOGBOOK_DIR}/logbook.md'] = _put(sink, f'{LOGBOOK_DIR}/logbook.md',
                                                        logbook.export_text(data), progress)
            written[f'{LOGBOOK_DIR}/logbook.json'] = _put(sink, f'{LOGBOOK_DIR}/logbook.json', data, progress)
            for attachment in planned['attachments']:
                member = f"{LOGBOOK_DIR}/attachments/{attachment['entry']}/{attachment['name']}"
                try:
                    written[member] = {'role': 'other', **_copy(
                        sink, member, attachment['path'],
                        not attachment['name'].lower().endswith(_STORED_SUFFIXES), progress)}
                except FileNotFoundError:
                    continue

    rows = [table_row(snapshot) for snapshot in exported_snapshots]
    columns, lines = run_table(rows, extra=[{'key': 'files', 'label': 'Files in this dataset'},
                                            {'key': 'bytes', 'label': 'Size of those files', 'unit': 'bytes'},
                                            {'key': 'directory', 'label': 'Directory in this dataset'}])
    for row, line in zip(rows, lines):
        files = run_files.get(row['run_number'], [])
        present = any(member.startswith(f"{RUNS_DIR}/run{row['run_number']}/") for member in written)
        line[-3:] = [len(files), sum(item['bytes'] for item in files),
                     f"{RUNS_DIR}/run{row['run_number']}/" if present else '']
        row.update(files=line[-3], bytes=line[-2], directory=line[-1])
    written[RUN_TABLE_CSV] = _put(sink, RUN_TABLE_CSV, table_csv(columns, lines), progress)
    written[RUN_TABLE_JSON] = _put(sink, RUN_TABLE_JSON, table_json(columns, rows, experiment), progress)
    written[README] = _put(sink, README, readme(about, rows, run_files, contents, has_logbook,
                                                planned['skipped'], experiment), progress)
    written[VERIFY_SCRIPT] = _put(sink, VERIFY_SCRIPT, VERIFY_SOURCE, progress)

    # The checksum list names the crate and the crate names the checksum list:
    # the crate is written first, with the size the list will have — every
    # line of it is known but for the crate's own checksum, which has the
    # length of any other.
    listed = sorted(list(written) + [CRATE])
    manifest_size = sum(64 + 2 + len(member.encode('utf-8')) + 1 for member in listed)
    crate_members = dict(written)
    crate_members[MANIFEST] = {'bytes': manifest_size}
    crate = build_crate(about, experiment, exported_snapshots, crate_members)
    written[CRATE] = _put(sink, CRATE, crate, progress)
    manifest = ''.join(f"{written[member]['sha256']}  {member}\n" for member in listed)
    written[MANIFEST] = _put(sink, MANIFEST, manifest, progress)

    return {
        'about': about,
        'files': {member: {'bytes': entry['bytes'], 'sha256': entry['sha256']} for member, entry in written.items()},
        'bytes': sum(entry['bytes'] for entry in written.values()),
        'runs': numbers,
        'citation': dataset_citation(about),
    }
