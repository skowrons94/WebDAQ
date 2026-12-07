# app/routes/experiment.py
import os
import logging
import functools
import threading
from datetime import datetime

from flask import Blueprint, request, jsonify
from app import db

from ..models.run_metadata import RunMetadata
from ..utils.jwt_utils import (jwt_required_custom, get_current_user, current_account,
                               experiment_admin_required, current_token)
from ..services import accounts
from ..services import run_fields
from ..utils.times import local_iso
from ..services import experiment_info
from ..services.daq_manager import get_daq_manager, BoardConfigError
from ..services.spy_manager import get_spy_manager
from ..services.caen_acquisition import get_caen_acquisition
from ..services.run_metadata_snapshot import sync_run_metadata_file
# Module-level helpers that read synchronisation straight from the board configs.
from ..services import caen_acquisition
from ..services import sync_chain
from ..services import run_data
from ..services import demo
from ..services import driver_runs
from ..hardware.daq import registry as daq_drivers
from ..services.daq_manager import outside_start_and_stop

# SQLite's INTEGER is 64 bits; nothing near it is a run number.
MAX_RUN_NUMBER = 2**31 - 1


def _run_number(value):
    """The run number a request names, or None when it names none."""
    if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 <= number <= MAX_RUN_NUMBER else None

logger = logging.getLogger(__name__)

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

# The Graphite/Carbon target for the independent rate publisher is read from
# conf/stats.json by caen_acquisition (see _graphite_from_stats).

bp = Blueprint('experiment', __name__)

# One start, stop or auto-restart at a time. Two Start requests arriving
# together (a double click, two browsers) used to configure a second
# acquisition under the one already starting: both reported success, and the
# coincidences failed until the next stop.


def _busy_running(what):
    return jsonify({'message': f'A run is going: {what} can be changed once it has stopped.'}), 409


STOP_WAIT_S = 60


def _between_runs(what: str):
    """For a route that changes what the next run is (its number, whether it
    saves, the size limit, the boards): refused while a run is going, and also
    while a start, stop or automatic restart is under way (the run lock is
    held then and is_running() can read False for seconds)."""
    def wrap(view):
        @functools.wraps(view)
        def guarded(*args, **kwargs):
            global _changing
            if not _run_lock.acquire(blocking=False):
                # Say what holds it: a run going, another of these changes,
                # or a start or stop.
                if daq_mgr.is_running():
                    return _busy_running(what)
                other = _changing
                if other:
                    message = f'Another change ({other}) is being made: try again in a moment.'
                    return jsonify({'message': message, 'code': 'busy'}), 409
                return _busy()
            try:
                if daq_mgr.is_running():
                    return _busy_running(what)
                _changing = what
                return view(*args, **kwargs)
            finally:
                _changing = None
                _run_lock.release()
        return guarded
    return wrap


# What a _between_runs change holding the run lock is changing, for the
# refusal of a second one at the same moment.
_changing = None


def _busy():
    return jsonify({'message': 'A start or stop is already in progress — wait a moment.', 'code': 'busy'}), 409


# Initialize managers (acquisition runs in-process via caendaq)
daq_mgr = get_daq_manager(test_flag=TEST_FLAG)
# Start, stop, auto-restart and reset change the run one at a time. The lock is
# the DAQ manager's, so a reset from Troubleshoot waits for it too.
_run_lock = daq_mgr.run_lock
spy_mgr = get_spy_manager(test_flag=TEST_FLAG)
caen_acq = get_caen_acquisition(test_flag=TEST_FLAG)


def set_flask_app(app):
    """Store Flask app reference for use in background threads (e.g., auto-restart)."""
    daq_mgr.flask_app = app


# Operator-entered run parameters that stay true across an automatic restart:
# the beam, target and settings did not change because a board failed.
# What every run has; the experiment's own parameters are in services/run_fields.py.
CARRIED_OVER_FIELDS = run_data.CARRIED_OVER_FIELDS


def record_run_start(run_number, boards, user_id=None, notes=None, carry_over=None, username=None):
    """
    Create or reset a run's metadata row when the run starts, with the hardware
    and software provenance captured from the open boards. Needs an application
    context. Never raises: a thin record must not stop a run.

    carry_over: {field: value} from the run it continues: CARRIED_OVER_FIELDS,
    and under 'parameters' the experiment's carry-over run parameters.
    """
    # Hardware + software provenance, captured now that the boards are open
    # and configured, so the record describes the run as it actually ran.
    try:
        boards_snapshot = caen_acq.board_info_all()
        versions_snapshot = caen_acq.software_versions()
    except Exception as e:
        logger.error(f"Could not capture acquisition provenance: {e}", exc_info=True)
        boards_snapshot, versions_snapshot = [], {}
    sync_mode = caen_acq.sync_mode(boards)

    try:
        run_metadata = RunMetadata.query.filter_by(run_number=run_number).first()
        if not run_metadata:
            run_metadata = RunMetadata(
                run_number=run_number,
                start_time=datetime.now(),
                user_id=user_id,
                username=username,
                # What the run is called outside this directory, from now on.
                identifier=experiment_info.mint()
            )
            db.session.add(run_metadata)
        else:
            # The run is overwritten: what was written about the old one (its
            # notes, flag, charge) must not end up on the new data. The old
            # notes stay in the server log, in case they were wanted.
            if run_metadata.notes:
                logger.warning(f"Run {run_number} overwritten; its notes were: {run_metadata.notes!r}")
            # Its labels too: a start from a script (or a label request that
            # fails) must not file the new data under the old target.
            run_data.reset_record(run_metadata, user_id=user_id, username=username)
            run_metadata.start_time = datetime.now()
        carry_over = dict(carry_over or {})
        parameters = carry_over.pop('parameters', None)
        for field, value in carry_over.items():
            setattr(run_metadata, field, value)
        if parameters:
            try:
                run_fields.apply(run_metadata, parameters)
            except run_fields.RunFieldError as e:
                # The list changed between the two runs: start without them.
                logger.warning(f"Run {run_number} starts without its carried-over parameters: {e}")
        if notes:
            run_metadata.notes = notes
        run_metadata.set_board_info(boards_snapshot)
        run_metadata.set_software_versions(versions_snapshot)
        run_metadata.sync_mode = sync_mode
        db.session.commit()
        sync_run_metadata_file(run_metadata)
        # The overwrite is done: its record is the new run's.
        daq_mgr.overwrite_done(run_number)
    except Exception as e:
        # Non-fatal: the run itself is fine, but say why the record is thin.
        logger.error(f"Could not record run {run_number} metadata: {e}", exc_info=True)
        db.session.rollback()


