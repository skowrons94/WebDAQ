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
import time
from datetime import datetime
from typing import Dict, List

logger = logging.getLogger(__name__)

NO_CHARGE_NOTE = '[This run\'s charge was not stored at its stop; it was integrated from its current.txt.]'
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
        # A charge of None is right for a run no current module measured (its
        # current.txt, if any, holds no readings): only a current.txt with
        # readings means a charge was measured and lost (a stop cut short).
        if (row.accumulated_charge is None and NO_CHARGE_NOTE not in (row.notes or '')
                and os.path.isfile(os.path.join(directory, 'current.txt'))):
            charge = run_data.charge_from_current_file(number, _charge_channel())
            if charge is not None and charge > 0:
                row.accumulated_charge = charge
                _note(row, NO_CHARGE_NOTE)
                touched = True
                done.append(f'run {number}: charge integrated from current.txt')
        if (not os.path.isfile(os.path.join(directory, ROI_FILE))
                and os.path.isfile(os.path.join(directory, run_data.ROI_HISTORY_FILE))
                and _had_rois(directory)
                and NO_ROI_NOTE not in (row.notes or '')):
            _note(row, NO_ROI_NOTE)
            touched = True
            done.append(f'run {number}: no roi.json, noted')
        metadata = os.path.join(directory, METADATA_FILENAME)
        # Only runs this recovery changed, and a metadata.json cut short (a
        # power cut while it was written). A run with none is left alone: an
        # archive run from before metadata.json, or one kept read-only.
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
        # Empty, or only the settings copied at a start that then failed: not
        # a run (run_data.holds_run_files).
        if not entries or not run_data.holds_run_files(directory):
            continue
        # Not the copied settings (copy2 keeps their old times): the run's own files.
        own = [e for e in entries if not run_data._COPIED_AT_START.match(os.path.basename(e))]
        times = [os.path.getmtime(e) for e in (own or entries)]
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
            # A read-only run directory (an archive) is not written, nor
            # reported as a failure: its record in the database is updated.
            if not os.access(run_data.run_dir(row.run_number), os.W_OK):
                logger.info(f'Run {row.run_number}: its directory is read-only; metadata.json not rewritten')
                continue
            try:
                sync_run_metadata_file(row)
            except Exception as e:
                logger.error(f'Run {row.run_number}: metadata.json not written again: {e}')
    return done


def _had_rois(directory: str) -> bool:
    """Whether the run had ROIs defined (its copy of histograms.json)."""
    try:
        with open(os.path.join(directory, 'histograms.json'), encoding='utf-8-sig') as f:
            config = json.load(f)
    except (OSError, ValueError):
        return True          # not known: say it rather than stay silent
    histograms = config.get('histograms', []) if isinstance(config, dict) else []
    return any(isinstance(h, dict) and h.get('rois') for h in histograms)


def remove_conf_temporaries(directory: str = '.') -> List[str]:
    """Temporary files a settings save cut short left in conf/ (older than a
    minute: one being written right now is kept)."""
    removed = []
    folder = os.path.join(directory, 'conf')
    try:
        names = os.listdir(folder)
    except OSError:
        return removed
    now = time.time()
    for name in names:
        if not (name.endswith('.tmp') or name.endswith('.restoring')):
            continue
        path = os.path.join(folder, name)
        try:
            if os.path.isfile(path) and now - os.path.getmtime(path) > 60:
                os.unlink(path)
                removed.append(name)
        except OSError as e:
            logger.error(f'{path} could not be removed: {e}')
    return removed


def remove_backup_leftovers(directory: str = '.') -> List[str]:
    """Hidden temporary files of a backup the server did not finish."""
    from .backup import backups_dir
    removed = []
    folder = backups_dir(os.path.abspath(directory))
    try:
        names = os.listdir(folder)
    except OSError:
        return removed
    now = time.time()
    for name in names:
        if name.startswith('.backup.') and (name.endswith('.tmp') or name.endswith('.tmp.db')
                                             or name.endswith('.tmp.metrics.db')):
            # Not one a backup is writing right now (the command line can make
            # one while the server starts): only leftovers older than an hour.
            try:
                if now - os.path.getmtime(os.path.join(folder, name)) < 3600:
                    continue
            except OSError:
                continue
            try:
                os.unlink(os.path.join(folder, name))
                removed.append(name)
            except OSError as e:
                logger.error(f'{name} in {folder} could not be removed: {e}')
    return removed


OVERWRITE_NOTE = ('[The server stopped while this run was being started over an earlier run {run}; '
                  'the earlier run is kept as {aside}. The end time is that of the last data.]')
STOPPED_OVERWRITE_NOTE = ('[This run\'s record could not be made at its start over an earlier run {run}: '
                          'the next startup made it this run\'s. The earlier run is kept as {aside}.]')


