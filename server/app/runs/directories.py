"""
Run directories: data/run<N>, claimed at a start, and archived by an overwrite.

An overwrite archives the earlier run before the new one starts: its
metadata.json is written into its folder, the folder is renamed
runN.overwritten-<time>, then its record is deleted and the logbook says where
it went. Each step can be repeated: a crash between two leaves what the same
step, done again by the next overwrite of that number, finishes. A saved start
that fails once its data are written (no record could be stored) sets them
aside the same way, as runN.failed-start-<time> (abandon).
"""
import errno
import glob
import logging
import os
import re
import shutil
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

DATA_DIR = 'data'

# What a start copies into data/run<N> before anything is acquired: the
# board settings and calibrations, the gates and the histogram setup.
COPIED_AT_START = re.compile(r'^(?:[A-Za-z0-9.+-]+_\d+\.(?:json|cal)|coincidences\.json|histograms\.json)$')


# The run folder cannot be written: a start fails, with the reason.
_CANNOT_WRITE = (errno.ENOSPC, errno.EACCES, errno.EPERM, errno.EROFS, errno.EDQUOT)


def run_dir(run_number: int) -> str:
    return os.path.join(DATA_DIR, f'run{int(run_number)}')


def holds_run_files(directory: str) -> bool:
    """Whether a run directory holds anything besides what a start copies into
    it (a start that failed before acquiring leaves only those)."""
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    return any(not COPIED_AT_START.match(name) for name in names)


def claim(run_number: int) -> str:
    """The directory a saved run writes into (made if missing)."""
    directory = run_dir(run_number)
    os.makedirs(directory, exist_ok=True)
    if not os.access(directory, os.W_OK):
        raise PermissionError(errno.EACCES, 'cannot be written', directory)
    return directory


def copy_settings(run_number: int, boards) -> None:
    """Everything the data cannot be interpreted without goes with it: each
    board's settings, its energy calibration, the coincidence gates and the
    histogram setup (RUReader stores these in the ROOT file too)."""
    from .. import boards as board_domain
    directory = claim(run_number)
    # Fixed before the copy, so the run keeps the settings it ran with.
    board_domain.get_manager().prepare_settings(boards)
    files = []
    for board in boards:
        files.append(board_domain.settings_path(board))
        files.append(f"calib/{board['name']}_{board['id']}.cal")
    files += ['conf/coincidences.json', 'conf/histograms.json']
    for path in files:
        if os.path.exists(path):
            try:
                shutil.copy2(path, directory)
            except OSError as e:
                if e.errno in _CANNOT_WRITE:      # the run could not keep its settings
                    raise
                logger.warning(f'Could not copy {path} into {directory}: {e}')


def abandon(run_number: int) -> Optional[str]:
    """The directory of a saved start that failed, so that a retry does not
    find "run N already exists" and no folder is left without a record:
    before acquiring, the settings it copied are removed and the directory
    goes; after (the record could not be stored), its files are set aside
    as runN.failed-start-<time>, as an overwrite sets a run aside. Answers
    where they went (None when nothing was set aside). Raises OSError when
    they could not be moved (a file still open on Windows): they stay in runN."""
    directory = run_dir(run_number)
    if not os.path.isdir(directory):
        return None
    if holds_run_files(directory):
        target = _archive_name(directory, 'failed-start')
        os.rename(directory, target)
        logger.warning(f'Run {run_number} did not start: its files were moved to {target}')
        return target
    try:
        for name in os.listdir(directory):
            os.unlink(os.path.join(directory, name))
        os.rmdir(directory)
        logger.info(f'Run {run_number} did not start: its directory was removed')
    except OSError as e:
        logger.warning(f'Run {run_number} did not start; its directory could not be removed: {e}')
    return None


def _archive_name(directory: str, why: str = 'overwritten') -> str:
    target = f"{directory}.{why}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    base, n = target, 1
    while os.path.exists(target):
        n += 1
        target = f'{base}-{n}'
    return target


def _archive_of(directory: str, row) -> Optional[str]:
    """The archive an interrupted archive of this record made: the one whose
    metadata.json names the record (step 1 wrote it before the rename)."""
    import json
    for path in sorted(glob.glob(f'{directory}.overwritten-*'), key=os.path.getmtime, reverse=True):
        try:
            with open(os.path.join(path, 'metadata.json'), encoding='utf-8') as f:
                named = json.load(f).get('Identifier')
        except (OSError, ValueError, AttributeError):
            continue
        if row.identifier and named == f'urn:uuid:{row.identifier}':
            return path
    return None


def archive(run_number: int) -> Optional[str]:
    """Archive run N before a run overwrites it. Answers where its files went
    (None when it had none). Needs an application context."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from ..services.run_metadata_snapshot import sync_run_metadata_file
    directory = run_dir(run_number)
    row = RunMetadata.query.filter_by(run_number=int(run_number)).first()
    target, existed = None, os.path.isdir(directory)
    if existed and os.listdir(directory):
        if row is not None and not sync_run_metadata_file(row):   # 1. the folder describes itself
            from ..services import run_records
            # Not this number's next run's failure: the archive's, and it stops here.
            why = run_records.take(run_number).get('metadata.json') or 'see the server log'
            raise OSError(f'its metadata.json could not be written ({why}); it was left as it is')
        target = _archive_name(directory)
        os.rename(directory, target)                         # 2. set aside, never deleted
        logger.warning(f'Run {run_number} is overwritten: its files were moved to {target}')
    elif os.path.isdir(directory):
        os.rmdir(directory)
    if row is not None:
        where = target or (None if existed else _archive_of(directory, row))
        # 3. the number is free; its logbook entries stay with the archive
        # (its metadata.json lists them), not with the next run of that number.
        from ..models.log_entry import LogEntry
        LogEntry.query.filter_by(run_number=run_number).update({'run_number': None})
        db.session.delete(row)
        db.session.commit()
        from .. import logbook
        text = (f'Run {run_number} was overwritten. Its files and metadata.json are in {where}.' if where
                else f'Run {run_number} was overwritten. It had no files.')
        try:
            logbook.automatic_entry(None, 'note', 'Note', f'Run {run_number} archived', text, tags=['daq'])
        except Exception as e:
            db.session.rollback()
            logger.error(f'Run {run_number}: the logbook entry of its archive was not written: {e}')
        return where
    return target
