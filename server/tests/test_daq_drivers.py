"""
Digitizer drivers as plug-ins (app/hardware/daq).

* the list-mode file an EventDriver writes, and its reader;
* the registry: the built-in drivers, entries older than drivers, a file in
  plugins/daq/, plug-ins that are broken or hang;
* the conformance kit (hardware/daq/testing.py) on the three built-in drivers
  and on doc/examples/daq_driver_example.py — and on a driver that breaks the
  rules, which it must catch;
* the rules for mixing drivers in one run;
* the HTTP surface: listing, adding an example board, its settings drawn from
  the schema, a run with it, installing a plug-in file.
"""

import glob
import importlib.util
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
import unittest.mock

import numpy as np

os.environ.setdefault('TEST_FLAG', 'True')

from app import create_app                                   # noqa: E402
from app.core import plugins as plugin_files             # noqa: E402
from app.boards.drivers import (Capabilities, DaqDriver, EventDriver, SettingField,  # noqa: E402
                              listmode)
from app.boards.drivers import registry, testing               # noqa: E402
from app.boards.drivers.base import RunContext, clean_board_settings   # noqa: E402
from app.boards import acquisition as driver_runs            # noqa: E402
from app.core import hang_guard                              # noqa: E402
from app.boards.drivers import base as driver_base            # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402
from tests import test_account                               # noqa: E402

EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       'doc', 'examples', 'daq_driver_example.py')


def _empty(directory):
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)


def load_example():
    spec = importlib.util.spec_from_file_location('daq_driver_example_under_test', EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


example = load_example()


# ── the list-mode file ───────────────────────────────────────────────────────

class ListModeFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='webdaq-listmode-')
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def header(self):
        return {'run': 7, 'board': 3, 'board_name': 'Box', 'driver': 'x', 'channels': 2,
                'energy_bins': 4096, 'simulated': False}

    def test_what_is_written_is_what_is_read(self):
        writer = listmode.ListModeWriter(self.dir, self.header())
        events = listmode.events_array([10, 20, 30], [0, 1, 0], [100, 200, 300], [0, 1, 2])
        writer.write(events)
        writer.close()
        writer.close()                       # twice is harmless
        self.assertEqual([os.path.basename(p) for p in writer.paths], ['run_7_Box_3.wdlm'])
        header, back = listmode.read_list_mode(writer.paths[0])
        self.assertEqual((header['format'], header['version'], header['time_unit']),
                         ('webdaq-listmode', 1, 'ns'))
        self.assertEqual(header['board'], 3)
        self.assertIn('time_origin', header)
        self.assertEqual(back.tolist(), events.tolist())

    def test_the_three_lines_of_the_documentation_read_it(self):
        writer = listmode.ListModeWriter(self.dir, self.header())
        writer.write(listmode.events_array([1, 2], 1, [5, 6]))
        writer.close()
        with open(writer.paths[0], 'rb') as f:
            assert f.readline().strip() == b'WDLM1'
            header = json.loads(f.readline())
            events = np.fromfile(f, dtype=[('timestamp', '<u8'), ('channel', '<u2'),
                                           ('flags', '<u2'), ('energy', '<u4')])
        self.assertEqual(header['record'][0]['name'], 'timestamp')
        self.assertEqual(events['energy'].tolist(), [5, 6])
        self.assertEqual(events['channel'].tolist(), [1, 1])

    def test_a_size_limit_starts_a_new_part_with_its_own_header(self):
        writer = listmode.ListModeWriter(self.dir, self.header(), max_file_bytes=8192)
        for _ in range(4):
            writer.write(listmode.events_array(np.arange(300), 0, np.arange(300)))
        writer.close()
        self.assertGreater(len(writer.paths), 1)
        total = 0
        for part, path in enumerate(writer.paths):
            header, events = listmode.read_list_mode(path)
            self.assertEqual(header['part'], part)
            total += len(events)
        self.assertEqual(total, 1200)

    def test_a_file_cut_short_gives_its_whole_records(self):
        writer = listmode.ListModeWriter(self.dir, self.header())
        writer.write(listmode.events_array([1, 2, 3], 0, [7, 8, 9]))
        writer.close()
        with open(writer.paths[0], 'rb+') as f:
            f.seek(-5, os.SEEK_END)
            f.truncate()
        _, events = listmode.read_list_mode(writer.paths[0])
        self.assertEqual(events['energy'].tolist(), [7, 8])
        other = os.path.join(self.dir, 'not.wdlm')
        with open(other, 'wb') as f:
            f.write(b'something else\n')
        with self.assertRaises(ValueError):
            listmode.read_list_mode(other)

    def test_events_are_taken_in_the_shapes_a_driver_returns(self):
        rows = listmode.as_events([(5, 1, 40), (6, 0, 41)])
        self.assertEqual(rows['channel'].tolist(), [1, 0])
        columns = listmode.as_events((np.array([5, 6]), np.array([1, 0]), np.array([40, 41]), np.array([1, 0])))
        self.assertEqual(columns['flags'].tolist(), [1, 0])
        self.assertIsNone(listmode.as_events(None))
        self.assertIsNone(listmode.as_events([]))
        for wrong in ([(1, 2)], [('a', 'b', 'c')], 5, [(1, -2, 3)]):
            with self.assertRaises(ValueError):
                listmode.as_events(wrong)


# ── the registry ─────────────────────────────────────────────────────────────

MINIMAL = '''
from app.hardware.daq import EventDriver

class Box(EventDriver):
    key = {key!r}
    label = {label!r}
    def read(self, board):
        return None
'''