def finish_overwrites() -> List[str]:
    """An overwrite the server did not finish (data/runN.overwriting.json is
    left): when the new start took no data, the earlier run is put back as it
    was; when it did, the record (still the earlier run's) is made the new
    run's, with a note naming where the earlier run is kept."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from . import experiment_info, run_data
    from .run_metadata_snapshot import sync_run_metadata_file
    done: List[str] = []
    try:
        names = [n for n in os.listdir(run_data.DATA_DIR) if n.endswith('.overwriting.json')]
    except OSError:
        return done
    for name in names:
        marker = os.path.join(run_data.DATA_DIR, name)
        try:
            with open(marker, encoding='utf-8') as f:
                info = json.load(f)
            number = int(info['run'])
            aside = str(info.get('aside') or '')
            marked_at = datetime.fromisoformat(info['at']) if info.get('at') else None
        except (OSError, ValueError, KeyError, TypeError):
            logger.error(f'{marker} could not be read: left in place')
            continue
        directory = run_data.run_dir(number)
        if aside and not os.path.isdir(aside) and os.path.isdir(directory):
            # The earlier run is in its place: never moved aside (cut before
            # the move), or already put back by a failed start (cut before the
            # marker was removed). Its files and record are its own.
            try:
                os.remove(marker)
            except OSError:
                pass
            done.append(f'run {number}: an overwrite that did not happen was cleared; the run is as it was')
            continue
        if not os.path.isdir(directory) or not run_data.holds_run_files(directory):
            # Nothing was taken: the earlier run comes back as it was.
            try:
                if os.path.isdir(directory):
                    for entry in os.listdir(directory):
                        os.unlink(os.path.join(directory, entry))
                    os.rmdir(directory)
                if aside and os.path.isdir(aside):
                    os.rename(aside, directory)
                os.remove(marker)
                done.append(f'run {number}: the overwrite did not take data; the earlier run is back')
            except OSError as e:
                logger.error(f'Run {number}: the earlier run could not be put back from {aside}: {e}')
            continue
        row = RunMetadata.query.filter_by(run_number=number).first()
        if row is not None and marked_at and row.start_time and row.start_time >= marked_at:
            # The record was made for the new run after the marker (a marker
            # left by a failed removal): it is right, and stays.
            try:
                os.remove(marker)
            except OSError:
                pass
            done.append(f'run {number}: an old overwrite note removed')
            continue
        files = [os.path.join(directory, e) for e in os.listdir(directory)
                 if not run_data._COPIED_AT_START.match(e)]
        times = [os.path.getmtime(f) for f in files] or [time.time()]
        # Stopped after the marker: the run ran to a normal stop on a record
        # its start could not make its own. What the stop wrote is the new
        # run's and is kept; the rest is the earlier run's and goes.
        stop = ((row.end_time, row.stopped_by, row.accumulated_charge)
                if row is not None and marked_at and row.end_time and row.end_time >= marked_at else None)
        if row is None:
            row = RunMetadata(run_number=number, identifier=experiment_info.mint())
            db.session.add(row)
        else:
            # Still the earlier run's record: none of it describes these data
            # (the same reset as at the start of an overwriting run).
            run_data.reset_record(row)
        row.start_time = datetime.fromtimestamp(min(times))
        if stop is not None:
            row.end_time, row.stopped_by, row.accumulated_charge = stop
        else:
            row.end_time = datetime.fromtimestamp(max(times))
            row.stopped_by = 'server'
        if stop is None and os.path.isfile(os.path.join(directory, 'current.txt')):
            charge = run_data.charge_from_current_file(number, _charge_channel())
            if charge is not None and charge > 0:
                row.accumulated_charge = charge
        _note(row, (STOPPED_OVERWRITE_NOTE if stop is not None else OVERWRITE_NOTE).format(
            run=number, aside=aside or 'nowhere (not found)'))
        db.session.commit()
        try:
            sync_run_metadata_file(row)
        except Exception as e:
            logger.error(f'Run {number}: metadata.json not written again: {e}')
        try:
            os.remove(marker)
        except OSError:
            pass
        done.append(f'run {number}: the interrupted overwrite was recorded as the new run')
    return done


def repair_after_start(daq_manager) -> List[str]:
    """Everything above, once, at start, after the run left open is closed."""
    done: List[str] = []
    running = daq_manager.get_run_number() if daq_manager.is_running() else None
    overwrites = []
    try:
        overwrites = finish_overwrites()
        done += overwrites
    except Exception as e:
        logger.error(f'An interrupted overwrite could not be finished: {e}', exc_info=True)
        try:
            from app import db
            db.session.rollback()
        except Exception:
            pass
    if overwrites:
        # After an interrupted overwrite the next run goes above every run, so
        # the next Start does not ask to overwrite again.
        daq_manager.state_recovered = True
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
    try:
        removed = remove_conf_temporaries()
        if removed:
            done.append(f'{len(removed)} leftover settings file(s) removed from conf/')
    except Exception as e:
        logger.error(f'Leftover settings files could not be removed: {e}')
    if done:
        logger.warning('After the last server stopped: ' + '; '.join(done))
    return done
