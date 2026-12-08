"""
conf/settings.json: the board list and what the next run is (its number,
saving, the file size limit), whether a run is going, and the automatic
restart. One file, one writer (save()), one lock for runs (run_lock).

The run fields stay here, beside the board list, because they share the file:
the runs package reads and sets them through the manager, and learns of a
start or stop through the run listeners (add_run_state_listener).
"""

import functools
import logging
import os
import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from ..utils import conf_files

logger = logging.getLogger(__name__)

SETTINGS_FILE = 'conf/settings.json'
BUSY_MESSAGE = 'A run is starting or stopping: try again once it has.'
ACQUIRING_MESSAGE = 'Boards are still acquiring: use Reset acquisition.'


class RunSettings:
    """conf/settings.json, held in memory (daq_state) and written whole."""

    def __init__(self, test_flag: bool = False):
        self.logger = logging.getLogger('app.boards.manager')
        self.test_flag = test_flag
        # One writer at a time for conf/settings.json (see _update_project).
        self._state_file_lock = threading.Lock()
        self.daq_state = self._load_or_create_state()
        # Acquisition runs inside this process, so a fresh manager means nothing is
        # acquiring — whatever the file says. A 'running' left behind by a crash or
        # a restart used to make the server claim a run was in progress: recovery
        # refused to reopen the boards, the stall alert watched an empty board list,
        # and the charge was filed against a run that had ended.
        if self.daq_state.get('running'):
            logger.warning(
                "conf/settings.json says a run was in progress, but the acquisition "
                "cannot survive a restart — clearing that flag. Run "
                f"{self.daq_state.get('run')} ended when the server stopped.")
            # Closed properly by runs/recovery.py, once there is a database.
            run_at_load = getattr(self, '_running_run_at_load', None)
            self._run_left_open = (run_at_load if run_at_load is not None else self.daq_state.get('run'),
                                   bool(self.daq_state.get('save')))
            self.daq_state['running'] = False
            self.daq_state['start_time'] = None
        # Auto-restart on board failure, kept in the file so a server restart
        # does not silently switch the protection off.
        self.auto_restart_enabled = bool(self.daq_state.get('auto_restart_enabled', False))
        self.auto_restart_delay = max(5, int(self.daq_state.get('auto_restart_delay', 30)))
        # Held while a run is started, stopped, restarted or reset.
        self.run_lock = threading.Lock()
        # Flask app reference for background threads that need app context
        self.flask_app = None
        # Called when a run starts or stops, whatever started or stopped it —
        # the charge integration hangs off this so it can never be left running
        # by a client that failed to say "stop".
        self.run_state_listeners: List[Callable[[bool], None]] = []

    # ── the file ─────────────────────────────────────────────────────────────

    def _load_or_create_state(self) -> Dict[str, Any]:
        """
        Load the DAQ state (conf/settings.json), or make a default one.

        A file cut short by a crash or a power cut is set aside, never
        overwritten, and the last good copy (settings.json.bak, kept at every
        save) is restored (utils/conf_files.py). Without one the boards are
        rebuilt from their register files (conf/<model>_<id>.json). Either
        way the next run number is never below a run that exists: a reset
        number would let the next run replace run 0's record.
        """
        for directory in ('conf', 'calib', 'data'):
            os.makedirs(directory, exist_ok=True)
        default_state = {
            'running': False, 'start_time': 0, 'run': 0, 'save': False,
            'limit_size': False, 'file_size_limit': 0, 'boards': [],
        }

        def check(data):
            if not isinstance(data, dict):
                return 'not an object'
            if not isinstance(data.get('boards', []), list):
                return 'its boards are not a list'
            return None

        existed = os.path.exists(SETTINGS_FILE)
        good_copy = conf_files._read_bak(SETTINGS_FILE, check) is not None
        before = len(conf_files.problems())
        state = conf_files.load_json(SETTINGS_FILE, default_state, validate=check, what='the DAQ settings')
        # Restored (or set aside) now, whether the file was damaged or missing
        # with a good copy beside it.
        recovered = len(conf_files.problems()) > before
        for key, value in default_state.items():
            state.setdefault(key, value)
        if recovered and not good_copy:
            # No good copy: Save, the size limit and the run number are the
            # defaults. Starts wait until someone sets Save again (a run that
            # was meant to be saved must not quietly go unsaved).
            state['settings_rebuilt'] = True
        if recovered and not state.get('boards'):
            rebuilt = self._boards_from_register_files()
            if rebuilt:
                state['boards'] = rebuilt
                logger.error(f"The DAQ settings were unreadable and had no good copy: "
                             f"{len(rebuilt)} board(s) rebuilt from their register files "
                             f"({', '.join(b['name'] + ' ' + str(b['id']) for b in rebuilt)}). "
                             "Check their connection settings on the Boards page.")
        # The run that was going when the server stopped is the one this file
        # (or its last good copy) names: kept before the floor below moves the
        # number on, so the startup recovery closes that run, not the next.
        if state.get('running'):
            try:
                self._running_run_at_load = int(state.get('run'))
            except (TypeError, ValueError):
                self._running_run_at_load = None
        # Never below a run that exists on disk (the database is asked once
        # it is there, see raise_run_number_floor).
        floor = self._highest_run_on_disk() + 1
        try:
            run = int(state.get('run') or 0)
        except (TypeError, ValueError):
            run = 0
        if floor > run and (recovered or not existed):
            logger.warning(f"The next run number was {run}, below the runs on disk: it is {floor} now.")
            state['run'] = floor
        if recovered or not existed:
            self.daq_state = state
            self._update_project()
            logger.info("Created or restored the DAQ state")
        else:
            logger.info("Loaded existing DAQ state")
        self.state_recovered = recovered or not existed
        return state

    def _boards_from_register_files(self) -> List[Dict[str, Any]]:
        """Board entries rebuilt from conf/<model>_<id>.json, which each hold
        what was read from the board (model, link, firmware). The VME address
        is not in them: the Boards page says to check it."""
        from ..services.board_scanner import dpp_from_firmware
        from .drivers.base import read_settings_file
        boards = []
        link_types = {'0': 'USB', '1': 'Optical', '5': 'A4818'}
        try:
            names = sorted(os.listdir('conf'))
        except OSError:
            return boards
        for name in names:
            if not name.endswith('.json') or '_' not in name:
                continue
            model, _, board_id = name[:-5].rpartition('_')
            if not board_id.isdigit() or not model:
                continue
            dump = read_settings_file({'name': model, 'id': board_id}, None)
            info = dump.get('dgtzs') if isinstance(dump, dict) else None
            if not isinstance(info, dict) or not info or not isinstance(dump.get('registers'), dict):
                continue
            amc = str(info.get('AMCFirmware') or '')
            vme = str(info.get('VMEAddress') or '').strip()
            boards.append({
                'id': board_id, 'name': str(info.get('BoardName') or model),
                # Written to the register file since this version; for an older
                # file it is unknown, and the run start waits for a person to
                # confirm the board (a wrong address would program another board).
                'vme': vme or '0', 'vme_unknown': not vme,
                'link_type': link_types.get(str(info.get('ConnectionType')), 'USB'),
                'link_num': int(info.get('LinkNb') or 0) if str(info.get('LinkNb') or '0').isdigit() else 0,
                'dpp': dpp_from_firmware(amc) or 'DPP-PHA',
                'chan': int(info.get('NbChannels') or 16) if str(info.get('NbChannels') or '').isdigit() else 16,
                'amc_firmware': amc, 'roc_firmware': str(info.get('Firmware') or ''),
                'rebuilt': True,
            })
        return boards

    def _update_project(self) -> None:
        """Persist the DAQ state to conf/settings.json.

        Written to a temporary file and moved into place, under a lock: this is
        called from request threads and from background threads (the auto-restart,
        the run-state listeners), and two interleaved writes used to leave invalid
        JSON — which the next start read as "no boards configured", replacing the
        board configuration with an empty one. Also kept as settings.json.bak:
        the copy a damaged file is restored from (utils/conf_files.py).
        """
        try:
            with self._state_file_lock:
                conf_files.save_json(SETTINGS_FILE, self.daq_state, indent=4)
        except Exception as e:
            logger.error(f"Error updating project: {e}")

    @staticmethod
    def _highest_run_on_disk() -> int:
        """The highest N of a data/runN directory (also one set aside as
        data/runN.overwritten-*); -1 when there is none."""
        highest = -1
        try:
            names = os.listdir('data')
        except OSError:
            return highest
        for name in names:
            if not name.startswith('run'):
                continue
            digits = name[3:].split('.', 1)[0]
            if digits.isdigit() and os.path.isdir(os.path.join('data', name)):
                highest = max(highest, int(digits))
        return highest

    def raise_run_number_floor(self, highest_recorded: Optional[int]) -> Optional[int]:
        """After a start that had to restore or recreate settings.json: the next
        run number is above every recorded run and every run directory.
        Answers the new number when it was raised. Never during a run."""
        if self.daq_state.get('running') or not getattr(self, 'state_recovered', False):
            return None
        floor = max(self._highest_run_on_disk(), highest_recorded if highest_recorded is not None else -1) + 1
        try:
            run = int(self.daq_state.get('run') or 0)
        except (TypeError, ValueError):
            run = 0
        if floor > run:
            self.daq_state['run'] = floor
            self._update_project()
            logger.warning(f"The next run number was {run}, below the recorded runs: it is {floor} now.")
            return floor
        return None

    def unconfirmed_boards(self) -> List[Dict[str, Any]]:
        """Boards rebuilt from their register files that nobody has checked yet."""
        return [b for b in self.daq_state.get('boards', []) if b.get('rebuilt')]

    def settings_unconfirmed(self) -> bool:
        """settings.json was unreadable with no good copy and nobody has set
        Save since."""
        return bool(self.daq_state.get('settings_rebuilt'))

    def confirm_boards(self) -> int:
        """A person checked the rebuilt boards on the Boards page."""
        changed = 0
        for board in self.daq_state.get('boards', []):
            if board.pop('rebuilt', None):
                board.pop('vme_unknown', None)
                changed += 1
        if changed:
            self._update_project()
        return changed

    # ── the next run ─────────────────────────────────────────────────────────

    def get_state(self) -> Dict[str, Any]:
        return self.daq_state.copy()

    def get_boards(self) -> List[Dict[str, Any]]:
        return self.daq_state['boards'].copy()

    def is_running(self) -> bool:
        """True if a run is going (set_running_state)."""
        return self.daq_state['running']

    def get_start_time(self) -> Optional[str]:
        return self.daq_state.get('start_time')

    def get_run_number(self) -> int:
        return self.daq_state['run']

    def set_run_number(self, run_number: int) -> None:
        self.daq_state['run'] = run_number
        self._update_project()
        logger.info(f"Run number set to {run_number}")

    def get_save_data(self) -> bool:
        return self.daq_state['save']

    def set_save_data(self, save: bool) -> None:
        self.daq_state['save'] = save
        self.daq_state.pop('settings_rebuilt', None)       # Save was set by a person
        self._update_project()
        logger.info(f"Save data set to {save}")

    def get_limit_data_size(self) -> bool:
        return self.daq_state['limit_size']

    def set_limit_data_size(self, limit_size: bool) -> None:
        self.daq_state['limit_size'] = limit_size
        self._update_project()
        logger.info(f"Limit data size set to {limit_size}")

    def get_data_size_limit(self) -> int:
        """The file size limit in bytes."""
        return self.daq_state['file_size_limit']

    def set_data_size_limit(self, file_size_limit: int) -> None:
        self.daq_state['file_size_limit'] = file_size_limit
        self._update_project()
        logger.info(f"Data size limit set to {file_size_limit}")

    # ── a run going ──────────────────────────────────────────────────────────

    def set_running_state(self, running: bool, start_time: Optional[str] = None) -> None:
        changed = bool(self.daq_state.get('running')) != bool(running)
        self.daq_state['running'] = running
        if running:
            self.board_status = {}   # reset board-failure flags at run start
            self._data_stop_reported = False
            self.data_stopped_at = None
            if start_time is None:
                # Emit a timezone-aware ISO 8601 timestamp (includes the local
                # UTC offset, e.g. 2026-05-27T14:30:00+02:00). Without the offset
                # the browser parses the string ambiguously and the run timer can
                # start with a wrong, sometimes negative, elapsed value.
                start_time = datetime.now().astimezone().isoformat()
            self.daq_state['start_time'] = start_time
        else:
            self.daq_state['start_time'] = None
        self._update_project()
        if changed:
            self._notify_run_state(bool(running))

    def add_run_state_listener(self, callback: Callable[[bool], None]) -> None:
        """
        Register `callback(running)`, called whenever a run starts or stops.

        Every path that begins or ends a run goes through set_running_state, so
        a listener sees the transition regardless of who caused it — the run
        buttons, an auto-restart, or a shutdown.
        """
        self.run_state_listeners.append(callback)

    def _notify_run_state(self, running: bool) -> None:
        """Tell the listeners the run state changed, without letting one break the rest."""
        for callback in list(self.run_state_listeners):
            try:
                callback(running)
            except Exception as e:
                logger.error(f"Run state listener failed: {e}")

    # ── the automatic restart ────────────────────────────────────────────────

    def get_auto_restart_enabled(self) -> bool:
        return self.auto_restart_enabled

    def set_auto_restart_enabled(self, enabled: bool) -> None:
        self.auto_restart_enabled = bool(enabled)
        self.daq_state['auto_restart_enabled'] = self.auto_restart_enabled
        self._update_project()
        logger.info(f"Auto-restart on failure set to {enabled}")

    def get_auto_restart_delay(self) -> int:
        return self.auto_restart_delay

    def set_auto_restart_delay(self, delay: int) -> None:
        """At least 5 seconds."""
        self.auto_restart_delay = max(5, int(delay))
        self.daq_state['auto_restart_delay'] = self.auto_restart_delay
        self._update_project()
        logger.info(f"Auto-restart delay set to {self.auto_restart_delay} seconds")


