"""
What the first round of testers found, kept found:

* the next run number is a whole number up to 2^31-1 (1.5, true and 10^20
  were taken, and the next start failed);
* an ROI has finite, different edges and a colour (one ROI of +-inf emptied
  the dashboard for everyone);
* a run is not converted while it is being written;
* a stats.csv without a metric column says so, not "nothing recorded";
* a Telegram chat ID is a number or a @channel;
* a viewer may clear the bell's unread count and ask whether Grafana answers.
"""

import os
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class FoundInRoundOne(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('vera', 'viewer')
        self.ana, self.vera = self.login('ana'), self.login('vera')

    def post(self, path, body, auth=None):
        return self.client.post(path, json=body, headers=auth or self.ana)

    def test_the_run_number_is_a_whole_number_in_range(self):
        for bad in (1.5, True, 99999999999, 10 ** 20, -1, 'x', None):
            self.assertEqual(self.post('/experiment/set_run_number', {'value': bad}).status_code, 400, bad)
        response = self.post('/experiment/set_run_number', {'value': 7})
        self.assertEqual(response.status_code, 200, response.get_json())

    def test_an_roi_has_finite_different_edges_and_a_colour(self):
        histogram = self.post('/histograms/config/histograms', {'boardId': '0', 'channel': 0}).get_json()
        path = f"/histograms/config/histograms/{histogram['id']}/rois"
        for bad in ({'low': 'abc', 'high': 5}, {'low': None, 'high': 5}, {'low': 5, 'high': 5},
                    {'low': 1, 'high': 5, 'color': 'zzz'}, {'low': True, 'high': 5}):
            self.assertEqual(self.post(path, bad).status_code, 400, bad)
        # JSON has no infinity; Python's reader takes it, so the check must too.
        response = self.client.post(path, data='{"low": -1e309, "high": 1e309}',
                                    headers={**self.ana, 'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 400)
        made = self.post(path, {'low': 6000, 'high': 4000, 'color': '#e11d48'})
        self.assertEqual(made.status_code, 201, made.get_json())
        self.assertEqual((made.get_json()['low'], made.get_json()['high']), (4000.0, 6000.0))
        roi = made.get_json()['id']
        self.assertEqual(self.client.put(f'{path}/{roi}', json={'high': 4000}, headers=self.ana).status_code, 400)
        self.assertEqual(self.client.put(f'{path}/{roi}', json={'enabled': False}, headers=self.ana).status_code, 200)

    def test_a_run_being_written_is_not_converted(self):
        from app.runs import files as run_data, convert as run_convert
        os.makedirs(os.path.join('data', 'run3'))
        with open(os.path.join('data', 'run3', 'run3.caendat'), 'wb') as f:
            f.write(b'\0' * 64)
        with mock.patch.object(run_convert, '_recording', side_effect=lambda n: n == 3):
            response = self.post('/data/runs/3/convert', {})
        self.assertEqual(response.status_code, 409)
        self.assertIn('still recording', response.get_json()['message'])

    def test_conversion_options_cannot_name_the_files(self):
        from app.runs import files as run_data, convert as run_convert
        manager = run_convert.get_conversion_manager()
        os.makedirs(os.path.join('data', 'run4'))
        with mock.patch.object(manager, '_convert') as convert, \
                mock.patch.object(manager, 'available', return_value='/bin/true'), \
                mock.patch.object(run_convert, 'list_files',
                                  return_value={'data': [{'name': 'run4.caendat'}], 'root': []}), \
                mock.patch('threading.Thread') as thread:
            manager.start(4, {'_input': '/etc/passwd', '_output': '/tmp/x.root', 'ts_unit': 'ns'})
            options = thread.call_args.kwargs['args'][2]
        convert.assert_not_called()
        self.assertEqual(options, {'ts_unit': 'ns'})

    def test_a_stats_file_without_metrics_says_so(self):
        from app.runs import files as run_data, convert as run_convert
        os.makedirs(os.path.join('data', 'run5'))
        with open(os.path.join('data', 'run5', 'stats.csv'), 'w') as f:
            f.write('# Start time: 2026-12-07 02:00:00\ntime\n0\n1\n')
        stats = run_data.read_stats(5)
        self.assertTrue(stats['available'])
        self.assertEqual(stats['columns'], ['time'])
        self.assertEqual(stats['n_samples'], 0)
        self.assertFalse(run_data.read_stats(6)['available'])

    def test_a_telegram_chat_id_is_a_number_or_a_channel(self):
        for bad in ('not a number', '12a', '@ab'):
            response = self.post('/notifications/transports/telegram', {'chat_id': bad})
            self.assertEqual(response.status_code, 400, bad)
        for good in ('-1001234567890', '42', '@lab_alerts', ''):
            response = self.post('/notifications/transports/telegram', {'chat_id': good})
            self.assertEqual(response.status_code, 200, (good, response.get_json()))

    def test_a_viewer_clears_the_bell_and_asks_after_grafana(self):
        self.assertEqual(self.post('/notifications/events/seen', {}, self.vera).status_code, 200)
        self.assertNotEqual(self.post('/grafana/test', {}, self.vera).status_code, 403)
        # Still refused: a change.
        self.assertEqual(self.post('/experiment/set_run_number', {'value': 3}, self.vera).status_code, 403)
