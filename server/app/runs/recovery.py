"""
At startup, what the last server left of its runs (it was killed, or the
computer lost power):

* runs left open are closed: the end time is that of their last file, the
  charge integrated from their current.txt;
* a closed run whose charge was not stored gets it from its current.txt;
* a run with no roi.json says where its ROI counts are (roi_history.csv);
* a run folder with no record gets one: rebuilt from its metadata.json when
  it has one, else made from its files' times;
* a metadata.json cut short is written again;
* the next run number goes above every run.

Each step on its own: one that fails is logged and the others still run.
Needs an application context; called once, at start (main.py).
"""
import glob
import json
import logging
import os
from datetime import datetime
from typing import List, Optional

from . import close, records
from .directories import COPIED_AT_START, DATA_DIR, holds_run_files, run_dir

logger = logging.getLogger(__name__)

LEFT_OPEN_NOTE = '[The DAQ server stopped without closing this run; the end time is that of its last data.]'
CHARGE_NOTE = '[Its charge was integrated from its current.txt.]'
NO_CHARGE_NOTE = '[This run\'s charge was not stored at its stop; it was integrated from its current.txt.]'
NO_ROI_NOTE = ('[The server stopped before this run\'s ROI counts were recorded (roi.json); '
               'the counts during the run are in its roi_history.csv.]')
ORPHAN_NOTE = ('[The server stopped in this run\'s first moments, before its record was made. '
               'Its files are kept; they may hold little or no data.]')
REBUILT_NOTE = '[This run\'s record was rebuilt from its metadata.json.]'


def _app():
    from flask import current_app
    return current_app._get_current_object()


def _store_charge(row, note: str, zero: bool = False) -> bool:
    """The run's charge from its current.txt, through the one charge writer."""
    from app import db
    from .files import charge_from_current_file
    found = charge_from_current_file(row.run_number, records.charge_channel())
    if found is None or (found[0] <= 0 and not zero):
        return False
    # Nothing of this session is left open for the writer to wait on;
    # metadata.json is written by the caller, with the note.
    db.session.commit()
    if not records.set_charge(_app(), row.run_number, found[0], uncovered_s=found[1], write_file=False):
        return False
    db.session.refresh(row)
    close.append_note(row, note)
    return True