class Registry(unittest.TestCase):
    def setUp(self):
        self.plugins = registry.plugins_dir()
        self.assertTrue(self.plugins.startswith(os.environ['WEBDAQ_HOME']))
        self.clear()
        registry.load_plugins()
        self.addCleanup(registry.load_plugins)
        self.addCleanup(self.clear)

    def clear(self):
        _empty(self.plugins)

    def plugin(self, name, source):
        with open(os.path.join(self.plugins, name), 'w', encoding='utf-8') as f:
            f.write(source)

    def test_the_built_in_drivers(self):
        keys = [info.key for info in registry.drivers() if info.builtin]
        self.assertEqual(keys, ['caen', 'sis3316', 'demo'])
        caen = registry.get('caen').describe()
        self.assertEqual(caen['pages'], ['caen-registers', 'tuner'])
        self.assertFalse(caen['generic'])
        self.assertTrue(caen['capabilities']['psd'])
        self.assertEqual(caen['max_board_id'], 31)
        demo = registry.get('demo').describe()
        self.assertTrue(demo['generic'])
        self.assertTrue(demo['demo_only'])
        self.assertTrue(demo['capabilities']['simulated'])
        self.assertEqual(demo['data_formats'][0]['pattern'], '*.wdlm')
        self.assertEqual([f['key'] for f in demo['channel_schema']], ['threshold_kev'])
        # The same object every time: a driver holds its boards.
        self.assertIs(registry.get('demo').driver, registry.get('demo').driver)

    def test_entries_older_than_drivers_are_read_as_what_they_were(self):
        self.assertEqual(registry.board_kind({'id': 0, 'dpp': 'DPP-PHA', 'link_type': 'USB'}), 'caen')
        self.assertEqual(registry.board_kind({'id': 1, 'vendor': 'sis3316'}), 'sis3316')
        self.assertEqual(registry.board_kind({'id': 2, 'simulated': True, 'name': 'V1730'}), 'demo')
        self.assertEqual(registry.board_kind({'id': 3, 'driver': 'mine'}), 'mine')
        # A CAEN board has the built-in pages; a simulated one the generic page of its driver.
        self.assertTrue(registry.driver_for({'id': 0}).pages)
        self.assertFalse(registry.driver_for({'id': 2, 'simulated': True}).pages)
        self.assertIsNone(registry.driver_for({'id': 3, 'driver': 'mine'}))
        self.assertIn('not installed', registry.missing_reason({'id': 3, 'driver': 'mine'}))
        described = registry.describe_board({'id': 3, 'driver': 'mine'})
        self.assertFalse(described['driver_available'])

    def test_a_file_in_the_plugins_directory_becomes_a_driver(self):
        shutil.copyfile(EXAMPLE, os.path.join(self.plugins, 'daq_driver_example.py'))
        self.plugin('_helpers.py', 'raise RuntimeError("a helper is not a plug-in")')
        self.plugin('notes.txt', 'not Python')
        registry.load_plugins()
        info = registry.get('example_listmode')
        self.assertIsNotNone(info)
        self.assertFalse(info.builtin)
        self.assertEqual(info.version, '1.0')
        self.assertTrue(info.source.endswith('daq_driver_example.py'))
        described = info.describe()
        self.assertTrue(described['generic'])
        self.assertEqual([f['key'] for f in described['connection_schema']], ['source', 'path', 'host', 'port'])
        self.assertEqual(described['board_schema'][0]['group'], 'Replay')
        self.assertEqual(registry.unavailable(), [])

    def test_a_plugin_that_does_not_load_is_listed_with_the_reason_and_stops_nothing(self):
        self.plugin('missing.py', 'import a_package_nobody_installed\n')
        self.plugin('typo.py', 'class Box(:\n')
        self.plugin('quits.py', 'import sys\nsys.exit(3)\n')
        self.plugin('empty.py', 'x = 1\n')
        self.plugin('badkey.py', MINIMAL.format(key='Has Space', label='Box'))
        self.plugin('nolabel.py', MINIMAL.format(key='nolabel', label=''))
        self.plugin('noread.py', 'from app.hardware.daq import EventDriver\n'
                                 'class Box(EventDriver):\n    key = "noread"\n    label = "Box"\n')
        self.plugin('norun.py', 'from app.hardware.daq import DaqDriver\n'
                                'class Box(DaqDriver):\n    key = "norun"\n    label = "Box"\n')
        self.plugin('badinit.py', MINIMAL.format(key='badinit', label='Box')
                    + '    def __init__(self):\n        raise OSError("no device")\n')
        self.plugin('good.py', MINIMAL.format(key='good', label='Good box'))
        with self.assertLogs('app.boards.drivers.registry', level='ERROR'):
            registry.load_plugins()
        reasons = {info.key: info.error for info in registry.unavailable()}
        self.assertIn('ModuleNotFoundError', reasons['missing'])
        self.assertIn('SyntaxError', reasons['typo'])
        self.assertIn('SystemExit', reasons['quits'])
        self.assertIn('defines no driver', reasons['empty'])
        self.assertIn('key must be', reasons['Has Space'])
        self.assertIn('label is empty', reasons['nolabel'])
        self.assertIn('does not implement read()', reasons['noread'])
        self.assertIn('does not implement open()', reasons['norun'])
        self.assertIn('no device', reasons['badinit'])
        # The good one next to them is there, and so are the built-in ones.
        self.assertIsNotNone(registry.get('good'))
        self.assertIsNotNone(registry.get('caen'))
        self.assertEqual(registry.why_unavailable('typo'), reasons['typo'])
        self.assertIn('could not be loaded', registry.missing_reason({'id': 1, 'driver': 'typo'}))

    def test_a_plugin_that_hangs_while_loading_is_given_up_on(self):
        self.plugin('hangs.py', 'import time\ntime.sleep(30)\n')
        self.plugin('z_good.py', MINIMAL.format(key='good', label='Good box'))
        started = time.monotonic()
        with unittest.mock.patch.object(plugin_files, 'LOAD_TIMEOUT_S', 0.5), \
                self.assertLogs('app.boards.drivers.registry', level='ERROR'):
            registry.load_plugins()
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn('did not finish loading', registry.why_unavailable('hangs'))
        self.assertIsNotNone(registry.get('good'))

    def test_a_plugin_cannot_take_the_place_of_a_built_in_driver_or_of_another(self):
        self.plugin('a_first.py', MINIMAL.format(key='box', label='First'))
        self.plugin('b_second.py', MINIMAL.format(key='box', label='Second'))
        self.plugin('c_caen.py', MINIMAL.format(key='caen', label='My CAEN'))
        with self.assertLogs('app.boards.drivers.registry', level='ERROR'):
            registry.load_plugins()
        self.assertEqual(registry.get('box').label, 'First')
        self.assertEqual(registry.get('caen').label, 'CAEN digitizer')
        errors = [info.error for info in registry.unavailable()]
        self.assertTrue(any('already taken' in e for e in errors))
        self.assertTrue(any('built-in driver' in e for e in errors))

    def test_a_new_file_is_loaded_without_a_restart_a_changed_one_is_not(self):
        self.plugin('first.py', MINIMAL.format(key='first', label='First'))
        registry.load_plugins()
        self.plugin('second.py', MINIMAL.format(key='second', label='Second'))
        self.plugin('first.py', MINIMAL.format(key='first', label='Changed'))
        self.assertEqual(registry.load_new_files(), ['second.py'])
        self.assertEqual(registry.get('second').label, 'Second')
        self.assertEqual(registry.get('first').label, 'First')
        self.assertEqual(registry.load_new_files(), [])

    def test_plugin_files_are_in_the_backup_of_the_installation(self):
        from app.services import backup
        self.plugin('my_box.py', MINIMAL.format(key='box', label='Box'))
        made = [os.path.basename(p) for p in backup.backup_installation_settings()]
        copies = [n for n in made if n.startswith('plugin-daq-my_box-') and n.endswith('.py')]
        self.assertEqual(len(copies), 1, made)
        with open(os.path.join(backup.accounts_backups_dir(), copies[0])) as f:
            self.assertIn("key = 'box'", f.read())
        # Unchanged: not copied again.
        self.assertFalse([p for p in backup.backup_installation_settings() if 'plugin-daq-my_box-' in p])

    def test_checking_an_uploaded_file(self):
        good = MINIMAL.format(key='up', label='Up').encode()
        self.assertEqual(plugin_files.check_file('daq', 'my_box.py', good)[0], 'my_box.py')
        for name, content in (('box.txt', good), ('1box.py', good), ('my box.py', good),
                              ('box.py', b''), ('box.py', b'class Box(:\n'), ('box.py', b'\xff\xfe\x00'),
                              ('box.py', b'x' * (plugin_files.MAX_PLUGIN_BYTES + 1))):
            with self.assertRaises(plugin_files.PluginFileError, msg=name):
                plugin_files.check_file('daq', name, content)
        # A path is cut down to its file name: nothing is written elsewhere.
        installed = plugin_files.install_file('daq', '../../elsewhere/my_box.py', good)
        self.assertEqual(os.path.dirname(installed['path']), self.plugins)
        with self.assertRaises(plugin_files.PluginFileError):
            plugin_files.install_file('daq', 'my_box.py', good)
        self.assertTrue(plugin_files.install_file('daq', 'my_box.py', good, replace=True)['replaced'])
        plugin_files.remove_file('daq', 'my_box.py')
        with self.assertRaises(plugin_files.PluginFileError):
            plugin_files.remove_file('daq', 'my_box.py')
        with self.assertRaises(plugin_files.PluginFileError):
            plugin_files.check_file('nonsense', 'box.py', good)


