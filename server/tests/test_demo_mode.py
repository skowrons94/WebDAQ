"""
Demo mode (app/services/demo.py, demo_source.py) and what goes with it.

* The mode is a file of the experiment directory; switching it deletes nothing.
* A simulated board is only added in demo mode and never next to a real one,
  a real one never next to a simulated one, and a run does not start where
  the board list and the mode disagree.
* The simulated beam trips and comes back; the spectra have their lines and
  fill at a rate that follows the beam.
* The simulated current module is offered in demo mode only, and follows it.
* A run taken with a simulated board says so in the run list, in its
  metadata.json and in its RO-Crate, also after demo mode was switched off.
* The routes: anyone in the experiment may ask, its administrators switch,
  nonsense is refused with a 400.
* Automatic backups can be switched off per experiment.
"""

import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

import numpy as np                                            # noqa: E402

import tests  # noqa: F401,E402  (scratch installation directory and run database)
from tests import test_account                                # noqa: E402

from app import create_app, db                                # noqa: E402
from app.hardware.current import registry                     # noqa: E402
from app.models.run_metadata import RunMetadata               # noqa: E402
from app.routes import current as current_routes              # noqa: E402
from app.routes import experiment                             # noqa: E402
from app.services import backup, demo, demo_source, ro_crate  # noqa: E402
from app.services.run_metadata_snapshot import build_run_metadata_snapshot  # noqa: E402
from app.utils.jwt_utils import generate_token                # noqa: E402

REAL = {'id': 4, 'name': 'V1730', 'dpp': 'DPP-PHA', 'link_type': 'USB', 'link_num': '0', 'vme': '0'}
SIMULATED = {'id': 5, 'name': 'V1730', 'simulated': True, 'link_type': 'Simulated'}