def perform_auto_restart(board_id: str, failure_type: str) -> None:
    """
    Perform auto-restart when board failure is detected.
    This function is called from a dedicated restart thread (not the monitoring thread).

    A run started from the browser is more than the acquisition: the browser
    also points the beam-current recording and stats.csv at the run and fills in
    its target and voltages. No browser takes part here, so this does all of it,
    or the new run's current, charge and stats would land in the failed run.
    Grafana's run-linked alerts are left alone: they are active for the failed
    run and stay correct, active, for the one that replaces it.

    Args:
        board_id: ID of the failed board
        failure_type: Description of the failure type
    """
    logger.info(f"Performing auto-restart due to {failure_type} on board {board_id}")

    # Get the Flask app reference from the daq_manager singleton
    app = daq_mgr.flask_app
    if app is None:
        logger.error("Flask app reference not set on daq_manager - cannot auto-restart")
        return

    # Imported here: route modules import each other only at call time.
    from . import current as current_routes
    from .stats import stats_manager

    # We need to create an app context since this runs in a background thread
    with _run_lock, app.app_context():
        # The operator may have stopped the run while this waited for the
        # lock: restarting it then would start a run nobody asked for (and
        # skip a run number).
        info = daq_mgr.get_last_restart_info() or {}
        if not daq_mgr.is_running() or info.get('run_number', daq_mgr.get_run_number()) != daq_mgr.get_run_number():
            logger.info("Auto-restart dropped: the run was stopped in the meantime")
            daq_mgr.restart_pending = False
            return
        old_stopped = False
        current_run_number = new_run_number = None
        try:
            current_run_number = daq_mgr.get_run_number()
            save_data = daq_mgr.get_save_data()
            was_recording_current = current_routes.is_recording_run()
            was_collecting_stats = bool(stats_manager.collecting)

            carry_over, user_id, username = {}, None, None
            try:
                old = RunMetadata.query.filter_by(run_number=current_run_number).first()
                if old:
                    carry_over = {f: getattr(old, f) for f in CARRIED_OVER_FIELDS
                                  if getattr(old, f) is not None}
                    carry_over['parameters'] = run_fields.carried_over(old)
                    user_id, username = old.user_id, accounts.run_username(old)
            except Exception as e:
                logger.error(f"Could not read run {current_run_number} metadata: {e}")
                db.session.rollback()

            # Stop monitoring, spy and acquisition
            daq_mgr.stop_board_monitoring()
            spy_mgr.stop_spy()
            old_stopped = True
            if not caen_acq.stop():
                _daq_problem(f'Run {current_run_number} did not stop cleanly',
                             f"Not every board stopped: {getattr(caen_acq, 'last_stop_error', '') or 'unknown error'}.",
                             run_number=current_run_number)
            data_stopped_at = caen_acq.writer_failure() if hasattr(caen_acq, 'writer_failure') else None
            daq_mgr.reacquire_digitizers()

            # Update run metadata with note about auto-stop
            if save_data:
                with _note_lock:
                    try:
                        run_metadata = RunMetadata.query.filter_by(run_number=current_run_number).first()
                        if run_metadata:
                            adopted = daq_mgr.adopt_overwritten_record(run_metadata)
                            run_metadata.end_time = datetime.now()
                            run_metadata.stopped_by = 'server'
                            # Append auto-restart note to existing notes
                            auto_note = f"[AUTO-RESTART] Run stopped due to {failure_type} on board {board_id}"
                            if run_metadata.notes:
                                run_metadata.notes = run_metadata.notes + "\n" + auto_note
                            else:
                                run_metadata.notes = auto_note
                            # Mark run as potentially bad
                            run_metadata.flag = 'bad'
                            _note_data_stopped(run_metadata, data_stopped_at)

                            db.session.commit()
                            if adopted:
                                daq_mgr.overwrite_done(current_run_number)
                            sync_run_metadata_file(run_metadata)
                            logger.info(f"Updated metadata for run {current_run_number} with auto-restart note")
                    except Exception as e:
                        logger.error(f"Error updating run metadata: {e}")
                        db.session.rollback()

            # Increment run number for next run
            if save_data:
                daq_mgr.increment_run_number()

            # Set not running state
            daq_mgr.set_running_state(False)

            # Close the failed run's current recording (storing its charge) and
            # stats.csv, as the Stop button does.
            if was_recording_current:
                try:
                    current_routes.stop_run_recording()
                except Exception as e:
                    logger.error(f"Could not stop the current recording of run {current_run_number}: {e}")
                    db.session.rollback()
            if was_collecting_stats:
                stats_manager.stop_run()
            # Its record files that could not be written are reported, as at Stop.
            if save_data:
                _report_run_records(current_run_number)

            logger.info(f"Run {current_run_number} stopped. Preparing to start new run...")

            # Small delay before starting new run
            import time
            time.sleep(2)

            # Start new run
            new_run_number = daq_mgr.get_run_number()

            # Prepare and start the new run via caendaq
            if not daq_mgr.prepare_run_start():
                logger.error("Failed to prepare run start during auto-restart")
                daq_mgr.abandon_run_start(new_run_number)
                _no_run_after_restart(current_run_number, new_run_number, 'the next run could not be prepared')
                return

            boards = daq_mgr.get_boards()
            save = daq_mgr.get_save_data()
            out_dir = f"data/run{new_run_number}"
            max_bytes = daq_mgr.get_data_size_limit() if daq_mgr.get_limit_data_size() else 0

            daq_mgr.release_digitizers()
            if not caen_acq.configure(boards, new_run_number, out_dir,
                                      max_file_bytes=max_bytes, write=save) \
               or not caen_acq.start():
                logger.error("Failed to start acquisition during auto-restart")
                daq_mgr.reacquire_digitizers()
                daq_mgr.abandon_run_start(new_run_number)
                _no_run_after_restart(current_run_number, new_run_number, 'the acquisition did not start')
                return

            # Set running state, enable the spy + board monitoring
            daq_mgr.set_running_state(True)
            spy_mgr.start_spy(daq_mgr.get_state())
            daq_mgr.start_board_monitoring()

            # The current recording and stats.csv follow the new run once it is
            # going, in the order the Start button uses (_start_run).
            if was_recording_current:
                message, status = current_routes.start_run_recording(new_run_number)
                if status != 200:
                    logger.error(f"Current recording for run {new_run_number} did not start: {message}")
            if was_collecting_stats and not stats_manager.start_run(new_run_number):
                logger.error(f"stats.csv for run {new_run_number} did not start")

            # Add new run to database, continuing the failed run's parameters
            if save:
                record_run_start(
                    new_run_number, boards, user_id=user_id, username=username, carry_over=carry_over,
                    notes=(f"[AUTO-RESTART] Automatically started after {failure_type} "
                           f"on board {board_id} in run {current_run_number}"))

            logger.info(f"Auto-restart complete. New run {new_run_number} started.")

        except Exception as e:
            logger.error(f"Error during auto-restart: {e}", exc_info=True)
            if old_stopped and not daq_mgr.is_running():
                if new_run_number is not None:
                    daq_mgr.abandon_run_start(new_run_number)
                _no_run_after_restart(current_run_number, new_run_number, f'an error: {e}')


def _no_run_after_restart(old_run, new_run, why: str) -> None:
    """The automatic restart stopped the failed run and could not start the
    next: the beam may be on with nothing taking data. Said loudly."""
    _daq_problem('Automatic restart failed: no run is going',
                 f'Run {old_run} was stopped after a board failure, and run {new_run} did not start: '
                 f'{why}. Start a run by hand.', run_number=old_run)


# Register the restart callback with the DAQ manager
daq_mgr.register_restart_callback(perform_auto_restart)

@bp.route("/experiment/start_run", methods=['POST'])
@jwt_required_custom
def start_run():
    if not _run_lock.acquire(blocking=False):
        return _busy()
    try:
        return _start_run()
    finally:
        _run_lock.release()


