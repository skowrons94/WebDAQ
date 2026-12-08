"""
What the second round of testers found, kept found:

* an ROI given with a new histogram is checked as one added on its own, and
  a colour without '#' is stored with it;
* the analysis reads a run's own ROOT file, not its coincidence file as well,
  and a run with only run<N>_coinc.root is not "converted";
* an alert threshold is a finite number, its seconds not negative;
* no run starts with a number above the highest.
"""

import os
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class FoundInRoundTwo(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')

    def post(self, path, body):
        return self.client.post(path, json=body, headers=self.ana)

    def test_rois_of_a_new_histogram_are_checked(self):
        for bad in ({'low': 7, 'high': 7}, {'low': 'abc', 'high': 3}, {'low': 1, 'high': 2, 'color': '<b>'}):
            response = self.post('/histograms/config/histograms', {'boardId': '0', 'channel': 0, 'rois': [bad]})
            self.assertEqual(response.status_code, 400, bad)
        made = self.post('/histograms/config/histograms',
                         {'boardId': '0', 'channel': 0, 'rois': [{'low': 1, 'high': 2, 'color': 'e11d48'}]})
        self.assertEqual(made.status_code, 201, made.get_json())
        self.assertEqual(made.get_json()['rois'][0]['color'], '#e11d48')

    def _root(self, run, *names):
        os.makedirs(os.path.join('data', f'run{run}'), exist_ok=True)
        for name in names:
            open(os.path.join('data', f'run{run}', name), 'wb').close()

    def test_the_analysis_reads_the_run_not_its_coincidence_file_too(self):
        from app.services import analysis
        from app.runs import files as run_data
        self._root(1, 'run1.root', 'run1_coinc.root')
        self._root(2, 'run2.root', 'run2_coinc.root')
        names = lambda run, **kw: [p.name for p in analysis.root_paths(run, **kw)]
        self.assertEqual(names(1), ['run1.root'])
        self.assertEqual(sorted(names(1, every=True)), ['run1.root', 'run1_coinc.root'])
        # A file named for one run names the same file of the others.
        self.assertEqual(names(2, filename='run1_coinc.root'), ['run2_coinc.root'])
        self.assertEqual(names(2, filename='run1.root'), ['run2.root'])
        self._root(3, 'run3_coinc.root')
        self.assertFalse(run_data.converted_root(run_data.list_files(3)))
        self.assertTrue(run_data.converted_root(run_data.list_files(1)))

    def test_an_alert_threshold_is_a_finite_number(self):
        for threshold in ('NaN', 'Infinity', 1e400, True, -5):
            response = self.post('/notifications/rules', {'type': 'beam_current', 'name': 'b',
                                                          'params': {'threshold': threshold}})
            self.assertEqual(response.status_code, 400, threshold)
        response = self.post('/notifications/rules', {'type': 'beam_current', 'name': 'b',
                                                      'params': {'threshold': 1, 'seconds': -10}})
        self.assertEqual(response.status_code, 400)

    def test_no_run_starts_above_the_highest_number(self):
        from app.routes import experiment
        from app.runs import controller
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=False), \
                mock.patch.object(controller.daq_mgr, 'get_run_number', return_value=controller.MAX_RUN_NUMBER + 1):
            response = self.post('/experiment/start_run', {})
        self.assertEqual(response.status_code, 409)
        self.assertIn('Set a lower one', response.get_json()['message'])