# ── guards for changes that must not meet a run ──────────────────────────────

_changing = None        # what a needs_idle change holding the lock is changing


def _manager():
    from .manager import get_manager
    return get_manager()


def run_lock():
    return _manager().run_lock


def is_running() -> bool:
    return bool(_manager().is_running())


def still_acquiring() -> bool:
    """The boards acquire with no run going: a Stop that did not stop them all."""
    from . import get_acquisition
    return not is_running() and bool(get_acquisition().is_running())


def _answer(message, code):
    from flask import jsonify
    return jsonify({'message': message, 'code': code}), 409


def _run_going(what):
    return _answer(f'A run is going: {what} can be changed once it has stopped.', 'run_going')


def needs_idle(what: str):
    """For a route that changes what the next run is (its number, saving, the
    boards): refused while a run is going (run_going) and while a start, stop
    or another such change is under way (busy), and while the boards still
    acquire after a Stop that did not stop them (acquiring). The view runs
    holding the run lock, so no start begins under it."""
    def wrap(view):
        @functools.wraps(view)
        def guarded(*args, **kwargs):
            global _changing
            lock = run_lock()
            if not lock.acquire(blocking=False):
                if is_running():
                    return _run_going(what)
                if _changing:
                    return _answer(f'Another change ({_changing}) is being made: try again in a moment.', 'busy')
                return _answer(BUSY_MESSAGE, 'busy')
            try:
                if is_running():
                    return _run_going(what)
                if still_acquiring():
                    return _answer(ACQUIRING_MESSAGE, 'acquiring')
                _changing = what
                return view(*args, **kwargs)
            finally:
                _changing = None
                lock.release()
        return guarded
    return wrap


def not_during_transition(view=None, *, busy=None):
    """For a call that touches the boards: it runs holding the run lock, so
    no start, stop or restart runs alongside it; busy() (a 409 'busy' by
    default) is answered while one is under way."""
    def wrap(fn):
        @functools.wraps(fn)
        def guarded(*args, **kwargs):
            lock = run_lock()
            if not lock.acquire(blocking=False):
                return busy() if busy else _answer(BUSY_MESSAGE, 'busy')
            try:
                return fn(*args, **kwargs)
            finally:
                lock.release()
        return guarded
    return wrap(view) if view is not None else wrap