def _scanning():
    """A board scan opens boards one after another: no run may start, and no
    board be added, until it is over."""
    from ..services import board_scanner
    scanner = board_scanner._scanner          # made by the digitizer routes; never created here
    if scanner is not None and scanner.is_running():
        return jsonify({'message': 'A board scan is going: wait for it to finish, or cancel it.',
                        'code': 'scanning'}), 409
    return None


def _start_run():
    refused = _scanning()
    if refused:
        return refused
    unconfirmed = daq_mgr.unconfirmed_boards()
    if unconfirmed:
        names = ', '.join(f"{b.get('name', 'board')} {b.get('id')}" for b in unconfirmed)
        return jsonify({'message': f'Check the boards on the Boards page: rebuilt after a damaged settings '
                                   f'file ({names}). Confirm them there before a run.',
                        'code': 'boards_unconfirmed'}), 409
    if daq_mgr.settings_unconfirmed():
        return jsonify({'message': 'The DAQ settings were unreadable and had no good copy: Save is off and the '
                                   'file size limit is reset. Set Save (on or off) and the size limit again, '
                                   'then start.',
                        'code': 'settings_unconfirmed'}), 409
    # Check if DAQ is already running
    if daq_mgr.is_running():
        return jsonify({'message': 'A run is already going'}), 409
    
    if int(daq_mgr.get_run_number()) > MAX_RUN_NUMBER:
        return jsonify({'message': f'The run number is above {MAX_RUN_NUMBER}. Set a lower one.'}), 409

    # Check if there are boards configured
    boards = daq_mgr.get_boards()
    if len(boards) == 0:
        return jsonify({'message': 'No boards are configured. Add one on the Boards page.'}), 404

    # Real and simulated boards never take data together, and simulated ones
    # only in demo mode (services/demo.py).
    # Nor do boards of different drivers, unless each can run on its own
    # clock; and a board whose driver is not installed cannot take data.
    refusal = demo.run_refusal(boards) or driver_runs.run_refusal(boards)
    if refusal:
        return jsonify({'message': refusal}), 409
    # Save "coincidences" that cannot be done: refused, with why.
    if daq_mgr.get_save_data():
        why = caen_acq.coincidences_only_refusal(boards)
        if why:
            return jsonify({'message': f'Save is "coincidences", but {why}. '
                                       f'Fix that, or set Save to "binary".', 'code': 'coincidences_only'}), 409

    # A saved run under a number that already holds data or a finished record
    # replaces them (the old files are moved aside, the record rewritten):
    # only on purpose, from the overwrite question (body {"overwrite": true}).
    # A number reset by a damaged settings file once let the next run replace
    # run 0 without a word.
    if daq_mgr.get_save_data():
        body = request.get_json(silent=True) or {}
        if body.get('overwrite') is not True:
            number = int(daq_mgr.get_run_number())
            if daq_mgr.run_exists(number):
                return jsonify({'message': f'Run {number} already exists. Set the next run number above '
                                           f'the last run, or confirm overwriting run {number}.',
                                'code': 'run_exists', 'run': number}), 409

    # Prepare for run start (creates the run directory when saving)
    if not daq_mgr.prepare_run_start():
        # The directory may already be claimed (and an earlier run set aside):
        # given back, as after a failed configure or start.
        daq_mgr.abandon_run_start(daq_mgr.get_run_number())
        return jsonify({'message': 'Failed to prepare run start'}), 500

    run = daq_mgr.get_run_number()
    save = daq_mgr.get_save_data()
    out_dir = f"data/run{run}"
    max_bytes = daq_mgr.get_data_size_limit() if daq_mgr.get_limit_data_size() else 0

    # Hand the boards over to caendaq (release the daq_manager's probe
    # connections so caendaq can open the digitizers), then configure + start.
    daq_mgr.release_digitizers()
    if not caen_acq.configure(boards, run, out_dir, max_file_bytes=max_bytes, write=save):
        daq_mgr.reacquire_digitizers()
        daq_mgr.abandon_run_start(run)
        return jsonify({'message': 'Failed to configure acquisition'}), 500
    if not caen_acq.start():
        daq_mgr.reacquire_digitizers()
        daq_mgr.abandon_run_start(run)
        return jsonify({'message': 'Failed to start acquisition'}), 500

    # Set running state and enable the on-demand spy.
    daq_mgr.set_running_state(True)
    spy_mgr.start_spy(daq_mgr.get_state())
    # Watch caendaq's board-FAIL signal (drives Telegram alerts + auto-restart).
    daq_mgr.start_board_monitoring()

    # Add run to database if saving data: the number and the choice the run
    # was started with, not re-read (nothing may change them meanwhile, but
    # the record must name the directory the data went to).
    if save:
        account = current_account()
        record_run_start(run, boards, user_id=account.id, username=account.username)
        warnings = _start_run_records(run)
    else:
        warnings = []

    return jsonify({'message': 'Run started successfully!', 'warnings': warnings}), 200


def _start_run_records(run_number):
    """The beam current and stats.csv of a saved run. Nothing already started
    for this run is started again (its log would be opened twice), and neither
    can fail the run. Returns what did not start, in words."""
    warnings = []
    try:
        from . import current as current_routes
        if not (current_routes.running and current_routes.current_accumulating_run_number == int(run_number)):
            message, status = current_routes.start_run_recording(run_number)
            logger.info(f'Beam current for run {run_number}: {message}')
            kind = (getattr(current_routes, 'settings', None) or {}).get('module_type', 'tetramm')
            if status >= 400 or (message != 'Acquisition started' and kind != 'none'):
                warnings.append('beam current is not recorded')
    except Exception as e:
        logger.warning(f'Beam current recording for run {run_number} not started: {e}')
        warnings.append('beam current is not recorded')
    try:
        from .stats import stats_manager
        if not (stats_manager.collecting and stats_manager.current_run_number == int(run_number)):
            # A refusal is said, not swallowed: the run would go on with no stats.csv.
            if not stats_manager.start_run(int(run_number)):
                logger.warning(f'stats.csv for run {run_number} not started (see the server log)')
                warnings.append('metrics are not recorded')
    except Exception as e:
        logger.warning(f'stats.csv for run {run_number} not started: {e}')
        warnings.append('metrics are not recorded')
    return warnings


def _note_data_stopped(run_metadata, data_stopped_at) -> None:
    """A run whose data file stopped being written (a full disk) says when, in
    its notes: the charge covers the whole run, the data do not."""
    if not data_stopped_at:
        return
    note = (f'[Its data stopped being written at '
            f'{datetime.fromtimestamp(data_stopped_at).strftime("%Y-%m-%d %H:%M:%S")} '
            f'(the data file could not be written: a full disk?). The charge is that of '
            f'the whole run, also the time with no data.]')
    run_metadata.notes = (f"{run_metadata.notes.rstrip()}\n\n{note}\n"
                          if run_metadata.notes else f"{note}\n")