# ── the conformance kit ──────────────────────────────────────────────────────

_scratch = tempfile.mkdtemp(prefix='webdaq-driver-kit-')
EVENTS_FILE = os.path.join(_scratch, 'events.txt')
example.write_example_file(EVENTS_FILE, events=5000)


def tearDownModule():
    shutil.rmtree(_scratch, ignore_errors=True)


class LineServer:
    """A TCP server sending "channel energy" lines, which can be taken away."""

    def __init__(self):
        self.server = None
        self.port = 0
        self._stop = threading.Event()
        self._clients = []

    def start(self):
        if self.server is not None:
            return
        self._stop = threading.Event()
        # The same port every time (the board's settings name it), so it must
        # not be one the system hands out for outgoing connections meanwhile:
        # chosen below that range, and waited for when something holds it.
        if not self.port:
            import random
            for _ in range(200):
                candidate = random.randint(20000, 29999)
                try:
                    socket.create_server(('127.0.0.1', candidate)).close()
                except OSError:
                    continue
                self.port = candidate
                break
        deadline = time.time() + 15
        while True:
            try:
                self.server = socket.create_server(('127.0.0.1', self.port))
                break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.2)
        threading.Thread(target=self._serve, args=(self.server, self._stop), daemon=True).start()

    def _serve(self, server, stop):
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                client, _ = server.accept()
            except OSError:
                continue
            self._clients.append(client)
            threading.Thread(target=self._feed, args=(client, stop), daemon=True).start()

    @staticmethod
    def _feed(client, stop):
        n = 0
        try:
            while not stop.is_set():
                client.sendall(b''.join(b'%d %d\n' % (i % 2, 100 + (n + i) % 900) for i in range(20)))
                n += 20
                time.sleep(0.02)
        except OSError:
            pass

    def stop(self):
        self._stop.set()
        for client in self._clients:
            try:
                client.close()
            except OSError:
                pass
        self._clients = []
        if self.server is not None:
            self.server.close()
            self.server = None


_line_server = LineServer()
_line_server.start()
_line_server.stop()          # keeps its port number for the tests below