def close_left_open(daq) -> Optional[int]:
    """Close the records with a start and no end (and the run settings.json
    said was going), and move the next run number above them. Answers the
    highest such run, or None."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from ..services.run_metadata_snapshot import sync_run_metadata_file
    left, daq._run_left_open = getattr(daq, '_run_left_open', None), None
    try:
        rows = {r.run_number: r for r in RunMetadata.query.filter(RunMetadata.end_time.is_(None)).all()}
        numbers = list(rows)
        # The run settings.json names, when it is one: a kill after the stop
        # moved the number on names the next run, which never existed.
        if left and left[0] is not None and left[1] and (
                RunMetadata.query.filter_by(run_number=int(left[0])).first() is not None
                or holds_run_files(run_dir(int(left[0])))):
            numbers.append(int(left[0]))
        for number, row in sorted(rows.items()):
            directory = run_dir(number)
            times = [os.path.getmtime(p) for p in glob.glob(os.path.join(directory, '*'))]
            close.close_record(row, end_time=datetime.fromtimestamp(max(times)) if times else datetime.now(),
                               stopped_by=row.stopped_by or 'server', note=LEFT_OPEN_NOTE)
            if row.accumulated_charge is None and _store_charge(row, CHARGE_NOTE, zero=True):
                db.session.commit()
                sync_run_metadata_file(row)
        if not numbers:
            return None
        highest = max(numbers)
        if int(daq.get_run_number() or 0) <= highest:
            daq.set_run_number(records.next_free_run(highest + 1))
        logger.warning(f"Run(s) {', '.join(str(n) for n in sorted(set(numbers)))} were left open by a server "
                       f"that did not stop cleanly: closed now; the next run is {daq.get_run_number()}.")
        return highest
    except Exception as e:
        logger.error(f'Runs left open by the last server could not be closed: {e}', exc_info=True)
        db.session.rollback()
        return None


def _readable_json(path: str):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _had_rois(directory: str) -> bool:
    """Whether the run had ROIs defined (its copy of histograms.json)."""
    config = _readable_json(os.path.join(directory, 'histograms.json'))
    if config is None:
        return True          # not known: say it rather than stay silent
    histograms = config.get('histograms', []) if isinstance(config, dict) else []
    return any(isinstance(h, dict) and h.get('rois') for h in histograms)


def _time(text):
    try:
        return datetime.fromisoformat(text).astimezone().replace(tzinfo=None) if text else None
    except (TypeError, ValueError):
        return None


def _rebuilt(number: int, snapshot):
    """A record from the run's own metadata.json (services/run_metadata_snapshot.py)."""
    from ..models.run_metadata import RunMetadata
    from ..services import experiment_info
    identifier = str(snapshot.get('Identifier') or '').removeprefix('urn:uuid:')
    row = RunMetadata(run_number=number, start_time=_time(snapshot.get('Start Time')),
                      identifier=identifier if experiment_info.is_identifier(identifier) else experiment_info.mint(),
                      doi=snapshot.get('DOI'), notes=snapshot.get('Notes'), flag=snapshot.get('Flag') or 'unknown',
                      target_name=snapshot.get('Target Name'), run_type=snapshot.get('Run Type'),
                      accumulated_charge=snapshot.get('Accumulated Charge'), user_id=snapshot.get('User ID'),
                      username=snapshot.get('User'), terminal_voltage=snapshot.get('Terminal Voltage'),
                      probe_voltage=snapshot.get('Probe Voltage'))
    parameters = {}
    for item in snapshot.get('Parameters') or []:
        if isinstance(item, dict) and item.get('Key'):
            entry = {'value': item.get('Value'), 'label': item.get('Label') or item['Key'], 'type': item.get('Type')}
            entry.update({k.lower(): item[k] for k in ('Unit', 'Description', 'Term') if item.get(k)})
            parameters[item['Key']] = entry
    row.parameters = json.dumps(parameters, ensure_ascii=False) if parameters else None
    acquisition = snapshot.get('Acquisition') if isinstance(snapshot.get('Acquisition'), dict) else {}
    row.set_board_info(acquisition.get('Boards'))
    row.set_software_versions(acquisition.get('Software'))
    row.sync_mode = acquisition.get('Synchronisation')
    return row, _time(snapshot.get('Stop Time')), snapshot.get('Stopped By') or 'server'


