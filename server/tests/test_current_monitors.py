"""
Several current monitors with labels, one of them the charge source: two
RBD 9103 on two ports, a second TetrAMM, a Graphite value; refused on the same
port or label; the charge source changes places with another monitor
(not during a run); the others log beside current.txt during a saved run.
"""

import os
import time
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

import tests  # noqa: F401,E402  (scratch installation directory and run database)
from tests import test_account  # noqa: E402

from app import create_app                      # noqa: E402
from app.utils.jwt_utils import generate_token  # noqa: E402


class _Setup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
        cls.client = cls.app.test_client()

    def setUp(self):
        from app.readers.current import service as current
        self.current = current
        self.before = {k: current.settings.get(k) for k in
                       ('module_type', 'label', 'main_id', 'rbd9103_port', 'tetramm_ip')}

    def tearDown(self):
        for config in list(self.current.monitors.configs):
            self.current.monitors.remove(config['id'])
        s = self.current.settings
        for key, value in self.before.items():
            if value is None:
                s.pop(key, None)
            else:
                s[key] = value
        if self.current.settings.get('module_type') != self.before['module_type']:
            self.current.switch_module(self.before['module_type'], force=True)
        self.current._save_settings()

    def post(self, url, body):
        return self.client.post(url, headers=self.auth, json=body)

    def listed(self):
        return self.client.get('/current/monitors', headers=self.auth).get_json()

    def rbd(self, label, port):
        return self.post('/current/monitors', {'label': label, 'module_type': 'rbd9103',
                                               'settings': {'rbd9103_port': port}})


