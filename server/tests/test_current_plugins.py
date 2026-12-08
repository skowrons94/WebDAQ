"""
A laboratory adds its own picoammeter without changing WebDAQ.

* What a current module is, is written down once (hardware/current/base.py):
  a plug-in gives a reading, and the history, the charge of a run, the run's
  current.txt and the reconnection after a fault are inherited.
* The modules there are come from a registry: the built-in ones as they were,
  and whatever is found in the installation's plugins/current/ directory or
  installed as a package. One that cannot be loaded is listed with the reason
  and stops nothing.
* The example of the manual (doc/examples/current_module_example.py) is put in
  that directory here and driven through the routes the pages use: chosen,
  read, integrated during a run, logged, reconfigured.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

import tests  # noqa: F401,E402  (scratch installation directory and run database)
from tests import test_account  # noqa: E402

from app import create_app                                   # noqa: E402
from app.hardware.current import CurrentModule, SettingError, SettingField   # noqa: E402
from app.readers.current import base, registry              # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE = os.path.join(os.path.dirname(SERVER_DIR), 'doc', 'examples', 'current_module_example.py')


def wait_for(condition, seconds=5.0, what='the condition'):
    """Poll rather than sleep a fixed time: a loaded machine is only slower."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError(f'{what} did not happen within {seconds} s')


class Steady(CurrentModule):
    """One current, whatever self.value says; fed by hand in the unit tests."""
    key = 'steady'
    label = 'Steady source'
    sample_interval_s = 0.02
    settings_schema = [SettingField('level', 'Level', 'number', 5.0, unit='µA', minimum=0, maximum=100)]

    def read(self):
        return self.settings['level']


class TwoInputs(CurrentModule):
    """A multi-channel module with fewer inputs than the TetrAMM."""
    key = 'two_inputs'
    label = 'Two inputs'
    single_channel = False
    channels = 2
    sample_interval_s = 0.02
    settings_schema = [SettingField('charge_channel', 'Charge channel', 'choice', '0', choices=('0', '1'))]

    def read(self):
        return [7.0, 0.5]


class Flaky(CurrentModule):
    key = 'flaky'
    label = 'Flaky meter'
    sample_interval_s = 0.01

    def __init__(self, settings=None):
        super().__init__(settings)
        self.present = False
        self.connects = 0
        self.closes = 0

    def connect(self):
        self.connects += 1
        if not self.present:
            raise ConnectionError('nothing answers on COM7')

    def read(self):
        if not self.present:
            raise ConnectionError('the meter went away')
        return 3.0

    def close(self):
        self.closes += 1


class SettingFieldTests(unittest.TestCase):
    def test_a_value_is_checked_against_its_type_and_limits(self):
        level = SettingField('level', 'Level', 'number', 5, unit='µA', minimum=0, maximum=100)
        self.assertEqual(level.clean(12), 12)
        self.assertEqual(level.clean('2,5'), 2.5)          # typed with a decimal comma
        for bad in (-1, 101, 'much', None, True, float('nan'), float('inf'), [1]):
            with self.assertRaises(SettingError, msg=bad):
                level.clean(bad)
        self.assertIn('100 µA', str(self._refusal(level, 101)))

        mode = SettingField('mode', 'Mode', 'choice', choices=('slow', 'fast'))
        self.assertEqual(mode.default, 'slow')
        self.assertEqual(mode.clean('fast'), 'fast')
        self.assertIn('slow, fast', str(self._refusal(mode, 'medium')))

        self.assertIs(SettingField('on', 'On', 'boolean').clean(True), True)
        for bad in ('true', 1, None):
            with self.assertRaises(SettingError):
                SettingField('on', 'On', 'boolean').clean(bad)

        name = SettingField('name', 'Name')
        self.assertEqual(name.clean('  COM3 '), 'COM3')
        for bad in (5, None, 'x' * 201):
            with self.assertRaises(SettingError):
                name.clean(bad)

    def _refusal(self, field, value):
        with self.assertRaises(SettingError) as refused:
            field.clean(value)
        return refused.exception

    def test_a_wrong_definition_is_the_authors_mistake_and_said_at_once(self):
        for wrong in (dict(key='has space', label='x'), dict(key='k', label=''),
                      dict(key='k', label='K', type='slider'),
                      dict(key='k', label='K', type='choice'),
                      dict(key='k', label='K', type='number', default='lots'),
                      dict(key='k', label='K', type='number', default=5, maximum=1)):
            with self.assertRaises(ValueError, msg=wrong):
                SettingField(**wrong)

    def test_a_page_is_told_everything_it_needs_to_draw_the_field(self):
        described = SettingField('mode', 'Mode', 'choice', 'fast', choices=('slow', 'fast'),
                                 help='How often.').to_dict()
        self.assertEqual(described, {'key': 'mode', 'label': 'Mode', 'type': 'choice', 'default': 'fast',
                                     'unit': '', 'help': 'How often.', 'choices': ['slow', 'fast']})
        json.dumps(described)

    def test_settings_change_all_together_or_not_at_all(self):
        schema = Steady.settings_schema
        self.assertEqual(base.changed_settings(schema, {'level': 5.0}, {'level': 9}), {'level': 9})
        for bad in ({'level': 500}, {'levle': 9}, [], None, 'level=9'):
            with self.assertRaises(SettingError, msg=bad):
                base.changed_settings(schema, {'level': 5.0}, bad)

    def test_a_stored_value_that_no_longer_fits_gives_way_to_the_default(self):
        schema = Steady.settings_schema
        with self.assertLogs('app.core.fields', level='WARNING'):
            self.assertEqual(base.stored_settings(schema, {'level': 'high', 'gone': 1}), {'level': 5.0})
        self.assertEqual(base.stored_settings(schema, {'level': 7}), {'level': 7})
        self.assertEqual(base.stored_settings(schema, 'nonsense'), {'level': 5.0})


class WhatAPlugInInheritsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-plugin-')
        self.module = Steady()
        # Readings are handed over with their own times, so the arithmetic is exact.
        self.clock = mock.patch.object(base.time, 'time', return_value=1000.0)
        self.now = self.clock.start()

    def tearDown(self):
        self.clock.stop()
        self.module.disconnect()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_single_channel_module_answers_with_numbers(self):
        self.module.add_sample(4.0, 1000.0)
        self.module.add_sample(6.0, 1001.0)
        self.assertEqual(self.module.get_data(), 6.0)
        array = self.module.get_data_array()
        self.assertEqual((len(array), array[-1], array[-2]), (100, 6.0, 4.0))
        self.assertEqual(self.module.get_history(since=0), [[1000.0, 4.0], [1001.0, 6.0]])
        self.assertEqual(self.module.get_history(since=1000.5), [[1001.0, 6.0]])
        self.assertEqual(self.module.get_charge_channel(), 0)

    def test_a_multi_channel_module_answers_per_channel_like_the_tetramm(self):
        module = TwoInputs()
        module.add_sample([7.0, 0.5], 1000.0)
        self.assertEqual(module.get_data(), {'0': 7.0, '1': 0.5})
        self.assertEqual(sorted(module.get_data_array()), ['0', '1'])
        self.assertEqual(module.get_history(), [[1000.0, 7.0]])
        # The operator chose the other input as the beam.
        module.update_settings({'charge_channel': '1'})
        self.assertEqual(module.get_charge_channel(), 1)
        self.assertEqual(module.get_history(), [[1000.0, 0.5]])

    def test_a_long_history_is_thinned_to_what_was_asked_for(self):
        for n in range(500):
            self.module.add_sample(float(n), 1000.0 + n)
        thinned = self.module.get_history(max_points=50)
        self.assertEqual(len(thinned), 50)
        self.assertEqual((thinned[0], thinned[-1]), ([1000.0, 0.0], [1499.0, 499.0]))

    def test_the_run_charge_covers_the_run_from_start_to_stop(self):
        self.module.add_sample(10.0, 990.0)             # before the run
        self.module.add_sample(10.0, 995.0)
        self.assertEqual(self.module.get_accumulated_charge(), 0.0)
        self.assertAlmostEqual(self.module.get_total_accumulated_charge(), 50.0)

        self.now.return_value = 1000.0                  # the run starts between two readings
        self.module.reset_accumulated_charge()
        self.module.set_accumulating(True)
        self.module.add_sample(20.0, 1005.0)            # a ramp from 10 to 20 over 995..1005
        # From the start (where the line is at 15) to the reading: 5 s at 17.5 µA.
        self.assertAlmostEqual(self.module.get_accumulated_charge(), 87.5)
        self.module.add_sample(20.0, 1007.0)
        self.now.return_value = 1008.0                  # the run stops after its last reading
        self.module.set_accumulating(False)
        self.assertAlmostEqual(self.module.get_accumulated_charge(), 87.5 + 40.0 + 20.0)
        self.assertFalse(self.module.is_accumulating())

        self.module.add_sample(20.0, 1009.0)            # after the run: the lifetime only
        self.assertAlmostEqual(self.module.get_accumulated_charge(), 147.5)
        self.assertAlmostEqual(self.module.get_total_accumulated_charge(), 50.0 + 150.0 + 40.0 + 40.0)

    def test_the_first_reading_of_a_run_is_held_back_to_its_start(self):
        self.module.reset_accumulated_charge()
        self.module.set_accumulating(True)
        self.module.add_sample(8.0, 1002.0)
        self.assertAlmostEqual(self.module.get_accumulated_charge(), 16.0)

    def test_a_silent_instrument_is_not_filled_in_but_counted_as_uncovered(self):
        self.module.reset_accumulated_charge()
        self.module.set_accumulating(True)
        self.module.add_sample(10.0, 1001.0)
        self.module.add_sample(10.0, 1101.0)            # a hundred seconds of nothing
        self.assertAlmostEqual(self.module.get_accumulated_charge(), 10.0)
        self.assertAlmostEqual(self.module.uncovered_s, 100.0)
        # A new run starts clean.
        self.module.reset_accumulated_charge()
        self.assertEqual((self.module.get_accumulated_charge(), self.module.uncovered_s), (0.0, 0.0))

    def test_an_instrument_read_once_a_minute_is_not_called_silent(self):
        self.module.sample_interval_s = 60.0
        self.assertEqual(self.module.max_gap_s, 300.0)
        self.assertEqual(self.module.max_sample_age(), 180.0)
        self.module.set_accumulating(True)
        self.module.add_sample(1.0, 1060.0)
        self.module.add_sample(1.0, 1120.0)
        self.assertAlmostEqual(self.module.get_accumulated_charge(), 120.0)

    def test_a_reading_that_is_not_a_number_is_not_a_measurement(self):
        self.module.add_sample(5.0, 1000.0)
        self.module.add_sample(float('nan'), 1001.0)
        self.module.add_sample(float('inf'), 1002.0)
        self.assertEqual(self.module.get_history(), [[1000.0, 5.0]])
        self.assertEqual(self.module.get_total_accumulated_charge(), 0.0)

    def test_the_wrong_number_of_channels_is_said_to_the_author(self):
        with self.assertRaises(ValueError) as wrong:
            TwoInputs().add_sample([1.0, 2.0, 3.0])
        self.assertIn('3 value(s) for a module of 2 channel(s)', str(wrong.exception))
        with self.assertRaises(ValueError):
            self.module.add_sample('strong')

    def test_the_run_log_is_the_file_every_module_writes(self):
        from app.runs import files as run_data
        folder = os.path.join(self.tmp, 'run12') + os.sep
        self.module.set_save_data(True, folder)
        self.module.add_sample(4.0, 1000.5)
        self.module.add_sample(6.0, 1001.5)
        self.module.set_save_data(False, './')
        self.module.add_sample(9.0, 1002.5)             # after the run: not logged
        with open(os.path.join(folder, 'current.txt'), encoding='utf-8') as f:
            lines = f.read().splitlines()
        self.assertTrue(lines[0].startswith('### Start time: '))
        self.assertEqual(lines[1], '# Time(s)\tCurrent(uA)')
        self.assertEqual([line.split() for line in lines[2:]],
                         [['5.00000000e-01', '4.000e+00'], ['1.50000000e+00', '6.000e+00']])
        # And the Data page reads it as it reads a TetrAMM's.
        with mock.patch.object(run_data, 'run_dir', return_value=folder):
            recorded = run_data.read_current(12)
        self.assertTrue(recorded['available'])
        self.assertEqual(len(recorded['samples']), 2)

        both = TwoInputs()
        both.set_save_data(True, folder)
        both.add_sample([7.0, 0.5], 1000.25)
        with open(os.path.join(folder, 'current.txt'), encoding='utf-8') as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[1], '# Time(s)\tCh0(uA)\tCh1(uA)')
        self.assertEqual(lines[2].split(), ['2.50000000e-01', '7.000e+00', '5.000e-01'])

    def test_a_run_directory_that_disappeared_is_said_once_and_recreated(self):
        folder = os.path.join(self.tmp, 'run13')
        self.module.set_save_data(True, folder)
        shutil.rmtree(folder)
        with self.assertLogs(self.module.logger, level='ERROR') as said:
            self.module.add_sample(1.0, 1001.0)
        self.assertEqual(len(said.output), 1)
        self.module.add_sample(2.0, 1002.0)             # the directory is back: this one is written
        with open(os.path.join(folder, 'current.txt'), encoding='utf-8') as f:
            self.assertEqual(len(f.read().splitlines()), 1)
        self.assertTrue(self.module.save_data)

    def test_readings_go_to_graphite_only_under_a_name_the_module_gives(self):
        sent = []
        self.module.carbon_target = lambda: ('graphite.example', 2003)
        with mock.patch.object(self.module._carbon, 'send', side_effect=lambda *a: sent.append(a)):
            self.module.add_sample(4.0, 1000.0)
            self.assertEqual((sent, self.module.history_metric()), ([], ''))
            self.module.graphite_metric = 'keithley.current'
            self.module.add_sample(5.0, 1001.0)
        self.assertEqual(sent, [('graphite.example', 2003, [('keithley.current', 5.0)], 1001.0)])
        both = TwoInputs()
        both.graphite_metric = 'quad'
        self.assertEqual(both.history_metric(1), 'quad.ch1')