def _report_run_records(stopped_run) -> str:
    """The record files of a saved run that just ended (roi.json, stats.csv,
    metadata.json, ...) that could not be written: metadata.json is tried once
    more, what the board monitor has not reported yet is alerted once, and the
    list is returned in words ('' when all were written). The same for every
    way a run ends."""
    from ..services import run_records
    unreported = run_records.pending(stopped_run)
    missing = run_records.take(stopped_run)
    if 'metadata.json' in missing:
        # The directory may be writable again: tried once more.
        try:
            row = RunMetadata.query.filter_by(run_number=stopped_run).first()
            if row is not None:
                sync_run_metadata_file(row)
                if os.path.isfile(os.path.join('data', f'run{stopped_run}', 'metadata.json')):
                    missing.pop('metadata.json', None)
                    unreported.pop('metadata.json', None)
        except Exception as e:
            logger.error(f'Run {stopped_run}: metadata.json still not written: {e}')
    if unreported:
        said = run_records.describe(unreported)
        _daq_problem(f'Run {stopped_run}: files not written',
                     f'These files of run {stopped_run} could not be written: {said}. '
                     f'Check that data/run{stopped_run} is writable and the disk is not full.',
                     run_number=stopped_run)
    return run_records.describe(missing) if missing else ''

@bp.route("/experiment/stop_run", methods=['POST'])
@jwt_required_custom
def stop_run():
    # A stop waits for a start or stop already going: two people pressing Stop
    # at once then get "Run stopped" and "No run is going", not an error.
    if not _run_lock.acquire(timeout=STOP_WAIT_S):
        return _busy()
    try:
        return _stop_run()
    finally:
        _run_lock.release()


def _daq_problem(subject: str, failure: str, run_number=None, lines=None) -> None:
    """Something left the acquisition in a state nobody chose (a stop that did
    not stop every board, an automatic restart that did not start, data that
    stopped being written): an alert and a Problem entry in the logbook."""
    from ..services import run_records
    run_records.report_problem(subject, failure, run_number=run_number, lines=lines)


def _stop_run():
    if not caen_acq.is_running() and not daq_mgr.is_running():
        # Stopped already, most often from another page: say so, and do not
        # let that page announce a stop of its own.
        return jsonify({'message': 'No run is going', 'code': 'not_running'}), 409

    # Stop monitoring + spy, then the acquisition, then return the boards to the
    # daq_manager's probe connections.
    daq_mgr.stop_board_monitoring()
    spy_mgr.stop_spy()
    # A backend that did not stop is reported, but the run is still ended
    # here: its record closed and the number moved on, so the next run cannot
    # write into this run's directory. Leaving it "running" would block every
    # Stop and Start until a reset, which is what the operator then needs.
    stop_problem = '' if caen_acq.stop() else (getattr(caen_acq, 'last_stop_error', '') or 'unknown error')
    if stop_problem:
        _daq_problem(f'Run {daq_mgr.get_run_number()} did not stop cleanly',
                     f'Not every board stopped: {stop_problem}. Use Reset acquisition before the next run.',
                     run_number=daq_mgr.get_run_number())
    # The data file could not be written any more (a full disk): the run took
    # no data from then on. Said in the answer (the board monitor raised the
    # alarm when it happened).
    data_stopped_at = caen_acq.writer_failure() if hasattr(caen_acq, 'writer_failure') else None
    stopped_run = daq_mgr.get_run_number()
    saved_run = daq_mgr.get_save_data()
    # Update run metadata in database
    if daq_mgr.get_save_data():
        run_number = daq_mgr.get_run_number()
        try:
            run_metadata = RunMetadata.query.filter_by(run_number=run_number).first()
            if run_metadata:
                adopted = daq_mgr.adopt_overwritten_record(run_metadata)
                run_metadata.end_time = datetime.now()
                account = current_account()
                run_metadata.stopped_by = account.username if account is not None else 'server'
                _note_data_stopped(run_metadata, data_stopped_at)
                db.session.commit()
                if adopted:
                    daq_mgr.overwrite_done(run_number)
                sync_run_metadata_file(run_metadata)
        except Exception as e:
            # Never fail the stop over metadata, but do not lose the reason
            # either — a silent pass here once hid a missing DB migration.
            logger.error(f"Failed to write run {run_number} metadata: {e}", exc_info=True)
            db.session.rollback()

    # Increment run number if we saved data
    if daq_mgr.get_save_data():
        daq_mgr.increment_run_number()

    # Set not running state. This also ends the run's charge integration, so
    # it comes straight after the acquisition stopped: reopening the boards
    # below takes a few seconds that are no part of the run.
    daq_mgr.set_running_state(False)

    # The run's stats.csv and current log end with it, whoever stopped it:
    # the browser closes them after its Stop, but a stop from a script, the
    # API or another page used to leave them writing into this run's files
    # through the next run. (Closing twice is harmless.)
    from . import current as current_routes
    from .stats import stats_manager
    try:
        if stats_manager.collecting:
            stats_manager.stop_run()
    except Exception as e:
        logger.error(f"Closing the run's stats.csv failed: {e}")
    try:
        if current_routes.is_recording_run():
            current_routes.stop_run_recording()
    except Exception as e:
        logger.error(f"Closing the run's current log failed: {e}")

    # Retries inside: the boards were closed by caendaq a moment ago and a CAEN
    # link is not always ready to be reopened that fast. Say which ones stayed
    # shut — they are the boards that will read "Disconnected" on the dashboard,
    # and "Reset acquisition" is what reopens them.
    reacquired = daq_mgr.reacquire_digitizers()
    still_closed = [bid for bid, ok in reacquired.items() if not ok]
    if still_closed:
        logger.warning(
            f"Run stopped, but board(s) {', '.join(still_closed)} did not reopen. "
            "They will show as disconnected until 'Reset acquisition' is used.")

    warnings = []
    if stop_problem:
        warnings.append(f'not every board stopped ({stop_problem}): use Reset acquisition')
    if data_stopped_at:
        warnings.append('its data stopped being written at '
                        f'{datetime.fromtimestamp(data_stopped_at).strftime("%H:%M:%S")} '
                        '(the data file could not be written: is the disk full?)')
    # Its record files (roi.json, roi_history.csv, stats.csv, metadata.json,
    # the coincidence summary): any that could not be written is said.
    if saved_run:
        said = _report_run_records(stopped_run)
        if said:
            warnings.append(f'these files could not be written: {said}')
    if warnings:
        message = ('Run stopped, but not every board stopped.' if stop_problem
                   else 'Run stopped, with problems.')
        return jsonify({'message': message, 'warnings': warnings}), 200
    return jsonify({'message': 'Run stopped successfully!'}), 200

@bp.route("/experiment/add_note", methods=['POST'])
@jwt_required_custom
def add_note():
    data = request.get_json(silent=True) or {}
    run_number = _run_number(data.get('run_number'))
    note = data.get('note')
    if run_number is None or not isinstance(note, str):
        return jsonify({'message': 'A run_number and a note are required.'}), 400
    
    with _note_lock:
        run_metadata = RunMetadata.query.filter_by(run_number=run_number).first()
        if run_metadata:
            run_metadata.notes = note
            db.session.commit()
            sync_run_metadata_file(run_metadata)
            return jsonify({'message': 'Note added successfully'}), 200
    return jsonify({'message': 'Run not found', 'code': 'run_not_found'}), 404

# Appends are read-modify-write on one text field: serialised here so two
# shifters adding a note at the same moment both keep theirs.
_note_lock = daq_mgr.notes_lock
# The same for a run's name, type and parameters.
_metadata_lock = threading.Lock()


def _username(run):
    """Who started this run (a RunMetadata), by name."""
    return accounts.run_username(run)


