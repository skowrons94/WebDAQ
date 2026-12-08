"""
What the API abuse test (round 7) sent, kept refused: every bad request is a
4xx with a JSON message, and a refused request changes nothing.

* a stats path that is not a metric name (true, a list, 1 MB) is refused,
  one already stored is dropped on load, and a path can be removed by index;
* a coincidence configuration without its gates or Save choice is refused,
  not filled with defaults that wipe the gates;
* only an administrator stops the alert watcher;
* ELOG and Grafana settings are checked whole before any is kept;
* the current module's settings are checked before any reaches the device;
* run, board and entry numbers above 2^31-1 are 404 or 400, not a database
  overflow; a JSON body that is not an object is 400 everywhere;
* parallel saves of the page preferences all succeed;
* a refused webhook save keeps its address out of the audit trail; the
  Telegram token is masked whole;
* a second change at the same moment says what is being changed.
"""

import json
import os
import threading
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class ApiInputs(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        # What these tests may change and other test modules share: the DAQ
        # manager's next-run settings and the saved page preferences.
        from app.runs.routes import daq_mgr
        from app.routes import ui
        self.daq = daq_mgr
        self._daq_state = (daq_mgr.get_run_number(), daq_mgr.get_save_data(),
                           daq_mgr.get_limit_data_size(), daq_mgr.get_data_size_limit())
        self._cache_file = ui._cache_path('wave-config')
        self._cache_text = open(self._cache_file).read() if os.path.exists(self._cache_file) else None
        self.make('ana', 'admin')
        self.make('olek', 'operator')
        self.make('vera', 'viewer')
        self.ana, self.olek, self.vera = self.login('ana'), self.login('olek'), self.login('vera')

    def tearDown(self):
        run, save, limit, size = self._daq_state
        self.daq.set_run_number(run)
        self.daq.set_save_data(save)
        self.daq.set_limit_data_size(limit)
        self.daq.set_data_size_limit(size)
        if self._cache_text is None:
            if os.path.exists(self._cache_file):
                os.unlink(self._cache_file)
        else:
            with open(self._cache_file, 'w') as f:
                f.write(self._cache_text)
        super().tearDown()

    def send(self, method, path, body=None, who=None, raw=None):
        headers = dict(who or self.ana)
        if raw is not None:
            headers['Content-Type'] = 'application/json'
            return self.client.open(path, method=method, data=raw, headers=headers)
        return self.client.open(path, method=method, json=body, headers=headers)

    def refused(self, response, status=400):
        self.assertEqual(response.status_code, status, response.get_data(as_text=True)[:300])
        self.assertTrue(response.is_json, response.get_data(as_text=True)[:200])
        said = response.get_json()
        self.assertTrue(said.get('message') or said.get('error'), said)

    # ── stats paths ─────────────────────────────────────────────────────────
    def test_a_stats_path_is_a_metric_name(self):
        from app.routes.stats import stats_manager
        before = [p['path'] for p in stats_manager.get_paths()]
        for bad in (True, [1, 2], 1e308, -1, {'$gt': ''}, '', 'a\nb', 'x' * 400):
            self.refused(self.send('POST', '/stats/paths', {'path': bad}, self.olek))
        self.refused(self.send('POST', '/stats/paths', {'path': 'lab.vacuum', 'alias': ['x']}))
        self.assertEqual([p['path'] for p in stats_manager.get_paths()], before)
        made = self.send('POST', '/stats/paths', {'path': 'lab.vacuum', 'alias': 'Vacuum', 'unit': 'mbar'})
        self.assertEqual(made.status_code, 201, made.get_json())
        index = [p['path'] for p in stats_manager.get_paths()].index('lab.vacuum')
        gone = self.send('DELETE', '/stats/paths', {'index': index})
        self.assertEqual(gone.status_code, 200, gone.get_json())
        self.assertNotIn('lab.vacuum', [p['path'] for p in stats_manager.get_paths()])
        self.refused(self.send('DELETE', '/stats/paths', {'index': 'x'}))
        # Graphite functions and tagged series stay allowed.
        for good in ('scale(lab.current, 1e6)', 'movingAverage(lab.vacuum, 10)', 'lab.temp;room=hall'):
            made = self.send('POST', '/stats/paths', {'path': good, 'alias': good[:20]})
            self.assertEqual(made.status_code, 201, (good, made.get_json()))
            self.send('DELETE', '/stats/paths', {'path': good})

    def test_a_bad_stored_path_is_dropped_on_load(self):
        from app.routes.stats import stats_manager
        path = stats_manager.config_path
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        config = json.loads(json.dumps(stats_manager.stats_config))
        saved = json.loads(json.dumps(config))
        try:
            config['paths'] = [{'path': True}, {'path': 'lab.ok', 'alias': 'OK', 'unit': '', 'enabled': True},
                               'junk', {'path': 'x' * 400}]
            with open(path, 'w') as f:
                json.dump(config, f)
            stats_manager.stats_config = stats_manager._load_config()
            self.assertEqual([p['path'] for p in stats_manager.get_paths()], ['lab.ok'])
        finally:
            with open(path, 'w') as f:
                json.dump(saved, f)
            stats_manager.stats_config = stats_manager._load_config()

    # ── coincidences ───────────────────────────────────────────────────────
    def test_a_partial_coincidence_configuration_is_refused(self):
        before = self.send('GET', '/coincidences/config').get_json()
        for body in ({'latency_ms': 1500}, {'value': 'abc'},
                     {**{k: v for k, v in before.items() if k != 'gates'}},
                     {**before, 'raw_data': 'yes'}, {**before, 'gates': 'none'},
                     {**before, 'surprise': 1}):
            self.refused(self.send('PUT', '/coincidences/config', body, self.olek))
        after = self.send('GET', '/coincidences/config').get_json()
        self.assertEqual(after, before)
        # The whole configuration, as GET gives it, is still taken.
        again = self.send('PUT', '/coincidences/config', before)
        self.assertEqual(again.status_code, 200, again.get_json())

    # ── alert watcher ──────────────────────────────────────────────────────
    def test_only_an_administrator_stops_the_alert_watcher(self):
        from app.routes import notifications
        with mock.patch.object(notifications.alerts, 'stop') as stop, \
                mock.patch.object(notifications.alerts, 'start'):
            self.refused(self.send('POST', '/notifications/watcher', {'action': 'stop'}, self.olek), 403)
            stop.assert_not_called()
            self.assertEqual(self.send('POST', '/notifications/watcher', {'action': 'start'}, self.olek).status_code, 200)
            done = self.send('POST', '/notifications/watcher', {'action': 'stop'})
            self.assertEqual(done.status_code, 200)
            self.assertEqual(done.get_json()['message'], 'Alert watcher stopped')

    # ── settings checked whole ──────────────────────────────────────────────
    def test_elog_and_grafana_settings_change_nothing_when_refused(self):
        from app.routes.elog import elog_client
        from app.routes.grafana import grafana_client
        elog_url, grafana_url = elog_client.url, grafana_client.url
        self.refused(self.send('POST', '/elog/settings',
                               {'url': 'https://after.example', 'default_attributes': 'abc'}))
        self.refused(self.send('POST', '/elog/settings', {'url': 'https://after.example', 'enabled': 'yes'}))
        self.refused(self.send('POST', '/grafana/settings', {'url': 'https://after.example', 'api_key': True}))
        self.assertEqual((elog_client.url, grafana_client.url), (elog_url, grafana_url))

    def test_current_module_settings_change_nothing_when_refused(self):
        from app.readers.current import service as current
        before = json.loads(json.dumps(current.settings))
        module = current.settings.get('module_type')
        bodies = {
            'tetramm': ({'ip': '10.0.0.9', 'port': 'abc'}, {'charge_channel': None, 'port': 70000},
                        {'ip': {'$gt': ''}}, {'ip': '../../etc/passwd'}, {'ip': 'x' * 300},
                        {'device_settings': 'abc'}),
            'rbd9103': ({'port': '/dev/ttyUSB9', 'baudrate': 'fast'}, {'high_speed': 'yes'},
                        {'port': '/dev/../etc/passwd'}, {'device_settings': 'abc'}),
            'graphite': ({'metric': 'a b'}, {'scale': 0}, {'poll_interval_s': 'x'}),
        }.get(module, ())
        for body in bodies:
            self.refused(self.send('POST', '/current/module_settings', body))
        self.assertEqual(json.loads(json.dumps(current.settings)), before)
        self.refused(self.send('POST', '/current/set_ip_port', {'ip': '10.0.0.1', 'port': 2 ** 70}))

    def test_a_setting_the_module_does_not_have_is_refused(self):
        from app.readers.current import service as current
        from app.readers.current.rbd9103 import RBD9103Controller
        rbd = RBD9103Controller(port='/dev/null')
        rbd.is_acquiring = True
        with mock.patch.object(current, 'controller', rbd), \
                mock.patch.object(rbd, 'is_connected', return_value=True):
            answer = self.send('POST', '/current/set/range', {'value': 'R1'})
        self.assertEqual(answer.status_code, 400, answer.get_json())
        self.assertIn('no setting', answer.get_json()['message'])

    def test_what_decides_the_charge_is_fixed_during_a_run(self):
        from app.readers.current import service as current
        stash = dict(current.settings)
        self.addCleanup(lambda: (current.settings.clear(), current.settings.update(stash)))
        current.settings.update({'module_type': 'tetramm', 'tetramm_charge_channel': 0,
                                 'tetramm_ip': '192.168.0.10', 'tetramm_port': 10001})
        module = 'tetramm'
        changes = {
            'tetramm': ('charge_channel', (int(current.settings.get('tetramm_charge_channel', 0)) + 1) % 4,
                        'tetramm_charge_channel'),
            'rbd9103': ('port', '/dev/ttyUSB7', 'rbd9103_port'),
            'graphite': ('metric', 'other.beam', 'graphite_metric'),
        }.get(module)
        if changes is None:
            self.skipTest(f'no built-in charge module here ({module})')
        field, value, key = changes
        before = current.settings.get(key)
        with mock.patch.object(current.daq_mgr, 'is_running', return_value=True), \
                mock.patch.object(current, 'module_error', None):
            refused = self.send('POST', '/current/module_settings', {field: value})
            same = self.send('POST', '/current/module_settings', {field: before})
        self.assertEqual(refused.status_code, 409, refused.get_json())
        self.assertEqual(refused.get_json().get('code'), 'run_going')
        self.assertEqual(current.settings.get(key), before)
        self.assertNotEqual(same.status_code, 409, same.get_json())

    # ── numbers in addresses ───────────────────────────────────────────────
    def test_huge_numbers_are_not_a_server_error(self):
        huge = 99999999999999999999999
        for method, path in (('GET', f'/data/runs/{huge}'), ('POST', f'/data/runs/{huge}/convert'),
                             ('GET', f'/analysis/runs/{huge}/schema'), ('GET', f'/elog/run_draft/{huge}'),
                             ('GET', f'/data/runs/{2 ** 31}')):
            response = self.send(method, path, {} if method == 'POST' else None)
            self.assertIn(response.status_code, (400, 404, 405), (path, response.status_code))
        for path in (f'/exports/citation?run={2 ** 70}', f'/logbook/run_summary?runs={2 ** 70}'):
            response = self.send('GET', path)
            self.assertIn(response.status_code, (400, 404), (path, response.get_data(as_text=True)[:200]))

    def test_odd_requests_that_answered_500(self):
        self.refused(self.send('POST', '/elog/entries', {'text': 'x', 'attributes': 'abc'}))
        self.refused(self.send('POST', '/histograms/rebin', raw='null'))
        self.assertEqual(self.send('GET', '/psd/7/0').status_code, 404)
        self.assertEqual(self.send('GET', '/psd/0/99999999').status_code, 404)
        settings = self.send('GET', '/digitizer/available_settings?limit=abc')
        self.assertEqual(settings.status_code, 200)
        self.assertIn('DPP-PHA', settings.get_json()['common_registers'])

    def test_a_json_body_is_an_object(self):
        for path in ('/experiment/set_save_data', '/stats/paths', '/notifications/transports/telegram',
                     '/elog/settings', '/current/module_settings', '/histograms/config/histograms'):
            for raw in ('[1, 2]', '"text"', '42', 'true'):
                self.refused(self.send('POST', path, raw=raw))

    def test_nonsense_values_are_refused(self):
        self.refused(self.send('POST', '/histograms/config/histograms', {'boardId': True, 'channel': 0}))
        self.refused(self.send('POST', '/histograms/config/histograms', {'boardId': 1e308, 'channel': 0}))
        self.refused(self.send('POST', '/histograms/config/histograms', {'boardId': '0', 'channel': 'x'}))
        self.refused(self.send('POST', '/stats/graphite_config', {'graphite_prefix': [1, 2]}))
        self.refused(self.send('POST', '/notifications/transports/zulip', {'site': {'$gt': ''}}))
        self.refused(self.send('POST', '/notifications/transports/telegram', {'bot_token': {'$gt': ''}}))
        self.refused(self.send('POST', '/experiment/set_limit_data_size', {'value': 'abc'}))
        self.refused(self.send('POST', '/experiment/set_data_size_limit', {'value': 1e308}))
        self.assertEqual(self.send('POST', '/experiment/set_data_size_limit', {'value': '100'}).status_code, 200)

    def test_settings_routes_with_wrong_types_never_answer_500(self):
        # Each route with its own fields, each sent values no field takes.
        fields = {
            '/stats/paths': ('path', 'alias', 'unit'),
            '/stats/graphite_config': ('graphite_prefix', 'graphite_host', 'graphite_port'),
            '/notifications/transports/telegram': ('enabled', 'bot_token', 'chat_id', 'clear_bot_token'),
            '/notifications/transports/zulip': ('enabled', 'site', 'bot_email', 'api_key', 'stream', 'topic'),
            '/elog/settings': ('enabled', 'url', 'user', 'password', 'default_attributes'),
            '/grafana/settings': ('url', 'api_key', 'clear_api_key'),
            '/current/module_settings': ('ip', 'port', 'charge_channel', 'baudrate', 'high_speed',
                                         'metric', 'scale', 'poll_interval_s'),
            '/current/set_ip_port': ('ip', 'port'),
            '/experiment/set_save_data': ('value',),
            '/experiment/set_run_number': ('value',),
            '/experiment/set_limit_data_size': ('value',),
            '/experiment/set_data_size_limit': ('value',),
            '/elog/entries': ('text', 'attributes', 'reply_to', 'encoding'),
        }
        values = ([1], {'$gt': {'$ne': 1}}, 1e308, 'a\x00b' * 3000)
        for path, names in fields.items():
            for field in names:
                for value in values:
                    response = self.send('POST', path, {field: value})
                    self.assertLess(response.status_code, 500,
                                    (path, field, str(value)[:20], response.get_data(as_text=True)[:200]))

    # ── files written at once ──────────────────────────────────────────────
    def test_parallel_saves_of_the_page_preferences_all_succeed(self):
        results = []

        def save(n):
            with self.app.test_client() as client:
                results.append(client.post('/api/cache', json={'type': 'wave-config', 'data': {'n': n}},
                                           headers=self.ana).status_code)
        threads = [threading.Thread(target=save, args=(n,)) for n in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results, [200] * 20)
        self.assertEqual([n for n in os.listdir('.') if n.endswith('.tmp')], [])

    # ── secrets ─────────────────────────────────────────────────────────────
    def test_a_refused_webhook_save_keeps_its_address_out_of_the_trail(self):
        secret = 'https://hooks.example.org/services/T000/B000/SECRETPART123'
        response = self.send('POST', '/notifications/transports/webhook', {'endpoints': [secret]})
        self.assertGreaterEqual(response.status_code, 400)
        trail = self.send('GET', '/audit', who=self.olek).get_data(as_text=True)
        self.assertNotIn('SECRETPART123', trail)

    def test_the_telegram_token_is_masked_whole(self):
        from app.services.telegram_notifier import TelegramNotifier
        masked = TelegramNotifier._mask_token('123456:SECRETSECRET56789')
        self.assertTrue(masked.endswith('89'))
        self.assertNotIn('123', masked)
        self.assertNotIn('SEC', masked)

    # ── a change at the same moment ────────────────────────────────────────
    def test_a_second_change_says_what_is_being_changed(self):
        from app.boards import settings as state
        state.run_lock().acquire()
        state._changing = 'the run number'
        try:
            response = self.send('POST', '/experiment/set_run_number', {'value': 5})
        finally:
            state._changing = None
            state.run_lock().release()
        self.assertEqual(response.status_code, 409)
        self.assertIn('Another change (the run number)', response.get_json()['message'])