class ExampleFromAFile(testing.conformance_case(
        example.ExampleListModeReader, {'source': 'file', 'path': EVENTS_FILE},
        missing_connection={'source': 'file', 'path': os.path.join(_scratch, 'nothing-here.txt')})):
    def test_the_spectra_are_the_events_of_the_file(self):
        self._begin(write=True)
        self._wait_for_events()
        time.sleep(0.5)
        self._end()
        _, saved = listmode.read_list_mode(glob.glob(os.path.join(self.out_dir, '*.wdlm'))[0])
        for ch in (0, 1):
            on_screen = self.driver.spectrum('0', ch, 'energy')
            from_file = np.bincount(saved['energy'][saved['channel'] == ch], minlength=len(on_screen))
            self.assertEqual(on_screen.tolist(), from_file.tolist())
        self.assertEqual(len(on_screen), example.ExampleListModeReader.energy_bins)


class ExampleFromASocket(testing.conformance_case(
        example.ExampleListModeReader, {'source': 'tcp', 'host': '127.0.0.1', 'port': _line_server.port},
        prepare=_line_server.start, break_device=_line_server.stop, restore_device=_line_server.start,
        failure_within_s=10)):
    @classmethod
    def tearDownClass(cls):
        _line_server.stop()

    def test_the_board_comes_back_when_the_device_does(self):
        self._begin(write=False)
        self._wait_for_events()
        _line_server.stop()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not self.driver.health()['0']['failed']:
            time.sleep(0.1)
        self.assertTrue(self.driver.health()['0']['failed'])
        before = self.driver.events('0', 0)
        _line_server.start()
        deadline = time.monotonic() + 15
        with unittest.mock.patch('app.boards.drivers.events.RECONNECT_EVERY_S', 0.3):
            while time.monotonic() < deadline and self.driver.events('0', 0) <= before:
                time.sleep(0.2)
        self.assertGreater(self.driver.events('0', 0), before, 'no events after the device came back')
        # Flagged for the rest of the run, as a CAEN board that failed once is.
        self.assertTrue(self.driver.health()['0']['failed'])
        self._end()


class DemoDriverConforms(testing.conformance_case(lambda: registry.get('demo').driver.__class__())):
    def test_what_is_saved_is_what_was_shown(self):
        self._begin(write=True)
        self._wait_for_events()
        time.sleep(1.0)
        self._end()
        header, saved = listmode.read_list_mode(glob.glob(os.path.join(self.out_dir, '*.wdlm'))[0])
        self.assertIs(header['simulated'], True)
        self.assertEqual(header['driver'], 'demo')
        self.assertGreater(len(saved), 100)
        self.assertTrue((np.diff(saved['timestamp'].astype(np.int64)) >= 0).all(), 'events are in time order')
        for ch in (0, 1):
            on_screen = self.driver.spectrum('0', ch, 'energy')
            from_file = np.bincount(saved['energy'][saved['channel'] == ch], minlength=len(on_screen))
            self.assertEqual(on_screen.tolist(), from_file.tolist())
            self.assertEqual(self.driver.events('0', ch), int((saved['channel'] == ch).sum()))
        self.assertIsNotNone(self.driver.waveform('0', 0))

    def test_the_settings_reach_the_events(self):
        d = self.driver
        d.open([dict(self.board)], self._context(write=False))
        settings = clean_board_settings(d, self.board, {'channels': [{'threshold_kev': 1500}, {}]})
        d.configure({'0': settings})
        d.arm()
        d.start()
        self._wait_for_events()
        time.sleep(0.6)
        self._end()
        kev = 8000.0 / d.energy_bins
        self.assertEqual(int(d.spectrum('0', 0, 'energy')[:int(1400 / kev)].sum()), 0)
        self.assertGreater(int(d.spectrum('0', 1, 'energy')[:int(1400 / kev)].sum()), 0)


def _caen_files():
    """A mock CAEN board's register file, as add_board writes it in test mode."""
    from app.utils.board_defaults import default_board_config
    os.makedirs('conf', exist_ok=True)
    path = 'conf/V1730_29.json'
    if not os.path.exists(path):
        with open(path, 'w') as f:
            json.dump(default_board_config(name='V1730', board_id=29, dpp='DPP-PHA', channels=16), f)


def _core_idle():
    from app.boards.acquisition import get_acquisition
    return not get_acquisition(True).is_running()


@unittest.skipUnless(importlib.util.find_spec('caendaq'), 'needs the caendaq module (its mock source)')
class CaenDriverConforms(testing.conformance_case(
        lambda: registry.get('caen').driver, prepare=_caen_files, test_mode=True,
        board={'id': 29, 'name': 'V1730', 'chan': 16, 'dpp': 'DPP-PHA', 'link_type': 'USB',
               'link_num': '0', 'vme': '0'})):
    def setUp(self):
        self.assertTrue(_core_idle(), 'another test left a run going')
        super().setUp()

    @classmethod
    def tearDownClass(cls):
        for path in ('conf/V1730_29.json',):
            if os.path.exists(path):
                os.remove(path)


def _sis_files():
    sis = registry.get('sis3316').driver
    board = dict(SIS_BOARD)
    sis.ensure_settings(board)
    settings = sis.load_settings(board)
    settings['channels']['0'] = dict(settings['channels'].get('0', {}), enabled=True)
    settings['board']['readout_interval_ms'] = 50
    sis.save_settings(board, settings)


SIS_BOARD = {'id': 78, 'name': 'SIS3316', 'chan': 16, 'dpp': 'SIS3316', 'vendor': 'sis3316',
             'link_type': 'Ethernet', 'link_num': '192.168.1.100', 'vme': '0'}


@unittest.skipUnless(importlib.util.find_spec('sis3316daq'), 'needs the sis3316daq package (its mock board)')
class Sis3316DriverConforms(testing.conformance_case(
        lambda: registry.get('sis3316').driver, prepare=_sis_files, test_mode=True, board=SIS_BOARD)):
    def setUp(self):
        self.assertTrue(_core_idle(), 'another test left a run going')
        super().setUp()

    @classmethod
    def tearDownClass(cls):
        registry.get('sis3316').driver.forget(SIS_BOARD['id'])
        if os.path.exists('conf/SIS3316_78.json'):
            os.remove('conf/SIS3316_78.json')