@bp.route("/experiment/append_run_note", methods=['POST'])
@jwt_required_custom
def append_run_note():
    """Add one line to a run's notes, stamped "[22 Oct 02:10 author]" with the
    server's time; the author is the name typed by the shifter, else the
    account. Returns the notes as they now are."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': 'Expected a JSON object'}), 400
    text = str(data.get('text') or '').strip()[:5000]
    if not text:
        return jsonify({'message': 'The note is empty'}), 400
    run_number = _run_number(data.get('run_number'))
    if run_number is None:
        return jsonify({'message': 'run_number must be a number'}), 400
    account = current_account().username or ''
    author = str(data.get('author') or '').strip()[:40] or account
    # A typed name (a shared shift account) keeps the account beside it, so
    # who wrote the note can always be traced.
    # (A script's API token signs as the script.)
    if account and current_token() is None and author.casefold() != account.casefold():
        author = f'{author}, {account}'
    # The date too: a night run's notes straddle midnight.
    line = f"[{datetime.now():%d %b %H:%M}{' ' + author if author else ''}] {text}"
    with _note_lock:
        run_metadata = RunMetadata.query.filter_by(run_number=run_number).first()
        if run_metadata is None:
            return jsonify({'message': 'Run not found', 'code': 'run_not_found'}), 404
        existing = (run_metadata.notes or '').rstrip()
        run_metadata.notes = f"{existing}\n\n{line}\n" if existing else f"{line}\n"
        db.session.commit()
        sync_run_metadata_file(run_metadata)
        return jsonify({'notes': run_metadata.notes}), 200


@bp.route("/experiment/run_fields", methods=['GET'])
@jwt_required_custom
def get_run_fields():
    """The run parameters and run types of this experiment (services/run_fields.py)."""
    return jsonify({**run_fields.load_all(), 'types': list(run_fields.TYPES)}), 200


@bp.route("/experiment/run_fields", methods=['PUT'])
@jwt_required_custom
def set_run_fields():
    """Replace `fields`, `run_types`, or both. Runs already taken keep what they recorded."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not ({'fields', 'run_types'} & set(data)):
        return jsonify({'message': 'Give fields, run_types, or both.'}), 400
    try:
        saved = run_fields.save(fields=data.get('fields'), run_types=data.get('run_types'))
    except run_fields.RunFieldError as e:
        return jsonify({'message': str(e)}), 400
    return jsonify({**saved, 'types': list(run_fields.TYPES)}), 200


@bp.route("/experiment/info", methods=['GET'])
@jwt_required_custom
def get_experiment_info():
    """What this experiment says about itself, with its identifier (services/experiment_info.py)."""
    return jsonify(experiment_info.public(experiment_info.load())), 200


@bp.route("/experiment/info", methods=['PUT'])
@jwt_required_custom
def set_experiment_info():
    """Change the fields given; the others, and the identifier, stay."""
    try:
        saved = experiment_info.save(request.get_json(silent=True))
    except experiment_info.ExperimentInfoError as e:
        return jsonify({'message': str(e)}), 400
    return jsonify(experiment_info.public(saved)), 200