class SamplingThreadTests(unittest.TestCase):
    def test_initialize_starts_reading_and_disconnect_stops_it(self):
        module = Steady({'level': 2.5})
        try:
            module.initialize()
            self.assertTrue(module.is_acquiring)
            wait_for(lambda: len(module.get_history()) >= 3, what='three readings')
            self.assertTrue(module.is_connected())
            self.assertTrue(module.check_thread())
            self.assertTrue(module.acquisition_thread.is_alive())
            self.assertEqual(module.get_data(), 2.5)
            thread = module.acquisition_thread
            module.initialize()                         # asked twice: still one thread
            self.assertIs(module.acquisition_thread, thread)
        finally:
            module.disconnect()
        self.assertFalse(thread.is_alive())
        self.assertEqual((module.is_connected(), module.is_acquiring, module.check_thread()),
                         (False, False, False))

    def test_an_instrument_that_is_not_there_stops_nothing_and_is_tried_again(self):
        module = Flaky()
        try:
            with mock.patch.object(base, 'RECONNECT_EVERY_S', 0.02), \
                 self.assertLogs(module.logger, level='WARNING') as said:
                module.initialize()                     # does not raise
                self.assertFalse(module.is_connected())
                self.assertEqual(module.last_error, 'nothing answers on COM7')
                wait_for(lambda: module.connects >= 4, what='further attempts')
                module.present = True
                wait_for(module.is_connected, what='the connection')
                wait_for(lambda: module.get_data() == 3.0, what='a reading')
                self.assertIsNone(module.last_error)
            # However often it was tried, the fault was said once.
            self.assertEqual(len([line for line in said.output if 'WARNING' in line]), 1)

            with mock.patch.object(base, 'RECONNECT_EVERY_S', 0.02), \
                 self.assertLogs(module.logger, level='WARNING'):
                module.present = False                  # it fails while reading
                wait_for(lambda: not module.is_connected(), what='the fault to be noticed')
                self.assertGreaterEqual(module.closes, 1)   # the device was let go of
                module.present = True
                wait_for(module.is_connected, what='the reconnection')
        finally:
            module.disconnect()

    def test_a_module_may_run_its_own_loop(self):
        class Streaming(CurrentModule):
            key = 'streaming'
            label = 'Streaming meter'

            def acquire(self):
                n = 0
                while not self.stopping():
                    n += 1
                    self.add_sample(float(n))
                    self.wait(0.01)

        module = Streaming()
        try:
            module.initialize()
            wait_for(lambda: module.get_data() >= 3.0, what='streamed readings')
        finally:
            module.disconnect()
        self.assertFalse(module.check_thread())

    def test_a_loop_that_falls_over_is_reported_not_propagated(self):
        class Broken(CurrentModule):
            key = 'broken'
            label = 'Broken meter'

            def acquire(self):
                raise RuntimeError('firmware too old')

        module = Broken()
        with self.assertLogs(module.logger, level='WARNING'):
            module.initialize()
            wait_for(lambda: not module.check_thread(), what='the loop to end')
        self.assertEqual(module.last_error, 'firmware too old')
        self.assertFalse(module.is_acquiring)
        module.disconnect()


