"""
The one start sequence and the one stop sequence of a run.

A start and a stop are called holding the run lock (runs/state.py). Both
answer (body, HTTP status) as the run routes send them. The current log and
stats.csv follow the run through recordings registered here (add_recording)
by the modules that keep them; the charge follows set_running_state's run
listeners.
"""
import logging
import os
import time
from datetime import datetime

from . import close, directories, records, state
from ..services import demo, driver_runs
from ..services.caen_acquisition import get_caen_acquisition
from ..services.spy_manager import get_spy_manager

logger = logging.getLogger(__name__)

# SQLite's INTEGER is 64 bits; nothing near it is a run number.
MAX_RUN_NUMBER = 2**31 - 1

daq_mgr = state.daq()
spy_mgr = get_spy_manager(test_flag=state.TEST_FLAG)
caen_acq = get_caen_acquisition(test_flag=state.TEST_FLAG)

# (start(run_number) -> what did not start, in words, or None; stop()):
# the records a saved run keeps besides its data (the current log, stats.csv).
_recordings = []


def add_recording(start, stop) -> None:
    _recordings.append((start, stop))


def set_flask_app(app) -> None:
    """For the threads that start and stop runs without a request (auto-restart)."""
    daq_mgr.flask_app = app


def report_problem(subject: str, failure: str, run_number=None, lines=None) -> None:
    """Something left the acquisition in a state nobody chose: an alert and a
    Problem entry in the logbook."""
    from ..services import run_records
    run_records.report_problem(subject, failure, run_number=run_number, lines=lines)


def _scanning():
    """A board scan opens boards one after another: no run may start meanwhile."""
    from ..services import board_scanner
    scanner = board_scanner._scanner          # made by the digitizer routes; never created here
    return scanner is not None and scanner.is_running()


def _refusal(number, save, overwrite):
    if _scanning():
        return {'message': 'A board scan is going: wait for it to finish, or cancel it.', 'code': 'scanning'}, 409
    unconfirmed = daq_mgr.unconfirmed_boards()
    if unconfirmed:
        names = ', '.join(f"{b.get('name', 'board')} {b.get('id')}" for b in unconfirmed)
        return {'message': f'Check the boards on the Boards page: rebuilt after a damaged settings '
                           f'file ({names}). Confirm them there before a run.', 'code': 'boards_unconfirmed'}, 409
    if daq_mgr.settings_unconfirmed():
        return {'message': 'The DAQ settings were unreadable and had no good copy: Save is off and the '
                           'file size limit is reset. Set Save (on or off) and the size limit again, '
                           'then start.', 'code': 'settings_unconfirmed'}, 409
    if daq_mgr.is_running():
        return {'message': 'A run is already going'}, 409
    if int(number) > MAX_RUN_NUMBER:
        return {'message': f'The run number is above {MAX_RUN_NUMBER}. Set a lower one.'}, 409
    boards = daq_mgr.get_boards()
    if not boards:
        return {'message': 'No boards are configured. Add one on the Boards page.'}, 404
    # Real and simulated boards never take data together, nor boards of
    # drivers that share no clock, nor a board whose driver is missing.
    refusal = demo.run_refusal(boards) or driver_runs.run_refusal(boards)
    if refusal:
        return {'message': refusal}, 409
    if save:
        why = caen_acq.coincidences_only_refusal(boards)
        if why:
            return {'message': f'Save is "coincidences", but {why}. Fix that, or set Save to "binary".',
                    'code': 'coincidences_only'}, 409
        # A number that already holds a run is overwritten only on purpose
        # (the overwrite question): its run is then archived.
        if not overwrite and records.run_exists(number):
            return {'message': f'Run {number} already exists. Set the next run number above the last '
                               f'run, or confirm overwriting run {number}.', 'code': 'run_exists', 'run': number}, 409
    return None