@bp.route("/experiment/add_run_metadata", methods=['POST'])
@jwt_required_custom
def add_run_metadata():
    """
    Label a run: its name, its type, and the experiment's run parameters.

    Body: run_number, and any of target_name, run_type and
    parameters = {key: value}. What is not named is left as it is.
    terminal_voltage and probe_voltage are also accepted at the top level, as
    they were before the parameters were the experiment's to choose.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'run_number' not in data:
        return jsonify({'message': 'run_number is required'}), 400
    run_number = _run_number(data['run_number'])
    if run_number is None:
        return jsonify({'message': 'run_number must be a number'}), 400

    labels = {}
    for key, what in (('target_name', 'The run name'), ('run_type', 'The run type')):
        if key in data:
            value = data[key]
            if value is not None and not isinstance(value, str):
                return jsonify({'message': f'{key} is text'}), 400
            value = (value or '').strip()
            if len(value) > 64:
                return jsonify({'message': f'{what} is at most 64 characters.'}), 400
            labels[key] = value or None

    fields = run_fields.load()
    known = {f['key'] for f in fields}
    parameters = data.get('parameters') or {}
    if not isinstance(parameters, dict):
        return jsonify({'message': 'parameters is an object of key and value'}), 400
    # The DOI a repository gave this run once it was deposited; '' takes it away.
    if 'doi' in data:
        try:
            labels['doi'] = experiment_info.clean_doi(data['doi'], 'The DOI of the run') or None
        except experiment_info.ExperimentInfoError as e:
            return jsonify({'message': str(e)}), 400
    parameters = dict(parameters)
    for key in run_fields.LEGACY_COLUMNS:
        if key not in data or key in parameters:
            continue
        if key in known:
            parameters[key] = data[key]
        elif data[key] not in (None, '', 0, '0'):
            # Said out loud: a script written for the two voltages would
            # otherwise be told "saved" while nothing was.
            return jsonify({'message': f'{key} is not a run parameter of this experiment. Add it '
                                       f'under Settings → Run parameters, or leave it out.'}), 400

    # Read, change and write as one step: two people labelling the same run at
    # the same moment must both keep what they entered.
    with _metadata_lock:
        db.session.expire_all()
        run_metadata = RunMetadata.query.filter_by(run_number=run_number).first()
        if not run_metadata:
            return jsonify({'message': 'Run not found', 'code': 'run_not_found'}), 404
        # One mistyped parameter must not cost the run its name, type and the
        # other parameters: the valid ones are saved, the refused ones named.
        try:
            refused = run_fields.apply_valid(run_metadata, parameters, fields)
        except run_fields.RunFieldError as e:
            db.session.rollback()
            return jsonify({'message': str(e)}), 400
        # Nothing at all saved: a plain refusal, as before.
        if refused and not labels and len(refused) == len(parameters):
            db.session.rollback()
            return jsonify({'message': next(iter(refused.values())), 'refused': refused}), 400
        for key, value in labels.items():
            setattr(run_metadata, key, value)
        db.session.commit()
        sync_run_metadata_file(run_metadata)
    if refused:
        names = {f['key']: f['label'] for f in fields}
        said = '; '.join(f"{names.get(k, k)} ({run_fields.short_reason(names.get(k, k), why)})"
                         for k, why in refused.items())
        return jsonify({'message': f'Saved, except {said}.', 'refused': refused}), 200
    return jsonify({'message': 'Run metadata added successfully'}), 200

@bp.route("/experiment/get_run_metadata/<run_number>", methods=['GET'])
@jwt_required_custom
def get_run_metadata(run_number):
    run_metadata = RunMetadata.query.filter_by(run_number=run_number).first()
    if run_metadata:
        return jsonify({
            'run_number': run_metadata.run_number,
            # What the run is called outside this directory (urn:uuid:…), and
            # the DOI it was given where it was deposited, if it was.
            'identifier': experiment_info.urn(experiment_info.run_identifier(run_metadata)),
            'doi': run_metadata.doi,
            # The stored value is the server's local wall-clock time
            # (datetime.now()). Sent as ISO with the server's offset from UTC
            # (utils/times.py): Flask's default encoder would tag it as GMT,
            # and a bare ISO string is read by a browser as ITS local time,
            # which is another moment when it sits in another time zone.
            'start_time': local_iso(run_metadata.start_time),
            'end_time': local_iso(run_metadata.end_time),
            'has_data': run_data.run_exists(run_metadata.run_number),
            'notes': run_metadata.notes,
            'target_name': run_metadata.target_name,
            'terminal_voltage': run_metadata.terminal_voltage,
            'probe_voltage': run_metadata.probe_voltage,
            'run_type': run_metadata.run_type,
            # The experiment's run parameters, each with the definition it
            # was entered under: {key: {value, label, type, unit, …}}.
            'parameters': run_fields.entries(run_metadata),
            'accumulated_charge': run_metadata.accumulated_charge,
            'user_id': run_metadata.user_id,
            'username': _username(run_metadata),
            'stopped_by': run_metadata.stopped_by,
            'flag': run_metadata.flag,
            # Acquisition provenance captured at run start (empty for older runs).
            'board_info': run_metadata.get_board_info(),
            'software_versions': run_metadata.get_software_versions(),
            # Demo or test mode: not measured data (services/demo.py).
            'simulated': demo.record_is_simulated(run_metadata.get_software_versions()),
            'sync_mode': run_metadata.sync_mode
        }), 200
    # ?missing_ok=1: "no record" is an expected answer (the poller asks about
    # the next run number, which normally has none), not an error to log.
    if request.args.get('missing_ok', '').lower() in ('1', 'true', 'yes'):
        return jsonify(None), 200
    return jsonify({'message': 'Run not found', 'code': 'run_not_found'}), 404

@bp.route("/experiment/get_run_metadata", methods=['GET'])
@jwt_required_custom
def get_all_run_metadata():
    run_metadata = RunMetadata.query.all()
    # order by run number reversed
    run_metadata = sorted(run_metadata, key=lambda x: x.run_number, reverse=True)
    # An empty database (no runs yet) is a valid state, not an error: return an
    # empty list with 200 so the client can just show "no previous runs".
    metadata = []
    experiment_info.ensure_run_identifiers(run_metadata)
    for run in run_metadata:
        metadata.append({
            'run_number': run.run_number,
            'identifier': experiment_info.urn(run.identifier),
            'doi': run.doi,
            # ISO with the server's offset (see get_run_metadata above).
            'start_time': local_iso(run.start_time),
            'end_time': local_iso(run.end_time),
            # Whether data/run<N>/ exists. A row with no end time and no data
            # is a run whose number was never used up (it saved nothing, or the
            # server stopped before it ended); the pages say so instead of
            # showing it as a finished run with no duration.
            'has_data': run_data.run_exists(run.run_number),
            'notes': run.notes,
            'target_name': run.target_name,
            'terminal_voltage': run.terminal_voltage,
            'probe_voltage': run.probe_voltage,
            'run_type': run.run_type,
            'parameters': run_fields.entries(run),
            'accumulated_charge': run.accumulated_charge,
            'user_id': run.user_id,
            'username': _username(run),
            'flag': run.flag,
            # Demo or test mode: not measured data (services/demo.py).
            'simulated': demo.record_is_simulated(run.get_software_versions()),
        })
    return jsonify(metadata), 200

# Route for adding CAEN boards
@bp.route("/experiment/add_board", methods=['POST'])
@jwt_required_custom
@_between_runs('the boards')
def add_caen():
    board_config = request.get_json()
    if not isinstance(board_config, dict):
        return jsonify({'message': 'The board to add is required.'}), 400
    refused = _scanning()
    if refused:
        return refused

    try:
        added = daq_mgr.add_board(board_config)
    except BoardConfigError as e:
        # The configuration is wrong (e.g. a duplicate board ID) — tell the
        # operator exactly what to fix rather than reporting a connection error.
        return jsonify({'message': str(e)}), 409

    if added:
        return jsonify(daq_mgr.get_boards()), 200
    # A driver says why (no file at that path, nothing listening at that
    # address); the CAEN library only that it could not connect.
    reason = getattr(daq_mgr, 'last_add_error', None)
    if isinstance(reason, str) and reason:
        if 'firmware' in reason:            # it answered: its firmware is not usable
            return jsonify({'message': reason}), 409
        return jsonify({'message': f'The board did not answer: {reason}'}), 404
    return jsonify({'message': 'Failed to connect to the board!'}), 404

# Route for removing a CAEN board
@bp.route("/experiment/remove_board", methods=['POST'])
@jwt_required_custom
@_between_runs('the boards')
def remove_caen():
    body = request.get_json(silent=True) or {}
    if body.get("id") is None or isinstance(body["id"], (dict, list)):
        return jsonify({'message': 'The id of the board to remove is required.'}), 400
    board_id = str(body["id"])
    
    if daq_mgr.remove_board(board_id):
        return jsonify(daq_mgr.get_boards()), 200
    else:
        return jsonify({'message': 'Failed to remove board'}), 404

# Route to update save data
@bp.route("/experiment/set_save_data", methods=['POST'])
@jwt_required_custom
@_between_runs('data saving')
def update_save_data():
    # Saving belongs to a run: it cannot change while one is running (stop_run
    # decides from it whether to record the end time and move the run number
    # on). The UI disables the switches then; a stale page must not slip past.
    if daq_mgr.is_running():
        return jsonify({'message': 'Data saving cannot change while a run is running: stop the run first.'}), 409
    save = (request.get_json(silent=True) or {}).get("value")
    if not isinstance(save, bool):
        return jsonify({'message': 'value must be true or false.'}), 400
    daq_mgr.set_save_data(save)
    return jsonify(daq_mgr.get_save_data())

# Route to update limit size
@bp.route("/experiment/set_limit_data_size", methods=['POST'])
@jwt_required_custom
@_between_runs('the file size limit')
def update_limit_size():
    if daq_mgr.is_running():
        return _busy_running('the file size limit')
    from ..utils import inputs
    limit_size = inputs.boolean(inputs.body(), "value", required=True, what="value")
    daq_mgr.set_limit_data_size(limit_size)
    return jsonify(daq_mgr.get_limit_data_size())

# Route to update file size limit
@bp.route("/experiment/set_data_size_limit", methods=['POST'])
@jwt_required_custom
@_between_runs('the file size limit')
def update_file_size_limit():
    if daq_mgr.is_running():
        return _busy_running('the file size limit')
    from ..utils import inputs
    data = request.get_json(silent=True)
    value = data.get("value") if isinstance(data, dict) else None
    # A whole number (the page sends one; "100" is taken too), at most 10^9:
    # 1e308 was kept as a 309-digit number.
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10 ** 9:
        return jsonify({'message': 'The size limit must be a whole number from 0 to 1000000000'}), 400
    file_size_limit = value
    daq_mgr.set_data_size_limit(file_size_limit)
    return jsonify(daq_mgr.get_data_size_limit())

# Route to get the save data
@bp.route("/experiment/get_save_data", methods=['GET'])
@jwt_required_custom
def get_save_data():
    return jsonify(daq_mgr.get_save_data())

# Route to get the limit size
@bp.route("/experiment/get_limit_data_size", methods=['GET'])
@jwt_required_custom
def get_limit_size():
    return jsonify(daq_mgr.get_limit_data_size())

# Route to get the file size limit
@bp.route("/experiment/get_data_size_limit", methods=['GET'])
@jwt_required_custom
def get_file_size_limit():
    return jsonify(daq_mgr.get_data_size_limit())

# ── Multi-board synchronisation ──────────────────────────────────────────────
# The boards can be started as a daisy chain so they share one time origin: the
# first board (lowest id) is the master and is started LAST by software, after
# every other board has been armed to wait for its RUN signal on S-IN/GPI.

@bp.route("/experiment/get_sync_settings", methods=['GET'])
@jwt_required_custom
def get_sync_settings():
    """How the boards are synchronised, and what would stop the chain starting.

    The chain model and its checks live in services/sync_chain.py, next to the
    explanation of how caendaq starts a synchronised run.
    """
    # The CAEN daisy chain: an SIS3316 is not part of it (it starts on its own).
    # Nor is a board of any other driver.
    status = sync_chain.chain_status([b for b in daq_mgr.get_boards()
                                      if daq_drivers.driver_key(b) == daq_drivers.CAEN])
    # Boards of different drivers share no clock: said wherever the
    # synchronisation is shown.
    status['mixed_drivers_notice'] = driver_runs.mixed_notice(daq_mgr.get_boards())
    return jsonify(status)


@bp.route("/experiment/board_info", methods=['GET'])
@jwt_required_custom
def get_live_board_info():
    """Full CAEN board identity + acquisition registers for the current run.

    Only populated while a run is configured (that is when the digitizers are
    open); otherwise `boards` is empty and only the software versions are known."""
    return jsonify({
        'boards': caen_acq.board_info_all(),
        'software': caen_acq.software_versions(),
        'sync_mode': caen_acq.sync_mode(daq_mgr.get_boards()),
        'running': caen_acq.is_running(),
        'mixed_drivers_notice': driver_runs.mixed_notice(daq_mgr.get_boards()),
    })


# Route for sending CAEN board
@bp.route("/experiment/get_board_configuration", methods=['GET'])
@jwt_required_custom
def get_board_configuration():
    return jsonify(daq_mgr.get_boards())

# Get run number from the database
@bp.route("/experiment/get_run_number", methods=['GET'])
@jwt_required_custom
def get_run_number():
    return jsonify(daq_mgr.get_run_number())

# Set run number in the database
@bp.route("/experiment/set_run_number", methods=['POST'])
@jwt_required_custom
@_between_runs('the run number')
def set_run_number():
    # During a run the number names the run being written: changing it would
    # make Stop close the wrong run's record and move on from the wrong number.
    if daq_mgr.is_running():
        return _busy_running('the run number')
    run_number = _run_number((request.get_json(silent=True) or {}).get("value"))
    if run_number is None:
        return jsonify({'message': f'The run number must be a whole number from 0 to {MAX_RUN_NUMBER}'}), 400
    daq_mgr.set_run_number(run_number)
    return jsonify(daq_mgr.get_run_number())

@bp.route("/experiment/next_free_run", methods=['GET'])
@jwt_required_custom
def next_free_run():
    """
    The first run number above every recorded run and every data/run<N>/
    directory (also one set aside, data/run<N>.overwritten-*): what Start
    offers instead of overwriting an earlier run.
    """
    highest = int(daq_mgr.get_run_number()) - 1
    try:
        for row in RunMetadata.query.with_entities(RunMetadata.run_number).all():
            if row[0] is not None:
                highest = max(highest, int(row[0]))
    except Exception as e:
        logger.error(f"Could not read the recorded run numbers: {e}")
    # The directories as the startup counts them, runs set aside included.
    highest = max(highest, daq_mgr._highest_run_on_disk())
    return jsonify({'run': highest + 1})


# Check run directory
@bp.route("/experiment/check_run_directory", methods=['GET'])
@jwt_required_custom
def check_run_directory():
    return jsonify(daq_mgr.check_run_directory())

# Whether a run is going, without a login: scripts/lunadaq asks before it
# stops the server (stopping it ends the run). Says nothing more than the run
# bar any visitor of the login page sees.
@bp.route("/experiment/run_active", methods=['GET'])
def run_active():
    return jsonify({'running': bool(daq_mgr.is_running()), 'run': daq_mgr.get_run_number()})


# Get run status
@bp.route("/experiment/get_run_status", methods=['GET'])
@jwt_required_custom
def get_run_status():
    return jsonify(daq_mgr.is_running())

@bp.route("/experiment/get_start_time", methods=['GET'])
@jwt_required_custom
def get_start_time():
    return jsonify(daq_mgr.get_start_time())

@bp.route('/experiment/file_bandwidth', methods=['GET'])
@jwt_required_custom
def get_file_bandwidth():
    return jsonify(daq_mgr.get_file_bandwidth())

@bp.route('/experiment/stats', methods=['GET'])
@jwt_required_custom
def get_stats():
    """Live per-board / per-channel rates (event/pileup/lost/satu per second and
    file write rate) from the caendaq statistics collector."""
    return jsonify(caen_acq.stats()), 200

@bp.route('/experiment/rate_history', methods=['GET'])
@jwt_required_custom
def get_rate_history_route():
    """The rates of the whole run (kept after it stops, until the next one).
    ?since=<t>&generation=<g> returns only the newer points while the history
    has not been thinned since (generation unchanged)."""
    from ..services.rate_history import get_rate_history
    since = request.args.get('since', type=float)
    generation = request.args.get('generation', type=int)
    return jsonify(get_rate_history().snapshot(since, generation)), 200

@bp.route('/experiment/board_diagnostics', methods=['GET'])
@jwt_required_custom
def get_board_diagnostics():
    """Every readout counter caendaq keeps per board this run (buffers, bytes,
    dropped blocks, comm errors, decoded events, FAIL aggregates), for the Board
    Health page. Empty between runs, since the counters live with the run."""
    return jsonify({
        'running': caen_acq.is_running(),
        'boards': caen_acq.board_diagnostics(),
        'fail_meaning': caen_acq.board_fail_meaning(),
    }), 200

@bp.route('/experiment/reset', methods=['POST'])
@jwt_required_custom
def reset():
    # During a run only on purpose: the page's Force reset, offered after a
    # Stop that failed, says {"force": true}. A plain reset (Maintenance,
    # Troubleshoot, a script) is refused then, as the Troubleshoot page says.
    body = request.get_json(silent=True)
    force = isinstance(body, dict) and body.get('force') is True
    if (daq_mgr.is_running() or caen_acq.is_running()) and not force:
        return jsonify({'message': 'A run is going: stop it first. After a Stop that failed, use Force reset.',
                        'code': 'running'}), 409
    try:
        spy_mgr.stop_spy()
    except Exception:
        pass

    if daq_mgr.reset_acquisition():
        return jsonify(0)
    else:
        return jsonify(-1)
    
# Route for updating run flag
@bp.route("/experiment/update_run_flag", methods=['POST'])
@jwt_required_custom
def update_run_flag():
    data = request.get_json(silent=True) or {}
    run_number = _run_number(data.get('run_number'))
    flag = data.get('flag')

    if run_number is None or not flag:
        return jsonify({'message': 'Missing run_number or flag'}), 400
    
    if flag not in ['good', 'unknown', 'bad']:
        return jsonify({'message': 'Invalid flag value. Must be good, unknown, or bad'}), 400
    
    run = RunMetadata.query.filter_by(run_number=run_number).first()
    if not run:
        return jsonify({'message': 'Run not found', 'code': 'run_not_found'}), 404
    
    run.flag = flag
    db.session.commit()
    sync_run_metadata_file(run)

    print(f"Run {run_number} flag updated to {flag}")
    print(db)
    
    return jsonify({'message': 'Flag updated successfully', 'flag': flag}), 200

# Route for updating run notes
@bp.route("/experiment/update_run_notes", methods=['POST'])
@jwt_required_custom
def update_run_notes():
    """Replace a run's notes with the edited text. With `base_notes` (the text
    the editor started from), notes added meanwhile (a quick note, an
    auto-restart note) are kept: appended below the edit when they came after
    it, refused with 409 when the text was changed some other way."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': 'Expected a JSON object'}), 400
    run_number = _run_number(data.get('run_number'))
    notes = str(data.get('notes') or '')
    base = data.get('base_notes')

    if run_number is None:
        return jsonify({'message': 'Missing run_number'}), 400

    with _note_lock:
        run = RunMetadata.query.filter_by(run_number=run_number).first()
        if not run:
            return jsonify({'message': 'Run not found', 'code': 'run_not_found'}), 404
        current = run.notes or ''
        merged = False
        if base is not None and current != base:
            start = str(base).rstrip()
            if not current.startswith(start):
                return jsonify({'message': 'These notes were changed by someone else meanwhile; '
                                           'the latest version is attached.', 'notes': current}), 409
            extra = current[len(start):].strip()
            if extra:
                notes = f"{notes.rstrip()}\n\n{extra}\n"
                merged = True
        run.notes = notes
        db.session.commit()
        sync_run_metadata_file(run)

    return jsonify({'message': 'Notes updated successfully', 'notes': notes, 'merged': merged}), 200