class CurrentMonitors(_Setup):
    def test_two_rbds_and_a_tetramm_with_labels(self):
        self.assertEqual(self.rbd('Collimator left', '/dev/ttyUSB1').status_code, 201)
        self.assertEqual(self.rbd('Collimator right', '/dev/ttyUSB2').status_code, 201)
        made = self.post('/current/monitors', {'label': 'Slits', 'module_type': 'tetramm',
                                               'settings': {'tetramm_ip': '10.0.0.7'}})
        self.assertEqual(made.status_code, 201, made.get_json())
        labels = [m['label'] for m in self.listed()['monitors'] if not m['is_charge_source']]
        self.assertEqual(labels, ['Collimator left', 'Collimator right', 'Slits'])
        # Simulated in test mode: each reads something of its own.
        for _ in range(30):
            self.current.monitors.poll()
            views = [m for m in self.listed()['monitors'] if not m['is_charge_source']]
            if all(m['reading'] is not None for m in views):
                break
            time.sleep(0.05)
        self.assertTrue(all(m['reading'] is not None for m in views), views)
        self.assertIsInstance(views[2]['reading'], dict)       # TetrAMM: channels

    def test_the_same_port_or_label_twice_is_refused(self):
        self.assertEqual(self.rbd('Collimator left', '/dev/ttyUSB1').status_code, 201)
        self.assertEqual(self.rbd('Other', '/dev/ttyUSB1').status_code, 409)
        self.assertEqual(self.rbd('collimator  LEFT', '/dev/ttyUSB3').status_code, 409)
        self.assertEqual(self.rbd('', '/dev/ttyUSB3').status_code, 400)
        self.assertEqual(self.post('/current/monitors', {'label': 'x', 'module_type': 'none'}).status_code, 400)
        self.assertEqual(self.post('/current/monitors', {'label': 'x', 'module_type': 'rbd9103',
                                                         'settings': {}}).status_code, 400)

    def test_the_charge_source_changes_places_not_during_a_run(self):
        self.current.settings['label'] = 'Target'
        self.rbd('Collimator left', '/dev/ttyUSB1')
        other = [m for m in self.listed()['monitors'] if m['label'] == 'Collimator left'][0]
        old_type = self.current.settings['module_type']
        with mock.patch.object(self.current.daq_mgr, 'is_running', return_value=True):
            self.assertEqual(self.post('/current/charge_source', {'id': other['id']}).status_code, 409)
        answer = self.post('/current/charge_source', {'id': other['id']})
        self.assertEqual(answer.status_code, 200, answer.get_json())
        listed = self.listed()
        source = listed['monitors'][0]
        self.assertEqual((source['label'], source['module_type'], source['is_charge_source']),
                         ('Collimator left', 'rbd9103', True))
        self.assertEqual(self.current.settings['rbd9103_port'], '/dev/ttyUSB1')
        others = listed['monitors'][1:]
        self.assertEqual([(m['label'], m['module_type']) for m in others], [('Target', old_type)])
        # The charge source cannot be removed; another one can.
        self.assertEqual(self.client.delete(f"/current/monitors/{source['id']}", headers=self.auth).status_code, 409)
        self.assertEqual(self.client.delete(f"/current/monitors/{others[0]['id']}", headers=self.auth).status_code, 200)

    def test_rename_and_the_run_log(self):
        self.rbd('Collimator left', '/dev/ttyUSB1')
        mid = self.current.monitors.configs[0]['id']
        renamed = self.client.put(f'/current/monitors/{mid}', headers=self.auth, json={'label': 'Slit A'})
        self.assertEqual(renamed.get_json()['monitor']['label'], 'Slit A')
        folder = os.path.join('data', 'run_monitors_test')
        self.current.monitors.start_run(folder)
        for _ in range(30):
            self.current.monitors.poll()
            time.sleep(0.02)
        self.current.monitors.stop_run()
        with open(os.path.join(folder, 'current_slit_a.txt')) as f:
            lines = f.read().splitlines()
        self.assertTrue(lines[0].startswith('### Start time'))
        self.assertEqual(lines[2], '# Time(s)\tCh0(uA)')
        self.assertGreater(len(lines), 4)

    def _poll_until_read(self):
        for _ in range(40):
            self.current.monitors.poll()
            if all(r.at is not None for r in self.current.monitors._runtimes.values()):
                return
            time.sleep(0.05)

    def test_a_monitor_is_an_alert_source(self):
        from app.services import alarm_rules, alarm_sources
        self.rbd('Collimator left', '/dev/ttyUSB1')
        made = self.post('/current/monitors', {'label': 'Slits', 'module_type': 'tetramm',
                                               'settings': {'tetramm_ip': '10.0.0.7'}})
        slits = made.get_json()['monitor']['id']
        left = self.current.monitors.configs[0]['id']
        self._poll_until_read()
        # Checked: a monitor is named; a channel is a small whole number or none.
        with self.assertRaises(alarm_rules.RuleError):
            alarm_rules.clean_params({'source': 'current_monitor'})
        with self.assertRaises(alarm_rules.RuleError):
            alarm_rules.clean_params({'source': 'current_monitor', 'monitor': slits, 'channel': 1.5})
        p = alarm_rules.clean_params({'source': 'current_monitor', 'monitor': slits, 'channel': 2,
                                      'condition': 'above', 'threshold': 1})
        self.assertEqual((p['monitor'], p['channel']), (slits, 2))
        self.assertEqual(alarm_rules.source_label(p), 'Slits channel 2')
        self.assertEqual(alarm_rules.unit_of(p), 'µA')
        # Read live: one channel, or the sum of them; one value for an RBD.
        one = alarm_sources.read(p, time.time(), None)
        total = alarm_sources.read({**p, 'channel': None}, time.time(), None)
        self.assertIsNotNone(one.value)
        self.assertGreaterEqual(total.value, one.value)
        rbd = alarm_sources.read({'source': 'current_monitor', 'monitor': left, 'channel': None}, time.time(), None)
        self.assertIsNotNone(rbd.value)
        # A monitor that has not answered lately is "do not know".
        self.current.monitors._runtimes[left].at = time.time() - 60
        self.assertIsNone(alarm_sources.read({'source': 'current_monitor', 'monitor': left,
                                              'channel': None}, time.time(), None))
        self.assertIsNone(alarm_sources.read({'source': 'current_monitor', 'monitor': 'nope',
                                              'channel': None}, time.time(), None))
        # Other sources keep no monitor.
        self.assertEqual(alarm_rules.clean_params({'source': 'beam_current', 'monitor': 'x'})['monitor'], '')

    def test_stats_follow_the_monitors(self):
        from app.routes.stats import stats_manager
        paths = lambda: {p['path'] if isinstance(p, dict) else p for p in stats_manager.get_paths()}
        self.rbd('Collimator left', '/dev/ttyUSB1')
        mid = self.current.monitors.configs[0]['id']
        on = self.client.put(f'/current/monitors/{mid}', headers=self.auth, json={'stats': True})
        self.assertTrue(on.get_json()['monitor']['stats'])
        self.assertIn('current.collimator_left', paths())
        # Renamed: the path follows; removed: it goes.
        self.client.put(f'/current/monitors/{mid}', headers=self.auth, json={'label': 'Slit A'})
        self.assertIn('current.slit_a', paths())
        self.assertNotIn('current.collimator_left', paths())
        self.client.delete(f'/current/monitors/{mid}', headers=self.auth)
        self.assertNotIn('current.slit_a', paths())

    def test_the_run_page_lists_the_monitor_logs(self):
        from app.runs import files as run_data
        self.rbd('Collimator left', '/dev/ttyUSB1')
        folder = run_data.run_dir(77)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, 'current.txt'), 'w') as f:
            f.write('### Start time: 2026-12-07 10:00:00.000000 ###\n# Time(s)\tCh0(uA)\n0\t1.0\n1\t1.0\n')
        self.current.monitors.start_run(folder)
        for _ in range(20):
            self.current.monitors.poll()
            time.sleep(0.02)
        self.current.monitors.stop_run()
        plain = run_data.read_current(77)
        self.assertNotIn('monitors', plain)
        page = self.client.get('/data/runs/77/current', headers=self.auth).get_json()
        self.assertTrue(page['available'])
        self.assertEqual([m['label'] for m in page['monitors']], ['Collimator left'])
        self.assertEqual(page['monitors'][0]['columns'], ['Time(s)', 'Ch0(uA)'])
        self.assertGreater(page['monitors'][0]['n_samples'], 0)