class InAScratchExperiment(unittest.TestCase):
    """Each test in its own empty experiment directory, demo mode off."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.mkdtemp(prefix='webdaq-demo-')
        os.chdir(self._tmp)
        demo._cached = None

    def tearDown(self):
        os.chdir(self._cwd)
        demo._cached = None
        shutil.rmtree(self._tmp, ignore_errors=True)

    def real_hardware(self):
        """As a server started without TEST_FLAG sees it."""
        patch = mock.patch.dict(os.environ, {'TEST_FLAG': ''})
        patch.start()
        self.addCleanup(patch.stop)


class TheModeTests(InAScratchExperiment):
    def test_an_experiment_is_not_in_demo_mode_until_it_is_switched_on(self):
        self.assertFalse(demo.enabled())
        demo.set_enabled(True)
        self.assertTrue(demo.enabled())
        with open(os.path.join('conf', 'demo.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f), {'enabled': True})
        demo.set_enabled(False)
        self.assertFalse(demo.enabled())

    def test_it_belongs_to_the_directory(self):
        demo.set_enabled(True)
        other = tempfile.mkdtemp(prefix='webdaq-demo-other-')
        self.addCleanup(shutil.rmtree, other, True)
        os.chdir(other)
        self.assertFalse(demo.enabled())
        os.chdir(self._tmp)
        self.assertTrue(demo.enabled())

    def test_a_file_that_is_not_what_it_should_be_means_off(self):
        os.makedirs('conf')
        for content in ('', 'nonsense', '[]', '{"enabled": "yes"}', '{"enabled": 1}'):
            with open(os.path.join('conf', 'demo.json'), 'w', encoding='utf-8') as f:
                f.write(content)
            demo._cached = None
            self.assertFalse(demo.enabled(), content)

    def test_a_file_saved_on_windows_with_a_byte_order_mark_is_read(self):
        os.makedirs('conf')
        with open(os.path.join('conf', 'demo.json'), 'w', encoding='utf-8-sig') as f:
            f.write('{"enabled": true}')
        self.assertTrue(demo.enabled())


class BoardRuleTests(InAScratchExperiment):
    def test_a_simulated_board_needs_demo_mode(self):
        self.real_hardware()
        with self.assertRaises(demo.DemoError) as refused:
            demo.check_new_board(dict(SIMULATED), [])
        self.assertIn('demo mode', str(refused.exception))
        demo.set_enabled(True)
        demo.check_new_board(dict(SIMULATED), [])

    def test_the_link_alone_asks_for_a_simulated_board(self):
        self.assertTrue(demo.wants_simulated({'id': 1, 'link_type': 'Simulated'}))
        self.assertTrue(demo.wants_simulated({'id': 1, 'simulated': True}))
        self.assertFalse(demo.wants_simulated({'id': 1, 'link_type': 'USB', 'simulated': 'yes'}))

    def test_real_and_simulated_boards_are_never_in_one_list(self):
        self.real_hardware()
        demo.set_enabled(True)
        with self.assertRaises(demo.DemoError):
            demo.check_new_board(dict(SIMULATED), [dict(REAL)])
        marked = dict(SIMULATED)
        with self.assertRaises(demo.DemoError):
            demo.check_new_board(dict(REAL), [marked])
        demo.set_enabled(False)
        with self.assertRaises(demo.DemoError):
            demo.check_new_board(dict(REAL), [marked])

    def test_a_real_board_is_not_added_in_demo_mode(self):
        self.real_hardware()
        demo.check_new_board(dict(REAL), [])
        demo.set_enabled(True)
        with self.assertRaises(demo.DemoError) as refused:
            demo.check_new_board(dict(REAL), [])
        self.assertIn('Switch demo mode off', str(refused.exception))

    def test_a_run_starts_only_where_list_and_mode_agree(self):
        self.real_hardware()
        real, simulated = dict(REAL), dict(SIMULATED)
        self.assertIsNone(demo.run_refusal([real]))
        self.assertIn('Demo mode is off', demo.run_refusal([simulated]))
        self.assertIn('cannot take data together', demo.run_refusal([real, simulated]))
        demo.set_enabled(True)
        self.assertIsNone(demo.run_refusal([simulated]))
        self.assertIn('boards are real', demo.run_refusal([real]))
        self.assertIn('cannot take data together', demo.run_refusal([real, simulated]))

    def test_what_counts_as_simulated_data(self):
        self.real_hardware()
        self.assertFalse(demo.run_is_simulated([dict(REAL)]))
        self.assertTrue(demo.run_is_simulated([dict(SIMULATED)]))
        with mock.patch.dict(os.environ, {'TEST_FLAG': 'True'}):
            # The developers' switch simulates every board.
            self.assertTrue(demo.run_is_simulated([dict(REAL)]))
        self.assertTrue(demo.record_is_simulated({'simulated': True}))
        self.assertTrue(demo.record_is_simulated({'acquisition_mode': 'mock'}))
        self.assertFalse(demo.record_is_simulated({'acquisition_mode': 'hardware'}))
        self.assertFalse(demo.record_is_simulated(None))


class BeamTests(unittest.TestCase):
    def setUp(self):
        demo_source.set_mean_current(10.0)
        demo_source.note_run_start(1000.0)
        self.addCleanup(demo_source.note_run_start)

    def test_the_beam_is_near_its_mean_and_moves(self):
        values = [demo_source.beam_current(1000.0 + t) for t in range(0, 200, 3)]
        self.assertTrue(all(9.0 < v < 11.0 for v in values), values)
        self.assertGreater(max(values) - min(values), 0.3)

    def test_it_trips_and_comes_back(self):
        self.assertEqual(demo_source.beam_current(1000.0 + demo_source.TRIP_AT_S + 1), 0.0)
        ramp = demo_source.beam_current(
            1000.0 + demo_source.TRIP_AT_S + demo_source.TRIP_LASTS_S + demo_source.TRIP_RAMP_S / 2)
        self.assertTrue(3.0 < ramp < 7.0, ramp)
        back = demo_source.beam_current(
            1000.0 + demo_source.TRIP_AT_S + demo_source.TRIP_LASTS_S + demo_source.TRIP_RAMP_S + 1)
        self.assertGreater(back, 9.0)

    def test_the_start_of_a_run_is_never_a_trip(self):
        self.assertTrue(all(demo_source.beam_current(1000.0 + t) > 9.0 for t in range(0, 200)))

    def test_the_mean_is_the_modules_setting(self):
        demo_source.set_mean_current(50.0)
        self.assertTrue(45.0 < demo_source.beam_current(1010.0) < 55.0)
        demo_source.set_mean_current(-3)
        self.assertEqual(demo_source.beam_current(1010.0), 0.0)


class SpectrumTests(unittest.TestCase):
    def setUp(self):
        demo_source.set_mean_current(10.0)
        demo_source.note_run_start(5000.0)
        self.addCleanup(demo_source.note_run_start)

    def board(self, seconds, bins=32768):
        board = demo_source.SimulatedBoard(bins, seed=7)
        board.start(5000.0)
        board.advance(5000.0 + seconds)
        return board

    @staticmethod
    def spectrum(board, channel):
        # advance() was given the time; do not let spectrum() draw up to now.
        with board._lock:
            return board._counts[channel].copy()

    def test_nothing_before_the_start_and_nothing_without_events(self):
        board = demo_source.SimulatedBoard(32768, seed=1)
        self.assertIsNone(board.spectrum(0))
        self.assertEqual(board.events(0), 0)

    def test_the_spectrum_has_its_lines_on_a_background(self):
        board = self.board(120)
        counts = self.spectrum(board, 0)
        kev = lambda e: int(e / demo_source.FULL_SCALE_KEV * board.bins)   # noqa: E731
        for line in (511.0, 843.8, 1014.4, 1778.9, 1460.8):
            peak = counts[kev(line) - 12:kev(line) + 12].sum()
            beside = counts[kev(line) + 40:kev(line) + 64].sum()
            self.assertGreater(peak, 3 * max(beside, 1), line)
        # A continuum under them, and nothing below the threshold.
        self.assertGreater(counts[kev(100):kev(200)].sum(), 500)
        self.assertEqual(counts[:kev(demo_source.THRESHOLD_KEV)].sum(), 0)
        self.assertEqual(int(counts.sum()), board._events[0])

    def test_the_scintillator_is_broader_than_the_germanium(self):
        board = self.board(120)
        kev = lambda e: int(e / demo_source.FULL_SCALE_KEV * board.bins)   # noqa: E731
        narrow = slice(kev(1778.9) - 12, kev(1778.9) + 12)
        wide = slice(kev(1778.9) - 300, kev(1778.9) + 300)
        germanium, scintillator = self.spectrum(board, 0), self.spectrum(board, 1)
        self.assertGreater(germanium[narrow].sum() / germanium[wide].sum(), 0.6)
        self.assertLess(scintillator[narrow].sum() / scintillator[wide].sum(), 0.2)

    def test_the_rate_follows_the_beam(self):
        expected = {d['channel']: d for d in demo_source.DETECTORS}[0]
        with_beam = self.board(100)._events[0] / 100.0
        self.assertAlmostEqual(with_beam, expected['beam_rate'] + expected['room_rate'], delta=40)
        demo_source.set_mean_current(0.0)
        without = self.board(100)._events[0] / 100.0
        self.assertAlmostEqual(without, expected['room_rate'], delta=6)
        demo_source.set_mean_current(20.0)
        double = self.board(100)._events[0] / 100.0
        self.assertAlmostEqual(double, 2 * expected['beam_rate'] + expected['room_rate'], delta=80)

    def test_the_rates_shown_are_the_ones_counted_with(self):
        board = self.board(1)
        rate, pileup = board.rates(5001.0)[0]
        self.assertTrue(550 < rate < 700, rate)
        self.assertTrue(0 < pileup < rate / 100)
        tripped = board.rates(5000.0 + demo_source.TRIP_AT_S + 1)[0][0]
        self.assertEqual(tripped, 25.0)

    def test_a_psd_board_has_as_many_bins_as_the_backend(self):
        board = self.board(20, bins=65536)
        self.assertEqual(len(self.spectrum(board, 1)), 65536)

    def test_a_stopped_board_counts_no_more(self):
        board = self.board(10)
        board.stop(5010.0)
        before = board._events[0]
        board.advance(5100.0)
        self.assertEqual(board._events[0], before)


class _Backend:
    """What caendaq.DAQ answers, as far as DemoDaq asks."""

    def __init__(self):
        self.started = self.stopped = False

    def start(self):
        self.started = True
        return True

    def stop(self):
        self.stopped = True

    def energy(self, board, channel):
        return np.full(4, 7, dtype=np.uint32)

    def qlong(self, board, channel):
        return np.full(4, 9, dtype=np.uint32)

    def channel_events(self, board, channel):
        return 1234

    def waveform(self, board, channel):
        return 'the backend waveform'

    def stats(self):
        return [{'board_id': 0, 'channels': [{'channel': 0, 'event_rate': 1.0, 'pileup_rate': 0.5},
                                             {'channel': 1, 'event_rate': 1.0, 'pileup_rate': 0.5}]},
                {'board_id': 1, 'channels': [{'channel': 0, 'event_rate': 2.0, 'pileup_rate': 0.5}]}]


class DemoDaqTests(unittest.TestCase):
    def setUp(self):
        demo_source.set_mean_current(10.0)
        self.backend = _Backend()
        self.model = demo_source.SimulatedBoard(32768, seed=3)
        self.daq = demo_source.DemoDaq(self.backend, {0: (self.model, 'energy')})

    def test_the_modelled_board_shows_the_model_and_the_rest_the_backend(self):
        self.assertTrue(self.daq.start())
        self.assertTrue(self.backend.started)
        time.sleep(0.3)
        spectrum = self.daq.energy(0, 0)
        self.assertEqual(len(spectrum), 32768)
        # Counts keep arriving between two questions.
        self.assertGreater(int(spectrum.sum()), 50)
        self.assertLessEqual(int(spectrum.sum()), self.daq.channel_events(0, 0))
        # A board that is not modelled, and what the model does not replace.
        self.assertEqual(list(self.daq.energy(1, 0)), [7, 7, 7, 7])
        self.assertEqual(list(self.daq.qlong(0, 0)), [9, 9, 9, 9])
        self.assertEqual(self.daq.channel_events(1, 0), 1234)
        self.assertEqual(self.daq.waveform(0, 0), 'the backend waveform')
        self.daq.stop()
        self.assertTrue(self.backend.stopped)
        self.assertEqual(int(self.daq.energy(0, 0).sum()), self.daq.channel_events(0, 0))

    def test_the_rates_of_the_modelled_board_follow_the_beam(self):
        self.daq.start()
        stats = self.daq.stats()
        self.assertGreater(stats[0]['channels'][0]['event_rate'], 500)
        self.assertGreater(stats[0]['channels'][1]['event_rate'], 800)
        self.assertEqual(stats[1]['channels'][0]['event_rate'], 2.0)
        self.daq.stop()

    def test_what_the_backend_does_not_have_the_view_does_not_have(self):
        self.assertFalse(hasattr(self.daq, 'waveform_of'))
        self.assertTrue(hasattr(self.daq, 'waveform'))


class CurrentModuleTests(InAScratchExperiment):
    def test_the_simulated_beam_is_offered_in_demo_mode_only(self):
        self.assertIsNone(registry.get('simulated'))
        self.assertNotIn('simulated', registry.keys())
        self.assertIn('demo mode', registry.why_unavailable('simulated'))
        demo.set_enabled(True)
        info = registry.get('simulated')
        self.assertIsNotNone(info)
        self.assertFalse(info.builtin)
        self.assertIn('simulated', registry.keys())
        self.assertIsNone(registry.why_unavailable('simulated'))

    def test_it_reads_the_beam_the_boards_count_with(self):
        demo.set_enabled(True)
        module = registry.create('simulated', {'beam_current': 40.0})
        module.connect()
        self.addCleanup(demo_source.set_mean_current, 10.0)
        demo_source.note_run_start()
        self.assertAlmostEqual(module.read(), demo_source.beam_current(), delta=2.0)
        self.assertTrue(35.0 < module.read() < 45.0)

    def test_a_plug_in_cannot_take_its_key(self):
        from app.hardware.current import CurrentModule

        class Impostor(CurrentModule):
            key = 'simulated'
            label = 'Not the simulated beam'

            def read(self):
                return 1.0

        self.assertFalse(registry.register(Impostor, 'a test'))
        registry.load_plugins()      # forget the refusal the test caused


class RecordTests(InAScratchExperiment):
    """What a run's files say, built from a run record."""

    def record(self, versions):
        run = RunMetadata(run_number=3)
        run.set_software_versions(versions)
        return run

    def test_metadata_json_always_says_whether_the_run_was_simulated(self):
        app = create_app()
        with app.app_context():
            simulated = build_run_metadata_snapshot(
                self.record({'webdaq': '1', 'acquisition_mode': 'mock', 'simulated': True}))
            measured = build_run_metadata_snapshot(
                self.record({'webdaq': '1', 'acquisition_mode': 'hardware'}))
        self.assertIs(simulated['Simulated'], True)
        self.assertIs(measured['Simulated'], False)

    def test_the_ro_crate_says_it_first(self):
        app = create_app()
        with app.app_context():
            snapshot = build_run_metadata_snapshot(
                self.record({'webdaq': '1', 'acquisition_mode': 'mock', 'simulated': True}))
            crate = ro_crate.build(snapshot)
            measured = ro_crate.build(build_run_metadata_snapshot(
                self.record({'webdaq': '1', 'acquisition_mode': 'hardware'})))
        graph = {entity['@id']: entity for entity in crate['@graph']}
        self.assertTrue(graph['./']['description'].startswith('SIMULATED DATA'))
        self.assertIs(graph['#simulated']['value'], True)
        self.assertEqual(graph['./']['additionalProperty'], [{'@id': '#simulated'}])
        plain = {entity['@id']: entity for entity in measured['@graph']}
        self.assertNotIn('#simulated', plain)
        self.assertNotIn('SIMULATED', plain['./']['description'])


