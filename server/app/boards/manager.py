"""
The board list (conf/settings.json "boards"), each board through its driver:
adding and removing a board, its settings file (settings_path), repairing the
files at start, whether a board answers, handing the boards to a run and back,
and registers written to a board during a run.

BoardManager is one object with three parts: settings.py (the file and the
run fields), monitor.py (watching the boards during a run) and this.
"""

import json
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..core.fields import SettingError
from ..services import demo
from ..utils.safe_registers import is_online_safe
from .drivers import registry
from .drivers.base import DriverError, guarded, read_settings_file, remove_settings_file, settings_path
from .monitor import BoardMonitor
from .settings import RunSettings

logger = logging.getLogger(__name__)

__all__ = ['BoardConfigError', 'BoardManager', 'get_manager', 'settings_path', 'board_kind']

board_kind = registry.board_kind


class BoardConfigError(ValueError):
    """A board configuration the operator has to fix (not a hardware failure).

    The message is written for the operator and is shown verbatim in the UI.
    """


def _acquisition():
    from .acquisition import get_acquisition
    return get_acquisition()


def _ask(driver, call, what: str):
    """A built-in driver is called as it is; a plug-in's call is given the
    time it states (a plug-in that hangs must not hang the page)."""
    info = registry.get(driver.key)
    if info is not None and info.builtin:
        return call()
    return guarded(call, driver.probe_timeout_s, what)