if __name__ == '__main__':
    unittest.main()


class ReviewFindings(_Setup):
    """What the code review found, kept found."""

    def test_a_monitor_stopped_while_connecting_is_closed(self):
        from app.readers.current import monitors as module
        opened, closed = [], []
        gate = __import__('threading').Event()

        class Slow:
            is_acquiring = False

            def initialize(self):
                opened.append(self)
                gate.wait(2)

            def disconnect(self):
                closed.append(self)

            def is_connected(self):
                return True

            def get_data(self):
                return 1.0

        with mock.patch.object(module, '_build', return_value=Slow()):
            config = {'id': 'mx', 'label': 'Slow', 'module_type': 'rbd9103', 'settings': {}, 'enabled': True}
            self.current.monitors._start(config)
            time.sleep(0.05)
            gate.set()
            self.current.monitors.stop('mx')
        self.assertEqual(len(opened), 1)
        self.assertEqual(closed, opened, 'the connection made after the stop is closed')

    def test_an_rbd_monitor_never_pushes_to_the_charge_series(self):
        from app.readers.current import monitors as module
        ctrl = module._build('rbd9103', {'rbd9103_port': '/dev/ttyUSB9'}, simulated=False, index=0)
        sent = []
        ctrl._carbon.send = lambda host, port, metrics, ts: sent.append(host)
        ctrl._push([1.0], time.time())
        self.assertEqual(sent, [''], 'an empty host: the pusher drops it')

    def test_a_failed_swap_puts_everything_back(self):
        self.assertEqual(self.rbd('Collimator left', '/dev/ttyUSB1').status_code, 201)
        monitor_id = next(m['id'] for m in self.listed()['monitors'] if m['label'] == 'Collimator left')
        source_before = self.listed()['charge_source']
        module_before = self.current.settings.get('module_type')
        real = self.current.switch_module

        def failing(module, force=False):
            if module == 'rbd9103':
                return {'error': 'no answer on /dev/ttyUSB1'}, 500
            return real(module, force=force)

        with mock.patch.object(self.current, 'switch_module', side_effect=failing):
            response = self.post('/current/charge_source', {'id': monitor_id})
        self.assertEqual(response.status_code, 500)
        self.assertIn('could not be used for the charge', response.get_json()['message'])
        listed = self.listed()
        self.assertEqual(listed['charge_source'], source_before)
        self.assertEqual(self.current.settings.get('module_type'), module_before)
        self.assertIn(monitor_id, [m['id'] for m in listed['monitors'] if not m['is_charge_source']])

    def test_no_swap_while_a_run_starts(self):
        self.assertEqual(self.rbd('Collimator left', '/dev/ttyUSB1').status_code, 201)
        monitor_id = next(m['id'] for m in self.listed()['monitors'] if m['label'] == 'Collimator left')
        busy = mock.Mock(acquire=mock.Mock(return_value=False))
        with mock.patch.object(self.current.daq_mgr, 'run_lock', busy):
            response = self.post('/current/charge_source', {'id': monitor_id})
        self.assertEqual(response.status_code, 409)
        self.assertIn('starting or stopping', response.get_json()['message'])

    def test_a_monitor_added_during_a_run_logs_with_a_header(self):
        import tempfile
        folder = tempfile.mkdtemp()
        monitors = self.current.monitors
        monitors.start_run(folder)
        try:
            self.assertEqual(self.rbd('Late', '/dev/ttyUSB4').status_code, 201)
            for _ in range(40):
                monitors.poll()
                path = os.path.join(folder, 'current_late.txt')
                if os.path.exists(path) and len(open(path).read().splitlines()) > 3:
                    break
                time.sleep(0.05)
        finally:
            monitors.stop_run()
        lines = open(os.path.join(folder, 'current_late.txt')).read().splitlines()
        self.assertTrue(lines[0].startswith('### Start time:'), lines[:3])
        self.assertEqual(lines[2], '# Time(s)\tCh0(uA)')

    def test_a_relabel_during_a_run_keeps_one_file(self):
        import tempfile
        folder = tempfile.mkdtemp()
        monitors = self.current.monitors
        self.assertEqual(self.rbd('Left', '/dev/ttyUSB5').status_code, 201)
        monitor_id = next(m['id'] for m in self.listed()['monitors'] if m['label'] == 'Left')
        monitors.start_run(folder)
        try:
            self.client.put(f'/current/monitors/{monitor_id}', headers=self.auth, json={'label': 'Left jaw'})
            for _ in range(20):
                monitors.poll()
                time.sleep(0.02)
        finally:
            monitors.stop_run()
        self.assertEqual(sorted(n for n in os.listdir(folder) if n.endswith('.txt')), ['current_left.txt'])

    def test_a_rule_on_a_monitor_keeps_working_once_it_gives_the_charge(self):
        self.assertEqual(self.rbd('Collimator left', '/dev/ttyUSB1').status_code, 201)
        monitor_id = next(m['id'] for m in self.listed()['monitors'] if m['label'] == 'Collimator left')
        response = self.post('/current/charge_source', {'id': monitor_id})
        self.assertEqual(response.status_code, 200, response.get_json())
        value = None
        for _ in range(40):
            value = self.current.monitors.latest(monitor_id)
            if value is not None:
                break
            time.sleep(0.05)
        self.assertIsNotNone(value, 'the charge source answers for its old monitor id')

    def test_ports_in_use(self):
        from app.readers.current.monitors import ports_in_use
        self.assertEqual(self.rbd('Collimator left', '/dev/ttyUSB7').status_code, 201)
        self.assertIn('/dev/ttyUSB7', ports_in_use())