def start(number, *, save, overwrite=False, by=(None, None), carry_over=None, notes=None):
    """Start run `number`. by: (user_id, username) of who started it."""
    refused = _refusal(number, save, overwrite)
    if refused:
        return refused
    from app import db
    from ..models.run_metadata import RunMetadata
    if int(daq_mgr.get_run_number()) != int(number):
        daq_mgr.set_run_number(int(number))
    with state.changing('starting'):
        archived = None
        if save and (overwrite or RunMetadata.query.filter_by(run_number=int(number)).first() is not None):
            try:
                archived = directories.archive(number)
            except Exception as e:
                # Repeating the overwrite finishes what was done (each step can be repeated).
                logger.error(f'Run {number} could not be archived: {e}', exc_info=True)
                db.session.rollback()
                return {'message': f'Run {number} could not be archived ({e}). Nothing was started.'}, 500

        def failed(message):
            directories.abandon(number)
            if archived:
                message += f'. Run {number} was archived as {os.path.basename(archived)}.'
            return {'message': message}, 500

        boards = daq_mgr.get_boards()
        try:
            daq_mgr._snapshot_run_registers()
            if save:
                directories.copy_settings(number, boards)
                daq_mgr._snapshot_run_registers()     # the recording bits may have changed them
        except Exception as e:
            logger.error(f'Error preparing run start: {e}')
            return failed(f'Failed to prepare run start: {e}')
        max_bytes = daq_mgr.get_data_size_limit() if daq_mgr.get_limit_data_size() else 0
        # The boards go from the probe connections to the acquisition.
        daq_mgr.release_digitizers()
        for step, message in ((lambda: caen_acq.configure(boards, number, f'data/run{number}',
                                                          max_file_bytes=max_bytes, write=save),
                               'Failed to configure acquisition'),
                              (lambda: caen_acq.start(), 'Failed to start acquisition')):
            if not step():
                daq_mgr.reacquire_digitizers()
                return failed(message)
        daq_mgr.set_running_state(True)
        spy_mgr.start_spy(daq_mgr.get_state())
        # Watches the boards' FAIL signal (alerts and the auto-restart).
        daq_mgr.start_board_monitoring()
        warnings = []
        if save:
            try:
                provenance = (caen_acq.board_info_all(), caen_acq.software_versions(), caen_acq.sync_mode(boards))
            except Exception as e:
                logger.error(f'Could not capture acquisition provenance: {e}', exc_info=True)
                provenance = ([], {}, caen_acq.sync_mode(boards))
            try:
                records.create_record(number, provenance=provenance, by=by, carry_over=carry_over, notes=notes)
            except Exception as e:
                # A run without a record is invisible: it does not start.
                _undo_start()
                return failed(f'Run {number} was stopped at once: its record could not be stored ({e})')
            for begin, _end in _recordings:
                try:
                    said = begin(int(number))
                except Exception as e:
                    logger.warning(f'Run {number}: a recording did not start: {e}')
                    said = 'a recording did not start'
                if said:
                    warnings.append(said)
    return {'message': 'Run started successfully!', 'warnings': warnings}, 200


def _undo_start() -> None:
    """A start that failed after its acquisition started: the boards stopped
    and returned, the run state idle (the listeners end their recordings)."""
    for step in (daq_mgr.stop_board_monitoring, spy_mgr.stop_spy, caen_acq.stop,
                 lambda: daq_mgr.set_running_state(False), daq_mgr.reacquire_digitizers):
        try:
            step()
        except Exception as e:
            logger.error(f'Undoing a failed start: {e}')


