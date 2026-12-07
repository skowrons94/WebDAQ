"""
DAQ Manager Module

This module provides centralized management of the Data Acquisition (DAQ) system state,
including board configurations, run control, and settings persistence. It extracts
the DAQ logic from the experiment routes to improve code organization.

Key Features:
- DAQ state management (running status, run number, save settings)
- Board configuration management (add/remove CAEN boards)
- Settings persistence to JSON files
- caendaq acquisition lifecycle + board-failure monitoring
- Run directory management
- Board information queries for digitizer control

Author: WebDAQ Refactoring
Purpose: Centralized DAQ state management
"""

import os
import json
import time
import logging
import threading
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime
from typing import Callable, Dict, List, Optional, Any

from .digitizer_container import DigitizerContainer
from .telegram_notifier import TelegramNotifier
from . import demo
from . import driver_runs
from ..hardware.daq import registry as daq_drivers
from ..utils.board_files import BOARD_FILE_LOCK, write_json_atomic
from ..utils.safe_registers import is_online_safe
from ..utils.board_defaults import default_board_config
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)


class BoardConfigError(ValueError):
    """A board configuration the operator has to fix (not a hardware failure).

    The message is written for the operator and is shown verbatim in the UI.
    """



def _requester():
    """Who asked, when a person's request does this (a reset from the page)."""
    try:
        from flask import has_request_context
        if not has_request_context():
            return None
        from ..utils.jwt_utils import current_account
        account = current_account()
        return account.username if account else None
    except Exception:
        return None


def overwrite_marker(run_number: int) -> str:
    """Written while run N is being overwritten (data/runN.overwriting.json)."""
    return os.path.join('data', f'run{int(run_number)}.overwriting.json')