# Route to get board status information
@bp.route("/experiment/get_board_status", methods=['GET'])
@jwt_required_custom
def get_board_status():
    """
    Get current status of all boards from the monitoring thread.
    Returns status information including whether boards have failed.
    """
    board_status = daq_mgr.get_board_status()
    return jsonify(board_status), 200

# Route to refresh all board connections
@bp.route("/experiment/refresh_board_connections", methods=['POST'])
@jwt_required_custom
@outside_start_and_stop()
def refresh_board_connections():
    """
    Refresh all persistent digitizer connections.
    Useful when boards are not responding properly.
    """
    try:
        # Check if DAQ is running - don't refresh during acquisition
        if daq_mgr.is_running():
            return jsonify({'message': 'Cannot refresh board connections while DAQ is running'}), 400
        
        boards = daq_mgr.get_boards()
        if not boards:
            return jsonify({'message': 'No boards configured'}), 404
        
        refreshed_count = 0
        failed_boards = []
        
        # Refresh each board connection
        for board in boards:
            board_id = str(board['id'])
            if daq_mgr.refresh_board_connection(board_id):
                refreshed_count += 1
            else:
                failed_boards.append(board_id)
        
        if failed_boards:
            message = f'Refreshed {refreshed_count}/{len(boards)} board connections. Failed boards: {", ".join(failed_boards)}'
            return jsonify({'message': message, 'refreshed': refreshed_count, 'failed': failed_boards}), 207
        else:
            message = f'Successfully refreshed all {refreshed_count} board connections'
            return jsonify({'message': message, 'refreshed': refreshed_count}), 200
            
    except Exception as e:
        return jsonify({'message': f'Error refreshing board connections: {str(e)}'}), 500


