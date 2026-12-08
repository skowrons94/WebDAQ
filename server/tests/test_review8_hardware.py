"""
What the eighth review found in the hardware glue, kept found:

* a missing CAEN library is an error, never a quiet switch to fake boards;
* a board's node on its optical chain is its own field, opened by the probe
  and by the run alike; two boards behind one VME bridge can be added;
* a database repair releases its connections first and fills what a
  re-stamp skips;
* one board scan at a time, and no run start or board added during one;
* a board handle closed under its lock; the umask read without changing it;
* settings with passwords written privately; a template's secret files stay
  private in a new experiment;
* a driver whose start fails part way leaves no file open, and a late read
  of a stopped run keeps nothing;
* a tuple of event rows is not mistaken for columns.
"""

import json
import os
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

import tests  # noqa: F401  (scratch installation directory and run database)


class TheCaenLibrary(unittest.TestCase):
    def setUp(self):
        from app.utils import dgtz
        self.dgtz = dgtz
        saved = (dgtz.TEST_FLAG, dgtz.libCAENDigitizer, dgtz.LIBRARY_PATH, dgtz.LIBRARY_ERROR)
        self.addCleanup(self._restore, saved)

    def _restore(self, saved):
        (self.dgtz.TEST_FLAG, self.dgtz.libCAENDigitizer,
         self.dgtz.LIBRARY_PATH, self.dgtz.LIBRARY_ERROR) = saved

    def test_missing_is_an_error_not_test_mode(self):
        dgtz = self.dgtz
        dgtz.TEST_FLAG, dgtz.libCAENDigitizer = False, None
        with mock.patch.object(dgtz, '_library_candidates', return_value=['/nowhere/libCAENDigitizer.so']):
            self.assertIsNone(dgtz.load_library())
            status = dgtz.library_status()
            board = dgtz.Digitizer(0, 0, 0, 0)
            with self.assertRaises(RuntimeError) as refused:
                board.open()
        self.assertFalse(dgtz.TEST_FLAG)
        self.assertFalse(board.get_connected())
        self.assertFalse(status['loaded'])
        self.assertIn('/nowhere/libCAENDigitizer.so', str(refused.exception))
        self.assertIn(dgtz.LIBRARY_ENV, str(refused.exception))

    def test_the_variable_chooses_the_file(self):
        with mock.patch.dict(os.environ, {self.dgtz.LIBRARY_ENV: '/opt/caen/libCAENDigitizer.so'}):
            self.assertEqual(self.dgtz._library_candidates(), ['/opt/caen/libCAENDigitizer.so'])

    def test_the_container_says_why(self):
        from app.boards.drivers.caen_probe import DigitizerContainer
        dgtz = self.dgtz
        dgtz.TEST_FLAG, dgtz.libCAENDigitizer = False, None
        container = DigitizerContainer(test_flag=False)
        with mock.patch.object(dgtz, '_library_candidates', return_value=['/nowhere/lib.so']):
            self.assertFalse(container.add_board({'id': 0, 'link_type': 'USB', 'link_num': 0, 'vme': '0'}))
        self.assertIn('could not be loaded', container.last_error)


class TheNode(unittest.TestCase):
    def test_rules_for_old_and_new_entries(self):
        from app.boards.drivers.caen_probe import board_node
        self.assertEqual(board_node({'id': 3, 'node': 5, 'link_type': 'Optical'}), 5)
        self.assertEqual(board_node({'id': 3, 'link_type': 'Optical', 'vme': '0'}), 3)      # as probed before
        self.assertEqual(board_node({'id': 3, 'link_type': 'Optical', 'vme': '32100000'}), 0)  # behind a bridge
        self.assertEqual(board_node({'id': 3, 'link_type': 'USB', 'vme': '0'}), 0)
        self.assertEqual(board_node({'id': 12, 'link_type': 'A4818', 'vme': '0'}), 0)

    def test_the_probe_opens_the_node(self):
        from app.boards.drivers import caen_probe as digitizer_container
        made = []

        class Fake:
            def __init__(self, *args):
                made.append(args)

            def open(self):
                pass

            def get_connected(self):
                return True

            def close(self):
                pass

        container = digitizer_container.DigitizerContainer(test_flag=False)
        with mock.patch.object(digitizer_container, 'digitizer', Fake), \
                mock.patch('app.utils.dgtz.load_library', return_value=object()):
            container.add_board({'id': 1, 'node': 0, 'link_type': 'Optical', 'link_num': 0, 'vme': '32110000'})
        self.assertEqual(made[0][2], 0)          # node 0, not id 1

    def test_two_boards_behind_one_bridge_get_two_ids(self):
        from app.services.board_scanner import BoardScanner
        scanner = BoardScanner(test_flag=True)
        scanner._taken_ids = set()
        info = {'ModelName': 'V1730', 'Channels': 16, 'AMC_FirmwareRel': '136.20'}
        for vme in (0x32100000, 0x32110000):
            scanner._record(scanner._record_from_info(
                {'link_type': 'Optical', 'link_num': '0', 'node': 0, 'vme': vme}, info))
        found = scanner.get_status()['found']
        self.assertEqual([r['node'] for r in found], [0, 0])
        self.assertEqual(sorted(r['id'] for r in found), [0, 1])

    def test_one_scan_at_a_time(self):
        from app.services.board_scanner import BoardScanner
        scanner = BoardScanner(test_flag=True)
        scanner.start({'usb': {'enabled': True, 'links': 8}}, [])
        with self.assertRaises(RuntimeError):
            scanner.start({'usb': {'enabled': True, 'links': 8}}, [])
        for _ in range(200):
            if not scanner.is_running():
                break
            time.sleep(0.02)


