"""
Watching the boards during a run: the board-failure alert, the automatic
restart, and a data file that can no longer be written.

Driven by the drivers' own failure counters (for a CAEN board caendaq's
board-FAIL counter, bit 26 of the aggregate header, and its read errors): no
board is polled, so nothing competes with the acquisition for the boards.
"""

import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..services.telegram_notifier import TelegramNotifier

logger = logging.getLogger(__name__)


def _acquisition():
    from .acquisition import get_acquisition
    return get_acquisition()


def name_boards(ids) -> str:
    """'Board 0', 'Boards 0 and 1', 'Boards 0, 1 and 2'."""
    ids = [str(i) for i in ids]
    if len(ids) == 1:
        return f'Board {ids[0]}'
    return f"Boards {', '.join(ids[:-1])} and {ids[-1]}"


class BoardMonitor:
    """The monitoring part of the board manager (manager.py)."""

    def _init_monitor(self) -> None:
        self.board_status: Dict[str, Dict[str, Any]] = {}  # {board_id: {'failed': bool, 'failures': int}}
        self.monitor_thread = None
        self.monitor_stop_event = threading.Event()
        self.restart_pending = False      # a restart is waiting for its delay
        self.last_restart_info = None     # the last auto-restart
        self.restart_callback = None      # called with (board_id, failure_type)
        self.telegram = TelegramNotifier()

    def start_board_monitoring(self) -> None:
        """When a run starts."""
        if self.monitor_thread and self.monitor_thread.is_alive():
            # It should have been stopped with the last run. A thread wedged in a
            # CAEN read survives its 5 s join, and returning here used to leave the
            # new run with no monitoring thread at all — no failure detection, no
            # alert, no auto-restart — with the previous run's flags still set.
            logger.warning("The board monitor from the previous run is still finishing; asking "
                           "it to stop and starting a fresh one for this run")
            self.monitor_stop_event.set()
            self.monitor_thread.join(timeout=2.0)
            if self.monitor_thread.is_alive():
                logger.warning("The previous board monitor has not exited; it stops on its next "
                               "pass (its own stop event is set)")
            self.monitor_thread = None
        for board in self.daq_state['boards']:
            self.board_status[str(board['id'])] = {'failed': False, 'last_value': 0}
        self.telegram.reset_notification_flag()
        # Board counters restart with the run, so the alert rules must forget
        # last run's failures and stalls or they would stay silent.
        try:
            from ..services.alerting import get_alert_manager
            get_alert_manager().reset_run_state()
        except Exception as e:
            logger.debug(f"Could not reset the alert rules: {e}")
        # A new run is being watched, so any restart that led here is over. Left
        # set until the restart thread finished, it blocked a restart for a board
        # failing again in the new run's first moments.
        self.restart_pending = False
        # A thread with an event of its own (see above).
        self.monitor_stop_event = threading.Event()
        self.monitor_thread = threading.Thread(target=self._monitor_boards_thread,
                                               args=(self.monitor_stop_event,), daemon=True)
        self.monitor_thread.start()
        logger.info("Board monitoring started")

    def stop_board_monitoring(self) -> None:
        """When a run stops."""
        if self.monitor_thread and self.monitor_thread.is_alive():
            self.monitor_stop_event.set()
            self.monitor_thread.join(timeout=5.0)
            if self.monitor_thread.is_alive():
                logger.warning("Board monitoring thread did not stop gracefully")
            else:
                logger.info("Board monitoring stopped")
        else:
            logger.info("Board monitoring was not running")

    def _monitor_boards_thread(self, stop: Optional[threading.Event] = None) -> None:
        """On the FIRST failure of a board: the board-failure alert and, if
        enabled, the auto-restart (once per board per run)."""
        logger.info("Board monitoring thread started")
        try:
            acq = _acquisition()
        except Exception as e:
            logger.error(f"Board monitoring: no acquisition: {e}")
            acq = None
        # This thread's own event: a restarted monitor gets a new one, so an
        # old thread still finishing a read stops instead of running on beside it.
        stop = stop or self.monitor_stop_event
        while not stop.is_set():
            try:
                if acq is not None and acq.is_running():
                    for board_id, h in acq.board_health().items():
                        st = self.board_status.setdefault(
                            board_id, {'failed': False, 'failures': 0, 'last_value': 0})
                        failures = int(h.get('failures', 0))
                        st['failures'] = failures
                        st['last_value'] = failures
                        # Act only on the first transition to "failed" for a board.
                        if h.get('failed') and not st['failed']:
                            st['failed'] = True
                            logger.warning(f"Board {board_id} FAILED (FAIL flag; {failures} aggregates)")
                            self.send_board_failure_notification(
                                board_id, self._get_failure_type_string(failures), self.daq_state['run'])
                            if self.auto_restart_enabled and not self.restart_pending:
                                self._handle_auto_restart(board_id, failures, stop)
                        st['lost_passes'] = st.get('lost_passes', 0) + 1 if h.get('not_answering') else 0
                    self._report_lost_boards()
                    self._check_data_written(acq)
            except Exception as e:
                logger.error(f"Error in board monitoring thread: {e}")
            if stop.wait(1.0):
                break
        logger.info("Board monitoring thread stopped")

    def _report_lost_boards(self) -> None:
        """Boards that stopped answering: one problem per link, after a few
        passes so that the boards behind one bridge are said together. No
        restart: a new run could not open them either."""
        waiting = [bid for bid, st in self.board_status.items()
                   if st.get('lost_passes') and not st.get('lost')]
        if not waiting or max(self.board_status[bid]['lost_passes'] for bid in waiting) < 4:
            return
        from ..services import run_records
        run = self.daq_state.get('run')
        links: Dict[str, Dict[str, List[str]]] = {}
        for board in self.daq_state['boards']:
            link = links.setdefault(f"{board.get('link_type') or 'Unknown'} link {board.get('link_num', '?')}",
                                    {'lost': [], 'answering': []})
            bid = str(board['id'])
            if bid in waiting:
                link['lost'].append(bid)
            elif not self.board_status.get(bid, {}).get('lost'):
                link['answering'].append(bid)
        for link, boards in links.items():
            if not boards['lost']:
                continue
            for bid in boards['lost']:
                self.board_status[bid]['lost'] = True
            who = name_boards(boards['lost'])
            logger.error(f"Run {run}: {who} stopped answering ({link})")
            where = (f"The other boards on {link} still answer: check this board."
                     if boards['answering'] else
                     f"{link}: nothing on it answers. Check that the crate or board is on and the cable is "
                     "in; if so, switch it off and on.")
            run_records.report_problem(
                f'{who} stopped answering',
                f'No data is coming from {who[0].lower() + who[1:]}. {where} WebDAQ tries to reconnect a few '
                'times in the first two minutes. If the data come back, start a new run: the times of '
                'the board start again from zero.',
                run_number=run)

    def _check_data_written(self, acq) -> None:
        """A run whose data file can no longer be written (a full disk) takes
        no more data, though its boards look "running": said once, as a
        board failure (alert) and a Problem in the logbook. And any record
        file of the run (roi_history.csv, stats.csv, ...) that could not be
        written is said as soon as it happens, not only at the Stop."""
        from ..services import run_records
        run = self.daq_state.get('run')
        at = acq.writer_failure()
        if at and not getattr(self, '_data_stop_reported', False):
            self._data_stop_reported = True
            self.data_stopped_at = at
            when = datetime.fromtimestamp(at).strftime('%H:%M:%S')
            logger.error(f"Run {run}: the data file could not be written since {when}; "
                         "the run takes no more data")
            run_records.report_problem(
                f'Run {run}: data stopped being written',
                f'The data file of run {run} could not be written from {when} on (is the disk full?). '
                'The run takes no more data although it is still going: stop it, free space, start a new run.',
                run_number=run)
        if self.daq_state.get('save') and run is not None:
            new = run_records.pending(run)
            if new:
                said = run_records.describe(new)
                run_records.report_problem(
                    f'Run {run}: files not written',
                    f'These files of run {run} could not be written: {said}. '
                    f'Check that data/run{run} is writable and the disk is not full.',
                    run_number=run)

    @staticmethod
    def _get_failure_type_string(failures: int) -> str:
        """A board failure for the alert and the run notes. What is known is
        how many data blocks (board aggregates) carried the board's FAIL flag:
        typically a full internal buffer or a lost link."""
        blocks = "data block" if failures == 1 else "data blocks"
        return f"Board FAIL flag ({failures} {blocks})"

    def _handle_auto_restart(self, board_id: str, failure_value: int,
                             stop: Optional[threading.Event] = None) -> None:
        """Wait for the configured delay, then trigger the restart callback."""
        stop = stop or self.monitor_stop_event
        self.restart_pending = True
        failure_type = self._get_failure_type_string(failure_value)
        logger.warning(f"Auto-restart triggered: Board {board_id} - {failure_type}")
        logger.info(f"Waiting {self.auto_restart_delay} seconds before restart...")
        self.last_restart_info = {
            'board_id': board_id,
            'failure_type': failure_type,
            'failure_value': failure_value,
            'timestamp': datetime.now().astimezone().isoformat(),
            'run_number': self.daq_state['run']
        }
        for _ in range(self.auto_restart_delay):
            if stop.is_set():
                logger.info("Auto-restart cancelled - monitoring stopped")
                self.restart_pending = False
                return
            time.sleep(1)
        # Signal the monitoring thread to stop its loop
        stop.set()
        # In a thread of its own: the monitoring thread cannot join itself.
        if self.restart_callback:
            logger.info("Triggering restart callback...")
            threading.Thread(target=self._execute_restart_callback, args=(board_id, failure_type),
                             daemon=True).start()
        else:
            logger.warning("No restart callback registered - cannot auto-restart")
            self.restart_pending = False

    def _execute_restart_callback(self, board_id: str, failure_type: str) -> None:
        """Waits for the monitoring thread to exit first, then restarts."""
        try:
            if self.monitor_thread and self.monitor_thread.is_alive():
                self.monitor_thread.join(timeout=10.0)
            self.restart_callback(board_id, failure_type)
        except Exception as e:
            logger.error(f"Error in restart callback: {e}")
        finally:
            # When the new run started, start_board_monitoring already cleared the
            # flag, and it may be set again by a failure in that run; only a
            # restart that did not get a run going is still ours to clear.
            if not (self.monitor_thread and self.monitor_thread.is_alive()):
                self.restart_pending = False

    def get_board_status(self) -> Dict[str, Dict[str, Any]]:
        """
        Per board id: {'failed': bool, 'failures': int}. A board that fails
        even once stays flagged for the rest of the run (reset at run start).

        Read-only: self.board_status belongs to the monitoring thread, which alerts
        on the OK -> failed transition. Recording the failure here first would hide
        that transition, and no alert or auto-restart would follow.
        """
        status = {bid: dict(st) for bid, st in self.board_status.items()}
        try:
            acq = _acquisition()
            if acq.is_running():
                for bid, h in acq.board_health().items():
                    prev = status.get(bid, {})
                    failures = int(h.get('failures', 0))
                    status[bid] = {
                        'failed': bool(h.get('failed') or h.get('not_answering')
                                       or prev.get('failed') or prev.get('lost')),
                        'not_answering': bool(h.get('not_answering')),
                        'failures': failures,
                        'last_value': failures,  # kept for frontend compatibility
                    }
        except Exception as e:
            logger.debug(f"get_board_status merge failed: {e}")
        return status

    def register_restart_callback(self, callback) -> None:
        """callback(board_id, failure_type), called for an auto-restart."""
        self.restart_callback = callback

    def get_last_restart_info(self) -> Optional[Dict[str, Any]]:
        return self.last_restart_info

    def is_restart_pending(self) -> bool:
        return self.restart_pending

    # ── Telegram (delegated to TelegramNotifier) ─────────────────────────────

    def get_telegram_settings(self) -> Dict[str, Any]:
        return self.telegram.get_settings()

    def set_telegram_settings(self, enabled: bool = None, bot_token: str = None, chat_id: str = None) -> None:
        self.telegram.set_settings(enabled=enabled, bot_token=bot_token, chat_id=chat_id)

    def test_telegram_connection(self) -> Dict[str, Any]:
        return self.telegram.test_connection()

    def send_board_failure_notification(self, board_id: str, failure_type: str, run_number: int) -> bool:
        """Raise the board-failure alert through the configured rules.

        The rules decide who hears about it (Telegram, Zulip, both, nobody) and
        keep it to one message per board per run; this only reports the failure.
        """
        if self.auto_restart_enabled:
            tail = [f"Auto-restart is enabled: the run restarts in {self.auto_restart_delay} s."]
        else:
            tail = ['Auto-restart is disabled — manual intervention required.']
        try:
            from ..services.alerting import get_alert_manager
            sent = get_alert_manager().board_failure(board_id, failure_type, run_number, extra_lines=tail)
        except Exception as e:
            logger.error(f"Could not raise the board-failure alert: {e}")
            return False
        if not sent:
            logger.info("Board failure raised no notification: no enabled board-failure "
                        "rule (Settings -> Notifications)")
        return any(any(a['results'].values()) for a in sent)