class BrowserFindings(_Setup):
    """What the browser testers found, kept found."""

    def _id(self, label):
        return next(m['id'] for m in self.listed()['monitors'] if m['label'] == label)

    def test_no_rename_during_a_run(self):
        self.assertEqual(self.rbd('Left', '/dev/ttyUSB1').status_code, 201)
        with mock.patch.object(self.current.daq_mgr, 'is_running', return_value=True):
            response = self.client.put(f"/current/monitors/{self._id('Left')}", headers=self.auth,
                                       json={'label': 'Left jaw'})
            self.assertEqual(response.status_code, 409)
            self.assertIn('once the run has stopped', response.get_json()['message'])
            # The stats switch is not a rename.
            same = self.client.put(f"/current/monitors/{self._id('Left')}", headers=self.auth,
                                   json={'label': 'Left', 'stats': False})
            self.assertEqual(same.status_code, 200, same.get_json())

    def test_a_watched_monitor_is_removed_only_when_asked_again(self):
        self.assertEqual(self.rbd('Left', '/dev/ttyUSB1').status_code, 201)
        monitor_id = self._id('Left')
        rules = [{'id': 'r1', 'name': 'Left too high', 'params': {'source': 'current_monitor', 'monitor': monitor_id}}]
        manager = mock.Mock(rules=rules)
        with mock.patch('app.services.alerting.get_alert_manager', return_value=manager):
            refused = self.client.delete(f'/current/monitors/{monitor_id}', headers=self.auth)
            self.assertEqual(refused.status_code, 409)
            self.assertEqual(refused.get_json()['code'], 'used_by_rules')
            self.assertIn('"Left too high"', refused.get_json()['message'])
            forced = self.client.delete(f'/current/monitors/{monitor_id}?force=1', headers=self.auth)
            self.assertEqual(forced.status_code, 200)

    def test_tetramm_stats_columns_in_channel_order(self):
        from app.readers.current import monitors as module
        added = []
        stats = mock.Mock(add_path=lambda path, **kw: added.append(path), remove_path=lambda path: None)
        from app.readers import sink
        with mock.patch.object(sink, 'stats', return_value=stats):
            sink.sync_stats([], module.Monitors.stats_paths(
                {'label': 'Slits', 'module_type': 'tetramm', 'stats': True}))
        self.assertEqual(added, [f'current.slits.ch{i}' for i in range(4)])

    def test_the_run_names_its_charge_source(self):
        import tempfile
        from app.runs import files as run_data
        folder = tempfile.mkdtemp()
        self.current.monitors.start_run(folder)
        self.current.monitors.stop_run()
        with open(os.path.join(folder, 'current_source.json')) as f:
            import json
            self.assertEqual(json.load(f)['label'], self.current._main_label())
        with open(os.path.join(folder, 'current.txt'), 'w') as f:
            f.write('### Start time: 2026-12-07 10:00:00.000000 ###\n# Time(s)\tCurrent(uA)\n0\t1\n1\t1\n')
        with mock.patch.object(run_data, 'run_dir', return_value=folder):
            self.assertEqual(run_data.read_current(1)['label'], self.current._main_label())

    def test_a_refusal_starts_with_a_capital(self):
        from app.readers.current import monitors as module
        with mock.patch.object(module.registry, 'get', return_value=None), \
                mock.patch.object(module.registry, 'why_unavailable',
                                  return_value='it is only offered in demo mode (Settings, Demo mode).'):
            with self.assertRaises(module.MonitorError) as caught:
                self.current.monitors.check('X', 'demo_thing', {}, [])
        self.assertTrue(str(caught.exception).startswith('It is only offered'))