from tests.test_experiment_access import InItsOwnExperiment


class NothingDuringAScan(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.auth = self.login('ana')

    def test_no_start_and_no_board_added(self):
        from app.services import board_scanner
        scanning = mock.Mock(is_running=mock.Mock(return_value=True))
        with mock.patch.object(board_scanner, '_scanner', scanning):
            start = self.client.post('/experiment/start_run', json={}, headers=self.auth)
            add = self.client.post('/experiment/add_board', json={'id': 5, 'link_type': 'USB'},
                                   headers=self.auth)
        self.assertEqual((start.status_code, start.get_json().get('code')), (409, 'scanning'))
        self.assertEqual(add.status_code, 409)


class TheDatabaseRepair(unittest.TestCase):
    def test_backfill_fills_only_what_is_empty(self):
        import sqlalchemy as sa
        from app.utils import db_repair
        with tempfile.TemporaryDirectory() as folder:
            engine = sa.create_engine(f'sqlite:///{os.path.join(folder, "app.db")}')
            with engine.begin() as con:
                con.execute(sa.text('CREATE TABLE "user" (id INTEGER PRIMARY KEY, username TEXT)'))
                con.execute(sa.text('CREATE TABLE run_metadata (id INTEGER PRIMARY KEY, user_id INTEGER, '
                                    'username TEXT, identifier TEXT)'))
                con.execute(sa.text("INSERT INTO \"user\" VALUES (1, 'maria')"))
                con.execute(sa.text("INSERT INTO run_metadata VALUES (1, 1, NULL, NULL), "
                                    "(2, 1, 'olek', 'kept'), (3, NULL, NULL, NULL)"))
            db = mock.Mock(engine=engine)
            said = db_repair.backfill(db)
            again = db_repair.backfill(db)
            with engine.connect() as con:
                rows = con.execute(sa.text('SELECT id, username, identifier FROM run_metadata ORDER BY id')).fetchall()
            engine.dispose()             # Windows will not remove a file still open
        self.assertIn('1 run given the name', said)
        self.assertIn('2 runs given an identifier', said)
        self.assertEqual(again, '')
        self.assertEqual(rows[0][1], 'maria')
        self.assertEqual(rows[1][1:], ('olek', 'kept'))
        self.assertTrue(rows[2][2])

    def test_connections_are_released_before_the_file_is_checked(self):
        from app.utils import db_repair
        order = []
        engine = mock.Mock(dispose=lambda: order.append('dispose'))
        fake_db = mock.Mock(engine=engine)
        app = mock.MagicMock()
        app.config = {'SQLALCHEMY_DATABASE_URI': 'sqlite:////nonexistent/app.db'}
        with mock.patch('app.db', fake_db), \
                mock.patch.object(db_repair, '_readable', side_effect=lambda p: order.append('check') or True), \
                mock.patch('flask_migrate.upgrade'), mock.patch('flask_migrate.stamp'), \
                mock.patch.object(db_repair, 'missing_schema', return_value=[]):
            db_repair.repair_database(app, 'migrations')
        self.assertEqual(order[0], 'dispose')


class FilesAndLocks(unittest.TestCase):
    def test_the_umask_is_read_without_changing_it(self):
        from app.utils import board_files
        expected = board_files._umask()
        with mock.patch('os.umask', side_effect=AssertionError('the umask was changed')):
            self.assertEqual(board_files._umask(), expected)

    def test_a_handle_is_closed_under_its_lock(self):
        from app.boards.drivers.caen_probe import DigitizerContainer
        container = DigitizerContainer(test_flag=False)
        lock = threading.Lock()
        closed = []
        container.connection_locks['0'] = lock
        container.digitizers['0'] = mock.Mock(close=lambda: closed.append(time.monotonic()))
        lock.acquire()
        released = []
        worker = threading.Thread(target=container.remove_board, args=('0',))
        worker.start()
        time.sleep(0.1)
        self.assertEqual(closed, [])             # waits for the register access holding the lock
        released.append(time.monotonic())
        lock.release()
        worker.join(2)
        self.assertTrue(closed and closed[0] >= released[0])
        self.assertIs(container.connection_locks['0'], lock)      # the same lock afterwards

    @unittest.skipIf(os.name != 'posix', 'file modes are a POSIX thing')
    def test_secrets_are_written_privately(self):
        from app.utils.board_files import write_private_json
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'telegram_settings.json')
            write_private_json(path, {'bot_token': 'geheim', 'name': 'Müller'})
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with open(path, encoding='utf-8') as f:
                self.assertEqual(json.load(f)['name'], 'Müller')

    @unittest.skipIf(os.name != 'posix', 'file modes are a POSIX thing')
    def test_a_template_secret_stays_private(self):
        from app.services import site
        with tempfile.TemporaryDirectory() as folder:
            template = os.path.join(folder, 'template')
            os.makedirs(template)
            for name in ('telegram_settings.json', 'stats.json'):
                with open(os.path.join(template, name), 'w') as f:
                    f.write('{}')
            conf = os.path.join(folder, 'conf')
            with mock.patch.object(site, 'template_dir', return_value=template), \
                    mock.patch.object(site, 'template_files', return_value=['stats.json', 'telegram_settings.json']):
                site.apply_template(conf)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(conf, 'telegram_settings.json')).st_mode), 0o600)
            self.assertNotEqual(stat.S_IMODE(os.stat(os.path.join(conf, 'stats.json')).st_mode), 0o600)


