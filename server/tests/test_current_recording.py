"""
The beam-current recorder must not be able to stop a run, nor outlive one.

Both faults cost beam time on the DAQ:

  * a picoammeter that was connected but not sampling answered 4xx to
    /current/start, which the dashboard awaits BEFORE starting the acquisition,
    so the run never started and the operator saw only "Failed to start the run";
  * a run that saved nothing never called /current/stop, so the recorder kept
    the previous run's directory. When that directory was removed it logged one
    error per sample — 413 of them, ~1 MB/h — while recording nothing.
"""

import logging
import socket
import threading
import time
import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from app.readers.current.tetramm import TetrAMMController


class FileLoggingFailureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-current-')
        self.c = TetrAMMController()
        self.c.run_start_time = 0.0
        self.c.save_data = True

    def tearDown(self):
        os.chmod(self.tmp, stat.S_IRWXU)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_directory_that_disappeared_is_recreated_once(self):
        gone = os.path.join(self.tmp, 'run932')
        self.c.save_folder = gone                      # never created
        with self.assertLogs('app.readers.current.tetramm', level='ERROR'):
            self.c._append_to_log(self.c.save_folder, 1.0, [1.0, 2.0, 3.0, 4.0])
        self.assertTrue(os.path.isdir(gone), "the run directory should have been recreated")
        # Recovered: writing works again and nothing is latched off.
        self.c._append_to_log(self.c.save_folder, 2.0, [1.0, 2.0, 3.0, 4.0])
        self.assertTrue(self.c.save_data)
        self.assertFalse(self.c._log_failed)
        with open(os.path.join(gone, 'current.txt')) as f:
            self.assertEqual(len(f.read().strip().splitlines()), 1)

    @unittest.skipIf(os.name == 'nt', 'a directory cannot be made read-only this way on Windows')
    def test_an_unwritable_destination_switches_logging_off_instead_of_spamming(self):
        readonly = os.path.join(self.tmp, 'readonly')
        os.makedirs(readonly)
        os.chmod(readonly, stat.S_IRUSR | stat.S_IXUSR)   # no write permission
        self.c.save_folder = os.path.join(readonly, 'run932')

        with self.assertLogs('app.readers.current.tetramm', level='ERROR') as first:
            self.c._append_to_log(self.c.save_folder, 1.0, [1.0, 2.0, 3.0, 4.0])
        self.assertFalse(self.c.save_data, "logging should be switched off, not retried forever")

        # Every later sample must stay silent: this is what filled the log.
        with mock.patch.object(self.c.logger, 'error') as err:
            for t in range(2, 60):
                self.c._append_to_log(self.c.save_folder, float(t), [1.0, 2.0, 3.0, 4.0])
            self.assertEqual(err.call_count, 0)
        self.assertGreaterEqual(len(first.output), 1)

    def test_pointing_the_recorder_somewhere_new_clears_the_latch(self):
        self.c._log_failed = True
        self.c.set_save_data(True, os.path.join(self.tmp, 'run933'))
        self.assertFalse(self.c._log_failed)
        self.c._append_to_log(self.c.save_folder, 1.0, [1.0, 2.0, 3.0, 4.0])
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'run933', 'current.txt')))


class RunStartIsNotBlockedTests(unittest.TestCase):
    """/current/start must never answer 4xx for a picoammeter problem."""

    class Controller:
        def __init__(self, acquiring):
            self.is_acquiring = acquiring
            self.saved = None
            self.initialised = 0
        def is_connected(self):            return True
        def reset_accumulated_charge(self): pass
        def set_save_data(self, on, folder): self.saved = (on, folder)
        def disconnect(self):               pass
        def initialize(self):               self.initialised += 1

    def run_start(self, acquiring, save):
        from app.readers.current import service as current_routes
        ctrl = self.Controller(acquiring)
        with mock.patch.object(current_routes, 'controller', ctrl), \
             mock.patch.object(current_routes.daq_mgr, 'get_save_data', return_value=save):
            message, status = current_routes.start_run_recording(940)
        return message, status, ctrl

    def test_a_sampling_module_starts_the_recording(self):
        message, status, ctrl = self.run_start(acquiring=True, save=False)
        self.assertEqual(status, 200)
        self.assertEqual(ctrl.saved, (False, "./"))

    def test_a_module_that_is_not_sampling_does_not_fail_the_request(self):
        message, status, ctrl = self.run_start(acquiring=False, save=False)
        self.assertEqual(status, 200, "a 4xx here aborts the whole run start in the dashboard")
        self.assertIn('current', message.lower())
        self.assertEqual(ctrl.initialised, 1, "it should try to bring the module back first")


