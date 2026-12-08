"""
The small things the testers found, kept found:

* a Stop with no run going says so (409), not "Run stopped";
* an alarm's entry in the text export reads "Alarm: Beam high", once;
* report.md has one title and one unit per current;
* conversion options RUReader would not take are refused, not changed;
* the same analysis saved twice adds no version;
* an alarm says which run it came during, true after the run ends too;
* the current module's settings show the reading the Overview shows.
"""

import os
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class SmallThings(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')

    def post(self, path, body=None):
        return self.client.post(path, json=body or {}, headers=self.ana)

    def test_a_stop_with_no_run_going_says_so(self):
        from app.routes import experiment
        from app.runs import controller
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=False), \
                mock.patch.object(controller.acq, 'is_running', return_value=False):
            response = self.post('/experiment/stop_run')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()['code'], 'not_running')

    def test_an_alarm_is_named_once_in_the_text_export(self):
        from app import logbook
        entry = {'id': 'x', 'created': '2026-12-07T02:00:00Z', 'type_label': 'Alarm',
                 'subject': 'Alarm: Beam high', 'author': 'WebDAQ'}
        text = logbook.export_text({'entries': [entry], 'runs': [], 'exported': '2026-12-07T03:00:00Z'})
        self.assertIn('Alarm: Beam high', text)
        self.assertNotIn('Alarm: Alarm:', text)
        entry = dict(entry, type_label='Shift', subject='Handover')
        text = logbook.export_text({'entries': [entry], 'runs': [], 'exported': '2026-12-07T03:00:00Z'})
        self.assertIn('Shift: Handover', text)

    def test_report_md_has_one_title_and_one_unit(self):
        from app.services import dataset
        from app.logbook import run_report
        self.assertEqual(dataset._markdown_report(2, 'Run 2 — Scan\n============\n\nStart  x\n'),
                         '# Run 2 — Scan\n\nStart  x\n')
        facts = {'run_number': 2, 'duration_s': 10, 'stats': {}, 'rois': {}, 'files': {}, 'snapshot': {},
                 'current': {'n_samples': 3, 'integration': {'duration_s': 10, 'channels': [
                     {'name': 'Ch0(uA)', 'mean_current_uA': 5.424, 'charge_uC': 54.24}]}}}
        text = run_report._build_text(None, facts)
        self.assertIn('Ch0 ', text)
        self.assertNotIn('Ch0(uA)', text)

    def test_conversion_options_out_of_range_are_refused(self):
        os.makedirs(os.path.join('data', 'run4'))
        for bad in ({'compression': 99}, {'compression': True}, {'ts_unit': 'bogus'},
                    {'source': '../../etc'}, {'algo': 'gzip'}, {'buffer_mb': 0},
                    {'wave_select': {'0': 3}}, {'wave_select': {'99': 1}}):
            response = self.post('/data/runs/4/convert', bad)
            self.assertEqual(response.status_code, 400, bad)
        from app.runs import convert as run_convert
        for good in ({}, {'compression': 9, 'ts_unit': 'ns', 'algo': 'zstd', 'buffer_mb': 64},
                     {'compression': '', 'source': 'coincidences', 'wave_select': {'0': 2}}):
            self.assertIsNone(run_convert.check_options(good), good)

    def test_the_same_analysis_saved_twice_adds_no_version(self):
        from app.services import analysis_reports
        from app.services.analysis import AnalysisError
        result = {'workflow': {'nodes': []}, 'provenance': {}, 'outputs': (1, 2)}
        if True:  # analysis/reports of this test's own directory
            report = analysis_reports.create({'name': 'Scan', 'kind': 'yield'}, result, 'ana')
            with self.assertRaises(AnalysisError) as refused:
                analysis_reports.add_version(report['id'], result, 'ana')
            self.assertEqual(refused.exception.status, 409)
            self.assertIn('Nothing changed', str(refused.exception))
            changed = analysis_reports.add_version(report['id'], dict(result, outputs=[1, 3]), 'ana')
            self.assertEqual(len(changed['versions']), 2)

    def test_an_alarm_says_which_run_it_came_during(self):
        from app.services import alerting
        watcher = alerting.AlertManager.__new__(alerting.AlertManager)
        watcher.sources = mock.Mock(run_number=mock.Mock(return_value=6))
        self.assertEqual(watcher._run_line(True), 'During run 6')
        self.assertEqual(watcher._run_line(False), 'No run was going')

    def test_the_settings_show_the_overviews_current(self):
        from app.readers.current import service as current
        controller = mock.Mock(socket=object(), is_acquiring=True, settings={}, acquisition_thread=None)
        controller.get_data.return_value = {'0': 10.5, '1': 0.0, '2': 0.0, '3': 0.0}
        with mock.patch.object(current, 'controller', controller), \
                mock.patch.dict(current.settings, {'module_type': 'tetramm'}), \
                mock.patch.object(current, 'module_error', None):
            status = self.client.get('/current/status', headers=self.ana).get_json()
        self.assertTrue(status['connected'], status)
        self.assertEqual(status['latest_measurements']['0'], 10.5)