def _orphans(rows, running_run) -> List[str]:
    """Run folders with no record: a start the server did not get through, or
    a database that lost the run."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from ..services import experiment_info
    from ..services.run_metadata_snapshot import METADATA_FILENAME
    done = []
    try:
        names = os.listdir(DATA_DIR)
    except OSError:
        return done
    for name in names:
        if not (name.startswith('run') and name[3:].isdigit()):
            continue
        number = int(name[3:])
        directory = os.path.join(DATA_DIR, name)
        if number in rows or number == running_run or not os.path.isdir(directory):
            continue
        entries = [os.path.join(directory, e) for e in os.listdir(directory)]
        # Empty, or only the settings copied at a start that then failed: not a run.
        if not entries or not holds_run_files(directory):
            continue
        snapshot = _readable_json(os.path.join(directory, METADATA_FILENAME))
        if isinstance(snapshot, dict) and snapshot.get('Run Number') == number:
            row, end, stopped_by = _rebuilt(number, snapshot)
            note, said = REBUILT_NOTE, f'run {number}: record rebuilt from its metadata.json'
        else:
            # Not the copied settings (copy2 keeps their old times): the run's own files.
            own = [e for e in entries if not COPIED_AT_START.match(os.path.basename(e))]
            times = [os.path.getmtime(e) for e in (own or entries)]
            row = RunMetadata(run_number=number, start_time=datetime.fromtimestamp(min(times)),
                              identifier=experiment_info.mint())
            end, stopped_by = datetime.fromtimestamp(max(times)), 'server'
            note, said = ORPHAN_NOTE, f'run {number}: record made for its files'
        db.session.add(row)
        close.close_record(row, end_time=end or datetime.fromtimestamp(max(map(os.path.getmtime, entries))),
                           stopped_by=stopped_by, note=note)
        rows[number] = row
        done.append(said)
    return done


def finish_interrupted_runs(running_run=None) -> List[str]:
    """The closed runs' missing charge, roi.json note and damaged
    metadata.json, and the folders with no record. Answers what was done."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from ..services.roi_analysis import ROI_FILE
    from .files import ROI_HISTORY_FILE
    from ..services.run_metadata_snapshot import METADATA_FILENAME, sync_run_metadata_file
    done: List[str] = []
    rows = {r.run_number: r for r in RunMetadata.query.all()}
    # First the folders with no record: they get their charge below too.
    orphans = _orphans(rows, running_run)
    changed = []
    for number, row in rows.items():
        directory = run_dir(number)
        if number == running_run or row.end_time is None or not os.path.isdir(directory):
            continue
        touched = False
        # A charge of None is right for a run no current module measured: only
        # a current.txt with readings means a charge was measured and lost.
        if (row.accumulated_charge is None and NO_CHARGE_NOTE not in (row.notes or '')
                and os.path.isfile(os.path.join(directory, 'current.txt')) and _store_charge(row, NO_CHARGE_NOTE)):
            touched = True
            done.append(f'run {number}: charge integrated from current.txt')
        if (not os.path.isfile(os.path.join(directory, ROI_FILE))
                and os.path.isfile(os.path.join(directory, ROI_HISTORY_FILE))
                and _had_rois(directory) and NO_ROI_NOTE not in (row.notes or '')):
            close.append_note(row, NO_ROI_NOTE)
            touched = True
            done.append(f'run {number}: no roi.json, noted')
        metadata = os.path.join(directory, METADATA_FILENAME)
        # Only runs changed here, a metadata.json cut short, and one older than
        # its record (written at the start, its stop could not be written). A
        # run with none is left alone: an archive from before metadata.json.
        snapshot = _readable_json(metadata) if os.path.isfile(metadata) else {}
        if touched or snapshot is None or (isinstance(snapshot, dict) and 'Stop Time' in snapshot
                                           and not snapshot['Stop Time']):
            changed.append((row, touched))
    if changed:
        db.session.commit()
        for row, touched in changed:
            # A read-only run directory (an archive) is not written, nor reported.
            if not os.access(run_dir(row.run_number), os.W_OK):
                logger.info(f'Run {row.run_number}: its directory is read-only; metadata.json not rewritten')
                continue
            if sync_run_metadata_file(row) and not touched:
                done.append(f'run {row.run_number}: metadata.json written again')
    return orphans + done


def _legacy_overwrite_notes() -> List[str]:
    """data/runN.overwriting.json of a version that marked overwrites: removed,
    no data touched (overwrites are archived at once now)."""
    done = []
    for path in glob.glob(os.path.join(DATA_DIR, 'run*.overwriting.json')):
        logger.warning(f'{path} is left by an older version: removed; no run was changed')
        try:
            os.remove(path)
            done.append(f'{os.path.basename(path)} removed')
        except OSError as e:
            logger.error(f'{path} could not be removed: {e}')
    return done


def recover(daq) -> List[str]:
    """Everything above, once, at start. Answers what was done."""
    from app import db
    done: List[str] = []
    closed = close_left_open(daq)
    if closed is not None:
        done.append(f'run {closed} closed')
    from ..models.run_metadata import RunMetadata
    recorded = {n for (n,) in RunMetadata.query.with_entities(RunMetadata.run_number).all()}
    for step in (_legacy_overwrite_notes,
                 lambda: finish_interrupted_runs(daq.get_run_number() if daq.is_running() else None)):
        try:
            done += step()
        except Exception as e:
            logger.error(f'What the last server left of its runs could not all be finished: {e}', exc_info=True)
            db.session.rollback()
    try:
        # Above the runs given a record here, so the first Start does not ask to overwrite one.
        new = {n for (n,) in RunMetadata.query.with_entities(RunMetadata.run_number).all()} - recorded
        if new and max(new) >= int(daq.get_run_number() or 0):
            daq.set_run_number(records.next_free_run(max(new) + 1))
            done.append(f'next run number moved to {daq.get_run_number()}')
        from sqlalchemy import func
        raised = daq.raise_run_number_floor(db.session.query(func.max(RunMetadata.run_number)).scalar())
        if raised is not None:
            done.append(f'next run number raised to {raised}')
    except Exception as e:
        logger.error(f'The next run number could not be checked against the recorded runs: {e}')
    if done:
        logger.warning('After the last server stopped: ' + '; '.join(done))
    return done