# Auto-restart on board failure routes

@bp.route("/experiment/get_auto_restart", methods=['GET'])
@jwt_required_custom
def get_auto_restart():
    """
    Get auto-restart on board failure setting.
    Returns whether auto-restart is enabled and the delay before restart.
    """
    return jsonify({
        'enabled': daq_mgr.get_auto_restart_enabled(),
        'delay': daq_mgr.get_auto_restart_delay(),
        'pending': daq_mgr.is_restart_pending(),
        'last_restart_info': daq_mgr.get_last_restart_info()
    }), 200


@bp.route("/experiment/set_auto_restart", methods=['POST'])
@jwt_required_custom
def set_auto_restart():
    """
    Set auto-restart on board failure setting.
    Request body: { "enabled": bool, "delay": int (optional, default 30 seconds) }
    """
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'message': 'Send {"enabled": true or false, "delay": seconds}.'}), 400
    enabled = data.get('enabled', False)
    delay = data.get('delay', 30)
    # Checked before anything is saved: "false" as text must not switch it on,
    # and a bad delay must not leave the switch changed and the delay not.
    if not isinstance(enabled, bool):
        return jsonify({'message': 'enabled is true or false.'}), 400
    if delay is not None and (isinstance(delay, bool) or not isinstance(delay, (int, float))
                              or delay != delay or not 5 <= delay <= 3600):
        return jsonify({'message': 'The delay is a number of seconds from 5 to 3600.'}), 400

    daq_mgr.set_auto_restart_enabled(enabled)
    if delay is not None:
        daq_mgr.set_auto_restart_delay(int(delay))

    return jsonify({
        'message': f'Auto-restart {"enabled" if enabled else "disabled"}',
        'enabled': daq_mgr.get_auto_restart_enabled(),
        'delay': daq_mgr.get_auto_restart_delay()
    }), 200


@bp.route("/experiment/get_restart_status", methods=['GET'])
@jwt_required_custom
def get_restart_status():
    """
    Get current restart status.
    Returns whether a restart is pending and info about the last restart.
    """
    return jsonify({
        'pending': daq_mgr.is_restart_pending(),
        'last_restart_info': daq_mgr.get_last_restart_info()
    }), 200


# Telegram notification routes

@bp.route("/experiment/get_telegram_settings", methods=['GET'])
@jwt_required_custom
def get_telegram_settings():
    """
    Get current Telegram notification settings.
    Returns enabled status, masked bot token, and chat ID.
    """
    settings = daq_mgr.get_telegram_settings()
    return jsonify(settings), 200


@bp.route("/experiment/set_telegram_settings", methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_telegram_settings():
    """
    Update Telegram notification settings.
    Request body: { "enabled": bool, "bot_token": string, "chat_id": string }
    All fields are optional - only provided fields will be updated.
    """
    data = request.get_json(silent=True) or {}
    enabled = data.get('enabled')
    bot_token = data.get('bot_token')
    chat_id = data.get('chat_id')

    daq_mgr.set_telegram_settings(enabled=enabled, bot_token=bot_token, chat_id=chat_id)

    return jsonify({
        'message': 'Telegram settings updated',
        'settings': daq_mgr.get_telegram_settings()
    }), 200


@bp.route("/experiment/test_telegram", methods=['POST'])
@jwt_required_custom
def test_telegram():
    """
    Send a test message to verify Telegram configuration.
    """
    result = daq_mgr.test_telegram_connection()
    status_code = 200 if result['success'] else 400
    return jsonify(result), status_code


@bp.route("/experiment/confirm_boards", methods=['POST'])
@jwt_required_custom
@outside_start_and_stop()
def confirm_boards():
    """The boards rebuilt from their register files (after a damaged settings
    file) were checked on the Boards page: runs may start again."""
    if daq_mgr.is_running():
        return jsonify({'message': 'A run is going.'}), 409
    return jsonify({'confirmed': daq_mgr.confirm_boards()}), 200
