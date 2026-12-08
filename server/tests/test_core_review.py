"""
What the review of the server core found, kept found:

* a calibration channel or board name that would build a giant table or
  reach outside calib/ is refused;
* a conversion takes the boards from the run's record only, and a job that
  fails while its command is built ends as failed, not "running" for ever;
* a stop that fails on one backend still stops the others and closes the
  coincidence file, and the run is ended with a warning, an alert and a
  logbook entry; a failed start stops what had started;
* the next run's settings cannot change while a start, stop or automatic
  restart holds the run lock;
* /current/start and /stats/run/start leave a running run's charge alone;
* an old stats.csv thread stops when a new run starts;
* a restarted board monitor or alert watcher does not run beside the old one;
* an automatic restart that leaves no run going says so loudly;
* a run's charge survives a busy database, and a crashed run gets its charge
  from its current.txt;
* the automatic-restart setting takes true/false and a sane delay only.
"""

import os
import threading
import time
from datetime import datetime
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment

from app import db
from app.models.run_metadata import RunMetadata

CURRENT = '### Start time: 2026-03-14 08:00:00.000000 ###\n# Time(s)\tCh0(uA)\n0.0\t2.0\n10.0\t2.0\n'


class FoundInTheCoreReview(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')

    def post(self, path, body=None):
        return self.client.post(path, json=body if body is not None else {}, headers=self.ana)

    # 1 ────────────────────────────────────────────────────────────────────
    def test_a_calibration_channel_or_name_out_of_bounds_is_refused(self):
        for path in ('/calib/get/V1730/0/2000000000', '/calib/get/V1730/0/64', '/calib/get/V..1730\\x/0/1'):
            response = self.client.get(path, headers=self.ana)
            self.assertEqual(response.status_code, 400, path)
        self.assertEqual(self.client.get('/calib/get/DT5730SB/0/3', headers=self.ana).status_code, 200)
        self.assertEqual(self.post('/calib/set/V1730/0/99999', {'a': 0, 'b': 1}).status_code, 400)
        self.assertEqual(self.post('/calib/set/V1730/0/abc', {'a': 0, 'b': 1}).status_code, 400)
        self.assertEqual(self.post('/calib/set/V1730/0/2', {'a': 1, 'b': 2}).status_code, 200)
        self.assertFalse(any(len(open(os.path.join('calib', f)).read()) > 10000
                             for f in os.listdir('calib') if f.endswith('.cal')))

    # 2 ────────────────────────────────────────────────────────────────────
    def test_a_conversion_takes_the_boards_of_the_run_record_only(self):
        from app.runs import files as run_data, convert as run_convert
        os.makedirs(os.path.join('data', 'run4'))
        with open(os.path.join('data', 'run4', 'run4.caendat'), 'wb') as f:
            f.write(b'\0' * 64)
        manager = run_convert.get_conversion_manager()
        with mock.patch.object(manager, 'start', return_value=(True, 'started')) as start:
            self.post('/data/runs/4/convert', {'boards': [{'name': '-o', 'id': '/tmp/x.root'}]})
        options = start.call_args.args[1]
        self.assertNotIn({'name': '-o', 'id': '/tmp/x.root'}, options['boards'])
        for bad in ({'name': '-o', 'id': 1}, {'name': 'V1730', 'id': '/tmp/x'}, {'name': 'V1730', 'id': 99}, 'x'):
            with self.assertRaises(ValueError):
                run_convert._board_argument(bad)
        self.assertEqual(run_convert._board_argument({'name': 'V1730', 'id': 0}), ('V1730', '0'))

    def test_a_job_that_fails_while_its_command_is_built_ends_as_failed(self):
        from app.runs import files as run_data, convert as run_convert
        manager = run_convert.get_conversion_manager()
        manager._jobs[5] = {'state': 'running', 'started_at': time.time()}
        with mock.patch.object(manager, '_convert_job', side_effect=KeyError('name')):
            manager._convert(5, '/bin/true', {'boards': 'x'})
        self.assertEqual(manager._jobs[5]['state'], 'failed')

    # 3 ────────────────────────────────────────────────────────────────────
    def _acquisition(self):
        from app.services.caen_acquisition import get_caen_acquisition
        acq = get_caen_acquisition()
        sis, drv = mock.MagicMock(), mock.MagicMock()
        patches = [mock.patch.object(type(acq), '_sis_boards', new_callable=mock.PropertyMock, return_value=[{'id': 's'}]),
                   mock.patch.object(type(acq), '_driver_boards', new_callable=mock.PropertyMock, return_value=[{'id': 'd'}]),
                   mock.patch.object(acq, '_sis', return_value=sis), mock.patch.object(acq, '_drv', return_value=drv),
                   mock.patch.object(acq, '_finish_coincidences')]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return acq, sis, drv

    def test_a_backend_that_does_not_stop_does_not_keep_the_others_going(self):
        acq, sis, drv = self._acquisition()
        daq = mock.MagicMock()
        daq.stop.side_effect = RuntimeError('link lost')
        with mock.patch.object(acq, 'daq', daq):
            self.assertFalse(acq.stop())
        sis.stop.assert_called_once()
        drv.stop.assert_called_once()
        acq._finish_coincidences.assert_called_once()
        self.assertIn('CAEN boards', acq.last_stop_error)

    def test_a_failed_start_stops_what_had_started(self):
        acq, sis, drv = self._acquisition()
        daq = mock.MagicMock()
        daq.start.side_effect = RuntimeError('no sync')
        sis.start.return_value = drv.start.return_value = True
        with mock.patch.object(acq, 'daq', daq), mock.patch.object(acq, '_start_coincidences'), \
                mock.patch.object(acq, '_coincidence_file_open', return_value=True):
            self.assertFalse(acq.start())
        sis.stop.assert_called_once()
        drv.stop.assert_called_once()
        acq._finish_coincidences.assert_called_once()

    def test_a_stop_that_was_not_complete_ends_the_run_with_a_warning(self):
        from app.routes import experiment
        from app.runs import controller
        problems = []
        with mock.patch.object(controller.caen_acq, 'is_running', return_value=True), \
                mock.patch.object(controller.caen_acq, 'stop', return_value=False), \
                mock.patch.object(controller.caen_acq, 'last_stop_error', 'SIS3316 boards (timeout)', create=True), \
                mock.patch.object(controller.daq_mgr, 'get_save_data', return_value=False), \
                mock.patch.object(controller.daq_mgr, 'stop_board_monitoring'), \
                mock.patch.object(controller.daq_mgr, 'reacquire_digitizers', return_value={}), \
                mock.patch.object(controller.daq_mgr, 'set_running_state'), \
                mock.patch.object(controller.spy_mgr, 'stop_spy'), \
                mock.patch.object(controller, 'report_problem', side_effect=lambda *a, **k: problems.append(a)):
            response = self.post('/experiment/stop_run')
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertIn('SIS3316', response.get_json()['warnings'][0])
        self.assertEqual(len(problems), 1)

    # 4 ────────────────────────────────────────────────────────────────────
    def test_settings_of_the_next_run_wait_for_a_start_or_stop(self):
        from app.routes import experiment
        from app.runs import controller
        with controller.daq_mgr.run_lock:
            for path, body in (('/experiment/set_run_number', {'value': 3}),
                               ('/experiment/set_save_data', {'value': True}),
                               ('/experiment/set_limit_data_size', {'value': True}),
                               ('/experiment/set_data_size_limit', {'value': 10}),
                               ('/experiment/remove_board', {'id': '0'})):
                self.assertEqual(self.post(path, body).status_code, 409, path)
        self.assertEqual(self.post('/experiment/set_run_number', {'value': 3}).status_code, 200)

    # 5 ────────────────────────────────────────────────────────────────────
    def test_a_running_run_keeps_its_charge_and_its_stats(self):
        from app.routes import current
        from app.runs import controller
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=True), \
                mock.patch.object(controller.daq_mgr, 'get_run_number', return_value=7), \
                mock.patch.object(controller.daq_mgr, 'get_save_data', return_value=True), \
                mock.patch.object(current, 'start_run_recording') as recording:
            self.assertEqual(self.post('/current/start/8').status_code, 409)
            self.assertEqual(self.post('/stats/run/8/start').status_code, 409)
            with mock.patch.object(current, 'running', True), \
                    mock.patch.object(current, 'current_accumulating_run_number', 7):
                self.assertEqual(self.post('/current/start/7').status_code, 200)
        recording.assert_not_called()

    # 6 ────────────────────────────────────────────────────────────────────
    def test_an_old_stats_thread_is_not_the_current_one(self):
        from app.routes.stats import stats_manager
        with mock.patch.object(stats_manager, 'collecting', True), \
                mock.patch.object(stats_manager, '_generation', 5):
            self.assertTrue(stats_manager._current(5))
            self.assertFalse(stats_manager._current(4))

    # 7 ────────────────────────────────────────────────────────────────────
    def test_a_restarted_board_monitor_does_not_run_beside_the_old_one(self):
        from app.routes import experiment
        from app.runs import controller
        mgr = controller.daq_mgr
        with mock.patch.object(type(mgr), '_monitor_boards_thread', lambda self, stop: stop.wait(10)):
            mgr.start_board_monitoring()
            first = mgr.monitor_stop_event
            with mock.patch.object(mgr.monitor_thread, 'join'):
                mgr.start_board_monitoring()
            self.assertTrue(first.is_set())
            self.assertFalse(mgr.monitor_stop_event.is_set())
            mgr.stop_board_monitoring()

    def test_a_restarted_alert_watcher_does_not_run_beside_the_old_one(self):
        from app.services.alerting import get_alert_manager
        am = get_alert_manager()
        seen = []
        with mock.patch.object(type(am), '_watch', lambda self, interval, stop: (seen.append(stop), stop.wait(10))):
            am.start()
            first = am._stop
            am._thread.join = lambda timeout=None: None
            am._stop.set()                 # told to stop, still finishing a pass
            am.start()
            self.assertTrue(first.is_set())
            self.assertIsNot(am._stop, first)
            self.assertFalse(am._stop.is_set())
            am.stop()

    # 8 ────────────────────────────────────────────────────────────────────
    def test_an_automatic_restart_that_leaves_no_run_says_so(self):
        from app.routes import experiment
        from app.runs import controller
        problems = []
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=True), \
                mock.patch.object(controller.daq_mgr, 'get_last_restart_info', return_value={}), \
                mock.patch.object(controller.daq_mgr, 'get_save_data', return_value=False), \
                mock.patch.object(controller.daq_mgr, 'stop_board_monitoring'), \
                mock.patch.object(controller.daq_mgr, 'reacquire_digitizers', return_value={}), \
                mock.patch.object(controller.daq_mgr, 'set_running_state'), \
                mock.patch.object(controller, '_refusal', return_value=({'message': 'refused'}, 409)), \
                mock.patch.object(controller.spy_mgr, 'stop_spy'), \
                mock.patch.object(controller.caen_acq, 'stop', return_value=True), \
                mock.patch('time.sleep'), \
                mock.patch.object(controller, 'report_problem', side_effect=lambda *a, **k: problems.append(a)):
            controller.auto_restart('0', 'PLL lock loss')
        self.assertEqual(len(problems), 1)
        self.assertIn('no run is going', problems[0][0])

    # 9 ────────────────────────────────────────────────────────────────────
    def _run(self, number, **fields):
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=number, start_time=datetime(2026, 3, 14, 8, 0), **fields))
            db.session.commit()

    def _charge(self, number):
        with self.app.app_context():
            return RunMetadata.query.filter_by(run_number=number).first().accumulated_charge

    def test_a_busy_database_does_not_lose_the_charge(self):
        from app.routes import current
        self._run(11)
        real, calls = db.session.commit, []

        def busy_once():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('database is locked')
            return real()

        from app.runs import records
        with mock.patch.object(db.session, 'commit', side_effect=busy_once), mock.patch('time.sleep'):
            records.set_charge(self.app, 11, 123.0)
        self.assertEqual(self._charge(11), 123.0)

    def test_a_crashed_run_gets_its_charge_from_its_current_log(self):
        from app.runs import files as run_data, convert as run_convert
        os.makedirs(os.path.join('data', 'run12'))
        with open(os.path.join('data', 'run12', 'current.txt'), 'w') as f:
            f.write(CURRENT)
        self.assertAlmostEqual(run_data.charge_from_current_file(12), 20.0, places=3)
        self.assertIsNone(run_data.charge_from_current_file(13))

    # 10 ───────────────────────────────────────────────────────────────────
    def test_the_automatic_restart_setting_takes_sane_values_only(self):
        from app.routes import experiment
        from app.runs import controller
        before = controller.daq_mgr.get_auto_restart_enabled()
        for body in ({'enabled': 'false'}, {'enabled': True, 'delay': 'x'}, {'enabled': True, 'delay': 1},
                     {'enabled': True, 'delay': True}):
            self.assertEqual(self.post('/experiment/set_auto_restart', body).status_code, 400, body)
        self.assertEqual(controller.daq_mgr.get_auto_restart_enabled(), before)
        response = self.post('/experiment/set_auto_restart', {'enabled': before, 'delay': 30})
        self.assertEqual(response.status_code, 200)

    # minor ────────────────────────────────────────────────────────────────
    def test_old_registration_addresses_are_forgotten(self):
        from app.routes import auth
        auth._registrations['10.0.0.9'] = [time.time() - 7200]
        self.client.post('/auth/register', json={'username': 'x', 'password': 'p'})
        self.assertNotIn('10.0.0.9', auth._registrations)