class InAScratchInstallation(unittest.TestCase):
    """The installation directory of the test run, with its plug-ins put back as found."""

    def setUp(self):
        self.plugins = registry.plugins_dir()
        self.assertTrue(self.plugins.startswith(os.environ['WEBDAQ_HOME']),
                        'the tests must not write into a real installation')
        self._clear()
        registry.load_plugins()

    def tearDown(self):
        self._clear()
        registry.load_plugins()

    def _clear(self):
        for name in os.listdir(self.plugins):
            path = os.path.join(self.plugins, name)
            shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)

    def plugin(self, name, source):
        with open(os.path.join(self.plugins, name), 'w', encoding='utf-8') as f:
            f.write(source)

    def install_example(self):
        shutil.copyfile(EXAMPLE, os.path.join(self.plugins, 'current_module_example.py'))

    def listed(self):
        return {info.key: info for info in registry.modules()}


MINIMAL = '''
from app.hardware.current import CurrentModule
class Meter(CurrentModule):
    key = {key!r}
    label = {label!r}
    def read(self):
        return 1.0
'''


class RegistryTests(InAScratchInstallation):
    def test_the_built_in_modules_are_listed_as_they_always_were(self):
        listed = self.listed()
        self.assertEqual(list(listed), ['none', 'tetramm', 'rbd9103', 'graphite'])
        self.assertEqual(registry.keys(), ['none', 'tetramm', 'rbd9103', 'graphite'])
        # What SINGLE_CHANNEL_MODULES said before the registry did.
        self.assertEqual({key for key in listed if registry.is_single_channel(key)},
                         {'rbd9103', 'graphite', 'none'})
        self.assertTrue(all(info.builtin and info.available for info in listed.values()))
        self.assertFalse(registry.is_plugin('tetramm'))
        self.assertFalse(registry.is_plugin('no-such-module'))
        for info in listed.values():
            json.dumps(info.describe())

    def test_the_built_in_controllers_are_built_from_the_experiments_settings(self):
        from app.readers.current.graphite import GraphiteCurrentController
        from app.readers.current.none import NoCurrentController
        from app.readers.current.rbd9103 import RBD9103Controller
        from app.readers.current.tetramm import TetrAMMController
        conf = {'tetramm_ip': '10.1.2.3', 'tetramm_port': 10002, 'rbd9103_port': 'COM9',
                'rbd9103_baudrate': 230400, 'rbd9103_high_speed': True,
                'graphite_metric': 'machine.current', 'graphite_metric_scale': 0.001}
        tetramm = registry.create('tetramm', conf)
        self.assertIsInstance(tetramm, TetrAMMController)
        self.assertEqual((tetramm.ip, tetramm.port), ('10.1.2.3', 10002))
        self.assertEqual(registry.create('tetramm', {}).ip, registry.DEFAULT_TETRAMM_IP)
        rbd = registry.create('rbd9103', conf)
        self.assertIsInstance(rbd, RBD9103Controller)
        self.assertEqual(rbd.port_name, 'COM9')
        graphite = registry.create('graphite', conf)
        self.assertIsInstance(graphite, GraphiteCurrentController)
        self.assertEqual((graphite.metric, graphite.scale), ('machine.current', 0.001))
        self.assertIsInstance(registry.create('none', conf), NoCurrentController)

    def test_a_file_in_the_plugins_directory_becomes_a_module(self):
        self.install_example()
        self.plugin('_helpers.py', 'raise RuntimeError("a helper is not a plug-in")')
        self.plugin('notes.txt', 'not Python')
        registry.load_plugins()
        example = self.listed()['example']
        self.assertEqual((example.label, example.single_channel, example.builtin, example.available),
                         ('Example picoammeter', True, False, True))
        self.assertTrue(example.source.endswith('current_module_example.py'))
        self.assertEqual([field.key for field in example.schema], ['beam_current', 'ripple', 'address', 'fail'])
        self.assertTrue(registry.is_plugin('example'))
        self.assertEqual(len(self.listed()), 5)         # the helper and the notes are not listed
        controller = registry.create('example', {'beam_current': 3})
        self.assertIsInstance(controller, CurrentModule)
        self.assertEqual(controller.settings['beam_current'], 3)
        self.assertEqual(controller.settings['ripple'], 'small')

    def test_a_plugin_that_does_not_load_is_listed_with_the_reason_and_stops_nothing(self):
        self.install_example()
        self.plugin('keithley.py', 'import a_package_nobody_installed\n')
        self.plugin('typo.py', 'class Meter(:\n')
        self.plugin('quits.py', 'import sys\nsys.exit(3)\n')
        self.plugin('empty.py', 'x = 1\n')
        self.plugin('nokey.py', MINIMAL.format(key='Has Space', label='Meter'))
        self.plugin('nolabel.py', MINIMAL.format(key='nolabel', label=''))
        self.plugin('noread.py', 'from app.hardware.current import CurrentModule\n'
                                 'class Meter(CurrentModule):\n    key = "noread"\n    label = "No read"\n')
        self.plugin('badfield.py', 'from app.hardware.current import CurrentModule, SettingField\n'
                                   'class Meter(CurrentModule):\n    key = "badfield"\n    label = "Bad"\n'
                                   '    settings_schema = [SettingField("a b", "A")]\n'
                                   '    def read(self):\n        return 1.0\n')
        with self.assertLogs('app.readers.current.registry', level='ERROR') as said:
            registry.load_plugins()
        listed = self.listed()
        self.assertTrue(listed['example'].available)    # the good one is not affected
        reasons = {key: info.error for key, info in listed.items() if not info.available}
        self.assertIn('a_package_nobody_installed', reasons['keithley'])
        self.assertIn('SyntaxError', reasons['typo'])
        self.assertIn('SystemExit', reasons['quits'])
        self.assertIn('defines no current module', reasons['empty'])
        self.assertIn('lower-case', reasons['Has Space'])
        self.assertIn('label is empty', reasons['nolabel'])
        self.assertIn('neither read() nor acquire()', reasons['noread'])
        self.assertIn('plain name', reasons['badfield'])
        self.assertEqual(len(said.output), 8)
        # It cannot be chosen, and asking says why.
        self.assertIsNone(registry.get('keithley'))
        self.assertIn('a_package_nobody_installed', registry.why_unavailable('keithley'))
        with self.assertRaises(KeyError):
            registry.create('keithley', {})
        self.assertNotIn('keithley', registry.keys())
        self.assertFalse(listed['keithley'].describe()['available'])

    def test_a_plugin_cannot_take_the_place_of_a_built_in_module_or_of_another(self):
        self.plugin('a_first.py', MINIMAL.format(key='meter', label='First'))
        self.plugin('b_second.py', MINIMAL.format(key='meter', label='Second'))
        self.plugin('c_tetramm.py', MINIMAL.format(key='tetramm', label='My TetrAMM'))
        with self.assertLogs('app.readers.current.registry', level='ERROR'):
            registry.load_plugins()
        self.assertEqual(registry.get('meter').label, 'First')
        self.assertTrue(registry.get('tetramm').builtin)
        errors = [info.error for info in registry.modules() if not info.available]
        self.assertEqual(len(errors), 2)
        self.assertTrue(any('already taken' in error for error in errors))
        self.assertTrue(any('built-in' in error for error in errors))

    def test_an_installed_package_offers_its_module_through_an_entry_point(self):
        class Point:
            def __init__(self, name, loaded):
                self.name, self._loaded = name, loaded

            def load(self):
                if isinstance(self._loaded, Exception):
                    raise self._loaded
                return self._loaded

        class Found(list):
            def select(self, group):
                return self if group == 'webdaq.current_modules' else []

        points = Found([Point('steady', Steady), Point('several', [TwoInputs, Flaky]),
                        Point('gone', ImportError('No module named lab_meters'))])
        with mock.patch('importlib.metadata.entry_points', return_value=points), \
                self.assertLogs('app.readers.current.registry', level='ERROR'):
            registry.load_plugins()
        listed = self.listed()
        self.assertTrue(all(listed[key].available for key in ('steady', 'two_inputs', 'flaky')))
        self.assertFalse(registry.is_single_channel('two_inputs'))
        self.assertIn('entry point "steady"', listed['steady'].source)
        self.assertIn('lab_meters', listed['gone'].error)

    def test_listing_what_is_installed_failing_is_survived(self):
        with mock.patch('importlib.metadata.entry_points', side_effect=RuntimeError('broken metadata')), \
                self.assertLogs('app.readers.current.registry', level='WARNING'):
            registry.load_plugins()
        self.assertEqual(registry.keys(), ['none', 'tetramm', 'rbd9103', 'graphite'])