class Careless(EventDriver):
    """A driver that breaks the rules the kit is there to catch."""
    key = 'careless'
    label = 'Careless'
    board_schema = [SettingField('gain', 'Gain', 'number', 1.0)]

    def read(self, board):
        time.sleep(0.05)
        return [(self.run_elapsed_ns(), 0, 10)]

    def stop(self):
        if not self._running:
            raise RuntimeError('stop() called twice')
        super().stop()

    def stats(self):
        time.sleep(1.5)                       # asks the device from a web request
        return [{'board': 0}]


class TheKitCatchesABadDriver(unittest.TestCase):
    def test_it_fails_the_tests_the_driver_breaks_and_passes_the_others(self):
        case = testing.conformance_case(Careless)
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(case)
        result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
        self.assertFalse(result.wasSuccessful())
        broken = {test.id().rsplit('.', 1)[-1] for test, _ in result.failures + result.errors}
        self.assertIn('test_stop_can_come_twice_and_without_a_start', broken)
        self.assertIn('test_what_a_page_asks_does_not_block', broken)
        self.assertIn('test_a_run_from_open_to_close', broken)       # the stats entry has no board_id
        self.assertNotIn('test_identity', broken)
        self.assertNotIn('test_the_schemas_are_valid', broken)

    def test_the_command_line_runs_it_on_a_file(self):
        with unittest.mock.patch('sys.stderr', new=io.StringIO()), \
                unittest.mock.patch('sys.stdout', new=io.StringIO()):
            self.assertEqual(testing._main([]), 2)
            self.assertEqual(testing._main([EXAMPLE, 'source=file', f'path={EVENTS_FILE}']), 0)


# ── mixing drivers ───────────────────────────────────────────────────────────

class Tied(EventDriver):
    key = 'tied'
    label = 'Tied box'
    capabilities = Capabilities(free_running=False)

    def read(self, board):
        return None


class MixingDrivers(unittest.TestCase):
    def setUp(self):
        registry.load_plugins()
        self.addCleanup(registry.load_plugins)
        registry.register(Tied, 'this test')
        registry.register(example.ExampleListModeReader, 'this test')

    def test_one_kind_of_board_needs_no_permission(self):
        self.assertIsNone(driver_runs.run_refusal([{'id': 0}, {'id': 1}]))
        self.assertIsNone(driver_runs.mixed_notice([{'id': 0}, {'id': 1}]))
        self.assertIsNone(driver_runs.run_refusal([{'id': 0, 'driver': 'tied'}]))

    def test_free_running_drivers_may_share_a_run_and_the_page_says_so(self):
        boards = [{'id': 0}, {'id': 1, 'vendor': 'sis3316'}, {'id': 2, 'driver': 'example_listmode'}]
        self.assertIsNone(driver_runs.run_refusal(boards))
        notice = driver_runs.mixed_notice(boards)
        self.assertIn('not synchronised', notice)
        for label in ('CAEN digitizer', 'Struck SIS3316', 'Example list-mode reader'):
            self.assertIn(label, notice)
        self.assertEqual(driver_runs.drivers_in(boards), ['caen', 'sis3316', 'example_listmode'])

    def test_a_driver_that_cannot_free_run_shares_a_run_with_no_other(self):
        refusal = driver_runs.run_refusal([{'id': 0}, {'id': 1, 'driver': 'tied'}])
        self.assertIn('Tied box cannot take data together', refusal)

    def test_a_board_without_its_driver_stops_the_run_with_the_reason(self):
        refusal = driver_runs.run_refusal([{'id': 0}, {'id': 5, 'driver': 'gone'}])
        self.assertIn('Board 5 needs the driver "gone"', refusal)

    def test_a_driver_that_blocks_a_request_is_given_up_on(self):
        with self.assertRaises(driver_base.DriverTimeout):
            driver_base.guarded(lambda: time.sleep(5), 0.2, 'probe')
        self.assertEqual(driver_base.guarded(lambda: 7, 1, 'probe'), 7)
        with self.assertRaises(KeyError):
            driver_base.guarded(lambda: {}['x'], 1, 'probe')

    def test_a_driver_that_fails_to_open_leaves_the_others_closed(self):
        class Refuses(EventDriver):
            key = 'refuses'
            label = 'Refuses'

            def connect(self, board):
                raise OSError('unplugged')

            def read(self, board):
                return None
        registry.register(Refuses, 'this test')
        runs = driver_runs.Acquisition()
        out = tempfile.mkdtemp(prefix='webdaq-mixed-')
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        # Registered after, so run before it: nothing is open when the
        # directory goes (Windows cannot remove an open file).
        self.addCleanup(runs.stop)
        boards = [{'id': 40, 'driver': 'example_listmode', 'name': 'ListFile', 'chan': 2,
                   'connection': {'source': 'file', 'path': EVENTS_FILE, 'host': '', 'port': 1}},
                  {'id': 41, 'driver': 'refuses', 'name': 'Refuses', 'chan': 1, 'connection': {}}]
        with self.assertLogs('app.boards.acquisition', level='ERROR') as logs:
            self.assertFalse(runs.configure(boards, 1, out, write=False))
        self.assertIn('unplugged', '\n'.join(logs.output))
        self.assertEqual(runs.get_boards(), [])
        self.assertFalse(registry.get('example_listmode').driver.is_running())
        # And the good one alone runs.
        self.assertTrue(runs.configure(boards[:1], 1, out, write=False))
        self.assertTrue(runs.start())
        self.assertTrue(runs.is_running())
        self.assertEqual(list(runs.board_health()), ['40'])
        self.assertTrue(runs.stop())
        self.assertEqual(runs.stats(), [])

    def _hanging_driver(self, where):
        """A driver whose `where` call ('connect', 'start' or 'stop') blocks
        until the test lets it go: a device whose link stopped answering."""
        gate = threading.Event()
        self.addCleanup(gate.set)

        class Hangs(EventDriver):
            key = f'hangs_{where}'
            label = 'Hanging box'
            start_timeout_s = 0.3
            stop_timeout_s = 0.3

            def connect(self, board):
                if where == 'connect':
                    gate.wait(10)

            def start(self):
                if where == 'start':
                    gate.wait(10)
                return super().start()

            def stop(self):
                if where == 'stop':
                    gate.wait(10)
                return super().stop()

            def read(self, board):
                time.sleep(0.01)
                return None
        registry.register(Hangs, 'this test')
        self.addCleanup(hang_guard._hung.clear)
        out = tempfile.mkdtemp(prefix='webdaq-hangs-')
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        return gate, [{'id': 42, 'driver': Hangs.key, 'name': 'Hangs', 'chan': 1, 'connection': {}}], out

    def test_a_driver_that_hangs_opening_fails_the_start_in_its_time(self):
        gate, boards, out = self._hanging_driver('connect')
        runs = driver_runs.Acquisition()
        started = time.monotonic()
        with self.assertLogs('app.boards.acquisition', level='ERROR') as logs:
            self.assertFalse(runs.configure(boards, 1, out, write=False))
        self.assertLess(time.monotonic() - started, 3)
        self.assertIn('do not answer (open() hangs)', '\n'.join(logs.output))
        self.assertIn('open() hangs', runs.last_start_error)
        # Still hung: the next start says so at once.
        started = time.monotonic()
        with self.assertLogs('app.boards.acquisition', level='ERROR'):
            self.assertFalse(runs.configure(boards, 2, out, write=False))
        self.assertLess(time.monotonic() - started, 0.5)
        # Back once the device answers.
        gate.set()
        deadline = time.monotonic() + 3
        while hang_guard.hung_keys() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(runs.configure(boards, 3, out, write=False))
        self.addCleanup(runs.stop)

    def test_a_driver_that_hangs_starting_fails_the_start_in_its_time(self):
        gate, boards, out = self._hanging_driver('start')
        runs = driver_runs.Acquisition()
        self.assertTrue(runs.configure(boards, 1, out, write=False))
        started = time.monotonic()
        with self.assertLogs('app.boards.acquisition', level='ERROR'):
            self.assertFalse(runs.start())
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(runs.is_running())

    def test_a_driver_that_hangs_stopping_ends_the_run_in_its_time(self):
        gate, boards, out = self._hanging_driver('stop')
        runs = driver_runs.Acquisition()
        self.assertTrue(runs.configure(boards, 1, out, write=False))
        self.assertTrue(runs.start())
        started = time.monotonic()
        with self.assertLogs('app.boards.acquisition', level='ERROR'):
            self.assertFalse(runs.stop())
        self.assertLess(time.monotonic() - started, 3)
        self.assertIn('Hangs 42 did not stop', runs.last_stop_error)
        self.assertFalse(runs.is_running())