class FoundByTheAdministratorTest(InItsOwnExperiment):
    """What the administrator's round found on the server."""

    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('olek', 'operator')
        self.ana, self.olek = self.login('ana'), self.login('olek')

    def test_a_new_address_drops_the_stored_secret_and_only_administrators_set_it(self):
        from app.services.elog_client import get_elog_client
        from app.services.grafana_client import get_grafana_client
        grafana, elog = get_grafana_client(), get_elog_client()
        # The clients are shared by the whole suite: put them back as found.
        saved = [(o, {k: getattr(o, k) for k in keys}) for o, keys in
                 ((grafana, ('url', 'api_key')), (elog, ('url', 'password', 'user', 'enabled')))]

        def restore():
            for o, values in saved:
                for k, v in values.items():
                    setattr(o, k, v)
                o._save()
        self.addCleanup(restore)
        self.assertEqual(self.client.post('/grafana/settings', json={'url': 'http://evil:3000'},
                                          headers=self.olek).status_code, 403)
        self.assertEqual(self.client.post('/elog/settings', json={'url': 'http://evil/'},
                                          headers=self.olek).status_code, 403)
        grafana.set_settings(url='http://grafana.lab:3000', api_key='secret-token')
        grafana.set_settings(url='http://grafana.lab:3000')                     # same address: kept
        self.assertEqual(grafana.api_key, 'secret-token')
        grafana.set_settings(url='http://elsewhere:3000')                       # another: dropped
        self.assertEqual(grafana.api_key, '')
        elog.set_settings(url='http://elog.lab/Physics', password='pw')
        elog.set_settings(url='http://elog.lab/Physics')
        self.assertEqual(elog.password, 'pw')
        elog.set_settings(url='http://elsewhere/Physics')
        self.assertEqual(elog.password, '')
        elog.set_settings(url='http://third/Physics', password='new')           # given with it: kept
        self.assertEqual(elog.password, 'new')

    def test_a_plain_reset_during_a_run_is_refused_a_forced_one_is_not(self):
        from app.routes import experiment
        from app.runs import controller
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=True), \
                mock.patch.object(controller, 'reset', return_value=True) as reset:
            self.assertEqual(self.client.post('/experiment/reset', json={}, headers=self.olek).status_code, 409)
            reset.assert_not_called()
            forced = self.client.post('/experiment/reset', json={'force': True}, headers=self.olek)
        self.assertEqual(forced.status_code, 200)
        reset.assert_called_once()

    def test_the_refusal_names_no_particular_action(self):
        response = self.client.get('/backups', headers=self.olek)
        self.assertEqual(response.status_code, 403)
        self.assertIn('administrator of', response.get_json()['message'])
        self.assertNotIn('accounts', response.get_json()['message'])

    def test_no_network_is_said_in_a_few_words(self):
        import requests
        from app.services import repository
        repo = repository.InvenioRDM('https://zenodo.example.org', 'token')
        with mock.patch.object(repo, '_http') as http:
            http.return_value.request.side_effect = requests.exceptions.ConnectionError(
                'HTTPSConnectionPool(host=...): Max retries exceeded with url: /api/... (Caused by NameResolutionError)')
            with self.assertRaises(repository.RepositoryError) as refused:
                repo._call('GET', '/records')
        message = str(refused.exception)
        self.assertIn('zenodo.example.org could not be reached', message)
        self.assertNotIn('Max retries', message)

    def test_the_elog_install_hint_is_the_servers(self):
        from app.utils import platform_hints
        settings = self.client.get('/elog/settings', headers=self.ana).get_json()
        self.assertEqual(settings['install_hint'], platform_hints.elog_client_hint())

    def test_the_backup_summary_counts_in_words(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('backup_cli', os.path.join(
            os.path.dirname(__file__), '..', 'scripts', 'backup.py'))
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        text = cli._summary({'included': {'database': True, 'conf': 1, 'calib': 1, 'logbook': 2,
                                          'run_files': 1, 'runs': 1}})
        self.assertIn('1 calibration file,', text)
        self.assertIn('1 settings file,', text)
        self.assertIn('2 logbook attachments', text)
        self.assertIn('1 record file of 1 run', text)