class ThroughTheRoutes(InAScratchInstallation):
    """The example plug-in, as the pages drive it."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        from app.readers.current import service as current
        self.current = current
        self.before = current.settings.get('module_type')
        self.plugin('broken_meter.py', 'import a_package_nobody_installed\n')
        self.install_example()
        with self.assertLogs('app.readers.current.registry', level='ERROR'):
            registry.load_plugins()

    def tearDown(self):
        # Back to the simulated picoammeter the other tests expect.
        self.current.settings.pop('plugins', None)
        if self.current.settings.get('module_type') != self.before or self.current.module_error:
            self.assertEqual(self.choose(self.before).status_code, 200)
        super().tearDown()

    def get(self, url):
        return self.client.get(url, headers=self.auth)

    def post(self, url, payload=None, **kwargs):
        return self.client.post(url, headers=self.auth, json=payload, **kwargs)

    def choose(self, key):
        return self.post('/current/module_type', {'module_type': key})

    def use_example(self, **settings):
        if settings:
            self.assertEqual(self.post('/current/modules/example/settings', settings).status_code, 200)
        response = self.choose('example')
        self.assertEqual(response.status_code, 200, response.get_json())
        wait_for(lambda: self.get('/current/history?seconds=30').get_json()['samples'],
                 what='the first readings')
        return response

    def test_the_page_is_told_which_modules_there_are_and_how_to_draw_their_settings(self):
        self.assertEqual(self.client.get('/current/modules').status_code, 401)
        body = self.get('/current/modules').get_json()
        modules = {m['key']: m for m in body['modules']}
        self.assertEqual(list(modules), ['none', 'tetramm', 'rbd9103', 'graphite', 'example', 'broken_meter'])
        self.assertEqual(body['active'], self.before)
        self.assertTrue(body['plugins_dir'].endswith(os.path.join('plugins', 'current')))
        self.assertFalse(modules['tetramm']['single_channel'])
        self.assertFalse(modules['tetramm']['generic_settings'])     # it keeps its own card
        example = modules['example']
        self.assertEqual((example['label'], example['single_channel'], example['builtin'],
                          example['generic_settings'], example['available']),
                         ('Example picoammeter', True, False, True, True))
        fields = {f['key']: f for f in example['schema']}
        self.assertEqual(fields['beam_current'], {
            'key': 'beam_current', 'label': 'Simulated current', 'type': 'number', 'default': 10.0,
            'unit': 'µA', 'help': 'The mean of the simulated beam.', 'minimum': 0, 'maximum': 1000})
        self.assertEqual(fields['ripple']['choices'], ['none', 'small', 'large'])
        self.assertEqual(fields['fail']['type'], 'boolean')
        self.assertFalse(modules['broken_meter']['available'])
        self.assertIn('a_package_nobody_installed', modules['broken_meter']['error'])

    def test_the_example_is_chosen_and_read_like_any_module(self):
        response = self.use_example(ripple='none')
        self.assertEqual(response.get_json()['message'], 'Switched to Example picoammeter')
        self.assertEqual(self.get('/current/module_type').get_json(), {'module_type': 'example'})
        self.assertTrue(self.get('/current/is_connected').get_json())
        self.assertAlmostEqual(self.get('/current/data').get_json(), 10.0)
        self.assertEqual(self.get('/current/collimator/1').get_json(), 0)    # it has no such inputs
        self.assertEqual(len(self.get('/current/data_array').get_json()), 100)

        history = self.get('/current/history?seconds=30').get_json()
        self.assertEqual(history['source'], 'controller-buffer')
        self.assertEqual((history['channel'], history['binned'], history['sample_interval_s']), (0, False, 0.2))
        timestamp, value = history['samples'][-1]
        self.assertAlmostEqual(timestamp, time.time(), delta=5)
        self.assertAlmostEqual(value, 10.0)
        binned = self.get('/current/history?seconds=30&bins=20').get_json()
        self.assertTrue(binned['binned'])
        self.assertEqual(len(binned['samples'][0]), 4)               # time, mean, min, max

        status = self.get('/current/status').get_json()
        self.assertEqual((status['module_type'], status['connected'], status['acquiring'],
                          status['thread_alive'], status['last_error']),
                         ('example', True, True, True, None))
        self.assertAlmostEqual(status['latest_measurement'], 10.0)
        self.assertEqual(status['settings']['ripple'], 'none')
        # The alert watcher reads it through the same controller.
        from app.services.alerting import _live_beam_current
        self.assertAlmostEqual(_live_beam_current(), 10.0)
        # The old TetrAMM route does not fall over on a module without an address.
        self.assertEqual(self.post('/current/set_ip_port', {'ip': '10.0.0.1', 'port': 10001}).status_code, 400)

    def test_the_charge_is_accumulated_while_a_run_is_going_and_not_after(self):
        self.use_example(ripple='none', beam_current=100)
        self.assertEqual(self.get('/current/accumulated').get_json(), 0.0)
        with mock.patch.object(self.current.daq_mgr, 'get_save_data', return_value=False):
            self.current._on_run_state_changed(True)
            started = time.time()
            self.assertTrue(self.current.controller.is_accumulating())
            wait_for(lambda: self.get('/current/accumulated').get_json() > 20.0, what='20 µC at 100 µA')
            self.current._on_run_state_changed(False)
            elapsed = time.time() - started
        charge = self.get('/current/accumulated').get_json()
        # 100 µA for the length of the run, from start to stop.
        self.assertAlmostEqual(charge, 100.0 * elapsed, delta=100.0 * 0.15)
        time.sleep(0.5)
        self.assertEqual(self.get('/current/accumulated').get_json(), charge)
        self.assertGreater(self.get('/current/total_accumulated').get_json(), charge)

    def test_a_run_that_saves_data_gets_the_readings_in_its_directory(self):
        self.use_example(ripple='none')
        run = 4711
        folder = os.path.join('data', f'run{run}')
        try:
            with mock.patch.object(self.current.daq_mgr, 'get_save_data', return_value=True), \
                    mock.patch.object(self.current.run_directories, 'claim'):
                response = self.post(f'/current/start/{run}')
                self.assertEqual(response.get_json(), {'message': 'Acquisition started'})
                path = os.path.join(folder, 'current.txt')

                def logged():
                    with open(path, encoding='utf-8') as f:
                        return [line for line in f.read().splitlines() if not line.startswith('#')]
                wait_for(lambda: len(logged()) >= 2, what='two logged readings')
                with self.app.app_context():
                    self.assertEqual(self.post('/current/stop').status_code, 200)
                lines = logged()
                time.sleep(0.5)
                self.assertEqual(logged(), lines, 'nothing is written after the stop')
            self.assertAlmostEqual(float(lines[0].split()[1]), 10.0)
            # What the dashboard shows as the current at the start of the run.
            from app.readers.current import history
            self.assertAlmostEqual(history._first_logged_current(run, 0), 10.0)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_its_settings_are_read_and_changed_through_the_generic_route(self):
        body = self.get('/current/modules/example/settings').get_json()
        self.assertEqual(body['settings'], {'beam_current': 10.0, 'ripple': 'small',
                                            'address': 'simulated', 'fail': False})
        self.assertEqual([f['key'] for f in body['schema']], ['beam_current', 'ripple', 'address', 'fail'])
        self.assertFalse(body['active'])                # settable before it is chosen

        self.use_example(ripple='none')
        response = self.post('/current/modules/example/settings', {'beam_current': '42.5'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['settings']['beam_current'], 42.5)
        # The module that is measuring takes it at once...
        wait_for(lambda: abs(self.get('/current/data').get_json() - 42.5) < 1e-6, what='the new current')
        # ...and it is kept with the experiment, next to the built-in modules' settings.
        with open(os.path.join('conf', 'current.json'), encoding='utf-8') as f:
            stored = json.load(f)
        self.assertEqual(stored['module_type'], 'example')
        self.assertEqual(stored['plugins']['example'],
                         {'beam_current': 42.5, 'ripple': 'none', 'address': 'simulated', 'fail': False})
        self.assertTrue(self.get('/current/modules/example/settings').get_json()['active'])

        # The route of the built-in modules serves the active plug-in as well.
        active = self.get('/current/module_settings').get_json()
        self.assertEqual((active['module_type'], active['settings']['beam_current']), ('example', 42.5))
        self.assertEqual(self.post('/current/module_settings', {'ripple': 'large'}).status_code, 200)
        self.assertEqual(self.current.controller.settings['ripple'], 'large')

    def test_a_setting_that_does_not_fit_is_refused_with_the_reason_and_changes_nothing(self):
        self.use_example()
        url = '/current/modules/example/settings'
        for payload, reason in (({'beam_current': 5000}, 'cannot be above 1000 µA'),
                                ({'beam_current': 'lots'}, 'must be a number'),
                                ({'ripple': 'huge'}, 'must be one of: none, small, large'),
                                ({'fail': 'yes'}, 'either on or off'),
                                ({'address': 7}, 'must be text'),
                                ({'range': 'auto'}, 'no setting called range'),
                                ({'beam_current': 20, 'ripple': 'huge'}, 'must be one of'),
                                ([1, 2], 'must be a JSON object'),
                                (None, 'names and values')):
            response = self.post(url, payload)
            self.assertEqual(response.status_code, 400, payload)
            self.assertIn(reason, response.get_json()['error'])
        self.assertEqual(self.client.post(url, headers=self.auth, data='{not json',
                                          content_type='application/json').status_code, 400)
        self.assertEqual(self.post('/current/module_settings', None).status_code, 400)
        self.assertEqual(self.get(url).get_json()['settings']['beam_current'], 10.0)
        self.assertEqual(self.current.controller.settings['beam_current'], 10.0)

        self.assertEqual(self.get('/current/modules/keithley/settings').status_code, 404)
        self.assertEqual(self.post('/current/modules/keithley/settings', {}).status_code, 404)
        builtin = self.get('/current/modules/tetramm/settings')
        self.assertEqual(builtin.status_code, 400)
        self.assertIn('/current/module_settings', builtin.get_json()['error'])
        broken = self.get('/current/modules/broken_meter/settings')
        self.assertEqual(broken.status_code, 400)
        self.assertIn('a_package_nobody_installed', broken.get_json()['error'])

    def test_an_instrument_that_is_off_is_shown_as_such_with_its_own_words(self):
        self.use_example()
        with mock.patch.object(base, 'RECONNECT_EVERY_S', 0.05), \
                self.assertLogs(self.current.controller.logger, level='WARNING'):
            self.assertEqual(self.post('/current/modules/example/settings', {'fail': True}).status_code, 200)
            wait_for(lambda: not self.get('/current/status').get_json()['connected'], what='the fault')
            # First the read that failed, then the attempts to connect again.
            wait_for(lambda: 'no instrument answers at simulated'
                     in (self.get('/current/status').get_json()['last_error'] or ''),
                     what='the reason')
            self.assertFalse(self.get('/current/is_connected').get_json())
            # A run is still started: it records no current, and says so.
            message = self.post('/current/start/4712').get_json()['message']
            self.assertEqual(message, 'The current module is not connected')
            # Switched on again, it comes back by itself.
            self.post('/current/modules/example/settings', {'fail': False})
            wait_for(lambda: self.get('/current/status').get_json()['connected'], what='the reconnection')

    def test_what_cannot_be_chosen_is_refused_with_the_reason(self):
        unknown = self.choose('keithley')
        self.assertEqual(unknown.status_code, 400)
        self.assertIn("'none', 'tetramm', 'rbd9103', 'graphite', 'example'", unknown.get_json()['error'])
        broken = self.choose('broken_meter')
        self.assertEqual(broken.status_code, 400)
        self.assertIn('a_package_nobody_installed', broken.get_json()['error'])
        for payload in (None, [], 'tetramm', {'module_type': 5}, {'module_type': ['example']}):
            self.assertEqual(self.post('/current/module_type', payload).status_code, 400, payload)
        self.assertEqual(self.get('/current/module_type').get_json(), {'module_type': self.before})

    def test_choosing_another_module_stops_the_plugin_and_keeps_the_lifetime_charge(self):
        self.use_example(beam_current=200, ripple='none')
        plugin = self.current.controller
        wait_for(lambda: plugin.get_total_accumulated_charge() > 10.0, what='some charge')
        self.assertEqual(self.choose('none').status_code, 200)
        self.assertFalse(plugin.check_thread())
        self.assertFalse(plugin.is_connected())
        self.assertGreater(self.get('/current/total_accumulated').get_json(), 10.0)
        self.assertEqual(self.get('/current/status').get_json()['module_type'], 'none')

    def test_a_plugin_whose_constructor_fails_leaves_a_server_that_answers(self):
        class Exploding(Steady):
            key = 'exploding'
            label = 'Exploding meter'

            def __init__(self, settings=None):
                raise RuntimeError('driver library not found')

        registry.register(Exploding, 'this test')
        with self.assertLogs('app.readers.current.service', level='ERROR'):
            response = self.choose('exploding')
        self.assertEqual(response.status_code, 500)
        self.assertIn('driver library not found', response.get_json()['error'])
        status = self.get('/current/status').get_json()
        self.assertEqual((status['module_type'], status['connected']), ('exploding', False))
        self.assertIn('driver library not found', status['module_error'])
        # Every poll of the dashboard still gets an answer, in the "no current" shape.
        self.assertEqual(self.get('/current/data').get_json(), 0)
        self.assertEqual(self.get('/current/collimator/1').get_json(), 0)
        self.assertEqual(self.get('/current/history?seconds=30').get_json()['samples'], [])
        self.assertIn('driver library not found', self.get('/current/module_settings').get_json()['error'])
        self.assertEqual(self.post('/current/module_settings', {'level': 1}).status_code, 400)
        self.assertIn('driver library not found', self.get('/current/modules').get_json()['active_error'])

    def test_a_multi_channel_plugin_is_read_per_channel(self):
        registry.register(TwoInputs, 'this test')
        self.assertEqual(self.choose('two_inputs').status_code, 200)
        wait_for(lambda: self.get('/current/data').get_json() == 7.0, what='a reading')
        self.assertEqual(self.get('/current/collimator/1').get_json(), 0.5)
        self.assertEqual(self.get('/current/collimator/2').get_json(), 0)    # it has only two inputs
        self.assertEqual(len(self.get('/current/data_array').get_json()), 100)
        # The other input as the beam: the readout, the history and the charge follow.
        self.assertEqual(self.post('/current/module_settings', {'charge_channel': '1'}).status_code, 200)
        self.assertEqual(self.get('/current/data').get_json(), 0.5)
        history = self.get('/current/history?seconds=30').get_json()
        self.assertEqual(history['channel'], 1)
        self.assertEqual(history['samples'][-1][1], 0.5)


class AtServerStartTests(unittest.TestCase):
    """What routes/current.py does when it is imported, in a server of its own."""

    def start(self, module_type, with_plugin, stored=None):
        with tempfile.TemporaryDirectory() as tmp:
            home, work = os.path.join(tmp, 'home'), os.path.join(tmp, 'work')
            os.makedirs(os.path.join(home, 'plugins', 'current'))
            os.makedirs(os.path.join(work, 'conf'))
            if with_plugin:
                shutil.copy(EXAMPLE, os.path.join(home, 'plugins', 'current'))
            conf = {'module_type': module_type, 'total_accumulated': 321.0}
            if stored is not None:
                conf['plugins'] = {'example': stored}
            with open(os.path.join(work, 'conf', 'current.json'), 'w', encoding='utf-8') as f:
                json.dump(conf, f)
            script = ('import json, time\n'
                      'from app.readers.current import service as current\n'
                      'c = current.controller\n'
                      'time.sleep(0.6)\n'
                      'print("RESULT " + json.dumps({"controller": type(c).__name__,\n'
                      '    "error": current.module_error, "connected": c.is_connected(),\n'
                      '    "single": current._is_single_channel(), "reading": c.get_data(),\n'
                      '    "total": c.get_total_accumulated_charge() >= 321.0,\n'
                      '    "settings": c.settings, "kept": current.settings["module_type"]}))\n')
            env = dict(os.environ, WEBDAQ_HOME=home, TEST_FLAG='True',
                       DATABASE_URL='sqlite:///' + os.path.join(work, 'app.db'),
                       PYTHONPATH=os.pathsep.join([SERVER_DIR, os.environ.get('PYTHONPATH', '')]))
            done = subprocess.run([sys.executable, '-c', script], cwd=work, env=env,
                                  capture_output=True, text=True, encoding='utf-8', timeout=120)
        lines = [line for line in done.stdout.splitlines() if line.startswith('RESULT ')]
        self.assertTrue(lines, f'the server did not start:\n{done.stdout[-2000:]}\n{done.stderr[-4000:]}')
        return json.loads(lines[-1][len('RESULT '):])

    def test_an_experiment_that_uses_a_plugin_starts_with_it_and_its_settings(self):
        result = self.start('example', with_plugin=True, stored={'beam_current': 33, 'ripple': 'none'})
        self.assertEqual((result['controller'], result['error'], result['connected'], result['single']),
                         ('ExamplePicoammeter', None, True, True))
        self.assertAlmostEqual(result['reading'], 33.0)
        self.assertTrue(result['total'], 'the lifetime charge of the experiment is carried over')
        self.assertEqual(result['settings']['address'], 'simulated')

    def test_a_plugin_that_was_removed_does_not_stop_the_server_from_starting(self):
        result = self.start('example', with_plugin=False)
        self.assertEqual((result['controller'], result['connected'], result['single'], result['reading']),
                         ('NoCurrentController', False, True, 0.0))
        self.assertIn('no current module called "example"', result['error'])
        self.assertTrue(result['total'])
        # The choice is kept: putting the file back and restarting brings it back.
        self.assertEqual(result['kept'], 'example')


if __name__ == '__main__':
    unittest.main()