class DAQManager:
    """
    Centralized manager for DAQ system state and operations.
    
    Handles all aspects of DAQ configuration including board management,
    run control settings, and persistence of state information.
    """
    
    def __init__(self, test_flag: bool = False):
        """
        Initialize DAQ Manager.
        
        Args:
            test_flag: Enable test mode for development
        """
        self.logger = logging.getLogger(__name__ + '.DAQManager')
        self.test_flag = test_flag
        # One writer at a time for conf/settings.json (see _update_project).
        self._state_file_lock = threading.Lock()
        
        # Initialize DAQ state
        self.daq_state = self._load_or_create_state()

        # Each CAEN board's registers as the running run started with them
        # (board id -> register dump), whether or not the run saves: the
        # energy-scale calculator compares a live peak with the settings that
        # produced it, not with the configuration edited since, nor with what
        # was written to the board mid-run (_note_run_register records that).
        self._run_start_registers: Dict[str, Dict[str, Any]] = {}
        self._run_written: Dict[str, Dict[int, int]] = {}
        # Energy-scale fields written to a board during the run, per board and
        # channel (see _note_run_register), and the value each such register
        # holds on the board now.
        self._run_scale_changes: Dict[str, Dict[int, set]] = {}
        self._run_live_values: Dict[str, Dict[int, int]] = {}

        # Acquisition runs inside this process, so a fresh manager means nothing is
        # acquiring — whatever the file says. A 'running' left behind by a crash or
        # a restart used to make the server claim a run was in progress: recovery
        # refused to reopen the boards, the stall alert watched an empty board list,
        # and the charge was filed against a run that had ended.
        if self.daq_state.get('running'):
            self.logger.warning(
                "conf/settings.json says a run was in progress, but the acquisition "
                "cannot survive a restart — clearing that flag. Run "
                f"{self.daq_state.get('run')} ended when the server stopped.")
            # Closed properly by close_run_left_open(), once there is a database.
            run_at_load = getattr(self, '_running_run_at_load', None)
            self._run_left_open = (run_at_load if run_at_load is not None else self.daq_state.get('run'),
                                   bool(self.daq_state.get('save')))
            self.daq_state['running'] = False
            self.daq_state['start_time'] = None
        
        # Initialize digitizer container for persistent connections
        self.digitizer_container = DigitizerContainer(test_flag=test_flag)
        
        # Initialize board monitoring
        self.board_status = {}  # Track board failure status: {board_id: {'failed': bool, 'last_value': int}}
        self.monitor_thread = None
        self.monitor_stop_event = threading.Event()

        # Auto-restart on board failure settings, kept in conf/settings.json so a
        # server restart does not silently switch the protection off.
        self.auto_restart_enabled = bool(self.daq_state.get('auto_restart_enabled', False))
        self.auto_restart_delay = max(5, int(self.daq_state.get('auto_restart_delay', 30)))
        self.restart_pending = False  # Flag to indicate restart is in progress
        self.last_restart_info = None  # Info about the last auto-restart event
        self._claimed_run: Optional[int] = None   # see claim_run_directory
        # Why the last add_board() answered False, when a driver said why.
        self.last_add_error: Optional[str] = None
        # Held while a run is started, stopped, restarted or reset.
        self.run_lock = threading.Lock()
        # Held by every read-modify-write of a run's notes (editor, quick
        # notes, the charge and auto-restart notes), so none is lost.
        self.notes_lock = threading.Lock()
        self._claim_lock = threading.Lock()
        self.restart_callback = None  # Callback function to trigger restart

        # Flask app reference for background threads that need app context
        self.flask_app = None

        # Called when a run starts or stops, whatever started or stopped it —
        # the charge integration hangs off this so it can never be left running
        # by a client that failed to say "stop".
        self.run_state_listeners: List[Callable[[bool], None]] = []

        # Telegram notification settings (loaded from persistent storage)
        self.telegram = TelegramNotifier()
        
        # Initialize persistent connections for existing boards (CAEN only: an
        # SIS3316 is reached over UDP by sis3316_acquisition, opened on demand)
        for board in self.daq_state.get('boards', []):
            board_id = str(board['id'])
            if str(board.get('vendor', '')).lower() == 'sis3316':
                continue
            if daq_drivers.is_plugin_board(board):
                continue      # its driver opens it (demo mode: there is nothing to open)
            if not self.digitizer_container.add_board(board):
                self.logger.warning(f"Failed to create persistent connection for board {board_id}")

        # A board listed in settings.json whose register file is missing leaves
        # every register-driven page (tuner, CAEN dashboard) empty and a run
        # unable to configure. Rebuild what is missing instead of carrying the
        # inconsistency forward.
        self._repair_board_configs()
        
        # Acquisition runs in-process via caen_acquisition (the caendaq module).
        self.logger.info("Acquisition backend: caendaq")

        # Update project files
        self._update_project()
    
    def _ensure_directories(self) -> None:
        """Ensure required directories exist."""
        directories = ['conf', 'calib', 'data']
        for directory in directories:
            if not os.path.exists(directory):
                os.makedirs(directory)
                self.logger.debug(f"Created directory: {directory}")
    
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
        from ..utils import conf_files
        self._ensure_directories()

        settings_file = 'conf/settings.json'
        default_state = {
            'running': False,
            'start_time': 0,
            'run': 0,
            'save': False,
            'limit_size': False,
            'file_size_limit': 0,
            'boards': [],
        }

        def check(data):
            if not isinstance(data, dict):
                return 'not an object'
            if not isinstance(data.get('boards', []), list):
                return 'its boards are not a list'
            return None

        existed = os.path.exists(settings_file)
        good_copy = conf_files._read_bak(settings_file, check) is not None
        before = len(conf_files.problems())
        state = conf_files.load_json(settings_file, default_state, validate=check, what='the DAQ settings')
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
                self.logger.error(f"The DAQ settings were unreadable and had no good copy: "
                                  f"{len(rebuilt)} board(s) rebuilt from their register files "
                                  f"({', '.join(b['name'] + ' ' + str(b['id']) for b in rebuilt)}). "
                                  "Check their connection settings on the Boards page.")
        # The run that was going when the server stopped is the one this file
        # (or its last good copy) names: kept before the floor below moves the
        # number on, so close_run_left_open closes that run, not the next.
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
            self.logger.warning(f"The next run number was {run}, below the runs on disk: it is {floor} now.")
            state['run'] = floor
        if recovered or not existed:
            self.daq_state = state
            self._update_project()
            self.logger.info("Created or restored the DAQ state")
        else:
            self.logger.info("Loaded existing DAQ state")
        self.state_recovered = recovered or not existed
        return state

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
            self.logger.warning(f"The next run number was {run}, below the recorded runs: it is {floor} now.")
            return floor
        return None

    def _boards_from_register_files(self) -> List[Dict[str, Any]]:
        """Board entries rebuilt from conf/<model>_<id>.json, which each hold
        what was read from the board (model, link, firmware). The VME address
        is not in them: the Boards page says to check it."""
        from .board_scanner import dpp_from_firmware
        boards = []
        link_types = {'0': 'USB', '1': 'Optical', '5': 'A4818'}
        try:
            names = sorted(os.listdir('conf'))
        except OSError:
            return boards
        for name in names:
            if not name.endswith('.json') or '_' not in name:
                continue
            stem = name[:-5]
            model, _, board_id = stem.rpartition('_')
            if not board_id.isdigit() or not model:
                continue
            try:
                with open(os.path.join('conf', name), encoding='utf-8') as f:
                    dump = json.load(f)
                info = dump.get('dgtzs') or {}
                if not isinstance(dump.get('registers'), dict) or not info:
                    continue
            except (OSError, ValueError, AttributeError):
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

    def _update_project(self) -> None:
        """Persist the DAQ state to conf/settings.json.

        Written to a temporary file and moved into place, under a lock: this is
        called from request threads and from background threads (the auto-restart,
        the run-state listeners), and two interleaved writes used to leave invalid
        JSON — which the next start read as "no boards configured", replacing the
        board configuration with an empty one.
        """
        path = 'conf/settings.json'
        try:
            from ..utils import conf_files
            with self._state_file_lock:
                # Also kept as settings.json.bak: the copy a damaged file is
                # restored from (utils/conf_files.py).
                conf_files.save_json(path, self.daq_state, indent=4)
            self.logger.debug("Project configuration updated")
        except Exception as e:
            self.logger.error(f"Error updating project: {e}")
    
    def get_state(self) -> Dict[str, Any]:
        """
        Get current DAQ state.
        
        Returns:
            Complete DAQ state dictionary
        """
        return self.daq_state.copy()
    
    def is_running(self) -> bool:
        """True if a run is active (tracked via set_running_state)."""

        return self.daq_state['running']
    
    def get_run_number(self) -> int:
        """
        Get current run number.
        
        Returns:
            Current run number
        """
        return self.daq_state['run']
    
    def set_run_number(self, run_number: int) -> None:
        """
        Set run number.
        
        Args:
            run_number: New run number
        """
        self.daq_state['run'] = run_number
        self._update_project()
        self.logger.info(f"Run number set to {run_number}")
    
    def get_save_data(self) -> bool:
        """
        Get save data setting.
        
        Returns:
            True if data saving is enabled
        """
        return self.daq_state['save']
    
    def set_save_data(self, save: bool) -> None:
        """
        Set save data setting.
        
        Args:
            save: Enable/disable data saving
        """
        self.daq_state['save'] = save
        self.daq_state.pop('settings_rebuilt', None)       # Save was set by a person
        self._update_project()
        self.logger.info(f"Save data set to {save}")
    
    def get_limit_data_size(self) -> bool:
        """
        Get limit data size setting.
        
        Returns:
            True if data size limiting is enabled
        """
        return self.daq_state['limit_size']
    
    def set_limit_data_size(self, limit_size: bool) -> None:
        """
        Set limit data size setting.
        
        Args:
            limit_size: Enable/disable data size limiting
        """
        self.daq_state['limit_size'] = limit_size
        self._update_project()
        self.logger.info(f"Limit data size set to {limit_size}")
    
    def get_data_size_limit(self) -> int:
        """
        Get data size limit value.
        
        Returns:
            File size limit in bytes
        """
        return self.daq_state['file_size_limit']
    
    def set_data_size_limit(self, file_size_limit: int) -> None:
        """
        Set data size limit value.
        
        Args:
            file_size_limit: File size limit in bytes
        """
        self.daq_state['file_size_limit'] = file_size_limit
        self._update_project()
        self.logger.info(f"Data size limit set to {file_size_limit}")
    
    def get_start_time(self) -> Optional[str]:
        """
        Get DAQ start time.

        Returns:
            Start time string or None if not running
        """
        return self.daq_state.get('start_time')

    def get_boards(self) -> List[Dict[str, Any]]:
        """
        Get list of configured CAEN boards.
        
        Returns:
            List of board configuration dictionaries
        """
        return self.daq_state['boards'].copy()
    
    @staticmethod
    def _has_registers(config_file: str) -> bool:
        """Whether a board config exists AND actually carries registers.

        Older test-mode runs wrote a placeholder with an empty "registers" block;
        treat those as missing so they get regenerated with real defaults.
        """
        try:
            with open(config_file) as f:
                return bool(json.load(f).get("registers"))
        except Exception:
            return False

    @staticmethod
    def board_config_path(board: Dict[str, Any]) -> str:
        """Where a board's register dump lives."""
        return f"conf/{board.get('name')}_{board.get('id')}.json"

    def _repair_board_configs(self) -> None:
        """
        Rebuild register files that are missing or empty.

        The board list and the register dumps are separate files, so they can
        drift apart — a config deleted by hand, a copied settings.json, an
        interrupted first start. The symptom is a board that looks configured
        while /digitizer/<id>/registers answers "Registers not found", which
        reads as a broken page rather than as missing data. Rebuilding here
        means the server comes up consistent with what it advertises.
        """
        from .sis3316_acquisition import get_sis3316_acquisition, is_sis3316
        from ..utils import conf_files
        for board in self.daq_state.get('boards', []):
            if daq_drivers.is_plugin_board(board):
                # Its settings are the driver's own: a missing file is
                # recreated with the defaults of its schema.
                driver = daq_drivers.driver_for(board)
                try:
                    if driver is not None:
                        driver_runs.ensure_settings_file(driver, board)
                    else:
                        self.logger.error(daq_drivers.missing_reason(board))
                except Exception as e:
                    self.logger.error(f"Could not create settings for board {board.get('id')}: {e}")
                continue
            if is_sis3316(board):
                # Not a CAEN register dump: a missing settings file is simply
                # recreated with the SIS3316 defaults.
                try:
                    get_sis3316_acquisition(self.test_flag).ensure_settings_file(board)
                except Exception as e:
                    self.logger.error(f"Could not create settings for SIS3316 {board.get('id')}: {e}")
                continue
            config_file = self.board_config_path(board)
            if os.path.exists(config_file):
                # A damaged file (cut short, another encoding) is set aside,
                # listed on the page, and its last good copy put back, like
                # every other settings file; never silently rebuilt.
                with BOARD_FILE_LOCK:
                    conf_files.load_json(config_file, None, what=f"register settings of board {board.get('id')}")
            if self._has_registers(config_file):
                continue

            board_id = str(board['id'])
            self.logger.warning(f"Board {board_id} has no register configuration at {config_file}")
            try:
                os.makedirs('conf', exist_ok=True)
                if self.test_flag or demo.is_simulated(board):
                    config = default_board_config(
                        name=board.get('name', 'V1730'),
                        board_id=int(board['id']),
                        dpp=board.get('dpp', 'DPP-PSD'),
                        channels=int(board.get('chan', 16)),
                        amc_firmware=board.get('amc_firmware'),
                    )
                    with BOARD_FILE_LOCK:
                        write_json_atomic(config_file, config, backup=True)
                    self.logger.info(
                        f"Rebuilt default {board.get('dpp', 'DPP-PSD')} configuration for mock "
                        f"board {board_id} ({len(config['registers'])} registers)")
                elif self._read_registers_from_board(board, config_file):
                    self.logger.info(f"Re-read register configuration for board {board_id} from the board")
                    # Written by the board's library: its last good copy follows.
                    data = conf_files.load_json(config_file, None)
                    if data:
                        with BOARD_FILE_LOCK:
                            write_json_atomic(config_file + '.bak', data)
                else:
                    self.logger.error(
                        f"Board {board_id} is configured but its registers could not be read — "
                        "the tuner and the CAEN dashboard will have nothing to show. "
                        "Check the connection, then remove and re-add the board.")
            except Exception as e:
                self.logger.error(f"Could not rebuild configuration for board {board_id}: {e}")

    def _read_registers_from_board(self, board: Dict[str, Any], config_file: str) -> bool:
        """Dump a connected board's registers to its config file. False if unreachable."""
        board_id = str(board['id'])
        dgtz = self.digitizer_container.get_digitizer(board_id)
        if dgtz is None:
            return False
        lock = self.digitizer_container.get_connection_lock(board_id)
        try:
            if lock:
                lock.acquire()
            if not dgtz.get_connected():
                return False
            if board.get('dpp') == 'DPP-PHA':
                dgtz.read_pha(config_file)
            else:
                dgtz.read_psd(config_file)
        except Exception as e:
            self.logger.error(f"Reading registers from board {board_id} failed: {e}")
            return False
        finally:
            if lock:
                lock.release()
        # The dump says which firmware the board runs: keep it with the board,
        # the pages choose the register set from it.
        try:
            with open(config_file) as f:
                amc = (json.load(f).get('dgtzs') or {}).get('AMCFirmware')
            if amc and not board.get('amc_firmware'):
                board['amc_firmware'] = str(amc)
        except (OSError, ValueError, AttributeError):
            pass
        return self._has_registers(config_file)

    def find_board_with_id(self, board_id: Any) -> Optional[Dict[str, Any]]:
        """The already-configured board using this id, or None.

        Compares as strings because ids arrive both as numbers (settings.json)
        and as strings (the REST API).
        """
        for board in self.daq_state['boards']:
            if str(board['id']) == str(board_id):
                return board.copy()
        return None

    def _validate_new_board(self, board_config: Dict[str, Any]) -> None:
        """
        Check a board can be added, and normalise its id.

        Board ids must be unique: the id names the board's configuration file,
        identifies the board inside the unified data file, and selects the master
        of a synchronised chain. Two boards sharing one would overwrite each
        other's configuration and make their data indistinguishable — so this is
        rejected up front, before any file is written or any board is opened.

        Raises:
            BoardConfigError: with a message meant for the operator
        """
        raw_id = board_config.get('id')
        if raw_id is None or str(raw_id).strip() == '':
            raise BoardConfigError("A board ID is required.")

        try:
            board_id = int(str(raw_id).strip())
        except (TypeError, ValueError):
            raise BoardConfigError(f"Board ID must be a whole number (got '{raw_id}').")

        if board_id < 0:
            raise BoardConfigError(f"Board ID must not be negative (got {board_id}).")
        from .sis3316_acquisition import is_sis3316
        if self._wants_driver(board_config):
            driver = daq_drivers.driver_for(self._driver_request(board_config))
            if driver is None:
                raise BoardConfigError(daq_drivers.missing_reason(self._driver_request(board_config)))
            if board_id > driver.max_board_id:
                raise BoardConfigError(f"A Board ID of {driver.label} must be between 0 and "
                                       f"{driver.max_board_id} (got {board_id}).")
        elif board_id > 31 and not is_sis3316(board_config):
            # The CAEN board id (0xEF08) is 5 bits in every data aggregate header:
            # a larger one would be cut and collide with another board's data.
            raise BoardConfigError(f"A CAEN Board ID must be between 0 and 31 (got {board_id}).")

        existing = self.find_board_with_id(board_id)
        if existing is not None:
            raise BoardConfigError(
                f"Board ID {board_id} is already used by '{existing.get('name', 'another board')}'. "
                "Two boards cannot share an ID — it names the board's configuration file, "
                "identifies it in the data file, and picks the master of a synchronised chain. "
                "Give this board a different ID, or remove the existing one first."
            )

        # Real and simulated boards never take data together (services/demo.py).
        try:
            demo.check_new_board(board_config, self.daq_state['boards'])
        except demo.DemoError as e:
            raise BoardConfigError(str(e))

        # Store the id as a number so sorting and comparisons stay consistent
        # regardless of whether it arrived as "1" or 1.
        board_config['id'] = board_id

        # A CAEN board's node on its optical chain is its own field (the id is
        # WebDAQ's name for it): 0-7, 0 on USB and behind a VME bridge.
        if not self._wants_driver(board_config) and not is_sis3316(board_config):
            from .digitizer_container import board_node
            raw_node = board_config.get('node')
            if raw_node is not None and str(raw_node).strip() != '':
                try:
                    node = int(str(raw_node).strip())
                except (TypeError, ValueError):
                    raise BoardConfigError(f"The node must be a whole number from 0 to 7 (got '{raw_node}').")
                if not 0 <= node <= 7:
                    raise BoardConfigError(f"The node must be from 0 to 7 (got {node}).")
                board_config['node'] = node
            else:
                board_config['node'] = board_node(board_config)
            # Two entries for one board would open it twice. (Simulated boards
            # of test and demo mode have no link to share.)
            here = self._link_key(board_config)
            simulated = self.test_flag or demo.enabled()
            for other in ([] if simulated else self.daq_state['boards']):
                if not self._wants_driver(other) and not is_sis3316(other) and self._link_key(other) == here:
                    raise BoardConfigError(
                        f"'{other.get('name', 'Another board')}' (ID {other.get('id')}) is already at that "
                        f"link, node and VME address.")

    @staticmethod
    def _link_key(board: Dict[str, Any]):
        from .digitizer_container import board_node
        try:
            vme = int(str(board.get('vme', '0') or '0'), 16)
        except ValueError:
            vme = 0
        return (board.get('link_type', 'USB'), str(board.get('link_num', 0)), board_node(board), vme)

    def _insert_board_sorted(self, board_config: Dict[str, Any]) -> None:
        """Insert a board into daq_state['boards'], keeping it sorted by id."""
        board_id = int(board_config['id'])
        insert_index = 0
        for i, existing in enumerate(self.daq_state['boards']):
            if int(existing['id']) > board_id:
                insert_index = i
                break
            insert_index = i + 1
        self.daq_state['boards'].insert(insert_index, board_config)

    def add_board(self, board_config: Dict[str, Any]) -> bool:
        """
        Add a new CAEN board to the configuration.

        Args:
            board_config: Board configuration dictionary

        Returns:
            True if successful, False if the board could not be reached

        Raises:
            BoardConfigError: the configuration itself is invalid (e.g. an ID
                another board already uses). Raised before anything is written
                or opened, so a rejected board leaves no trace.
        """
        self.last_add_error = None
        self._validate_new_board(board_config)

        if self._wants_driver(board_config):
            return self._add_driver_board(board_config)

        from .sis3316_acquisition import is_sis3316
        if is_sis3316(board_config):
            return self._add_sis3316_board(board_config)

        try:
            # Test mode: no hardware. Register a mock board with sensible defaults
            # so the whole flow (add board -> start run -> mock data) works. The
            # MockDigitizer answers for any board added here.
            if self.test_flag:
                board_config.setdefault("name", "V1730")   # decodable default (PHA & PSD)
                board_config["chan"] = int(board_config.get("chan", 16))
                os.makedirs("conf", exist_ok=True)
                os.makedirs("calib", exist_ok=True)
                config_file = f"conf/{board_config['name']}_{board_config['id']}.json"
                # With no hardware to read, fabricate the register dump the
                # digitizer would have produced. It is the source of truth for
                # the dashboard and for how the run starts (0x8100), so an empty
                # one leaves the UI blank — regenerate those too.
                if not self._has_registers(config_file):
                    config = default_board_config(
                        name=board_config['name'],
                        board_id=int(board_config['id']),
                        dpp=board_config.get('dpp', 'DPP-PSD'),
                        channels=board_config['chan'],
                        amc_firmware=board_config.get('amc_firmware'),
                    )
                    with BOARD_FILE_LOCK:
                        write_json_atomic(config_file, config, backup=True)
                    self.logger.info(
                        f"Created default {board_config.get('dpp', 'DPP-PSD')} register "
                        f"configuration for mock board at {config_file} "
                        f"({len(config['registers'])} registers)")
                calib_file = f"calib/{board_config['name']}_{board_config['id']}.cal"
                with open(calib_file, 'w') as f:
                    for _ in range(board_config['chan']):
                        f.write("0.0 1.0\n")
                self._insert_board_sorted(board_config)
                self._update_project()
                self.logger.info(f"Added mock board: {board_config['name']} (ID {board_config['id']})")
                return True

            # Create persistent digitizer connection
            if not self.digitizer_container.add_board(board_config):
                self.logger.error(f"Failed to create persistent connection for board {board_config['id']}")
                # Why, for the page (no CAEN library, a CAEN error code).
                self.last_add_error = self.digitizer_container.last_error
                return False
            
            # Get board information from the persistent connection
            board_id = str(board_config['id'])
            dgtz = self.digitizer_container.get_digitizer(board_id)
            
            if dgtz is None:
                self.logger.error(f"Failed to get digitizer instance for board {board_id}")
                return False
            
            # Get board information
            lock = self.digitizer_container.get_connection_lock(board_id)
            refused = False
            with lock:
                if dgtz.get_connected():
                    board_info = dgtz.get_info()
                    board_config["name"] = board_info["ModelName"]
                    board_config["chan"] = int(board_info["Channels"])
                    # Which register manual applies (utils/caen_families.py):
                    # the x724 legacy and current DPP-PHA differ.
                    board_config["amc_firmware"] = str(board_info.get("AMC_FirmwareRel", ""))
                    board_config["roc_firmware"] = str(board_info.get("ROC_FirmwareRel", ""))
                    from .board_scanner import firmware_note
                    note = firmware_note(board_config["amc_firmware"])
                    if note:
                        self.logger.error(f"Board {board_id}: {note}")
                        self.last_add_error = note
                        refused = True
                    
                    else:
                        # Read and save register configuration
                        config_file = f"conf/{board_config['name']}_{board_config['id']}.json"
                        if board_config["dpp"] == "DPP-PHA":
                            dgtz.read_pha(config_file)
                        elif board_config["dpp"] == "DPP-PSD":
                            dgtz.read_psd(config_file)
                else:
                    self.logger.error(f"Board {board_id} not connected after creation")
                    refused = True
            # Closed after the board's lock is let go: closing takes the same
            # (not re-entrant) lock, and inside it the request would hang for good.
            if refused:
                self.digitizer_container.remove_board(board_id)
                return False

            # Open the file and search for reg_ef08 to set the "value" to board id
            with BOARD_FILE_LOCK:
                with open(config_file, 'r') as f:
                    config_data = json.load(f)
                if "reg_EF08" in config_data["registers"]:
                    config_data["registers"]["reg_EF08"]["value"] = f"0x{int(board_config['id']):X}"
                write_json_atomic(config_file, config_data, backup=True)
            
            # Create calibration file
            calib_file = f"calib/{board_config['name']}_{board_config['id']}.cal"
            with open(calib_file, 'w') as f:
                for channel in range(board_config['chan']):
                    f.write("0.0 1.0\n")
            
            # Add board to configuration in sorted order by board_id
            self._insert_board_sorted(board_config)

            # Update project
            self._update_project()
            
            self.logger.info(f"Added board: {board_config['name']} (ID: {board_config['id']})")
            return True
            
        except Exception as e:
            self.logger.error(f"Error adding board: {e}")
            # Clean up persistent connection on error
            board_id = str(board_config.get('id', ''))
            if board_id:
                self.digitizer_container.remove_board(board_id)
            return False
    
    @staticmethod
    def _driver_request(board_config: Dict[str, Any]) -> Dict[str, Any]:
        """The board being added, as far as choosing its driver goes: a
        simulated board is the demo driver's whatever else the form sent."""
        if demo.wants_simulated(board_config):
            return {'driver': daq_drivers.DEMO, 'id': board_config.get('id')}
        return board_config

    def _wants_driver(self, board_config: Dict[str, Any]) -> bool:
        """Whether a board being added is reached through a driver alone
        (hardware/daq): every kind but CAEN and SIS3316."""
        return daq_drivers.is_plugin_board(self._driver_request(board_config))

    def _add_driver_board(self, board_config: Dict[str, Any]) -> bool:
        """Add a board of a driver: check how it is reached against the
        driver's connection schema, ask the driver what is there (a wrong
        address is refused here rather than at the first run), and create its
        settings and calibration files."""
        from ..hardware.current.base import SettingError, changed_settings, default_settings
        key = daq_drivers.driver_key(self._driver_request(board_config))
        info = daq_drivers.get(key)
        driver = info.driver
        try:
            connection = changed_settings(driver.connection_schema,
                                          default_settings(driver.connection_schema),
                                          board_config.get('connection') or {})
        except SettingError as e:
            raise BoardConfigError(str(e))
        board: Dict[str, Any] = {
            'id': board_config['id'], 'driver': key, 'driver_version': info.version,
            'connection': connection, 'vme': '0',
            # What the older pages show in their columns for any board.
            'link_type': demo.SIMULATED_LINK if driver.capabilities.simulated else info.label,
            'link_num': ', '.join(str(v) for v in connection.values() if str(v) != '')[:80] or '0',
        }
        if driver.capabilities.simulated:
            board['simulated'] = True
        try:
            found = driver_runs.guarded(lambda: driver.probe(dict(board)), driver.probe_timeout_s,
                                        'probe') or {}
        except Exception as e:
            self.logger.error(f"{info.label}: board {board['id']} did not answer: {e}")
            self.last_add_error = str(e) or type(e).__name__
            return False
        name = ''.join(c if c.isalnum() or c == '-' else '-' for c in str(found.get('model') or info.label))
        name = name.strip('-')[:40] or 'Board'
        board['name'] = name if name[0].isalpha() else f'B{name}'
        try:
            board['chan'] = max(1, min(256, int(found.get('channels') or driver.default_channels)))
        except (TypeError, ValueError):
            board['chan'] = driver.default_channels
        variant = str(board_config.get('dpp') or found.get('variant') or '')
        board['dpp'] = variant if variant in driver.capabilities.variants else info.label
        for extra in ('serial', 'firmware'):
            if found.get(extra) is not None:
                board[extra] = str(found[extra])
        try:
            os.makedirs("conf", exist_ok=True)
            os.makedirs("calib", exist_ok=True)
            driver_runs.ensure_settings_file(driver, board)
            calib_file = f"calib/{board['name']}_{board['id']}.cal"
            if not os.path.exists(calib_file):
                with open(calib_file, 'w') as f:
                    for _ in range(board['chan']):
                        f.write("0.0 1.0\n")
            driver.board_added(dict(board))
        except Exception as e:
            self.logger.error(f"Error adding board {board['id']} of {info.label}: {e}")
            self.last_add_error = str(e) or type(e).__name__
            return False
        # The caller's dict becomes the entry, as for the other kinds.
        board_config.clear()
        board_config.update(board)
        self._insert_board_sorted(board_config)
        self._update_project()
        self.logger.info(f"Added {info.label} board {board['name']} (ID {board['id']})")
        return True

    def _add_sis3316_board(self, board_config: Dict[str, Any]) -> bool:
        """Add a Struck SIS3316 reached over Ethernet (UDP).

        The board is identified over the network before it is added (the mock
        stands in for it in test mode), so a wrong address is refused here
        rather than at the first run. Its settings file is the sis3316daq
        settings format, created with defaults on first add.
        """
        from .sis3316_acquisition import DEFAULT_HOST, VENDOR, get_sis3316_acquisition
        sis = get_sis3316_acquisition(self.test_flag)
        board_config.update({
            "name": "SIS3316", "chan": 16, "dpp": "SIS3316", "vendor": VENDOR,
            "link_type": "Ethernet", "vme": "0",
            "link_num": str(board_config.get("link_num") or DEFAULT_HOST).strip(),
        })
        try:
            info = sis.identify(board_config, self.daq_state['boards'])
        except Exception as e:
            sis.forget(board_config['id'])
            self.logger.error(f"SIS3316 at {board_config['link_num']} did not answer: {e}")
            return False
        board_config["serial"] = info.get("serial")
        os.makedirs("calib", exist_ok=True)
        sis.ensure_settings_file(board_config)
        calib_file = f"calib/{board_config['name']}_{board_config['id']}.cal"
        if not os.path.exists(calib_file):
            with open(calib_file, 'w') as f:
                for _ in range(board_config['chan']):
                    f.write("0.0 1.0\n")
        self._insert_board_sorted(board_config)
        self._update_project()
        self.logger.info(f"Added SIS3316 serial {info.get('serial')} at {board_config['link_num']} "
                         f"(ID {board_config['id']})")
        return True

    def remove_board(self, board_id: str) -> bool:
        """
        Remove a CAEN board from the configuration.
        
        Args:
            board_id: ID of board to remove
            
        Returns:
            True if successful, False otherwise
        """
        try:
            board_id = str(board_id)  # Ensure it's a string
            
            # Find the board by ID
            board_index = None
            for i, board in enumerate(self.daq_state['boards']):
                if str(board['id']) == board_id:
                    board_index = i
                    break
            
            if board_index is not None:
                board = self.daq_state['boards'][board_index]
                
                # Remove persistent digitizer connection
                from .sis3316_acquisition import get_sis3316_acquisition, is_sis3316
                if daq_drivers.is_plugin_board(board):
                    driver = daq_drivers.driver_for(board)
                    if driver is not None:
                        try:
                            driver.board_removed(dict(board))
                        except Exception as e:
                            self.logger.warning(f"{driver.key}.board_removed({board_id}): {e}")
                    # Its settings go with it, like its calibration below: a
                    # board added later under this id may be another device,
                    # and must not inherit them unseen.
                    settings_file = self.board_config_path(board)
                    if os.path.exists(settings_file):
                        os.remove(settings_file)
                elif is_sis3316(board):
                    get_sis3316_acquisition(self.test_flag).forget(board_id)
                else:
                    self.digitizer_container.remove_board(board_id)
                
                # Remove calibration file
                calib_file = f"calib/{board['name']}_{board['id']}.cal"
                if os.path.exists(calib_file):
                    os.remove(calib_file)
                
                # Remove board from configuration
                removed_board = self.daq_state['boards'].pop(board_index)
                
                # Update project
                self._update_project()
                
                self.logger.info(f"Removed board: {removed_board['name']} (ID: {removed_board['id']})")
                return True
            else:
                self.logger.warning(f"Board with ID {board_id} not found")
                return False
                
        except Exception as e:
            self.logger.error(f"Error removing board: {e}")
            return False
    
    def check_run_directory(self) -> bool:
        """Whether a saved start under the current number would replace a run
        (the page's overwrite question): the same rule as Start's refusal."""
        return self.run_exists(int(self.daq_state['run']))

    def run_exists(self, run_number: int) -> bool:
        """A run is there when its directory holds run files (not only the
        settings a failed start copied) or its record is finished. Needs an
        application context."""
        from .run_data import holds_run_files
        from ..models.run_metadata import RunMetadata
        directory = f"data/run{run_number}"
        if os.path.isdir(directory) and holds_run_files(directory):
            return True
        record = RunMetadata.query.filter_by(run_number=run_number).first()
        return record is not None and record.end_time is not None
    
    def claim_run_directory(self, run_number: int) -> None:
        """Called by every step that writes into data/run<N> at a start (the
        current log, stats.csv and the acquisition, in whichever order the
        start sequence runs them): the first one sets an old directory aside,
        the others find it already theirs. The claim ends when the run stops."""
        with self._claim_lock:
            if self._claimed_run == run_number:
                return
            self._set_aside_old_run(run_number)
            os.makedirs(f"data/run{run_number}", exist_ok=True)
            self._claimed_run = run_number

    def overwrite_done(self, run_number: int) -> None:
        """The overwritten run's record now describes the new run."""
        try:
            os.remove(overwrite_marker(run_number))
        except OSError:
            pass

    def adopt_overwritten_record(self, row) -> bool:
        """At the stop of an overwriting run whose start could not make the
        record its own (record_run_start failed, its marker is still here):
        the record is made this run's now, before the stop writes its end,
        charge and notes, so that nothing of the earlier run describes these
        data and nothing written for this run is erased later. The earlier
        run's notes go to the log. The caller commits, then calls
        overwrite_done(). True when it did something."""
        number = int(row.run_number)
        try:
            with open(overwrite_marker(number), encoding='utf-8') as f:
                info = json.load(f)
            marked_at = datetime.fromisoformat(info['at']) if info.get('at') else None
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if marked_at is not None and row.start_time is not None and row.start_time >= marked_at:
            return False                     # already this run's (the marker's removal failed)
        from . import run_data
        if row.notes:
            self.logger.warning(f"Run {number}: its record was still the earlier run's; "
                                f"its notes were: {row.notes!r}")
        run_data.reset_record(row)
        started = None
        try:
            started = datetime.fromisoformat(self.daq_state.get('start_time')).astimezone().replace(tzinfo=None)
        except (TypeError, ValueError):
            pass
        row.start_time = started or marked_at or datetime.now()
        aside = str(info.get('aside') or 'nowhere (not found)')
        row.notes = (f"[This run's record could not be made at its start over an earlier run {number}: "
                     f"its stop made it this run's. The earlier run is kept as {aside}.]\n")
        return True

    def abandon_run_start(self, run_number: int) -> None:
        """A start that failed before acquiring: its claim on data/run<N> ends,
        and the settings it copied there are removed (an empty directory goes
        too), so a retry does not find "run N already exists" and a restart
        does not make a record for it. Anything else in the directory stays."""
        from .run_data import holds_run_files
        with self._claim_lock:
            if self._claimed_run == run_number:
                self._claimed_run = None
            run_dir = f"data/run{run_number}"
            marker = overwrite_marker(run_number)
            if os.path.isdir(run_dir) and holds_run_files(run_dir):
                if not os.path.exists(marker):
                    return
                # An overwrite whose start wrote files and then failed: those
                # are kept beside, and the earlier run comes back (left as it
                # was, the crash recovery took them for the new run and wiped
                # the earlier run's record).
                try:
                    with open(marker, encoding='utf-8') as f:
                        aside = json.load(f).get('aside')
                    if aside and os.path.isdir(aside):
                        failed = f"{run_dir}.failed-start-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
                        os.rename(run_dir, failed)
                        os.rename(aside, run_dir)
                        self.logger.warning(f"Run {run_number} did not start: its files are in {failed}, "
                                            f"the earlier run is back")
                    os.remove(marker)
                except (OSError, ValueError) as e:
                    self.logger.warning(f"Run {run_number} did not start; the earlier run could not be put back: {e}")
                return
            try:
                if os.path.isdir(run_dir):
                    for name in os.listdir(run_dir):
                        os.unlink(os.path.join(run_dir, name))
                    os.rmdir(run_dir)
                    self.logger.info(f"Run {run_number} did not start: its directory was removed")
                # An overwrite that did not happen: the earlier run comes back.
                if os.path.exists(marker):
                    with open(marker, encoding='utf-8') as f:
                        aside = json.load(f).get('aside')
                    if aside and os.path.isdir(aside):
                        os.rename(aside, run_dir)
                        self.logger.info(f"Run {run_number} did not start: the earlier run is back")
                    os.remove(marker)
            except (OSError, ValueError) as e:
                self.logger.warning(f"Run {run_number} did not start; its directory could not be put right: {e}")

    def _set_aside_old_run(self, run_number: int) -> Optional[str]:
        """A run started under a number whose directory already holds data (an
        overwrite, a run left unfinished by a crash) must not share it: the
        acquisition writes its files next to the old ones (run_N_0000_1…),
        RUReader converts them all as one run, and the old ROOT file, ROI and
        history files would pass for the new run's. The old directory is
        moved aside, never deleted. Returns where it went, or None."""
        run_dir = f"data/run{run_number}"
        if not os.path.isdir(run_dir):
            return None
        try:
            entries = os.listdir(run_dir)
        except OSError:
            return None
        if not entries:
            return None
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        target = f"{run_dir}.overwritten-{stamp}"
        n = 1
        while os.path.exists(target):
            n += 1
            target = f"{run_dir}.overwritten-{stamp}-{n}"
        # Said before it is done: a crash between the move and the new run's
        # record must not leave the old record over new (or no) data. Startup
        # (crash_recovery.finish_overwrites) reads this and puts things right.
        try:
            with open(overwrite_marker(run_number), 'w', encoding='utf-8') as f:
                json.dump({'run': run_number, 'aside': target, 'at': datetime.now().isoformat()}, f)
        except OSError as e:
            self.logger.warning(f"Run {run_number}: the overwrite could not be noted: {e}")
        os.rename(run_dir, target)
        self.logger.warning(f"Run {run_number} started again: its earlier files were moved to {target}")
        return target

    def prepare_run_start(self) -> bool:
        """
        Prepare for run start (create directories, copy configs).
        
        Returns:
            True if preparation successful
        """
        try:
            run_number = self.daq_state['run']
            save = self.daq_state['save']
            
            # Check if directory exists before starting DAQ
            data_dir = "data/"
            if not os.path.exists(data_dir):
                os.makedirs(data_dir)
            
            self._snapshot_run_registers()

            # If save is enabled, create the run directory
            if save:
                run_dir = f"data/run{run_number}/"
                self.claim_run_directory(run_number)
                
                # Everything the data cannot be interpreted without goes with
                # it: each board's settings, its energy calibration, and the
                # coincidence gates and time offsets the online spectra used.
                # RUReader stores these files in the ROOT file too.
                import shutil
                from .caen_acquisition import ensure_recording_bits
                from .sis3316_acquisition import is_sis3316
                files = []
                for board in self.daq_state['boards']:
                    # Fixed before the copy, so the run keeps the settings it ran with.
                    if daq_drivers.driver_key(board) == daq_drivers.CAEN:
                        ensure_recording_bits(board, self.logger)
                    files.append(f"conf/{board['name']}_{board['id']}.json")
                    files.append(f"calib/{board['name']}_{board['id']}.cal")
                files.append("conf/coincidences.json")
                files.append("conf/histograms.json")   # ROIs, ranges, rebinning
                for path in files:
                    if os.path.exists(path):
                        try:
                            shutil.copy2(path, run_dir)
                        except OSError as e:
                            self.logger.warning(f"Could not copy {path} into {run_dir}: {e}")
                # ensure_recording_bits may have changed the files just copied.
                self._snapshot_run_registers()
            
            return True
            
        except Exception as e:
            self.logger.error(f"Error preparing run start: {e}")
            return False
    
    def set_running_state(self, running: bool, start_time: Optional[str] = None) -> None:
        """
        Set DAQ running state.
        
        Args:
            running: True if DAQ is running
            start_time: Start time string (auto-generated if None)
        """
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
            # A marker still here means the start did not make the record the
            # new run's (record_run_start removes it when it does): it stays,
            # and the next startup does it, keeping what this stop wrote
            # (crash_recovery.finish_overwrites).
            self._claimed_run = None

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
                self.logger.error(f"Run state listener failed: {e}")

    def increment_run_number(self) -> None:
        """Increment run number (typically after successful run)."""
        if self.daq_state['save'] or self.test_flag:
            self.daq_state['run'] += 1
            self._update_project()
            self.logger.info(f"Run number incremented to {self.daq_state['run']}")
    
    def get_file_bandwidth(self) -> float:
        """
        Current file write bandwidth in MB/s, summed across boards, from the
        caendaq statistics.
        """
        try:
            from .caen_acquisition import get_caen_acquisition
            total_bps = sum(b.get('write_rate', 0.0)
                            for b in get_caen_acquisition(self.test_flag).stats())
            return total_bps / (1024.0 * 1024.0)
        except Exception as e:
            self.logger.debug(f"Error getting file bandwidth: {e}")
            return 0.0
    
    def _snapshot_run_registers(self) -> None:
        """Keep each CAEN board's register dump as this run starts with it."""
        from .sis3316_acquisition import is_sis3316
        snapshot: Dict[str, Dict[str, Any]] = {}
        for board in self.daq_state.get('boards', []):
            if is_sis3316(board) or daq_drivers.is_plugin_board(board):
                continue
            try:
                with open(f"conf/{board['name']}_{board['id']}.json") as f:
                    registers = json.load(f).get('registers')
                if isinstance(registers, dict):
                    snapshot[str(board['id'])] = registers
            except (OSError, ValueError, KeyError) as e:
                self.logger.warning(f"No register snapshot for board {board.get('id')}: {e}")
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
        written = getattr(self, '_run_written', {}).get(board_id, {})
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
        Write a register straight to a board (online tuning).

        Which of the two ways in depends on who holds the board: during a run
        that is caendaq, between runs it is the probe connection. The caller
        does not need to know which.

        Only registers on the safe list are written; anything else is reported
        back unwritten, with the reason, so the change still lives in the
        configuration file and applies at the next start.

        Returns:
            {'written': bool, 'reason': str, 'via': 'run'|'probe'|''}
        """
        board = self.find_board_with_id(board_id)
        if board is None:
            return {'written': False, 'reason': f"No board with id {board_id}.", 'via': ''}
        from .sis3316_acquisition import is_sis3316
        if is_sis3316(board):
            return {'written': False, 'via': '', 'reason': (
                "CAEN registers do not apply to the SIS3316; change its settings on "
                "its own settings page.")}
        if daq_drivers.is_plugin_board(board):
            return {'written': False, 'via': '', 'reason': (
                "This board has no CAEN registers; change its settings on its own "
                "settings page.")}

        allowed, reason = is_online_safe(int(address), board.get('dpp', 'DPP-PSD'),
                                         board.get('name'), board.get('amc_firmware'),
                                         # Fields held until the next run matter only during one.
                                         value=int(value) if self.is_running() else None,
                                         previous=self._run_register_value(str(board_id), int(address)))
        if not allowed:
            return {'written': False, 'reason': reason, 'via': ''}

        if self.is_running():
            from .caen_acquisition import get_caen_acquisition
            acquisition = get_caen_acquisition(self.test_flag)
            if acquisition.write_register(str(board_id), int(address), int(value)):
                self._run_written.setdefault(str(board_id), {})[int(address)] = int(value)
                self._log_register_change(board, int(address), int(value))
                self._note_run_register(str(board_id), int(address), int(value))
                return {'written': True, 'reason': '', 'via': 'run'}
            return {'written': False, 'via': 'run', 'reason': (
                "The running acquisition did not accept the write. The configuration has "
                "been saved and applies at the next run.")}

        if self.digitizer_container.write_register(str(board_id), int(address), int(value)):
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
            self.logger.warning(f"Could not log the register change in {run_dir}: {e}")

    def release_digitizers(self) -> None:
        """Close the persistent probe connections so caendaq can open the boards
        for a run. Best-effort; a no-op in test mode / when nothing is connected."""
        for board_id in self.digitizer_container.get_all_board_ids():
            dgtz = self.digitizer_container.get_digitizer(board_id)
            lock = self.digitizer_container.get_connection_lock(board_id)
            if dgtz is None:
                continue
            try:
                if lock:
                    with lock:
                        if dgtz.get_connected():
                            dgtz.close()
                elif dgtz.get_connected():
                    dgtz.close()
            except Exception as e:
                self.logger.warning(f"release_digitizers: board {board_id}: {e}")

    def reacquire_digitizers(self, attempts: int = 3, delay: float = 1.0) -> Dict[str, bool]:
        """Reopen the persistent probe connections after a run.

        Retries, because the first attempt right after a run routinely fails: the
        boards are closed by caendaq microseconds earlier and a CAEN link — an
        optical chain especially — is not always ready to be reopened that fast.
        Without the retry a single transient CommError left every board reading
        "Disconnected" on the dashboard for the rest of the session, since nothing
        else reopens them until the next run.

        Best-effort: a board that stays shut is logged, not raised. Returns
        {board_id: connected} so callers can say which ones came back.
        """
        results: Dict[str, bool] = {}
        for board_id in self.digitizer_container.get_all_board_ids():
            dgtz = self.digitizer_container.get_digitizer(board_id)
            lock = self.digitizer_container.get_connection_lock(board_id)
            if dgtz is None:
                continue

            tries = max(1, attempts)
            last_error: Optional[Exception] = None
            connected = False
            for attempt in range(tries):
                try:
                    if lock:
                        with lock:
                            if not dgtz.get_connected():
                                dgtz.open()
                            connected = dgtz.get_connected()
                    else:
                        if not dgtz.get_connected():
                            dgtz.open()
                        connected = dgtz.get_connected()
                    last_error = None
                except Exception as e:
                    last_error = e
                    connected = False

                # The retry hangs off the connection actually being back, not off
                # open() having raised: a board that comes back closed without an
                # error deserves the same second chance.
                if connected:
                    if attempt:
                        self.logger.info(
                            f"reacquire_digitizers: board {board_id} reopened on "
                            f"attempt {attempt + 1}")
                    break
                self.logger.debug(
                    f"reacquire_digitizers: board {board_id} attempt {attempt + 1}"
                    f"/{tries}: {last_error or 'still closed'}")
                if attempt < tries - 1:
                    time.sleep(delay)

            results[board_id] = connected
            if not connected:
                self.logger.warning(
                    f"reacquire_digitizers: board {board_id} did not reopen after "
                    f"{tries} attempts"
                    + (f": {last_error}" if last_error else "")
                    + " — it will show as disconnected until it is refreshed or a "
                      "new run is started.")
        return results

    def reset_acquisition(self) -> bool:
        """
        Reset the acquisition: stop board monitoring, tear down the caendaq DAQ,
        return the boards to the probe layer, and clear the running flag. Used by
        the 'Reset acquisition' button to recover from a stuck state.
        """
        # Never alongside a start, stop or auto-restart: two of them closing
        # and reopening the boards at once leave the state out of step with
        # the hardware (a run writing while the page says stopped).
        if not self.run_lock.acquire(timeout=60):
            self.logger.error("Reset refused: a start or stop has held the run for a minute")
            return False
        try:
            return self._reset_acquisition_locked()
        finally:
            self.run_lock.release()

    def _reset_acquisition_locked(self) -> bool:
        was_running = self.is_running()
        try:
            self.stop_board_monitoring()
        except Exception as e:
            self.logger.debug(f"reset: stop monitoring: {e}")
        try:
            from .caen_acquisition import get_caen_acquisition
            get_caen_acquisition(self.test_flag).stop()
        except Exception as e:
            self.logger.warning(f"reset: error stopping acquisition: {e}")
        if was_running:
            self.end_interrupted_run('a reset of the acquisition')
        try:
            self.reacquire_digitizers()
        except Exception as e:
            self.logger.debug(f"reset: reacquire: {e}")
        self.set_running_state(False)
        return True

    def close_run_left_open(self) -> Optional[int]:
        """
        Finish the records of runs the server did not get to stop: it was
        killed, or the computer lost power. Returns the highest such run, or
        None.

        Closed by what the database says (a record with a start and no end),
        not only by the run settings.json names: a damaged settings file may
        name another number. The end time is that of the last thing written
        to the run's directory, which is when the data stopped; the charge is
        integrated from its current.txt. The next run number then goes above
        every run closed here. Needs an application context. Called once, at
        startup (nothing is acquiring then).
        """
        left, self._run_left_open = getattr(self, '_run_left_open', None), None
        try:
            from app import db
            from ..models.run_metadata import RunMetadata
            from . import run_data
            from .run_metadata_snapshot import sync_run_metadata_file
            rows = {r.run_number: r for r in RunMetadata.query.filter(RunMetadata.end_time.is_(None)).all()}
            if left and left[0] is not None and left[1]:
                number = int(left[0])
                if number not in rows:
                    row = RunMetadata.query.filter_by(run_number=number).first()
                    if row is not None and row.end_time is None:
                        rows[number] = row
            closed = []
            for run_number, row in sorted(rows.items()):
                directory = run_data.run_dir(run_number)
                last_write = None
                if os.path.isdir(directory):
                    times = [os.path.getmtime(os.path.join(directory, name)) for name in os.listdir(directory)]
                    last_write = max(times) if times else None
                row.end_time = datetime.fromtimestamp(last_write) if last_write else datetime.now()
                row.stopped_by = row.stopped_by or 'server'
                note = '[The DAQ server stopped without closing this run; the end time is that of its last data.]'
                if row.accumulated_charge is None:
                    try:
                        from ..routes import current as current_routes
                        channel = current_routes._charge_channel_index()
                    except Exception:
                        channel = 0
                    charge = run_data.charge_from_current_file(run_number, channel)
                    if charge is not None:
                        row.accumulated_charge = charge
                        note += ' [Its charge was integrated from its current.txt.]'
                row.notes = f"{row.notes.rstrip()}\n\n{note}\n" if row.notes else f"{note}\n"
                closed.append(row)
            if closed:
                db.session.commit()
                for row in closed:
                    try:
                        sync_run_metadata_file(row)
                    except Exception as e:
                        self.logger.error(f"Run {row.run_number}: metadata.json not written again: {e}")
            numbers = [r.run_number for r in closed]
            if left and left[0] is not None and left[1]:
                numbers.append(int(left[0]))
            if not numbers:
                return None
            highest = max(numbers)
            try:
                current = int(self.daq_state.get('run') or 0)
            except (TypeError, ValueError):
                current = 0
            if current <= highest:
                self.daq_state['run'] = highest + 1
                self._update_project()
            self.logger.warning(f"Run(s) {', '.join(str(n) for n in sorted(set(numbers)))} were left open by a "
                                f"server that did not stop cleanly: closed now; the next run is "
                                f"{self.daq_state.get('run')}.")
            return highest
        except Exception as e:
            self.logger.error(f"Runs left open by the last server could not be closed: {e}")
            return None

    def end_interrupted_run(self, why: str) -> None:
        """A run interrupted by a reset or a server shutdown ends as a Stop would, in the
        same order: its end time, the next run number (when it was saved), the
        stopped state (which ends the charge integration: the boards' reopening
        below is no part of the run), then its stats.csv and current log."""
        run_number, saved = self.daq_state.get('run'), self.daq_state.get('save')
        if saved:
            try:
                from app import db
                from ..models.run_metadata import RunMetadata
                from .run_metadata_snapshot import sync_run_metadata_file
                from ..routes.experiment import _note_data_stopped
                row = RunMetadata.query.filter_by(run_number=run_number).first()
                adopted = row is not None and self.adopt_overwritten_record(row)
                if row is not None and row.end_time is None:
                    row.end_time = datetime.now()
                    row.stopped_by = _requester() or 'server'
                    # Why, and when its data stopped, as the other closes say.
                    note = f'[Ended by {why}.]'
                    row.notes = f"{row.notes.rstrip()}\n\n{note}\n" if row.notes else f"{note}\n"
                    try:
                        from .caen_acquisition import get_caen_acquisition
                        _note_data_stopped(row, get_caen_acquisition(self.test_flag).writer_failure())
                    except Exception as e:
                        self.logger.debug(f"run {run_number}: writer failure not read: {e}")
                    db.session.commit()
                    if adopted:
                        self.overwrite_done(run_number)
                    sync_run_metadata_file(row)
            except Exception as e:
                self.logger.error(f"reset: run {run_number} end time not recorded: {e}")
                try:
                    db.session.rollback()
                except Exception:
                    pass
            self.increment_run_number()
        self.set_running_state(False)
        try:
            from ..routes.stats import stats_manager
            if stats_manager.collecting:
                stats_manager.stop_run()
        except Exception as e:
            self.logger.error(f"reset: closing stats.csv failed: {e}")
        try:
            from ..routes import current as current_routes
            if current_routes.is_recording_run():
                current_routes.stop_run_recording()
        except Exception as e:
            self.logger.error(f"reset: closing the current log failed: {e}")
        # Its record files that could not be written are reported, as at Stop.
        if saved:
            try:
                from ..routes.experiment import _report_run_records
                _report_run_records(run_number)
            except Exception as e:
                self.logger.error(f"run {run_number}: unwritten files not reported: {e}")
        self.logger.warning(f"Run {run_number} ended by {why}")
    
    def get_board_info(self, board_id: str) -> Optional[Dict[str, Any]]:
        """
        Get information for a specific board.
        
        Args:
            board_id: Board ID string
            
        Returns:
            Board configuration dictionary or None if not found
        """
        # Board ids reach us as strings from the URL, but may be stored as ints
        # (boards added through the API keep the string, older/hand-written
        # settings.json files use numbers). Compare as strings so either works.
        for board in self.daq_state['boards']:
            if str(board['id']) == str(board_id):
                return board.copy()
        return None
    
    def get_board_by_index(self, index: int) -> Optional[Dict[str, Any]]:
        """
        Get board information by index.
        
        Args:
            index: Board index in the list
            
        Returns:
            Board configuration dictionary or None if not found
        """
        if 0 <= index < len(self.daq_state['boards']):
            return self.daq_state['boards'][index].copy()
        return None
    
    def _monitor_boards_thread(self, stop: Optional[threading.Event] = None) -> None:
        """
        Monitor board health from caendaq's board-FAIL counter (bit 26 of the
        aggregate header) — no board is polled directly, so there is no conflict
        with caendaq owning the digitizers during a run. On the FIRST failure of a
        board it sends a Telegram notification and, if enabled, triggers the
        auto-restart callback (once per board per run).
        """
        self.logger.info("Board monitoring thread started (caendaq board-FAIL)")

        try:
            from .caen_acquisition import get_caen_acquisition
            acq = get_caen_acquisition(self.test_flag)
        except Exception as e:
            self.logger.error(f"Board monitoring: no caendaq acquisition: {e}")
            acq = None

        # This thread's own event: a restarted monitor gets a new one, so an
        # old thread still finishing a CAEN read stops instead of running on
        # beside it.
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
                            self.logger.warning(
                                f"Board {board_id} FAILED (caendaq FAIL bit; {failures} aggregates)")
                            self.send_board_failure_notification(
                                board_id, self._get_failure_type_string(failures),
                                self.daq_state['run'])
                            if self.auto_restart_enabled and not self.restart_pending:
                                self._handle_auto_restart(board_id, failures, stop)
                    self._check_data_written(acq)

            except Exception as e:
                self.logger.error(f"Error in board monitoring thread: {e}")

            if stop.wait(1.0):
                break

        self.logger.info("Board monitoring thread stopped")

    def _check_data_written(self, acq) -> None:
        """A run whose data file can no longer be written (a full disk) takes
        no more data, though its boards look "running": said once, as a
        board failure (alert) and a Problem in the logbook. And any record
        file of the run (roi_history.csv, stats.csv, ...) that could not be
        written is said as soon as it happens, not only at the Stop."""
        from . import run_records
        run = self.daq_state.get('run')
        at = acq.writer_failure() if hasattr(acq, 'writer_failure') else None
        if at and not getattr(self, '_data_stop_reported', False):
            self._data_stop_reported = True
            self.data_stopped_at = at
            when = datetime.fromtimestamp(at).strftime('%H:%M:%S')
            self.logger.error(f"Run {run}: the data file could not be written since {when}; "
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

    def _get_failure_type_string(self, failures: int) -> str:
        """
        Describe a board failure for the Telegram alert and the run notes.

        caendaq reports only how many data blocks (board aggregates) carried the
        board's FAIL flag (bit 26) — typically a full internal buffer or a lost
        link. There is no failure register behind it, so the count is all there
        is to say; it used to be decoded as register bits, giving labels such as
        "Board Error (0x2)" that meant nothing.

        Args:
            failures: Number of aggregates with the FAIL flag so far this run
        """
        blocks = "data block" if failures == 1 else "data blocks"
        return f"Board FAIL flag ({failures} {blocks})"

    def _handle_auto_restart(self, board_id: str, failure_value: int,
                             stop: Optional[threading.Event] = None) -> None:
        """
        Handle auto-restart when a board failure is detected.
        Waits for the configured delay, then triggers the restart callback.

        Args:
            board_id: ID of the failed board
            failure_value: The register value indicating the failure type
        """
        stop = stop or self.monitor_stop_event
        self.restart_pending = True

        # Determine failure type from the register value
        failure_type = self._get_failure_type_string(failure_value)

        self.logger.warning(f"Auto-restart triggered: Board {board_id} - {failure_type}")
        self.logger.info(f"Waiting {self.auto_restart_delay} seconds before restart...")

        # Store restart info for later use
        self.last_restart_info = {
            'board_id': board_id,
            'failure_type': failure_type,
            'failure_value': failure_value,
            'timestamp': datetime.now().astimezone().isoformat(),
            'run_number': self.daq_state['run']
        }

        # Wait for the configured delay (checking if we should stop)
        for _ in range(self.auto_restart_delay):
            if stop.is_set():
                self.logger.info("Auto-restart cancelled - monitoring stopped")
                self.restart_pending = False
                return
            time.sleep(1)

        # Signal the monitoring thread to stop its loop
        stop.set()

        # Run the restart callback in a separate thread so we don't try to
        # join the monitoring thread from within itself
        if self.restart_callback:
            self.logger.info("Triggering restart callback...")
            restart_thread = threading.Thread(
                target=self._execute_restart_callback,
                args=(board_id, failure_type),
                daemon=True
            )
            restart_thread.start()
        else:
            self.logger.warning("No restart callback registered - cannot auto-restart")
            self.restart_pending = False

    def _execute_restart_callback(self, board_id: str, failure_type: str) -> None:
        """
        Execute the restart callback in a separate thread.
        Waits for the monitoring thread to exit first to avoid conflicts.

        Args:
            board_id: ID of the failed board
            failure_type: Description of the failure type
        """
        try:
            # Wait for the monitoring thread to finish exiting
            if self.monitor_thread and self.monitor_thread.is_alive():
                self.monitor_thread.join(timeout=10.0)

            self.restart_callback(board_id, failure_type)
        except Exception as e:
            self.logger.error(f"Error in restart callback: {e}")
        finally:
            # When the new run started, start_board_monitoring already cleared the
            # flag, and it may be set again by a failure in that run; only a
            # restart that did not get a run going is still ours to clear.
            if not (self.monitor_thread and self.monitor_thread.is_alive()):
                self.restart_pending = False
    
    def start_board_monitoring(self) -> None:
        """
        Start the board monitoring thread.
        Should be called when a run starts.
        """
        if self.monitor_thread and self.monitor_thread.is_alive():
            # It should have been stopped with the last run. A thread wedged in a
            # CAEN read survives its 5 s join, and returning here used to leave the
            # new run with no monitoring thread at all — no failure detection, no
            # alert, no auto-restart — with the previous run's flags still set.
            self.logger.warning(
                "The board monitor from the previous run is still finishing; asking "
                "it to stop and starting a fresh one for this run")
            self.monitor_stop_event.set()
            self.monitor_thread.join(timeout=2.0)
            if self.monitor_thread.is_alive():
                self.logger.warning(
                    "The previous board monitor has not exited; it stops on its next "
                    "pass (its own stop event is set)")
            self.monitor_thread = None

        # Reset all board statuses
        for board in self.daq_state['boards']:
            board_id = str(board['id'])
            self.board_status[board_id] = {'failed': False, 'last_value': 0}

        # Reset Telegram notification flag for new run
        self.reset_telegram_notification_flag()

        # Board counters restart with the run, so the alert rules must forget
        # last run's failures and stalls or they would stay silent.
        try:
            from .alerting import get_alert_manager
            get_alert_manager().reset_run_state()
        except Exception as e:
            self.logger.debug(f"Could not reset the alert rules: {e}")

        # A new run is being watched, so any restart that led here is over. Left
        # set until the restart thread finished, it blocked a restart for a board
        # failing again in the new run's first moments.
        self.restart_pending = False

        # Start monitoring thread, with an event of its own (see above)
        self.monitor_stop_event = threading.Event()
        self.monitor_thread = threading.Thread(target=self._monitor_boards_thread,
                                               args=(self.monitor_stop_event,), daemon=True)
        self.monitor_thread.start()
        self.logger.info("Board monitoring started")
    
    def stop_board_monitoring(self) -> None:
        """
        Stop the board monitoring thread.
        Should be called when a run stops.
        """
        if self.monitor_thread and self.monitor_thread.is_alive():
            self.monitor_stop_event.set()
            self.monitor_thread.join(timeout=5.0)
            if self.monitor_thread.is_alive():
                self.logger.warning("Board monitoring thread did not stop gracefully")
            else:
                self.logger.info("Board monitoring stopped")
        else:
            self.logger.info("Board monitoring was not running")
    
    def get_board_status(self) -> Dict[str, Dict[str, Any]]:
        """
        Current per-board status, keyed by board id: {'failed': bool, 'failures': int}.

        During a run this is driven by caendaq's board-FAIL counter (bit 26 of the
        aggregate header). A board that fails even once stays flagged for the rest
        of the run (the flag is reset at run start). No board is polled directly.

        Read-only: self.board_status belongs to the monitoring thread, which alerts
        on the OK -> failed transition. Recording the failure here first would hide
        that transition, and no Telegram alert or auto-restart would follow.
        """
        status = {bid: dict(st) for bid, st in self.board_status.items()}
        try:
            from .caen_acquisition import get_caen_acquisition
            acq = get_caen_acquisition(self.test_flag)
            if acq.is_running():
                for bid, h in acq.board_health().items():
                    prev = status.get(bid, {})
                    failures = int(h.get('failures', 0))
                    status[bid] = {
                        'failed': bool(h.get('failed')) or bool(prev.get('failed')),
                        'failures': failures,
                        'last_value': failures,  # kept for frontend compatibility
                    }
        except Exception as e:
            self.logger.debug(f"get_board_status caendaq merge failed: {e}")
        return status

    def get_auto_restart_enabled(self) -> bool:
        """
        Get auto-restart on failure setting.

        Returns:
            True if auto-restart is enabled
        """
        return self.auto_restart_enabled

    def set_auto_restart_enabled(self, enabled: bool) -> None:
        """
        Set auto-restart on failure setting.

        Args:
            enabled: Enable/disable auto-restart on board failure
        """
        self.auto_restart_enabled = bool(enabled)
        self.daq_state['auto_restart_enabled'] = self.auto_restart_enabled
        self._update_project()
        self.logger.info(f"Auto-restart on failure set to {enabled}")

    def get_auto_restart_delay(self) -> int:
        """
        Get auto-restart delay in seconds.

        Returns:
            Delay in seconds before auto-restart
        """
        return self.auto_restart_delay

    def set_auto_restart_delay(self, delay: int) -> None:
        """
        Set auto-restart delay in seconds.

        Args:
            delay: Delay in seconds before auto-restart (minimum 5 seconds)
        """
        self.auto_restart_delay = max(5, int(delay))
        self.daq_state['auto_restart_delay'] = self.auto_restart_delay
        self._update_project()
        self.logger.info(f"Auto-restart delay set to {self.auto_restart_delay} seconds")

    def register_restart_callback(self, callback) -> None:
        """
        Register a callback function to be called when auto-restart is triggered.
        The callback receives (board_id, failure_type) as arguments.

        Args:
            callback: Callable that takes (board_id: str, failure_type: str)
        """
        self.restart_callback = callback
        self.logger.info("Restart callback registered")

    def get_last_restart_info(self) -> Optional[Dict[str, Any]]:
        """
        Get information about the last auto-restart event.

        Returns:
            Dictionary with restart info or None if no restart has occurred
        """
        return self.last_restart_info

    def is_restart_pending(self) -> bool:
        """
        Check if a restart is currently pending (waiting for delay).

        Returns:
            True if restart is pending
        """
        return self.restart_pending

    # ==================== Telegram Notification Methods ====================

    # --- Telegram (delegated to TelegramNotifier) ---
    def get_telegram_settings(self) -> Dict[str, Any]:
        return self.telegram.get_settings()

    def set_telegram_settings(self, enabled: bool = None, bot_token: str = None, chat_id: str = None) -> None:
        self.telegram.set_settings(enabled=enabled, bot_token=bot_token, chat_id=chat_id)

    def test_telegram_connection(self) -> Dict[str, Any]:
        return self.telegram.test_connection()

    def reset_telegram_notification_flag(self) -> None:
        self.telegram.reset_notification_flag()

    def send_board_failure_notification(self, board_id: str, failure_type: str,
                                        run_number: int) -> bool:
        """Raise the board-failure alert through the configured rules.

        The rules decide who hears about it (Telegram, Zulip, both, nobody) and
        keep it to one message per board per run; this only reports the failure.
        """
        if self.auto_restart_enabled:
            tail = [f"Auto-restart is enabled: the run restarts in "
                    f"{self.auto_restart_delay} s."]
        else:
            tail = ['Auto-restart is disabled — manual intervention required.']
        try:
            from .alerting import get_alert_manager
            sent = get_alert_manager().board_failure(
                board_id, failure_type, run_number, extra_lines=tail)
        except Exception as e:
            self.logger.error(f"Could not raise the board-failure alert: {e}")
            return False
        if not sent:
            self.logger.info(
                "Board failure raised no notification: no enabled board-failure "
                "rule (Settings -> Notifications)")
        return any(any(a['results'].values()) for a in sent)

    def _board_held_by_acquisition(self, board_id: str) -> bool:
        """Whether caendaq currently holds this board open for the running acquisition.

        Says nothing about the link being healthy — that is what the 'failed' flag
        from board monitoring is for. It answers only "who owns this board", which
        is what connectivity needs while the probe layer has let go of it.
        """
        try:
            from .caen_acquisition import get_caen_acquisition
            acq = get_caen_acquisition(self.test_flag)
            return acq.is_running() and acq.board_index(str(board_id)) is not None
        except Exception as e:
            self.logger.debug(f"connectivity: no caendaq state for board {board_id}: {e}")
            return False

    def check_board_connectivity(self) -> Dict[str, Dict[str, Any]]:
        """
        Check connectivity status of all configured boards.

        Which layer to ask depends on who owns the boards. Outside a run that is
        the persistent probe connections. During a run it is caendaq: start_run
        calls release_digitizers() to hand the boards over, so the probe layer has
        no connections left and asking it would report every board as
        disconnected mid-run while the acquisition is reading them perfectly well.

        Returns:
            Dictionary mapping board_id to connectivity status:
            {'connected': bool, 'ready': bool, 'failed': bool}
        """
        board_connectivity = {}

        for board in self.daq_state['boards']:
            board_id = str(board['id'])
            connectivity_status = {
                'connected': False,
                'ready': False,
                'failed': self.board_status.get(board_id, {}).get('failed', False)
            }
            
            if daq_drivers.is_plugin_board(board) and not demo.is_simulated(board):
                connectivity_status['connected'] = self._driver_board_connected(board)
                connectivity_status['ready'] = (connectivity_status['connected']
                                                and not self.is_running())
            elif self.test_flag or demo.is_simulated(board):
                # In test mode, simulate connectivity
                connectivity_status['connected'] = True
                connectivity_status['ready'] = not self.is_running()
            elif str(board.get('vendor', '')).lower() == 'sis3316':
                connectivity_status['connected'] = self._sis3316_connected(board)
                connectivity_status['ready'] = (connectivity_status['connected']
                                                and not self.is_running())
            elif self.is_running():
                # caendaq owns the boards for the duration of the run.
                connectivity_status['connected'] = self._board_held_by_acquisition(board_id)
                connectivity_status['ready'] = False
            else:
                # Use persistent digitizer connection
                connectivity_status['connected'] = self.digitizer_container.is_connected(board_id)
                connectivity_status['ready'] = connectivity_status['connected'] and not self.is_running()
            
            board_connectivity[board_id] = connectivity_status
        
        return board_connectivity
    
    def _driver_board_connected(self, board: Dict[str, Any]) -> bool:
        """A driver's board is connected when its driver says so. During a run
        the acquisition holds it, and its failure flag is the answer."""
        driver = daq_drivers.driver_for(board)
        if driver is None:
            return False
        board_id = str(board['id'])
        if self.is_running():
            try:
                from .caen_acquisition import get_caen_acquisition
                acq = get_caen_acquisition(self.test_flag)
                return acq.board_index(board_id) is not None and \
                    not acq.board_health().get(board_id, {}).get('failed', False)
            except Exception:
                return False
        try:
            return bool(driver_runs.guarded(lambda: driver.connected(dict(board)),
                                            driver.probe_timeout_s, 'connected'))
        except Exception as e:
            self.logger.debug(f"Board {board_id} not reachable: {e}")
            return False

    def _sis3316_connected(self, board: Dict[str, Any]) -> bool:
        """An SIS3316 is connected when it answers over UDP. During a run the
        acquisition owns the link, so its failure flag is the answer instead."""
        from .sis3316_acquisition import get_sis3316_acquisition
        sis = get_sis3316_acquisition(self.test_flag)
        if self.is_running():
            return self._board_held_by_acquisition(str(board['id'])) and \
                not sis.health().get(str(board['id']), {}).get('failed', False)
        try:
            sis.identify(board, self.daq_state['boards'])
            return True
        except Exception as e:
            self.logger.debug(f"SIS3316 {board.get('id')} not reachable: {e}")
            return False

    def refresh_board_connection(self, board_id: str) -> bool:
        """
        Refresh persistent connection for a specific board.
        
        Args:
            board_id: Board ID string
            
        Returns:
            True if successful, False otherwise
        """
        # Find the board configuration
        board_config = None
        for board in self.daq_state['boards']:
            if str(board['id']) == str(board_id):
                board_config = board
                break
        
        if board_config is None:
            self.logger.error(f"Board configuration not found for board {board_id}")
            return False

        if str(board_config.get('vendor', '')).lower() == 'sis3316':
            return self._sis3316_connected(board_config)
        if demo.is_simulated(board_config):
            return True
        if daq_drivers.is_plugin_board(board_config):
            driver = daq_drivers.driver_for(board_config)
            if driver is None:
                return False
            try:
                return bool(driver_runs.guarded(lambda: driver.reconnect(dict(board_config)),
                                                driver.probe_timeout_s, 'reconnect'))
            except Exception as e:
                self.logger.warning(f"Board {board_id} did not come back: {e}")
                return False
        return self.digitizer_container.refresh_board_connection(board_id, board_config)
    
    def cleanup(self) -> None:
        """
        Clean up resources when shutting down the DAQ manager.
        Closes all persistent digitizer connections and stops monitoring.
        """
        self.logger.info("Cleaning up DAQ manager resources")
        
        # Stop board monitoring thread
        self.stop_board_monitoring()
        
        # Clean up all digitizer connections
        self.digitizer_container.cleanup()
        
        # Clear board status
        self.board_status.clear()
        
        self.logger.info("DAQ manager cleanup completed")
    
    def __del__(self) -> None:
        """Destructor - ensure cleanup is called."""
        try:
            self.cleanup()
        except Exception as e:
            # Use print instead of logger since logger may not be available during destruction
            print(f"Error during DAQ manager cleanup: {e}")


# Global instance - will be initialized by the application
daq_manager = None

def get_daq_manager(test_flag: bool = False) -> DAQManager:
    """
    Get or create the global DAQ manager instance.
    
    Args:
        test_flag: Enable test mode
        
    Returns:
        DAQ manager instance
    """
    global daq_manager
    if daq_manager is None:
        daq_manager = DAQManager(test_flag=test_flag)
    return daq_manager

BUSY_MESSAGE = 'A run is starting or stopping: try again once it has.'


def outside_start_and_stop(busy=None):
    """For a call that touches the boards: it holds the run lock, so no start,
    stop or auto-restart runs alongside it. A start in progress reads "not
    running" (is_running()) for seconds, which the callers' own run checks
    did not see. busy() is answered while one is under way (a route's 409 by
    default)."""
    import functools
    if busy is None:
        def busy():
            from flask import jsonify
            return jsonify({'message': BUSY_MESSAGE, 'code': 'busy'}), 409

    def wrap(fn):
        @functools.wraps(fn)
        def guarded(*args, **kwargs):
            lock = get_daq_manager().run_lock
            if not lock.acquire(blocking=False):
                return busy()
            try:
                return fn(*args, **kwargs)
            finally:
                lock.release()
        return guarded
    return wrap