class SecondReview(_Setup):
    """What the second code review found, kept found."""

    def test_a_connection_finished_after_a_timed_out_stop_is_closed(self):
        from app.readers.current import monitors as module
        state = {'open': False}
        gate = __import__('threading').Event()

        class Slow:
            is_acquiring = False

            def initialize(self):
                gate.wait(2)
                state['open'] = True            # the port opens only now

            def disconnect(self):
                state['open'] = False

            def is_connected(self):
                return state['open']

            def get_data(self):
                return 1.0

        with mock.patch.object(module, '_build', return_value=Slow()), \
                mock.patch.object(module.Monitors, 'STOP_WAIT_S', 0.05):
            config = {'id': 'mz', 'label': 'Slow two', 'module_type': 'rbd9103', 'settings': {}, 'enabled': True}
            self.current.monitors._start(config)
            time.sleep(0.05)
            runtime = self.current.monitors._runtimes['mz']
            self.current.monitors.stop('mz')     # gives up waiting: close() before the port is open
            gate.set()
            runtime.thread.join(2)
        self.assertFalse(state['open'], 'the connection made after the stop is closed')

    def test_channels_that_are_not_numbers_cost_no_other_monitor(self):
        from app.readers.current import monitors as module
        sent = []

        class Named:
            is_acquiring = False

            def initialize(self):
                pass

            def disconnect(self):
                pass

            def is_connected(self):
                return True

            def get_data(self):
                return {'left': 1.0, 'right': 2.0}

        class Broken(Named):
            def get_data(self):
                raise RuntimeError('odd answer')

        mon = self.current.monitors
        with mock.patch.object(mon, '_runtimes', {}):
            for key, ctrl in (('ma', Named()), ('mb', Broken())):
                runtime = module._Runtime({'id': key, 'label': f'Mon {key}', 'module_type': 'rbd9103'})
                runtime.controller = ctrl
                mon._runtimes[key] = runtime
            with mock.patch.object(mon._carbon, 'send', side_effect=lambda h, p, points, t: sent.extend(points)), \
                    mock.patch.object(mon, '_simulated', return_value=False):
                mon.poll()
            self.assertEqual(sorted(p[0] for p in sent), ['current.mon_ma.left', 'current.mon_ma.right'])
            self.assertIn('odd answer', mon._runtimes['mb'].error)
        self.assertEqual(module.channel_keys({'10': 1, '2': 1, 'b': 1, 'a': 1}), ['2', '10', 'a', 'b'])

    def test_a_reading_from_a_dead_acquisition_is_not_live(self):
        from app.readers.current import monitors as module

        class Frozen:
            is_acquiring = True
            last_sample_time = time.time() - 120.0

            def is_connected(self):
                return True

            def get_data(self):
                return 3.0

        mon = self.current.monitors
        runtime = module._Runtime({'id': 'mf', 'label': 'Frozen', 'module_type': 'rbd9103'})
        runtime.controller = Frozen()
        with mock.patch.object(mon, '_runtimes', {'mf': runtime}):
            mon._read_one(runtime)
            self.assertTrue(runtime.connected)
            self.assertIsNone(mon.latest('mf'), 'two minutes old is not a reading now')
            runtime.controller.last_sample_time = time.time()
            mon._read_one(runtime)
            self.assertEqual(mon.latest('mf')[0], 3.0)
            self.assertIsNone(runtime.error)

    def test_a_port_a_slow_control_device_uses_is_refused(self):
        from app.readers.current import monitors as module
        with mock.patch('app.readers.slow_control.service.ports_in_use', return_value={'/dev/ttyUSB5': 'Scroll pump'}):
            response = self.client.post('/current/monitors', headers=self.auth, json={
                'label': 'Collimator', 'module_type': 'rbd9103', 'settings': {'rbd9103_port': '/dev/ttyUSB5'}})
        self.assertEqual(response.status_code, 409, response.get_json())
        self.assertIn('Scroll pump', response.get_json()['message'])
        self.assertIsNone(module.slow_control_port_owner('/dev/ttyUSB6'))

    def test_the_settings_file_is_only_written_whole(self):
        import inspect
        source = inspect.getsource(self.current)
        # Every write, the first default file included, goes through the
        # atomic writer that also keeps the last good copy (utils/conf_files).
        self.assertEqual(source.count('open("conf/current.json", "w")'), 0)
        self.assertIn('_conf_files.save_json("conf/current.json"', source)