# ── over HTTP ────────────────────────────────────────────────────────────────

BOARD_ID = 88


class DriverRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.operator = {'Authorization': f'Bearer {generate_token(test_account("operator"))}'}
        cls.client = cls.app.test_client()
        cls.plugins = registry.plugins_dir()

    def get(self, url):
        return self.client.get(url, headers=self.auth)

    def post(self, url, payload=None):
        return self.client.post(url, headers=self.auth, json=payload)

    def put(self, url, payload=None):
        return self.client.put(url, headers=self.auth, json=payload)

    def setUp(self):
        _empty(self.plugins)
        registry.load_plugins()
        self.post('/experiment/remove_board', {'id': BOARD_ID})

    def tearDown(self):
        if self.get('/experiment/get_run_status').get_json():
            self.post('/experiment/stop_run')
        self.post('/experiment/remove_board', {'id': BOARD_ID})
        _empty(self.plugins)
        registry.load_plugins()

    def upload(self, name=None, content=None, headers=None, **form):
        with open(EXAMPLE, 'rb') as f:
            data = dict(form, file=(io.BytesIO(content if content is not None else f.read()),
                                    name or 'daq_driver_example.py'))
        return self.client.post('/site/plugins/daq', headers=headers or self.auth, data=data,
                                content_type='multipart/form-data')

    def add_example_board(self):
        if registry.get('example_listmode') is None:
            self.assertEqual(self.upload().status_code, 200)
        return self.post('/experiment/add_board', {
            'id': BOARD_ID, 'driver': 'example_listmode',
            'connection': {'source': 'file', 'path': EVENTS_FILE}})

    def test_the_drivers_are_listed_with_what_the_pages_need(self):
        body = self.get('/daq/drivers').get_json()
        keys = [d['key'] for d in body['drivers']]
        self.assertEqual(keys[:3], ['caen', 'sis3316', 'demo'])
        self.assertTrue(body['plugins_dir'].endswith(os.path.join('plugins', 'daq')))
        demo = body['drivers'][2]
        self.assertFalse(demo['offered'])            # not in demo mode
        self.assertTrue(body['drivers'][0]['offered'])

    def test_installing_a_driver_file_is_for_installation_administrators(self):
        refused = self.upload(headers=self.operator)
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(self.client.get('/site/plugins', headers=self.operator).status_code, 403)
        self.assertEqual(plugin_files.plugin_files('daq'), [])

        listing = self.get('/site/plugins').get_json()
        self.assertIn('runs inside the DAQ server', listing['warning'])
        self.assertEqual(sorted(listing['kinds']), ['current', 'daq', 'slow_control'])

        installed = self.upload()
        self.assertEqual(installed.status_code, 200, installed.get_json())
        body = installed.get_json()
        self.assertEqual(body['installed']['provides'], [{'key': 'example_listmode',
                                                          'label': 'Example list-mode reader'}])
        self.assertFalse(body['installed']['restart_needed'])
        self.assertEqual([f['name'] for f in body['kinds']['daq']['files']], ['daq_driver_example.py'])
        self.assertIn('example_listmode', [d['key'] for d in self.get('/daq/drivers').get_json()['drivers']])

        again = self.upload()
        self.assertEqual(again.status_code, 400)
        self.assertIn('already', again.get_json()['message'])
        replaced = self.upload(replace='1').get_json()
        self.assertTrue(replaced['installed']['restart_needed'])

        for name, content in (('notes.txt', b'x = 1\n'), ('broken.py', b'class Box(:\n')):
            r = self.upload(name=name, content=content)
            self.assertEqual(r.status_code, 400, name)
        self.assertEqual(self.client.post('/site/plugins/daq', headers=self.auth).status_code, 400)
        self.assertEqual(self.upload(name='x.py', content=b'x = 1\n').status_code, 200)
        listing = self.get('/site/plugins').get_json()['kinds']['daq']['files']
        broken = next(f for f in listing if f['name'] == 'x.py')
        self.assertIn('defines no driver', broken['errors'][0])

        removed = self.client.delete('/site/plugins/daq/x.py', headers=self.auth)
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(self.client.delete('/site/plugins/daq/x.py', headers=self.auth).status_code, 400)
        self.assertEqual(self.client.delete('/site/plugins/daq/daq_driver_example.py',
                                            headers=self.operator).status_code, 403)

    def test_a_current_module_file_is_installed_the_same_way(self):
        from app.readers.current import registry as current_registry
        current_example = os.path.join(os.path.dirname(EXAMPLE), 'current_module_example.py')
        with open(current_example, 'rb') as f:
            r = self.client.post('/site/plugins/current', headers=self.auth, content_type='multipart/form-data',
                                 data={'file': (io.BytesIO(f.read()), 'current_module_example.py')})
        try:
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertEqual(r.get_json()['installed']['provides'][0]['key'], 'example')
            self.assertTrue(current_registry.is_plugin('example'))
        finally:
            self.client.delete('/site/plugins/current/current_module_example.py', headers=self.auth)
            current_registry.load_plugins()

    def test_adding_a_board_of_a_driver(self):
        r = self.post('/experiment/add_board', {'id': BOARD_ID, 'driver': 'example_listmode'})
        self.assertEqual(r.status_code, 409)                      # the driver is not installed
        self.assertIn('not installed', r.get_json()['message'])
        self.assertEqual(self.upload().status_code, 200)

        r = self.post('/daq/drivers/example_listmode/probe',
                      {'connection': {'source': 'file', 'path': '/no/such/file'}})
        self.assertEqual(r.status_code, 404)
        self.assertIn('no file', r.get_json()['message'])
        r = self.post('/daq/drivers/example_listmode/probe',
                      {'connection': {'source': 'file', 'path': EVENTS_FILE}})
        self.assertEqual((r.status_code, r.get_json()['model']), (200, 'ListFile'))

        r = self.post('/experiment/add_board', {'id': BOARD_ID, 'driver': 'example_listmode',
                                                'connection': {'source': 'file', 'path': '/no/such/file'}})
        self.assertEqual(r.status_code, 404)
        self.assertIn('no file', r.get_json()['message'])
        r = self.post('/experiment/add_board', {'id': BOARD_ID, 'driver': 'example_listmode',
                                                'connection': {'source': 'usb'}})
        self.assertEqual(r.status_code, 409)
        self.assertIn('Read from must be one of', r.get_json()['message'])
        r = self.post('/experiment/add_board', {'id': 123456, 'driver': 'example_listmode'})
        self.assertEqual(r.status_code, 409)

        r = self.add_example_board()
        self.assertEqual(r.status_code, 200, r.get_json())
        board = next(b for b in r.get_json() if b['id'] == BOARD_ID)
        self.assertEqual((board['driver'], board['driver_version'], board['name'], board['chan']),
                         ('example_listmode', '1.0', 'ListFile', 2))
        self.assertEqual(board['connection']['path'], EVENTS_FILE)
        self.assertTrue(os.path.exists(f'conf/ListFile_{BOARD_ID}.json'))
        self.assertTrue(os.path.exists(f'calib/ListFile_{BOARD_ID}.cal'))

        listed = next(b for b in self.get('/daq/boards').get_json()['boards'] if b['id'] == BOARD_ID)
        self.assertEqual(listed['driver_label'], 'Example list-mode reader')
        self.assertTrue(listed['generic'])
        self.assertEqual(listed['pages'], [])
        self.assertFalse(listed['capabilities']['waveforms'])
        self.assertTrue(self.get('/digitizer/connectivity').get_json()[str(BOARD_ID)]['connected'])
        # A CAEN register cannot be written to it.
        r = self.post(f'/digitizer/{BOARD_ID}/setting/reg_1080', {'value': 1, 'online': True})
        self.assertNotEqual(r.status_code, 500)

    def test_the_settings_page_is_drawn_from_the_schema(self):
        self.assertEqual(self.add_example_board().status_code, 200)
        body = self.get(f'/daq/boards/{BOARD_ID}/settings').get_json()
        self.assertEqual([f['key'] for f in body['board_schema']], ['replay_rate', 'loop'])
        self.assertEqual(body['board_schema'][0]['unit'], 'events/s')
        self.assertEqual(body['settings']['board'], {'replay_rate': 500, 'loop': True})
        self.assertEqual(len(body['settings']['channels']), 2)
        self.assertTrue(body['online'])

        r = self.put(f'/daq/boards/{BOARD_ID}/settings',
                     {'board': {'replay_rate': 2000}, 'channels': {'1': {'threshold': 50}}})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertTrue(r.get_json()['applied'])
        self.assertEqual(r.get_json()['settings']['channels'][1]['threshold'], 50)
        with open(f'conf/ListFile_{BOARD_ID}.json') as f:
            stored = json.load(f)
        self.assertEqual((stored['driver'], stored['board']['replay_rate']), ('example_listmode', 2000))

        for wrong in ({'board': {'replay_rate': -1}}, {'board': {'nothing': 1}},
                      {'channels': {'7': {'threshold': 1}}}, {'channels': {'0': {'threshold': 'x'}}},
                      {'other': 1}, [1]):
            r = self.put(f'/daq/boards/{BOARD_ID}/settings', wrong)
            self.assertEqual(r.status_code, 400, wrong)
        # Nothing of the refused requests was kept.
        self.assertEqual(self.get(f'/daq/boards/{BOARD_ID}/settings').get_json()['settings']['board']['replay_rate'],
                         2000)
        self.assertEqual(self.get('/daq/boards/4242/settings').status_code, 404)

    def test_a_run_with_the_example_board(self):
        self.assertEqual(self.add_example_board().status_code, 200)
        self.put(f'/daq/boards/{BOARD_ID}/settings', {'board': {'replay_rate': 2000}})
        self.post('/experiment/set_save_data', {'value': True})
        # Under a number no earlier test used: a saved start onto an existing
        # run is refused without overwrite (crash-recovery rule).
        free = self.get('/experiment/next_free_run').get_json()['run']
        self.post('/experiment/set_run_number', {'value': free})
        started = self.post('/experiment/start_run')
        self.assertEqual(started.status_code, 200, started.get_json())
        run = self.get('/experiment/get_run_number').get_json()
        try:
            deadline = time.monotonic() + 10
            entries = 0
            while time.monotonic() < deadline and not entries:
                time.sleep(0.3)
                histogram = json.loads(self.get(f'/histograms/{BOARD_ID}/0').data)
                if isinstance(histogram, str):
                    histogram = json.loads(histogram)
                entries = histogram['fEntries']
            self.assertGreater(entries, 0)
            self.assertEqual(histogram['_typename'], 'TH1F')
            mine = next(b for b in self.get('/experiment/stats').get_json()
                        if str(b.get('webdaq_id')) == str(BOARD_ID))
            self.assertEqual(mine['driver'], 'example_listmode')
            self.assertEqual(len(mine['channels']), 2)
            self.assertFalse(self.get('/experiment/get_board_status').get_json()[str(BOARD_ID)]['failed'])
            self.assertIn(str(BOARD_ID), self.get('/experiment/board_diagnostics').get_json()['boards'])
            info = self.get('/experiment/board_info').get_json()
            board = next(b for b in info['boards'] if b['board_id'] == str(BOARD_ID))
            self.assertEqual((board['driver'], board['driver_version']), ('example_listmode', '1.0'))
            self.assertEqual(info['software']['drivers']['example_listmode']['version'], '1.0')
            # Settings can be changed during the run: the driver says so.
            r = self.put(f'/daq/boards/{BOARD_ID}/settings', {'channels': {'0': {'threshold': 3}}})
            self.assertTrue(r.get_json()['applied'])
            self.assertTrue(r.get_json()['running'])
        finally:
            self.assertEqual(self.post('/experiment/stop_run').status_code, 200)
        files = glob.glob(f'data/run{run}/run_{run}_ListFile_{BOARD_ID}*.wdlm')
        self.assertEqual(len(files), 1)
        header, events = listmode.read_list_mode(files[0])
        self.assertEqual((header['driver'], header['board']), ('example_listmode', BOARD_ID))
        self.assertGreater(len(events), 0)
        # The settings the run was taken with are in its directory, and its
        # record names the driver and describes the file.
        self.assertTrue(os.path.exists(f'data/run{run}/ListFile_{BOARD_ID}.json'))
        with open(f'data/run{run}/metadata.json') as f:
            record = json.load(f)
        recorded = next(b for b in record['Acquisition']['Boards'] if b['board_id'] == str(BOARD_ID))
        self.assertEqual(recorded['driver'], 'example_listmode')
        self.assertEqual(recorded['data_formats'][0]['pattern'], '*.wdlm')

    def test_a_board_whose_driver_is_gone_is_kept_and_stops_a_run(self):
        self.assertEqual(self.add_example_board().status_code, 200)
        os.remove(os.path.join(self.plugins, 'daq_driver_example.py'))
        registry.load_plugins()
        listed = next(b for b in self.get('/daq/boards').get_json()['boards'] if b['id'] == BOARD_ID)
        self.assertFalse(listed['driver_available'])
        self.assertIn('not installed', self.get('/daq/boards').get_json()['problem'])
        r = self.post('/experiment/start_run')
        self.assertEqual(r.status_code, 409)
        self.assertIn('needs the driver "example_listmode"', r.get_json()['message'])
        self.assertFalse(self.get('/digitizer/connectivity').get_json()[str(BOARD_ID)]['connected'])
        self.assertEqual(self.get(f'/daq/boards/{BOARD_ID}/settings').status_code, 409)
        from app.services import diagnostics
        check = diagnostics.check_plugins()[0]
        self.assertEqual(check['status'], diagnostics.BAD)
        self.assertIn(str(BOARD_ID), check['summary'])
        self.assertEqual(self.post('/experiment/remove_board', {'id': BOARD_ID}).status_code, 200)

    def test_a_broken_plugin_is_on_the_system_page(self):
        from app.services import diagnostics
        self.assertEqual(diagnostics.check_plugins()[0]['status'], diagnostics.OK)
        with open(os.path.join(self.plugins, 'typo.py'), 'w') as f:
            f.write('class Box(:\n')
        with self.assertLogs('app.boards.drivers.registry', level='ERROR'):
            registry.load_plugins()
        check = diagnostics.check_plugins()[0]
        self.assertEqual(check['status'], diagnostics.WARN)
        self.assertIn('typo', check['summary'])
        self.assertTrue(any('SyntaxError' in str(v) for v in check['details'].values()))


if __name__ == '__main__':
    unittest.main()
