"""
A current module that hangs must not hang the server.

A device whose link stops answering (a USB-serial adapter wedged in the
kernel, a plug-in waiting on a socket without a timeout) used to block the
start of the server (the module is connected as the server starts), a run
start (which reconnects a module that is not sampling) and, through the
settings lock, the charge total the pages poll every second.
"""

import os
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

from app.core import hang_guard                    # noqa: E402
from app.readers.current import base, service      # noqa: E402


class Hangs:
    """A module whose initialize() blocks until the test lets it go."""
    label = 'Hanging meter'

    def __init__(self, gate):
        self.gate = gate
        self.is_acquiring = False

    def initialize(self):
        self.gate.wait(10)

    def disconnect(self):
        pass

    def get_total_accumulated_charge(self):
        return 1.5


class CurrentHangTests(unittest.TestCase):
    def setUp(self):
        self.gate = threading.Event()
        self.addCleanup(self.gate.set)
        for p in (mock.patch.object(base, 'LIFE_TIMEOUT_S', 0.3),
                  mock.patch.dict(hang_guard._hung, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_reconnect_gives_up_and_the_next_fails_at_once(self):
        ctrl = Hangs(self.gate)
        started = time.monotonic()
        with self.assertRaises(hang_guard.Hung) as raised:
            service.reconnect(ctrl)
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn('Hanging meter does not answer (initialize() hangs)', str(raised.exception))
        started = time.monotonic()
        with self.assertRaises(hang_guard.Hung):
            service.reconnect(ctrl)
        self.assertLess(time.monotonic() - started, 0.1)

    def test_the_server_starts_with_a_module_that_hangs(self):
        with mock.patch.dict(service.settings, {'module_type': 'tetramm'}), \
                mock.patch.object(service, '_build', return_value=Hangs(self.gate)), \
                mock.patch.object(service.current_modules, 'is_plugin', return_value=False):
            started = time.monotonic()
            ctrl = service._startup()
        self.assertLess(time.monotonic() - started, 2)
        self.assertIsInstance(ctrl, Hangs)

    def test_the_charge_total_does_not_wait_for_a_module_being_reset(self):
        held, release = threading.Event(), threading.Event()

        def reset_in_progress():
            with service._settings_lock:
                held.set()
                release.wait(5)
        threading.Thread(target=reset_in_progress, daemon=True).start()
        self.addCleanup(release.set)
        held.wait(2)
        with mock.patch.object(service, 'controller', Hangs(self.gate)):
            started = time.monotonic()
            self.assertEqual(service.total_accumulated(), 1.5)
        self.assertLess(time.monotonic() - started, 1.5)


class SlowControlPortTests(unittest.TestCase):
    def test_a_command_does_not_wait_for_good_on_a_port_a_hung_read_holds(self):
        from app.readers.slow_control import service as slow_control, transport
        held, release = threading.Event(), threading.Event()

        def hung_read():
            with transport.port_lock('/dev/ttyHUNG'):
                held.set()
                release.wait(5)
        threading.Thread(target=hung_read, daemon=True).start()
        self.addCleanup(release.set)
        held.wait(2)
        with mock.patch.object(slow_control, 'PORT_WAIT_S', 0.2):
            started = time.monotonic()
            with self.assertRaises(slow_control.SlowControlError) as raised:
                with slow_control._port_for_request('/dev/ttyHUNG'):
                    pass
        self.assertLess(time.monotonic() - started, 1)
        self.assertIn('busy', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