class RouteTests(unittest.TestCase):
    """Through the application, in the suite's own experiment directory. The
    server runs under TEST_FLAG here, which does not change the rules for a
    board that asks to be simulated."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.tokens = {role: generate_token(test_account(role))
                          for role in ('admin', 'operator', 'viewer')}
        cls.client = cls.app.test_client()

    def setUp(self):
        self.mgr = experiment.daq_mgr
        # The suite's own board is put aside: these tests start from an
        # empty list, and give everything back.
        self.saved = {key: self.mgr.daq_state.get(key) for key in ('boards', 'run', 'save')}
        self.mgr.daq_state['boards'] = []
        self.module = current_routes.settings.get('module_type')
        demo._cached = None
        self.assertFalse(demo.enabled())

    def tearDown(self):
        if self.mgr.is_running():
            self.call('POST', '/experiment/stop_run')
        demo.set_enabled(False)
        try:
            os.remove(demo.DEMO_FILE)
        except OSError:
            pass
        demo._cached = None
        for board in list(self.mgr.daq_state['boards']):
            for path in (f"conf/{board['name']}_{board['id']}.json", f"calib/{board['name']}_{board['id']}.cal"):
                if demo.is_simulated(board) and os.path.exists(path):
                    os.remove(path)
        self.mgr.daq_state.update(self.saved)
        self.mgr._update_project()
        if current_routes.settings.get('module_type') != self.module:
            current_routes.switch_module(self.module)
        try:
            os.remove(os.path.join('conf', 'backup.json'))
        except OSError:
            pass

    def call(self, method, path, body=None, role='admin'):
        headers = {'Authorization': f'Bearer {self.tokens[role]}'} if role else {}
        response = self.client.open(path, method=method, json=body, headers=headers)
        answer = response.get_json(silent=True)
        if answer is None and response.data:
            # A histogram is sent as the JSON text itself.
            try:
                answer = json.loads(response.data)
            except ValueError:
                pass
        return response.status_code, answer

    # ── the switch ───────────────────────────────────────────────────────────

    def test_everyone_in_the_experiment_may_ask(self):
        for role in ('admin', 'operator', 'viewer'):
            status, body = self.call('GET', '/experiment/demo', role=role)
            self.assertEqual(status, 200, role)
            self.assertEqual(body, {'enabled': False, 'test_mode': True, 'simulated_boards': 0,
                                    'real_boards': 0, 'problem': None})
        self.assertEqual(self.call('GET', '/experiment/demo', role=None)[0], 401)

    def test_only_an_administrator_of_the_experiment_switches_it(self):
        for role in ('operator', 'viewer'):
            status, _ = self.call('PUT', '/experiment/demo', {'enabled': True}, role=role)
            self.assertEqual(status, 403, role)
        self.assertFalse(demo.enabled())
        status, body = self.call('PUT', '/experiment/demo', {'enabled': True})
        self.assertEqual((status, body['enabled']), (200, True))
        self.assertTrue(demo.enabled())
        status, body = self.call('PUT', '/experiment/demo', {'enabled': False})
        self.assertEqual((status, body['enabled']), (200, False))

    def test_nonsense_is_refused_not_an_error(self):
        for body in ({}, {'enabled': 'yes'}, {'enabled': 1}, {'enabled': None}, {'on': True}):
            status, answer = self.call('PUT', '/experiment/demo', body)
            self.assertEqual(status, 400, body)
            self.assertIn('message', answer)
        response = self.client.put('/experiment/demo', data='[true]', content_type='application/json',
                                   headers={'Authorization': f"Bearer {self.tokens['admin']}"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(demo.enabled())

    def test_the_current_module_follows_the_mode(self):
        current_routes.switch_module('none')
        self.call('PUT', '/experiment/demo', {'enabled': True})
        self.assertEqual(current_routes.settings['module_type'], 'simulated')
        status, body = self.call('GET', '/current/modules')
        self.assertIn('simulated', [m['key'] for m in body['modules']])
        self.call('PUT', '/experiment/demo', {'enabled': False})
        self.assertEqual(current_routes.settings['module_type'], 'none')
        status, body = self.call('GET', '/current/modules')
        self.assertNotIn('simulated', [m['key'] for m in body['modules']])
        status, body = self.call('POST', '/current/module_type', {'module_type': 'simulated'})
        self.assertEqual(status, 400)
        self.assertIn('demo mode', body['error'])

    def test_a_module_the_laboratory_chose_is_left_alone(self):
        current_routes.switch_module('graphite')
        self.call('PUT', '/experiment/demo', {'enabled': True})
        self.assertEqual(current_routes.settings['module_type'], 'graphite')
        self.call('PUT', '/experiment/demo', {'enabled': False})
        self.assertEqual(current_routes.settings['module_type'], 'graphite')

    # ── boards ───────────────────────────────────────────────────────────────

    def test_a_simulated_board_is_refused_outside_demo_mode(self):
        status, body = self.call('POST', '/experiment/add_board', {'id': 5, 'simulated': True})
        self.assertEqual(status, 409)
        self.assertIn('demo mode', body['message'])
        self.assertEqual(self.mgr.daq_state['boards'], [])

    def test_a_simulated_board_is_added_like_a_board_and_marked(self):
        self.call('PUT', '/experiment/demo', {'enabled': True})
        status, boards = self.call('POST', '/experiment/add_board', {'id': 5, 'simulated': True})
        self.assertEqual(status, 200, boards)
        self.assertEqual(len(boards), 1)
        board = boards[0]
        self.assertIs(board['simulated'], True)
        self.assertEqual(board['link_type'], 'Simulated')
        self.assertEqual((board['name'], board['dpp'], board['chan']), ('V1730', 'DPP-PHA', 16))
        self.assertTrue(os.path.exists('conf/V1730_5.json'))
        status, connectivity = self.call('GET', '/digitizer/connectivity')
        self.assertTrue(connectivity['5']['connected'])
        status, body = self.call('GET', '/experiment/demo')
        self.assertEqual((body['simulated_boards'], body['real_boards'], body['problem']), (1, 0, None))

    def test_a_board_without_the_mark_is_not_added_next_to_it(self):
        self.call('PUT', '/experiment/demo', {'enabled': True})
        self.call('POST', '/experiment/add_board', {'id': 5, 'simulated': True})
        status, body = self.call('POST', '/experiment/add_board', dict(REAL))
        self.assertEqual(status, 409)
        self.assertIn('simulated board', body['message'])
        self.assertEqual(len(self.mgr.daq_state['boards']), 1)

    def test_switching_off_keeps_the_board_and_stops_its_runs(self):
        self.call('PUT', '/experiment/demo', {'enabled': True})
        self.call('POST', '/experiment/add_board', {'id': 5, 'simulated': True})
        status, body = self.call('PUT', '/experiment/demo', {'enabled': False})
        self.assertEqual(body['simulated_boards'], 1)
        self.assertIn('Demo mode is off', body['problem'])
        status, body = self.call('POST', '/experiment/start_run')
        self.assertEqual(status, 409)
        self.assertIn('Demo mode is off', body['message'])
        self.assertFalse(self.mgr.is_running())
        self.assertTrue(os.path.exists('conf/V1730_5.json'))

    # ── a run ────────────────────────────────────────────────────────────────

    def test_a_demo_run_shows_the_model_and_is_marked_for_good(self):
        self.call('PUT', '/experiment/demo', {'enabled': True})
        self.call('POST', '/experiment/add_board', {'id': 5, 'simulated': True})
        self.mgr.daq_state['run'] = 7301
        self.assertEqual(self.call('POST', '/experiment/set_save_data', {'value': True})[0], 200)
        status, body = self.call('POST', '/experiment/start_run')
        self.assertEqual(status, 200, body)
        try:
            # Not switched under a run.
            self.assertEqual(self.call('PUT', '/experiment/demo', {'enabled': False})[0], 409)
            time.sleep(2.5)
            status, histogram = self.call('GET', '/histograms/5/0/energy?raw=1')
            self.assertEqual(status, 200)
            counts = np.array(histogram['fArray'][1:-1])
            self.assertEqual(len(counts), 32768)
            self.assertGreater(counts.sum(), 600)
            # The model's spectrum, not the backend's bump around bin 9500.
            line = int(1014.4 / demo_source.FULL_SCALE_KEV * 32768)
            self.assertGreater(counts[line - 12:line + 12].sum(), 20)
            self.assertLess(counts[9000:10500].sum(), counts.sum() * 0.1)
            status, stats = self.call('GET', '/experiment/stats')
            rates = {c['channel']: c['event_rate'] for c in stats[0]['channels']}
            self.assertTrue(500 < rates[0] < 800, rates)
            self.assertNotIn('energy_warning', stats[0]['channels'][0])
        finally:
            status, body = self.call('POST', '/experiment/stop_run')
        self.assertEqual(status, 200, body)
        self.addCleanup(shutil.rmtree, 'data/run7301', True)

        def listed():
            status, runs = self.call('GET', '/experiment/get_run_metadata')
            return {run['run_number']: run for run in runs}[7301]

        self.assertIs(listed()['simulated'], True)
        status, one = self.call('GET', '/experiment/get_run_metadata/7301')
        self.assertIs(one['simulated'], True)
        self.assertIs(one['software_versions']['simulated'], True)
        with open('data/run7301/metadata.json', encoding='utf-8') as f:
            self.assertIs(json.load(f)['Simulated'], True)
        with open('data/run7301/ro-crate-metadata.json', encoding='utf-8') as f:
            self.assertIn('#simulated', [entity['@id'] for entity in json.load(f)['@graph']])
        # Switching the mode off un-marks nothing.
        self.call('PUT', '/experiment/demo', {'enabled': False})
        self.assertIs(listed()['simulated'], True)
        with self.app.app_context():
            RunMetadata.query.filter_by(run_number=7301).delete()
            db.session.commit()

    # ── backups ──────────────────────────────────────────────────────────────

    def test_automatic_backups_are_on_until_switched_off(self):
        status, body = self.call('GET', '/backups')
        self.assertIs(body['automatic'], True)
        status, body = self.call('PUT', '/backups/settings', {'automatic': False})
        self.assertEqual((status, body), (200, {'automatic': False}))
        self.assertIs(self.call('GET', '/backups')[1]['automatic'], False)
        self.assertFalse(backup.automatic_enabled())
        for nonsense in ({}, {'automatic': 'no'}, {'automatic': 0}):
            self.assertEqual(self.call('PUT', '/backups/settings', nonsense)[0], 400, nonsense)
        self.assertEqual(self.call('PUT', '/backups/settings', {'automatic': True}, role='operator')[0], 403)
        self.assertEqual(self.call('PUT', '/backups/settings', {'automatic': True})[0], 200)
        self.assertTrue(backup.automatic_enabled())


class TemplateTests(InAScratchExperiment):
    def test_a_template_saved_in_demo_mode_carries_no_simulated_beam(self):
        from app.services import site
        home = os.path.join(self._tmp, 'home')
        with mock.patch.dict(os.environ, {'WEBDAQ_HOME': home}):
            os.makedirs('conf')
            with open('conf/current.json', 'w', encoding='utf-8') as f:
                json.dump({'module_type': 'simulated', 'total_accumulated': 12.5,
                           'plugins': {'simulated': {'beam_current': 30}}}, f)
            with open('conf/demo.json', 'w', encoding='utf-8') as f:
                json.dump({'enabled': True}, f)
            self.assertEqual(site.save_template(), ['current.json'])
            with open(os.path.join(site.template_dir(), 'current.json'), encoding='utf-8') as f:
                saved = json.load(f)
            self.assertEqual(saved['module_type'], 'none')
            self.assertEqual(saved['total_accumulated'], 0)
            # Demo mode itself is the experiment's, never the template's.
            self.assertNotIn('demo.json', os.listdir(site.template_dir()))


class AutomaticBackupTests(InAScratchExperiment):
    def test_switched_off_no_archive_is_made_and_by_hand_still_is(self):
        home = os.path.join(self._tmp, 'home')
        with mock.patch.dict(os.environ, {'WEBDAQ_HOME': home}):
            os.makedirs('conf')
            with open('conf/settings.json', 'w', encoding='utf-8') as f:
                json.dump({'run': 1, 'boards': []}, f)
            backup.set_automatic(False)
            self.assertIsNone(backup.automatic()['backup'])
            self.assertEqual(backup.list_backups(), [])
            self.assertTrue(backup.create(kind='manual')['name'].endswith('-manual.zip'))
            backup.set_automatic(True)
            self.assertIsNotNone(backup.automatic()['backup'])

    def test_a_damaged_settings_file_leaves_them_on(self):
        os.makedirs('conf')
        with open('conf/backup.json', 'w', encoding='utf-8') as f:
            f.write('{not json')
        self.assertTrue(backup.automatic_enabled())
        with self.assertRaises(backup.BackupError):
            backup.set_automatic('off')


if __name__ == '__main__':
    unittest.main()