class BrowserRoundFive(_Setup):
    """What the fifth browser round found, kept found."""

    def test_ids_are_never_given_twice(self):
        mon = self.current.monitors
        ids = {mon._new_id([]) for _ in range(200)}
        self.assertEqual(len(ids), 200)

    def test_a_monitor_counts_from_its_first_reading(self):
        import tempfile
        from app.runs import files as run_data
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(folder, ignore_errors=True))
        path = os.path.join(folder, 'current_slit.txt')
        with open(path, 'w') as f:
            f.write('### Start time: 2026-12-07 10:00:00.000000 ###\n# Slit\n# Time(s)\tCh0(uA)\n')
            for t in range(60, 121):
                f.write(f'{t:.8e}\t1.000e+00\t\n')
        with mock.patch.object(run_data, 'run_window', return_value=(0.0, 120.0)):
            log = run_data._read_current_file(path, 7, 2000)
        charge = log['integration']['channels'][0]['charge_uC']
        self.assertAlmostEqual(charge, 60.0, places=3)      # 60 s at 1 µA, not 120

    def test_the_rules_on_a_monitor_can_be_asked(self):
        with mock.patch('app.readers.current.routes._rules_watching', return_value=['Slit high']):
            answer = self.client.get('/current/monitors/m9/rules', headers=self.auth)
        self.assertEqual(answer.get_json(), {'rules': ['Slit high']})