def _report_run_records(stopped_run) -> str:
    """The record files of a saved run that just ended that could not be
    written: metadata.json is tried once more, what the board monitor has not
    reported yet is alerted once, and the list is answered in words."""
    from ..models.run_metadata import RunMetadata
    from ..services import run_records
    from ..services.run_metadata_snapshot import sync_run_metadata_file
    unreported = run_records.pending(stopped_run)
    missing = run_records.take(stopped_run)
    if 'metadata.json' in missing:
        try:
            row = RunMetadata.query.filter_by(run_number=stopped_run).first()
            if row is not None:
                sync_run_metadata_file(row)
                if os.path.isfile(os.path.join(directories.run_dir(stopped_run), 'metadata.json')):
                    missing.pop('metadata.json', None)
                    unreported.pop('metadata.json', None)
        except Exception as e:
            logger.error(f'Run {stopped_run}: metadata.json still not written: {e}')
    if unreported:
        report_problem(f'Run {stopped_run}: files not written',
                       f'These files of run {stopped_run} could not be written: {run_records.describe(unreported)}. '
                       f'Check that data/run{stopped_run} is writable and the disk is not full.',
                       run_number=stopped_run)
    return run_records.describe(missing) if missing else ''


def stop(reason, *, by, flag=None, note=None):
    """End the run: `reason` for the log, `by` who stopped it (an account
    name or 'server'), `note` and `flag` for its record."""
    from app import db
    from ..models.run_metadata import RunMetadata
    was_running = daq_mgr.is_running()
    if not caen_acq.is_running() and not was_running:
        return {'message': 'No run is going', 'code': 'not_running'}, 409
    number, save = daq_mgr.get_run_number(), daq_mgr.get_save_data() and was_running
    with state.changing('stopping'):
        daq_mgr.stop_board_monitoring()
        spy_mgr.stop_spy()
        # A backend that did not stop is reported, and the run is still ended:
        # its record closed and the number moved on, so the next run cannot
        # write into this run's directory.
        problem = '' if caen_acq.stop() else (getattr(caen_acq, 'last_stop_error', '') or 'unknown error')
        if problem:
            report_problem(f'Run {number} did not stop cleanly',
                           f'Not every board stopped: {problem}. Use Reset acquisition before the next run.',
                           run_number=number)
        data_stopped_at = caen_acq.writer_failure() if hasattr(caen_acq, 'writer_failure') else None
        unclosed = ''
        if save:
            ended = datetime.now()
            for attempt in range(3):                  # a database busy for a moment
                try:
                    row = RunMetadata.query.filter_by(run_number=number).first()
                    if row is not None:
                        close.close_record(row, end_time=ended, stopped_by=by, note=note, flag=flag,
                                           data_stopped_at=data_stopped_at)
                    unclosed = ''
                    break
                except Exception as e:
                    logger.error(f'Failed to close the record of run {number}: {e}', exc_info=True)
                    db.session.rollback()
                    unclosed = str(e)[:200]
                    time.sleep(0.5 * (attempt + 1))
            if unclosed:
                # As a board that did not stop: the run is ended all the same (the
                # number moves on, its folder stays its own), said loudly, and the
                # next start of the server closes the record.
                report_problem(f'Run {number}: its record was not closed',
                               f'The end of run {number} (stopped by {by}) could not be stored: {unclosed}. '
                               f'Check the disk; the record is closed when the server starts again.',
                               run_number=number)
            daq_mgr.increment_run_number()
        # Ends the charge integration: right after the acquisition, before the
        # boards are reopened (seconds that are no part of the run).
        daq_mgr.set_running_state(False)
        for _begin, end in reversed(_recordings):
            try:
                end()
            except Exception as e:
                logger.error(f'Run {number}: closing a recording failed: {e}')
        still_closed = [bid for bid, ok in daq_mgr.reacquire_digitizers().items() if not ok]
        if still_closed:
            logger.warning(f"Run stopped, but board(s) {', '.join(still_closed)} did not reopen. "
                           "They will show as disconnected until 'Reset acquisition' is used.")
        warnings = []
        if unclosed:
            warnings.append(f'its record was not closed ({unclosed})')
        if problem:
            warnings.append(f'not every board stopped ({problem}): use Reset acquisition')
        if data_stopped_at:
            warnings.append('its data stopped being written at '
                            f'{datetime.fromtimestamp(data_stopped_at).strftime("%H:%M:%S")} '
                            '(the data file could not be written: is the disk full?)')
        said = _report_run_records(number) if save else ''
        if said:
            warnings.append(f'these files could not be written: {said}')
    logger.info(f'Run {number} stopped ({reason})')
    if warnings:
        message = ('Run stopped, but not every board stopped.' if problem else
                   'Run stopped, but its record was not closed.' if unclosed else 'Run stopped, with problems.')
        return {'message': message, 'warnings': warnings}, 200
    return {'message': 'Run stopped successfully!'}, 200