class FakeTetrAMM(threading.Thread):
    """A TetrAMM on a local port: counts connections and the ones still open."""

    def __init__(self):
        super().__init__(daemon=True)
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        self.connections, self.open = 0, 0

    def run(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            self.connections += 1
            self.open += 1
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        buffer = b''
        while True:
            try:
                data = conn.recv(1024)
            except OSError:
                data = b''
            if not data:
                self.open -= 1
                return
            buffer += data
            while b'\r' in buffer:
                command, buffer = buffer.split(b'\r', 1)
                conn.send(b'1e-6 2e-6 3e-6 4e-6\r\n' if command == b'ACQ:ON' else b'ACK\r\n')


class ReconnectTests(unittest.TestCase):
    """Connecting again lets go of the device first (service.reconnect)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-reconnect-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)

    def test_a_tetramm_keeps_one_socket(self):
        from app.readers.current import service
        from app.readers.current.tetramm import TetrAMMController
        fake = FakeTetrAMM()
        fake.start()
        self.addCleanup(fake.server.close)
        ctrl = TetrAMMController(ip='127.0.0.1', port=fake.port)
        ctrl.carbon_target = None
        ctrl.initialize()
        self.addCleanup(ctrl.disconnect)
        service.reconnect(ctrl)
        time.sleep(0.5)
        self.assertEqual(fake.connections, 2)
        self.assertEqual(fake.open, 1, 'the first socket is closed before the second is opened')
        self.assertTrue(ctrl.is_connected())

    def test_an_rbd_closes_its_port_before_opening_it_again(self):
        from app.readers.current import rbd9103, service
        opened = []

        class Port:
            """An exclusive port: a second open while one is open fails."""
            def __init__(self, **options):
                if any(p.is_open for p in opened):
                    raise rbd9103.serial.SerialException('[Errno 11] Could not exclusively lock port')
                self.is_open = True
                opened.append(self)

            def write(self, data):
                pass

            def readline(self):
                time.sleep(0.05)
                return b'S=S,Range=002nA,+5.0000,nA\r\n'

            read = lambda self, size=1: self.readline()

            def close(self):
                self.is_open = False

        with mock.patch.object(rbd9103.serial, 'Serial', Port):
            ctrl = rbd9103.RBD9103Controller(port='/dev/ttyFAKE0')
            ctrl.carbon_target = None
            ctrl.initialize()
            self.addCleanup(ctrl.disconnect)
            service.reconnect(ctrl)
            time.sleep(0.3)
            self.assertEqual(len(opened), 2)
            self.assertFalse(opened[0].is_open)
            self.assertTrue(opened[1].is_open, 'the new port is the one left open')
            self.assertIsNone(ctrl.last_error)
            self.assertTrue(ctrl.is_connected())


class RbdSpeedTests(unittest.TestCase):
    """The speed follows the high-speed setting, after a restart as when it is set."""

    def test_the_baud_rate_follows_high_speed(self):
        from app.readers.current import registry
        for stored, high, baud in ((230400, False, 57600), (57600, True, 230400), (57600, False, 57600)):
            ctrl = registry.create('rbd9103', {'rbd9103_port': '/dev/null', 'rbd9103_baudrate': stored,
                                               'rbd9103_high_speed': high})
            self.assertEqual((ctrl.baudrate, ctrl.high_speed), (baud, high))
            switched = registry.create('rbd9103', {'rbd9103_high_speed': not high})
            switched.set_high_speed(high)
            self.assertEqual((switched.baudrate, switched.acquisition_interval),
                             (ctrl.baudrate, ctrl.acquisition_interval))

    def _device(self, baud, option=True):
        """A 9103 that talks at the speed it last had, and changes it only on
        &UF / &US (user guide, command 'U'); without the high-speed option it
        refuses as the 9103s at IBF do (firmware 02.09)."""
        from app.readers.current import rbd9103
        device = {'baud': baud, 'opened': []}

        class Port:
            def __init__(self, **options):
                self.baudrate, self.is_open, self.out = options['baudrate'], True, []
                device['opened'].append(self.baudrate)

            def write(self, data):
                if self.baudrate != device['baud']:
                    return                                   # noise to the device
                command = data.decode().strip()
                if command in ('&UF', '&US') and not option:
                    self.out.append(b'&U, Mode=S\r\n&A,Failed: Parm\r\n')
                elif command in ('&UF', '&US'):
                    device['baud'] = 230400 if command == '&UF' else 57600
                elif command == '&Q':
                    self.out.append(b'RBD Instruments: PicoAmmeter\r\n')

            def reset_input_buffer(self):
                self.out.clear()

            in_waiting = 0

            def read(self, size=1):
                # At the wrong speed: garbage, never an end of line.
                time.sleep(0.01)
                return b'\xff\xe0' if self.baudrate != device['baud'] else self.readline()

            def readline(self):
                time.sleep(0.01)
                if self.baudrate != device['baud']:
                    time.sleep(30)                   # garbage keeps it waiting
                    return b''
                if self.out:
                    return self.out.pop(0)
                return (b'&s=,Range=002nA,' + b','.join([b'+1.0000'] * 10) + b',nA\r\n'
                        if device['baud'] == 230400 else b'&S=,Range=002nA,+1.0000,nA\r\n')

            def close(self):
                self.is_open = False

        return device, mock.patch.object(rbd9103.serial, 'Serial', Port)

    def test_high_speed_is_switched_on_the_device_too(self):
        from app.readers.current import rbd9103
        for start, high in ((57600, True), (230400, False), (57600, False), (230400, True)):
            device, fake = self._device(start)
            with fake:
                ctrl = rbd9103.RBD9103Controller(port='/dev/ttyFAKE0', high_speed=high)
                ctrl.carbon_target = None
                started = time.monotonic()
                ctrl.initialize()
                self.assertLess(time.monotonic() - started, 8, 'a wrong speed does not hang the connection')
                self.addCleanup(ctrl.disconnect)
                want = 230400 if high else 57600
                self.assertEqual(device['baud'], want, f'from {start}, high speed {high}')
                self.assertEqual(ctrl.serial_port.baudrate, want)
                deadline = time.time() + 3
                while not ctrl.is_connected() and time.time() < deadline:
                    time.sleep(0.05)
                self.assertTrue(ctrl.is_connected(), f'from {start}, high speed {high}')
                self.assertEqual(ctrl.settings['high_speed'], high)
                ctrl.disconnect()

    def test_a_9103_without_the_option_says_so(self):
        from app.readers.current import rbd9103
        device, fake = self._device(57600, option=False)
        with fake:
            ctrl = rbd9103.RBD9103Controller(port='/dev/ttyFAKE0', high_speed=True)
            ctrl.carbon_target = None
            started = time.monotonic()
            ctrl.initialize()
            self.addCleanup(ctrl.disconnect)
            self.assertLess(time.monotonic() - started, 8)
            self.assertEqual(device['baud'], 57600)
            self.assertIn('no high-speed option', ctrl.last_error)
            self.assertFalse(ctrl.is_connected())

    def test_a_high_speed_message_gives_its_ten_samples(self):
        from app.readers.current.rbd9103 import RBD9103Controller
        ctrl = RBD9103Controller(port='/dev/null')
        line = '\0&s=,Range=002nA,-0.0009,-0.0007,-0.0006,-0.0009,-0.0007,-0.0007,-0.0007,-0.0010,-0.0004,-0.0006,nA'
        samples = ctrl._parse_high_speed_sample(line)
        self.assertEqual(len(samples), 10)
        self.assertEqual(samples[0][1], '002nA')
        self.assertAlmostEqual(samples[0][2], -0.0009e-9)
        self.assertAlmostEqual(samples[-1][2], -0.0006e-9)


class ReadingsTests(unittest.TestCase):
    def test_a_device_setting_without_a_schema_is_refused_not_ignored(self):
        from app.readers.current.base import SettingError
        from app.readers.current.rbd9103 import RBD9103Controller
        with self.assertRaises(SettingError):
            RBD9103Controller(port='/dev/null').set_setting('range', 'R1')

    def test_readings_of_one_moment_go_on_from_the_latest(self):
        from app.readers.current.rbd9103 import RBD9103Controller
        ctrl = RBD9103Controller(port='/dev/null')
        ctrl.carbon_target = None
        ctrl.add_sample(1.0, 1000.0)
        ctrl.add_sample(5.0, 1000.0)            # the same time stamp: the latest stands
        ctrl.add_sample(5.0, 1001.0)
        self.assertAlmostEqual(ctrl.get_total_accumulated_charge(), 5.0)


if __name__ == '__main__':
    unittest.main()
