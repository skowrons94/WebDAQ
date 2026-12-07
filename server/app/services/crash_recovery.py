"""
What a crash, a kill or a power cut can leave half done, finished at start.

`close_run_left_open` (daq_manager) closes the run that was going. This goes
over what else a stop interrupted at the wrong moment can leave:

* a run whose end time was stored but not its charge (the server died between
  the two): the charge is integrated from its current.txt, with a note;
* a run with no roi.json (the server died before the stop wrote it): a note
  says so and where the ROI counts of the run are (roi_history.csv);
* a run directory with no record (the server died in the first moments of a
  start): a record is made, saying what happened, so the run page and the
  Logbook show it instead of "Run not found";
* a run's metadata.json cut short: written again from the database;
* the next run number below a run that exists, after settings.json had to be
  restored or recreated (daq_manager.raise_run_number_floor);
* a backup interrupted mid-write: its hidden temporary files (one a copy of
  the database with the accounts' password hashes) are removed.

Each step on its own: one that fails is logged and the others still run.
Needs an application context; called once, at start (main.py).
"""

import json
import logging
import os
from datetime import datetime
from typing import Dict, List

logger = logging.getLogger(__name__)

NO_CHARGE_NOTE = '[The server stopped before this run\'s charge was stored; it was integrated from its current.txt.]'
NO_ROI_NOTE = ('[The server stopped before this run\'s ROI counts were recorded (roi.json); '
               'the counts during the run are in its roi_history.csv.]')
ORPHAN_NOTE = ('[The server stopped in this run\'s first moments, before its record was made. '
               'Its files are kept; they may hold little or no data.]')


def _note(row, note: str) -> None:
    if note in (row.notes or ''):
        return
    row.notes = f"{row.notes.rstrip()}\n\n{note}\n" if row.notes else f"{note}\n"


def _charge_channel() -> int:
    try:
        from ..routes import current as current_routes
        return current_routes._charge_channel_index()
    except Exception:
        return 0


def _readable_json(path: str) -> bool:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            json.load(f)
        return True
    except (OSError, ValueError):
        return False


def finish_interrupted_runs(running_run=None) -> List[str]:
    """Items 1-4 of the module docstring, for every recorded run. Answers what
    was done, one line each."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from . import experiment_info, run_data
    from .roi_analysis import ROI_FILE
    from .run_metadata_snapshot import METADATA_FILENAME, sync_run_metadata_file

    done: List[str] = []
    rows: Dict[int, RunMetadata] = {r.run_number: r for r in RunMetadata.query.all()}
    changed = []
    for number, row in rows.items():
        if number == running_run or row.end_time is None:
            continue
        directory = run_data.run_dir(number)
        if not os.path.isdir(directory):
            continue
        touched = False
        if row.accumulated_charge is None and os.path.isfile(os.path.join(directory, 'current.txt')):
            charge = run_data.charge_from_current_file(number, _charge_channel())
            if charge is not None:
                row.accumulated_charge = charge
                _note(row, NO_CHARGE_NOTE)
                touched = True
                done.append(f'run {number}: charge integrated from current.txt')
        if (not os.path.isfile(os.path.join(directory, ROI_FILE))
                and os.path.isfile(os.path.join(directory, run_data.ROI_HISTORY_FILE))
                and NO_ROI_NOTE not in (row.notes or '')):
            _note(row, NO_ROI_NOTE)
            touched = True
            done.append(f'run {number}: no roi.json, noted')
        metadata = os.path.join(directory, METADATA_FILENAME)
        if touched or (os.path.isfile(metadata) and not _readable_json(metadata)):
            changed.append(row)
            if not touched:
                done.append(f'run {number}: metadata.json written again')
    # Directories with no record: a start the server did not get through.
    try:
        names = os.listdir(run_data.DATA_DIR)
    except OSError:
        names = []
    for name in names:
        if not (name.startswith('run') and name[3:].isdigit()):
            continue
        number = int(name[3:])
        directory = os.path.join(run_data.DATA_DIR, name)
        if number in rows or number == running_run or not os.path.isdir(directory):
            continue
        try:
            entries = [os.path.join(directory, e) for e in os.listdir(directory)]
        except OSError:
            continue
        if not entries:
            continue
        times = [os.path.getmtime(e) for e in entries]
        row = RunMetadata(run_number=number,
                          start_time=datetime.fromtimestamp(min(times)),
                          end_time=datetime.fromtimestamp(max(times)),
                          stopped_by='server', identifier=experiment_info.mint())
        _note(row, ORPHAN_NOTE)
        db.session.add(row)
        rows[number] = row
        changed.append(row)
        done.append(f'run {number}: record made for its files')
    if changed:
        db.session.commit()
        for row in changed:
            try:
                sync_run_metadata_file(row)
            except Exception as e:
                logger.error(f'Run {row.run_number}: metadata.json not written again: {e}')
    return done


def remove_backup_leftovers(directory: str = '.') -> List[str]:
    """Hidden temporary files of a backup the server did not finish."""
    from .backup import backups_dir
    removed = []
    folder = backups_dir(os.path.abspath(directory))
    try:
        names = os.listdir(folder)
    except OSError:
        return removed
    for name in names:
        if name.startswith('.backup.') and (name.endswith('.tmp') or name.endswith('.tmp.db')
                                             or name.endswith('.tmp.metrics.db')):
            try:
                os.unlink(os.path.join(folder, name))
                removed.append(name)
            except OSError as e:
                logger.error(f'{name} in {folder} could not be removed: {e}')
    return removed


def repair_after_start(daq_manager) -> List[str]:
    """Everything above, once, at start, after the run left open is closed."""
    done: List[str] = []
    running = daq_manager.get_run_number() if daq_manager.is_running() else None
    try:
        done += finish_interrupted_runs(running)
    except Exception as e:
        logger.error(f'Runs interrupted by the last server could not all be finished: {e}', exc_info=True)
        try:
            from app import db
            db.session.rollback()
        except Exception:
            pass
    try:
        from ..models.run_metadata import RunMetadata
        from sqlalchemy import func
        from app import db
        highest = db.session.query(func.max(RunMetadata.run_number)).scalar()
        raised = daq_manager.raise_run_number_floor(highest)
        if raised is not None:
            done.append(f'next run number raised to {raised}')
    except Exception as e:
        logger.error(f'The next run number could not be checked against the recorded runs: {e}')
    try:
        removed = remove_backup_leftovers()
        if removed:
            done.append(f'{len(removed)} leftover backup file(s) removed')
    except Exception as e:
        logger.error(f'Leftover backup files could not be removed: {e}')
    if done:
        logger.warning('After the last server stopped: ' + '; '.join(done))
    return done