class BoardManager(RunSettings, BoardMonitor):
    """The boards of the experiment and what the next run is."""

    def __init__(self, test_flag: bool = False):
        RunSettings.__init__(self, test_flag)
        self._init_monitor()
        # Each board's registers as the running run started with them (board
        # id -> register dump), whether or not the run saves: the energy-scale
        # calculator compares a live peak with the settings that produced it,
        # not with the configuration edited since, nor with what was written to
        # the board mid-run (_note_run_register records that).
        self._run_start_registers: Dict[str, Dict[str, Any]] = {}
        self._run_written: Dict[str, Dict[int, int]] = {}
        # Energy-scale fields written to a board during the run, per board and
        # channel, and the value each such register holds on the board now.
        self._run_scale_changes: Dict[str, Dict[int, set]] = {}
        self._run_live_values: Dict[str, Dict[int, int]] = {}
        # Why the last add_board() answered False, when the driver said why.
        self.last_add_error: Optional[str] = None
        for board in self.daq_state.get('boards', []):
            driver = registry.driver_for(board)
            if driver is not None:
                driver.attach(board)
        # A board listed in settings.json whose settings file is missing leaves
        # every page of the board empty and a run unable to configure: what is
        # missing is rebuilt instead of carrying the inconsistency forward.
        self._repair_board_configs()
        self._update_project()

    def _repair_board_configs(self) -> None:
        for board in self.daq_state.get('boards', []):
            driver = registry.driver_for(board)
            if driver is None:
                logger.error(registry.missing_reason(board))
                continue
            try:
                driver.ensure_settings(board)
            except Exception as e:
                logger.error(f"Could not create settings for board {board.get('id')}: {e}")

    # ── the board list ───────────────────────────────────────────────────────

    def get_board_info(self, board_id: Any) -> Optional[Dict[str, Any]]:
        """A board of the list (a copy), or None. Ids arrive as numbers
        (settings.json) and as strings (the URL): compared as strings."""
        for board in self.daq_state['boards']:
            if str(board['id']) == str(board_id):
                return board.copy()
        return None

    def boards_as_found(self) -> List[Dict[str, Any]]:
        """The board list with what each board says of itself (serial, ADC
        bits, firmware) through its driver's probe: the scan does not probe a
        board already added, and shows this instead. Between runs only."""
        out = []
        for board in self.daq_state['boards']:
            driver = registry.driver_for(board)
            found: Dict[str, Any] = {}
            if driver is not None and not demo.is_simulated(board) and not self.is_running():
                try:
                    found = _ask(driver, lambda: driver.probe(dict(board)), 'probe') or {}
                except Exception as e:
                    logger.debug(f"Board {board.get('id')}: {e}")
            out.append({**board, **{k: found[k] for k in ('serial', 'adc_bits', 'roc_firmware', 'amc_firmware')
                                    if found.get(k) not in (None, '', 0)}})
        return out

    @staticmethod
    def _driver_request(request: Dict[str, Any]) -> Dict[str, Any]:
        """The board being added, as far as choosing its driver goes: a
        simulated board is the demo driver's whatever else the form sent."""
        if demo.wants_simulated(request):
            return {'driver': registry.DEMO, 'id': request.get('id')}
        return request

    def _validate_new_board(self, request: Dict[str, Any]):
        """
        Check a board can be added, normalise its id, and answer its driver.

        Board ids must be unique: the id names the board's configuration file,
        identifies the board inside the unified data file, and selects the master
        of a synchronised chain. Two boards sharing one would overwrite each
        other's configuration and make their data indistinguishable — so this is
        rejected up front, before any file is written or any board is opened.
        """
        raw_id = request.get('id')
        if raw_id is None or str(raw_id).strip() == '':
            raise BoardConfigError("A board ID is required.")
        try:
            board_id = int(str(raw_id).strip())
        except (TypeError, ValueError):
            raise BoardConfigError(f"Board ID must be a whole number (got '{raw_id}').")
        if board_id < 0:
            raise BoardConfigError(f"Board ID must not be negative (got {board_id}).")
        driver = registry.driver_for(self._driver_request(request))
        if driver is None:
            raise BoardConfigError(registry.missing_reason(self._driver_request(request)))
        if board_id > driver.max_board_id:
            # The CAEN board id (0xEF08) is 5 bits in every data aggregate header:
            # a larger one would be cut and collide with another board's data.
            raise BoardConfigError(f"A Board ID of {driver.label} must be between 0 and "
                                   f"{driver.max_board_id} (got {board_id}).")
        existing = self.get_board_info(board_id)
        if existing is not None:
            raise BoardConfigError(
                f"Board ID {board_id} is already used by '{existing.get('name', 'another board')}'. "
                "Two boards cannot share an ID — it names the board's configuration file, "
                "identifies it in the data file, and picks the master of a synchronised chain. "
                "Give this board a different ID, or remove the existing one first.")
        # Real and simulated boards never take data together (services/demo.py).
        try:
            demo.check_new_board(request, self.daq_state['boards'])
        except demo.DemoError as e:
            raise BoardConfigError(str(e))
        # Stored as a number, so sorting and comparisons stay consistent.
        request['id'] = board_id
        try:
            driver.check_new_board(request, self.daq_state['boards'], self.test_flag or demo.enabled())
        except ValueError as e:
            raise BoardConfigError(str(e))
        return driver

    def _insert_board_sorted(self, board: Dict[str, Any]) -> None:
        """Into the list, kept sorted by id."""
        board_id = int(board['id'])
        index = next((i for i, b in enumerate(self.daq_state['boards']) if int(b['id']) > board_id),
                     len(self.daq_state['boards']))
        self.daq_state['boards'].insert(index, board)

    def add_board(self, request: Dict[str, Any]) -> bool:
        """
        Add a board: its driver opens it, says what it is and makes its
        settings file; its calibration file follows.

        Returns False when the board could not be reached (last_add_error
        says why when the driver did). Raises BoardConfigError when the
        configuration itself is invalid (e.g. an ID another board already
        uses), before anything is written or opened.
        """
        self.last_add_error = None
        driver = self._validate_new_board(request)
        try:
            board = driver.new_board(request, self.daq_state['boards'])
        except SettingError as e:
            raise BoardConfigError(str(e))
        except Exception as e:
            logger.error(f"{driver.label}: board {request.get('id')} did not answer: {e}")
            self.last_add_error = str(e) or (None if isinstance(e, DriverError) else type(e).__name__)
            return False
        try:
            os.makedirs("conf", exist_ok=True)
            os.makedirs("calib", exist_ok=True)
            driver.ensure_settings(board)
            calib_file = f"calib/{board['name']}_{board['id']}.cal"
            if not os.path.exists(calib_file):
                with open(calib_file, 'w') as f:
                    for _ in range(int(board['chan'])):
                        f.write("0.0 1.0\n")
            driver.board_added(dict(board))
        except Exception as e:
            logger.error(f"Error adding board {board['id']} of {driver.label}: {e}")
            self.last_add_error = str(e) or type(e).__name__
            try:
                driver.board_removed(dict(board))
            except Exception as removal:
                logger.debug(f"{driver.key}.board_removed({board['id']}): {removal}")
            return False
        # The caller's dict becomes the entry.
        request.clear()
        request.update(board)
        self._insert_board_sorted(request)
        self._update_project()
        logger.info(f"Added {driver.label} board {request['name']} (ID {request['id']})")
        return True

    def remove_board(self, board_id: Any) -> bool:
        board_id = str(board_id)
        index = next((i for i, b in enumerate(self.daq_state['boards']) if str(b['id']) == board_id), None)
        if index is None:
            logger.warning(f"Board with ID {board_id} not found")
            return False
        try:
            board = self.daq_state['boards'][index]
            driver = registry.driver_for(board)
            if driver is not None:
                try:
                    driver.board_removed(dict(board))
                except Exception as e:
                    logger.warning(f"{driver.key}.board_removed({board_id}): {e}")
            if driver is None or not driver.pages:
                # Settings drawn from a driver's schema go with the board: a
                # board added later under this id may be another device, and
                # must not inherit them unseen.
                remove_settings_file(board)
            calib_file = f"calib/{board['name']}_{board['id']}.cal"
            if os.path.exists(calib_file):
                os.remove(calib_file)
            removed = self.daq_state['boards'].pop(index)
            self._update_project()
            logger.info(f"Removed board: {removed['name']} (ID: {removed['id']})")
            return True
        except Exception as e:
            logger.error(f"Error removing board: {e}")
            return False

    # ── whether the boards answer ────────────────────────────────────────────

    def check_board_connectivity(self) -> Dict[str, Dict[str, Any]]:
        """
        {board_id: {'connected', 'ready', 'failed', 'acquiring'}} for every board.

        Who to ask depends on who holds the boards: between runs the driver,
        during a run the acquisition (which holds them; asking the driver's
        probe then would report every board as disconnected mid-run).
        acquiring, between runs: a board a stop did not reach (True), or one
        that does not answer the question (None).
        """
        running = self.is_running()
        out = {}
        for board in self.daq_state['boards']:
            board_id = str(board['id'])
            driver = registry.driver_for(board)
            acquiring = False
            if driver is None:
                connected = False
            elif demo.is_simulated(board):
                connected = True
            elif running:
                connected = _acquisition().connected_in_run(board_id)
            else:
                try:
                    connected = bool(_ask(driver, lambda: driver.connected(dict(board)), 'connected'))
                except Exception as e:
                    logger.debug(f"Board {board_id} not reachable: {e}")
                    connected = False
                if connected:
                    acquiring = self.board_acquiring(board)
            out[board_id] = {'connected': connected, 'ready': connected and not running and acquiring is False,
                             'failed': self.board_status.get(board_id, {}).get('failed', False),
                             'acquiring': acquiring}
        return out

    def board_acquiring(self, board) -> Optional[bool]:
        """Between runs: whether the board still acquires, as its driver
        reads it from the hardware; None when it does not answer."""
        driver = registry.driver_for(board)
        if driver is None or demo.is_simulated(board):
            return False
        try:
            return _ask(driver, lambda: driver.still_acquiring(dict(board)), 'still_acquiring')
        except Exception as e:
            logger.debug(f"Board {board.get('id')}: still acquiring? {e}")
            return None

    def still_acquiring(self) -> List[str]:
        """After a stop: "V1730 0 still acquiring". A board that does not answer
        (no probe connection, e.g. off when the server started) is not a stop
        problem: its card says so."""
        return [f"{b.get('name', 'board')} {b['id']} still acquiring" for b in self.daq_state['boards']
                if self.board_acquiring(b) is True]

    def reset_board(self, board_id: Any) -> bool:
        """"Reset board", between runs: its connection closed and reopened,
        and its driver's reset (CAEN: a software reset)."""
        board = next((b for b in self.daq_state['boards'] if str(b['id']) == str(board_id)), None)
        driver = registry.driver_for(board) if board is not None else None
        if driver is None:
            return False
        if demo.is_simulated(board):
            return True
        try:
            return bool(_ask(driver, lambda: driver.reset_board(dict(board)), 'reset_board'))
        except Exception as e:
            logger.warning(f"Board {board_id} was not reset: {e}")
            return False

    def refresh_board_connection(self, board_id: Any) -> bool:
        """Try to get a board back between runs ("Refresh connections")."""
        board = next((b for b in self.daq_state['boards'] if str(b['id']) == str(board_id)), None)
        if board is None:
            logger.error(f"Board configuration not found for board {board_id}")
            return False
        if demo.is_simulated(board):
            return True
        driver = registry.driver_for(board)
        if driver is None:
            return False
        try:
            return bool(_ask(driver, lambda: driver.reconnect(board), 'reconnect'))
        except Exception as e:
            logger.warning(f"Board {board_id} did not come back: {e}")
            return False

    def _drivers(self):
        return [info.driver for info in registry.drivers() if info.driver is not None]

    def release_digitizers(self) -> None:
        """Before a run: the drivers let go of what they hold between runs."""
        for driver in self._drivers():
            try:
                driver.release()
            except Exception as e:
                logger.warning(f"{driver.key}.release(): {e}")

    def reacquire_digitizers(self, attempts: int = 3, delay: float = 1.0) -> Dict[str, bool]:
        """After a run: {board id: reopened}. Best-effort."""
        results: Dict[str, bool] = {}
        for driver in self._drivers():
            try:
                results.update(driver.reacquire(attempts, delay))
            except Exception as e:
                logger.warning(f"{driver.key}.reacquire(): {e}")
        return results

    def cleanup(self) -> None:
        """The server stops: the monitor, and every connection the drivers hold."""
        logger.info("Cleaning up the board connections")
        self.stop_board_monitoring()
        for driver in self._drivers():
            try:
                driver.cleanup()
            except Exception as e:
                logger.warning(f"{driver.key}.cleanup(): {e}")
        self.board_status.clear()

    def __del__(self) -> None:
        try:
            self.cleanup()
        except Exception as e:
            # The logger may be gone while the interpreter ends.
            print(f"Error during board manager cleanup: {e}")

    def get_file_bandwidth(self) -> float:
        """The file write rate of the run in MB/s, summed over the boards."""
        try:
            return sum(b.get('write_rate', 0.0) for b in _acquisition().stats()) / (1024.0 * 1024.0)
        except Exception as e:
            logger.debug(f"Error getting file bandwidth: {e}")
            return 0.0

    # ── registers during a run ───────────────────────────────────────────────

    def snapshot_run_registers(self) -> None:
        """Keep each board's register dump as this run starts with it."""
        snapshot: Dict[str, Dict[str, Any]] = {}
        for board in self.daq_state.get('boards', []):
            data = read_settings_file(board, None)
            if data is None:
                logger.warning(f"No register snapshot for board {board.get('id')}: no settings file")
            elif isinstance(data, dict) and isinstance(data.get('registers'), dict):
                snapshot[str(board['id'])] = data['registers']
        self._run_start_registers = snapshot
        self._run_written = {}
        self._run_scale_changes = {}
        self._run_live_values = {}

    def run_registers(self, board_id: str) -> Optional[Dict[str, Any]]:
        """The registers this run started with on this board, or None between runs."""
        if not self.is_running():
            return None
        return self._run_start_registers.get(str(board_id))

    def run_scale_changes(self, board_id: str) -> Dict[int, list]:
        """Per channel, the energy-scale fields written to the board since the run started."""
        changes = self._run_scale_changes.get(str(board_id), {})
        return {ch: sorted(fields) for ch, fields in changes.items() if fields}

    # The DPP-PHA registers that set where a line lands on the energy axis,
    # by offset in a channel's 0x1n00 block, with the bits that matter.
    _ENERGY_SCALE_FIELDS = {
        0xC4: [('Fine Gain', 0xFFFF)],
        0x80: [('Trapezoid Rescaling', 0x3F), ('Decimation', 0x300), ('Decimation Gain', 0xC00)],
        0x5C: [('Trapezoid Rise Time', 0xFFF)],
        0x68: [('Decay Time', 0xFFFF)],
    }

    def _note_run_register(self, board_id: str, address: int, value: int) -> None:
        """
        A register written to the board during the run. The run's reference
        keeps the values it started with: the live spectrum holds the counts
        taken before the write too, so a peak in it is not at the new scale.
        A write that moves the energy scale is recorded for its channel
        instead, so the calculator can say the spectrum mixes two scales.
        """
        board_id, address, value = str(board_id), int(address), int(value)
        registers = self._run_start_registers.get(board_id)
        if not registers:
            return
        fields = self._ENERGY_SCALE_FIELDS.get(address & 0xFF)
        block = address & 0xF000
        if not fields or block not in (0x1000, 0x8000):
            return
        # 0x8nXX writes every channel at once (broadcast), 0x1nXX channel n.
        if block == 0x8000:
            offsets = {int(str(r.get('address', '')), 16) for r in registers.values()
                       if str(r.get('address', '')).lower().startswith('0x1')}
            channels = sorted({(a >> 8) & 0xF for a in offsets if a & 0xFF == address & 0xFF})
        else:
            channels = [(address >> 8) & 0xF]
        live = self._run_live_values.setdefault(board_id, {})
        for ch in channels:
            ch_addr = 0x1000 | (ch << 8) | (address & 0xFF)
            before = live.get(ch_addr)
            if before is None:
                for reg in registers.values():
                    try:
                        if int(str(reg.get('address', '')), 16) == ch_addr:
                            before = int(str(reg.get('value')), 16)
                            break
                    except (TypeError, ValueError):
                        continue
            live[ch_addr] = value
            for name, mask in fields:
                # Unknown start value: assume the write changed it.
                if before is None or (before & mask) != (value & mask):
                    self._run_scale_changes.setdefault(board_id, {}).setdefault(ch, set()).add(name)

    def _run_register_value(self, board_id: str, address: int) -> Optional[int]:
        """What the board holds at this address during a run: the last value
        written live, else the one the run started with. None between runs."""
        if not self.is_running():
            return None
        written = self._run_written.get(board_id, {})
        if address in written:
            return written[address]
        for reg in (self._run_start_registers.get(board_id) or {}).values():
            try:
                if int(str(reg.get('address', '')), 16) == address:
                    return int(str(reg.get('value', '')), 16)
            except (TypeError, ValueError):
                continue
        return None

    def write_board_register(self, board_id: str, address: int, value: int) -> Dict[str, Any]:
        """
        Write a register straight to a board (online tuning), through its
        driver: during a run the acquisition holds the board, between runs the
        probe connection does.

        Only registers on the safe list are written; anything else is reported
        back unwritten, with the reason, so the change still lives in the
        configuration file and applies at the next start.

        Returns {'written': bool, 'reason': str, 'via': 'run'|'probe'|''}
        """
        board = self.get_board_info(board_id)
        if board is None:
            return {'written': False, 'reason': f"No board with id {board_id}.", 'via': ''}
        driver = registry.driver_for(board)
        if driver is None or 'caen-registers' not in driver.pages:
            return {'written': False, 'via': '', 'reason': (
                "This board has no CAEN registers; change its settings on its own settings page.")}
        running = self.is_running()
        allowed, reason = is_online_safe(int(address), board.get('dpp', 'DPP-PSD'),
                                         board.get('name'), board.get('amc_firmware'),
                                         # Fields held until the next run matter only during one.
                                         value=int(value) if running else None,
                                         previous=self._run_register_value(str(board_id), int(address)))
        if not allowed:
            return {'written': False, 'reason': reason, 'via': ''}
        written = driver.write_register(str(board_id), int(address), int(value))
        if running:
            if written:
                self._run_written.setdefault(str(board_id), {})[int(address)] = int(value)
                self._log_register_change(board, int(address), int(value))
                self._note_run_register(str(board_id), int(address), int(value))
                return {'written': True, 'reason': '', 'via': 'run'}
            return {'written': False, 'via': 'run', 'reason': (
                "The running acquisition did not accept the write. The configuration has "
                "been saved and applies at the next run.")}
        if written:
            return {'written': True, 'reason': '', 'via': 'probe'}
        return {'written': False, 'via': 'probe', 'reason': (
            "The board did not accept the write — it may be disconnected. The configuration "
            "has been saved and applies at the next run.")}

    REGISTER_HISTORY_FILE = "register_history.jsonl"

    def _log_register_change(self, board: Dict[str, Any], address: int, value: int) -> None:
        """A register written during a saved run is logged in the run directory,
        with its time: the settings copied at the start no longer tell the whole
        story of the data (as calib_history.jsonl does for calibrations)."""
        if not self.daq_state.get('save'):
            return
        run_dir = f"data/run{self.daq_state.get('run')}"
        if not os.path.isdir(run_dir):
            return
        entry = {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "board": str(board.get('id')), "board_name": str(board.get('name')),
                 "address": f"0x{address:04X}", "value": f"0x{value:X}"}
        try:
            with open(os.path.join(run_dir, self.REGISTER_HISTORY_FILE), "a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            logger.warning(f"Could not log the register change in {run_dir}: {e}")

    @staticmethod
    def prepare_settings(boards: List[Dict[str, Any]]) -> None:
        """Before a run copies them: each board's settings file as the run
        will use it. As at the server's start: a driver that cannot is logged,
        and the run goes on with the file as it is."""
        for board in boards:
            driver = registry.driver_for(board)
            if driver is None:
                continue
            try:
                driver.ensure_settings(board)
            except Exception as e:
                logger.error(f"Could not prepare the settings of board {board.get('id')}: {e}")


_manager: Optional[BoardManager] = None


def get_manager(test_flag: bool = False) -> BoardManager:
    global _manager
    if _manager is None:
        _manager = BoardManager(test_flag=test_flag)
    return _manager
