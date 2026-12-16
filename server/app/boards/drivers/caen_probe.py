"""
The CAEN boards' probe connections, kept open between runs.

Keeps the boards open (via the ctypes ``digitizer`` wrapper) so the app can probe
them (board info, register reads, connectivity) without repeated open/close. The
connections are released to caendaq during a run and reacquired afterwards
(CaenDriver.release / reacquire).
"""

import time
import logging
import threading
from typing import Dict, List, Optional, Any

from ...utils.dgtz import digitizer

logger = logging.getLogger(__name__)


def board_node(board: Dict[str, Any]) -> int:
    """The board's node on its optical chain (CAEN's ConetNode).

    New entries carry it as `node`. Older ones did not: the probe then opened
    node = id, which is what the scanner had found the board at, so a board on
    an optical chain or A4818 keeps that (ids 0-7); a USB board and one behind
    a VME bridge (non-zero VME address) are on node 0.
    """
    # USB has no chain: node 0, whatever an entry says. (A VME bridge can
    # itself sit at a node of an optical chain, so an explicit node is kept
    # for a board behind one.)
    if board.get('link_type') == 'USB':
        return 0
    node = board.get('node')
    if node is not None and str(node).strip() != '':
        try:
            return max(0, min(7, int(node)))
        except (TypeError, ValueError):
            return 0
    try:
        vme = int(str(board.get('vme', '0') or '0'), 16)
    except ValueError:
        vme = 0
    if board.get('link_type') in ('Optical', 'A4818') and not vme:
        try:
            board_id = int(board.get('id', 0))
        except (TypeError, ValueError):
            return 0
        return board_id if 0 <= board_id <= 7 else 0
    return 0


class DigitizerContainer:
    """Manage persistent digitizer connections, keyed by board id."""

    def __init__(self, test_flag: bool = False):
        self.logger = logging.getLogger(__name__ + '.DigitizerContainer')
        self.test_flag = test_flag
        self.digitizers: Dict[str, digitizer] = {}          # board_id -> digitizer
        self.connection_locks: Dict[str, threading.Lock] = {}  # board_id -> lock
        # Why the last connection failed, for the page (e.g. no CAEN library).
        self.last_error: Optional[str] = None

    def _create_digitizer(self, board_config: Dict[str, Any]) -> Optional[digitizer]:
        """Create and open a digitizer connection with retry logic."""
        if self.test_flag:
            return None

        link_type_map = {"USB": 0, "Optical": 1, "A4818": 5}
        link_type = link_type_map.get(board_config["link_type"], 0)

        # The third argument of CAEN_DGTZ_OpenDigitizer is the board's node on
        # an optical chain (0 for USB and for boards behind a VME bridge), not
        # WebDAQ's id for it.
        dgtz = digitizer(
            link_type,
            int(board_config["link_num"]),
            board_node(board_config),
            int(board_config["vme"], 16),
        )

        self.last_error = None
        from ...utils import dgtz as dgtz_module
        if not dgtz_module.TEST_FLAG and dgtz_module.load_library() is None:
            self.last_error = dgtz_module.LIBRARY_ERROR
            self.logger.error(self.last_error)
            return None
        for attempt in range(3):
            try:
                dgtz.open()
                if dgtz.get_connected():
                    self.logger.info(f"Connected to board {board_config['id']} on attempt {attempt + 1}")
                    return dgtz
                self.logger.warning(f"Failed to connect to board {board_config['id']} on attempt {attempt + 1}")
            except Exception as e:
                self.last_error = str(e)
                self.logger.error(f"Exception connecting to board {board_config['id']} attempt {attempt + 1}: {e}")
                if isinstance(e, dgtz_module.LinkHung):
                    break       # a hung link does not come back in a second
            if attempt < 2:
                time.sleep(1.0)

        self.logger.error(f"Failed to connect to board {board_config['id']} after 3 attempts")
        return None

    def add_board(self, board_config: Dict[str, Any]) -> bool:
        """Add a board and create its persistent connection."""
        board_id = str(board_config['id'])
        # One lock object per board for good: a reader holding the old one
        # while it is replaced would otherwise be guarding nothing.
        lock = self.connection_locks.setdefault(board_id, threading.Lock())
        dgtz = self._create_digitizer(board_config)
        if dgtz is not None:
            with lock:
                self.digitizers[board_id] = dgtz
            self.logger.info(f"Added persistent connection for board {board_id}")
            return True
        return False

    def _close(self, board_id: str) -> None:
        """Close a board's handle under its lock, so no register read or write
        is inside a CAEN call on it at that moment."""
        lock = self.connection_locks.get(board_id)
        dgtz = self.digitizers.get(board_id)
        if dgtz is None:
            return
        try:
            if lock is not None:
                with lock:
                    dgtz.close()
            else:
                dgtz.close()
            self.logger.info(f"Closed connection for board {board_id}")
        except Exception as e:
            self.logger.error(f"Error closing connection for board {board_id}: {e}")
        self.digitizers.pop(board_id, None)

    def remove_board(self, board_id: str) -> None:
        """Remove a board and close its connection."""
        board_id = str(board_id)
        self._close(board_id)

    def get_digitizer(self, board_id: str) -> Optional[digitizer]:
        return self.digitizers.get(str(board_id))

    def get_connection_lock(self, board_id: str) -> Optional[threading.Lock]:
        return self.connection_locks.get(str(board_id))

    def is_connected(self, board_id: str) -> bool:
        if self.test_flag:
            return True
        dgtz = self.get_digitizer(board_id)
        if dgtz is None:
            return False
        try:
            return dgtz.get_connected()
        except Exception as e:
            self.logger.error(f"Error checking connection for board {board_id}: {e}")
            return False

    def _on_board(self, board_id: str, call, what: str):
        """call(digitizer) on the open probe connection, under its lock: its
        answer, or None when the board is not open or the call failed. Only
        between runs: during a run these handles are closed and the boards
        belong to caendaq (see CaenDriver.release)."""
        dgtz, lock = self.get_digitizer(board_id), self.get_connection_lock(board_id)
        if dgtz is None or lock is None:
            return None
        try:
            with lock:
                return call(dgtz) if dgtz.get_connected() else None
        except Exception as e:
            self.logger.error(f"Board {board_id}: {what} failed: {e}")
            return None

    def write_register(self, board_id: str, address: int, value: int) -> bool:
        if self.test_flag:
            self.logger.info(f"Test mode: pretending to write 0x{value:X} to 0x{address:X} "
                             f"on board {board_id}")
            return True
        return self._on_board(board_id, lambda d: d.write_register(address, value) or True,
                              f"writing 0x{value:X} to 0x{address:X}") is True

    def read_register(self, board_id: str, address: int) -> Optional[int]:
        return self._on_board(board_id, lambda d: d.read_register(address), f"reading 0x{address:X}")

    def reset(self, board_id: str) -> bool:
        """The board's software reset (CAEN_DGTZ_Reset)."""
        return self._on_board(board_id, lambda d: d.reset() or True, "the software reset") is True

    def refresh_board_connection(self, board_id: str, board_config: Dict[str, Any]) -> bool:
        """Close and reopen a board's connection."""
        self.remove_board(board_id)
        return self.add_board(board_config)

    def get_all_board_ids(self) -> List[str]:
        return list(self.digitizers.keys())

    def cleanup(self) -> None:
        """Close all connections (each under its lock; the locks are kept)."""
        for board_id in list(self.digitizers):
            self._close(board_id)
        self.digitizers.clear()