class DriverRuns(unittest.TestCase):
    def _driver(self):
        from app.boards.drivers import EventDriver

        class Box(EventDriver):
            key = 'review8box'
            label = 'Box'

            def read(self, board):
                return None

        return Box()

    def test_a_failed_start_leaves_no_file_open(self):
        from app.boards.drivers import base, listmode
        made = []

        class Writer:
            def __init__(self, *args, **kwargs):
                if len(made) == 1:
                    raise OSError('disk full')
                self.closed = False
                made.append(self)

            def close(self):
                self.closed = True

        driver = self._driver()
        with tempfile.TemporaryDirectory() as out:
            driver.open([{'id': 0}, {'id': 1}], base.RunContext(run=1, out_dir=out, write=True))
            with mock.patch.object(listmode, 'ListModeWriter', Writer):
                with self.assertRaises(OSError):
                    driver.start()
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].closed)
        self.assertFalse(driver.is_running())

    def test_a_late_read_of_a_stopped_run_keeps_nothing(self):
        from app.boards.drivers import base
        driver = self._driver()
        release = threading.Event()

        def slow_read(board):
            release.wait(2)
            return [(1, 0, 100)]

        driver.read = slow_read
        driver.stop_timeout_s = 1.2
        with tempfile.TemporaryDirectory() as out:
            driver.open([{'id': 0}], base.RunContext(run=1, out_dir=out, write=False))
            state = driver._runs['0']
            driver.start()
            time.sleep(0.05)
            driver.stop()                      # the reader is left in its read
            release.set()
            time.sleep(0.2)
        self.assertEqual(int(state.events.sum()), 0)

    def test_the_read_in_flight_at_a_normal_stop_is_kept(self):
        from app.boards.drivers import base
        driver = self._driver()
        release = threading.Event()
        calls = []

        def read(board):
            calls.append(1)
            if len(calls) == 1:
                release.wait(3)          # in flight when Stop is pressed
                return [(1, 0, 100)]
            return None

        driver.read = read
        driver.stop_timeout_s = 5
        with tempfile.TemporaryDirectory() as out:
            driver.open([{'id': 0}], base.RunContext(run=1, out_dir=out, write=False))
            state = driver._runs['0']
            driver.start()
            time.sleep(0.05)
            stopping = threading.Thread(target=driver.stop)
            stopping.start()
            time.sleep(0.1)
            release.set()                # the read returns within the stop's wait
            stopping.join(5)
        self.assertEqual(int(state.events.sum()), 1)


class EventShapes(unittest.TestCase):
    def test_rows_in_a_tuple_are_rows(self):
        from app.boards.drivers import listmode
        rows = ((10, 1, 500), (20, 2, 600), (30, 3, 700))
        events = listmode.as_events(rows)
        self.assertEqual(list(events['timestamp']), [10, 20, 30])
        self.assertEqual(list(events['channel']), [1, 2, 3])

    def test_columns_are_columns(self):
        from app.boards.drivers import listmode
        events = listmode.as_events((np.array([10, 20, 30, 40]), np.array([1, 1, 2, 2]),
                                     np.array([5, 6, 7, 8])))
        self.assertEqual(list(events['energy']), [5, 6, 7, 8])


if __name__ == '__main__':
    unittest.main()
