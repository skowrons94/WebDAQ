"""
A CAEN link that hangs must not hang the server.

Seen on a V1718: USB errors, then the kernel stuck in its USB hub code. A call
into the CAEN library on that link never returned: every page request that
read the board waited behind it, and the server, restarted, waited for it
before serving. Each call is now given up after a time and the link marked
hung, so further calls fail at once until it answers again.
"""

import os
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

from app.core import hang_guard                              # noqa: E402
from app.utils import dgtz                                    # noqa: E402
from app.boards.drivers.caen_probe import DigitizerContainer  # noqa: E402


class FakeLibrary:
    """CAENDigitizer whose calls hang while `stuck` is set."""

    def __init__(self):
        self.stuck = threading.Event()
        self.gate = threading.Event()
        self.calls = 0

    def _maybe_hang(self):
        self.calls += 1
        if self.stuck.is_set():
            self.gate.wait(10)
        return 0

    def CAEN_DGTZ_OpenDigitizer(self, *args):
        return self._maybe_hang()

    def CAEN_DGTZ_CloseDigitizer(self, *args):
        return self._maybe_hang()

    def CAEN_DGTZ_ReadRegister(self, *args):
        return self._maybe_hang()

    def CAEN_DGTZ_WriteRegister(self, *args):
        return self._maybe_hang()

    def CAEN_DGTZ_GetInfo(self, *args):
        return self._maybe_hang()


class LinkHangTests(unittest.TestCase):
    def setUp(self):
        self.lib = FakeLibrary()
        for p in (mock.patch.object(dgtz, 'TEST_FLAG', False),
                  mock.patch.object(dgtz, 'libCAENDigitizer', self.lib),
                  mock.patch.object(dgtz, 'CALL_TIMEOUT_S', 0.3),
                  mock.patch.dict(hang_guard._hung, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.lib.gate.set)      # no thread left waiting

    def _board(self):
        board = dgtz.Digitizer(0, 0, 0, 0x32120000)
        board.open()
        return board

    def test_a_hung_call_is_given_up_and_the_next_fails_at_once(self):
        board = self._board()
        self.lib.stuck.set()
        started = time.monotonic()
        with self.assertRaises(dgtz.LinkHung):
            board.read_register(0x8104)
        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(board.get_connected())

        calls = self.lib.calls
        started = time.monotonic()
        with self.assertRaises(dgtz.LinkHung):
            board.write_register(0x8000, 1)
        self.assertLess(time.monotonic() - started, 0.1)
        self.assertEqual(self.lib.calls, calls, "the library was called on a hung link")

    def test_the_link_is_used_again_once_the_call_returns(self):
        board = self._board()
        self.lib.stuck.set()
        with self.assertRaises(dgtz.LinkHung):
            board.read_register(0x8104)
        self.lib.stuck.clear()
        self.lib.gate.set()
        deadline = time.monotonic() + 2
        while dgtz.hung_links() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(board.read_register(0x8104), 0)
        self.assertTrue(board.get_connected())

    def test_opening_a_board_on_a_hung_link_gives_up(self):
        # What the server does at start, before it serves the pages.
        self.lib.stuck.set()
        container = DigitizerContainer()
        started = time.monotonic()
        added = container.add_board({'id': 0, 'link_type': 'USB', 'link_num': 0, 'vme': '32120000'})
        self.assertFalse(added)
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn('USB link 0 does not answer', container.last_error)

    def test_a_register_dump_on_a_hung_link_writes_nothing(self):
        board = self._board()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'V1724_0.json')
            info = {'ModelName': 'V1724', 'Channels': 8, 'AMC_FirmwareRel': '128.64'}
            with mock.patch.object(board, 'get_info', return_value=info):
                self.lib.stuck.set()
                with self.assertRaises(dgtz.LinkHung):
                    board.read_pha(path)
            self.assertFalse(os.path.exists(path))


if __name__ == '__main__':
    unittest.main()
