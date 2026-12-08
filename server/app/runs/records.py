"""
Run records (the RunMetadata rows): made at a start, their notes and labels
changed under one lock, their charge stored by one writer, and the one rule
for whether a run number is taken.
"""
import logging
import os
import threading
import time
from datetime import datetime

from .directories import holds_run_files, run_dir

logger = logging.getLogger(__name__)

# Every read-modify-write of a run's notes, labels or parameters (the editor,
# quick notes, the charge and the closing notes) holds this, so none is lost.
lock = threading.Lock()

# A run's labels the next run continues with after an automatic restart (the
# experiment's carry-over run parameters aside: services/run_fields.py).
CARRIED_OVER_FIELDS = ('target_name', 'run_type')

# The input that carries the integrated beam current; set by the current
# routes (the startup recovery integrates a run's current.txt on it).
charge_channel = lambda: 0  # noqa: E731


def run_exists(run_number: int) -> bool:
    """A run is there when its directory holds run files (not only the
    settings a failed start copied) or its record is finished. Needs an
    application context."""
    from ..models.run_metadata import RunMetadata
    directory = run_dir(run_number)
    if os.path.isdir(directory) and holds_run_files(directory):
        return True
    record = RunMetadata.query.filter_by(run_number=int(run_number)).first()
    return record is not None and record.end_time is not None


def next_free_run(first: int) -> int:
    """The first number from `first` on with no record and no run files: the
    run after one that stopped (or the next free one after it), and what
    Start offers instead of an overwrite. A number set back continues its
    own series. Needs an application context."""
    from ..models.run_metadata import RunMetadata
    number = int(first)
    try:
        taken = {n for (n,) in RunMetadata.query.with_entities(RunMetadata.run_number)
                 .filter(RunMetadata.run_number >= number).all()}
    except Exception as e:
        logger.error(f'Could not read the recorded run numbers: {e}')
        taken = set()
    while number in taken or holds_run_files(run_dir(number)):
        number += 1
    return number


def create_record(run_number, *, provenance, by=(None, None), carry_over=None, notes=None) -> None:
    """The record of a run that has just started. provenance: (boards,
    software versions, sync mode) of the open boards. carry_over: labels and,
    under 'parameters', the run parameters it continues with. Needs an
    application context. Raises when the record could not be stored: a run
    without a record is invisible."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from ..services import experiment_info, run_fields
    from ..services.run_metadata_snapshot import sync_run_metadata_file
    boards, versions, sync_mode = provenance
    try:
        row = RunMetadata(run_number=run_number, start_time=datetime.now(), user_id=by[0], username=by[1],
                          identifier=experiment_info.mint())
        db.session.add(row)
        carry_over = dict(carry_over or {})
        parameters = carry_over.pop('parameters', None)
        for field, value in carry_over.items():
            setattr(row, field, value)
        if parameters:
            try:
                run_fields.apply(row, parameters)
            except run_fields.RunFieldError as e:
                # The list changed between the two runs: start without them.
                logger.warning(f'Run {run_number} starts without its carried-over parameters: {e}')
        row.notes = notes or None
        row.set_board_info(boards)
        row.set_software_versions(versions)
        row.sync_mode = sync_mode
        db.session.commit()
        sync_run_metadata_file(row)
    except Exception as e:
        logger.error(f'Could not record run {run_number} metadata: {e}', exc_info=True)
        db.session.rollback()
        raise


def carried_over(run_number):
    """(carry_over, (user_id, username)) of a run another one continues."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from ..services import accounts, run_fields
    try:
        old = RunMetadata.query.filter_by(run_number=run_number).first()
        if old is None:
            return {}, (None, None)
        carry = {f: getattr(old, f) for f in CARRIED_OVER_FIELDS if getattr(old, f) is not None}
        carry['parameters'] = run_fields.carried_over(old)
        return carry, (old.user_id, accounts.run_username(old))
    except Exception as e:
        logger.error(f'Could not read run {run_number} metadata: {e}')
        db.session.rollback()
        return {}, (None, None)


def append_note(app, run_number, note: str) -> bool:
    """Append a line to a saved run's notes, from any thread."""
    from app import db
    from ..models.run_metadata import RunMetadata
    from ..services.run_metadata_snapshot import sync_run_metadata_file
    if run_number is None or app is None:
        return False
    with app.app_context(), lock:
        row = RunMetadata.query.filter_by(run_number=int(run_number)).first()
        if row is None:
            return False
        row.notes = f'{row.notes}\n{note}' if row.notes else note
        db.session.commit()
        sync_run_metadata_file(row)
    return True


def set_charge(app, run_number, charge, uncovered_s: float = 0.0, write_file: bool = True) -> bool:
    """Store a run's accumulated charge (None: not measured): the one writer.
    Time with no reading of the current monitor is not in the charge; the
    notes say how much. A busy database is tried again before giving up.
    Answers whether it was stored. In that app's context already, its
    session is used (a second one would wait for the first's open write)."""
    from contextlib import nullcontext
    from flask import current_app, has_app_context
    from app import db
    from ..models.run_metadata import RunMetadata
    from ..services.run_metadata_snapshot import sync_run_metadata_file
    if run_number is None or app is None:
        return False
    here = has_app_context() and current_app._get_current_object() is app
    context = (lambda: nullcontext()) if here else app.app_context
    for attempt in range(3):
        try:
            with context(), lock:
                row = RunMetadata.query.filter_by(run_number=int(run_number)).first()
                if row is None:
                    return False
                row.accumulated_charge = charge
                note = (f'[charge] The beam current monitor gave no reading for {uncovered_s:.0f} s of '
                        f'this run: that time is not in the accumulated charge.')
                if charge is not None and uncovered_s >= 1.0 and note not in (row.notes or ''):
                    logger.warning(f'Run {run_number}: {note}')
                    row.notes = f'{row.notes}\n{note}' if row.notes else note
                db.session.commit()
                if write_file:
                    sync_run_metadata_file(row)
            return True
        except Exception as e:
            try:
                with context():
                    db.session.rollback()
            except Exception:
                pass
            if attempt == 2:
                logger.error(f'Run {run_number}: the accumulated charge ({charge} µC) could not be stored: {e}. '
                             f'It can be integrated again from the run\'s current.txt.')
            else:
                time.sleep(0.5 * (attempt + 1))
    return False