def _requester():
    """Who asked, when a person's request does this (a reset from a page)."""
    try:
        from flask import has_request_context
        if not has_request_context():
            return None
        from ..utils.jwt_utils import current_account
        account = current_account()
        return account.username if account else None
    except Exception:
        return None


def reset(by=None) -> bool:
    """Reset the acquisition: a run going is stopped as by Stop, then the
    boards are closed, reopened and idle. Also after a Stop that failed."""
    lock = state.run_lock()
    if not lock.acquire(timeout=60):
        logger.error('Reset refused: a start or stop has held the run for a minute')
        return False
    try:
        try:
            spy_mgr.stop_spy()
        except Exception as e:
            logger.debug(f'reset: spy stop: {e}')
        if daq_mgr.is_running():
            stop('reset', by=by or _requester() or 'server', note='[Ended by a reset of the acquisition.]')
        for step in (daq_mgr.stop_board_monitoring, caen_acq.stop, daq_mgr.reacquire_digitizers):
            try:
                step()
            except Exception as e:
                logger.warning(f'reset: {e}')
        daq_mgr.set_running_state(False)
        return True
    finally:
        lock.release()


def auto_restart(board_id: str, failure_type: str) -> None:
    """After a board failure: the run is stopped (flagged bad) and the next
    one started with its labels and parameters, on the restart thread."""
    app = daq_mgr.flask_app
    if app is None:
        logger.error('Flask app reference not set on daq_manager - cannot auto-restart')
        return
    logger.info(f'Performing auto-restart due to {failure_type} on board {board_id}')
    with state.run_lock(), app.app_context():
        # Stopped by the operator while this waited for the lock: nothing to restart.
        info = daq_mgr.get_last_restart_info() or {}
        old = daq_mgr.get_run_number()
        if not daq_mgr.is_running() or info.get('run_number', old) != old:
            logger.info('Auto-restart dropped: the run was stopped in the meantime')
            daq_mgr.restart_pending = False
            return
        new = None
        try:
            save = daq_mgr.get_save_data()
            carry_over, by = records.carried_over(old)
            stop('auto-restart', by='server', flag='bad',
                 note=f'[AUTO-RESTART] Run stopped due to {failure_type} on board {board_id}')
            time.sleep(2)
            new = daq_mgr.get_run_number()
            if save and records.run_exists(new):
                # Never an overwrite nobody confirmed: the next free number.
                new = records.next_free_run(new, daq_mgr._highest_run_on_disk())
            body, status = start(new, save=save, by=by, carry_over=carry_over,
                                 notes=(f'[AUTO-RESTART] Automatically started after {failure_type} '
                                        f'on board {board_id} in run {old}'))
            if status != 200:
                _no_run_after_restart(old, new, body['message'])
                return
            logger.info(f'Auto-restart complete. New run {new} started.')
        except Exception as e:
            logger.error(f'Error during auto-restart: {e}', exc_info=True)
            if not daq_mgr.is_running():
                if new is not None:
                    directories.abandon(new)
                _no_run_after_restart(old, new, f'an error: {e}')


def _no_run_after_restart(old_run, new_run, why: str) -> None:
    """The restart stopped the failed run and could not start the next: the
    beam may be on with nothing taking data. Said loudly."""
    report_problem('Automatic restart failed: no run is going',
                   f'Run {old_run} was stopped after a board failure, and run {new_run} did not start: '
                   f'{why}. Start a run by hand.', run_number=old_run)


daq_mgr.register_restart_callback(auto_restart)
