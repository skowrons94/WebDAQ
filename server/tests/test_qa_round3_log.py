"""
What the third round of testers found after the run, kept found:

* a hand-edited mute, Telegram token or rule list does not take the alert
  pages down, and one odd rule costs only itself, its warning kept;
* each account has its own unread markers on the bell;
* the same report under the same name is not saved twice;
* report.md and the logbook export write charge, sizes and durations as the
  pages do.
"""

import json
import os
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_alerting import AlertTestCase
from tests.test_experiment_access import InItsOwnExperiment

from app.services.alerting import AlertManager, BEAM_CURRENT, BOARD_FAILURE


class OddStoredValues(AlertTestCase):
    def test_a_mute_that_is_not_one_is_ignored(self):
        from app.services.alert_delivery import _clean_mute
        for bad in ('tomorrow', {'until': 'tomorrow'}, {'until': True}, {}, {'until': float('nan')}):
            self.assertIsNone(_clean_mute(bad), bad)
        kept = _clean_mute({'until': 1e9, 'by': 'ana', 'reason': '  beam   tuning '})
        self.assertEqual((kept['until'], kept['by'], kept['reason']), (1e9, 'ana', 'beam tuning'))
        self.assertTrue(_clean_mute({'until_run_end': True, 'run_number': 4})['until_run_end'])

    def test_a_numeric_telegram_token_is_text(self):
        from app.services.telegram_notifier import TelegramNotifier
        self.assertEqual(TelegramNotifier._mask_token(1234567), '*******')

    def test_one_rule_that_is_not_one_costs_only_itself(self):
        self.rule(BEAM_CURRENT, threshold=5.0)
        path = os.path.join(self.tmp, 'conf', 'alerts.json')
        stored = self.stored()
        stored['rules'].append('not a rule')
        with open(path, 'w') as f:
            json.dump(stored, f)

        fresh = AlertManager(sources=self.sources, transports={'telegram': self.telegram})
        self.assertEqual([r['type'] for r in fresh.get_rules()], [BEAM_CURRENT, 'run_problem'])
        self.assertEqual([r['rule'] for r in fresh.rejected_rules], ['not a rule'])
        self.assertTrue(os.path.exists(path))
        # An edit of another rule keeps the unreadable one in the file.
        fresh.add_rule({'type': BOARD_FAILURE, 'transports': ['telegram'], 'params': {}})
        self.assertIn('not a rule', self.stored()['rules'])

    def test_the_warning_of_an_unreadable_file_outlives_a_restart(self):
        with open(os.path.join(self.tmp, 'conf', 'alerts.json'), 'w') as f:
            f.write('{ this is not json')
        AlertManager(sources=self.sources, transports={'telegram': self.telegram})
        again = AlertManager(sources=self.sources, transports={'telegram': self.telegram})
        self.assertTrue(again.load_error)
        again.add_rule({'type': BEAM_CURRENT, 'transports': ['telegram'], 'params': {'threshold': 1}})
        self.assertEqual(again.load_error, '')


class FoundInRoundThree(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('vera', 'viewer')
        self.ana, self.vera = self.login('ana'), self.login('vera')

    def test_each_account_has_its_own_unread_markers(self):
        from app.services.alert_log import AlertLog
        log = AlertLog(path=os.path.join('conf', 'alert_log_r3.json'))
        log.record('alert', 'Beam low')
        with mock.patch('app.routes.notifications.alert_log', return_value=log):
            seen = self.client.post('/notifications/events/seen', json={}, headers=self.vera)
            self.assertEqual(seen.status_code, 200)
            self.assertEqual(seen.get_json()['summary']['unseen'], 0)
            ana = self.client.get('/notifications/events/summary', headers=self.ana).get_json()
        self.assertEqual((ana['unseen'], ana['undelivered']), (1, 1))

    def test_the_same_report_is_not_saved_twice(self):
        from app.services import analysis_reports
        result = {'workflow': {'nodes': []}, 'nodes': {'yield': {'value': 1.0}}, 'provenance': {'3': {}}}
        analysis_reports.create({'name': 'Scan A', 'kind': 'yield'}, result, 'ana')
        with self.assertRaises(analysis_reports.AnalysisError) as refused:
            analysis_reports.create({'name': 'Scan A', 'kind': 'yield'}, result, 'ana')
        self.assertEqual(getattr(refused.exception, 'status', 400), 409)
        self.assertIn('Same as the report', str(refused.exception))
        # Another name, or another result, is a report of its own.
        analysis_reports.create({'name': 'Scan B', 'kind': 'yield'}, result, 'ana')
        analysis_reports.create({'name': 'Scan A', 'kind': 'yield'}, {**result, 'provenance': {'4': {}}}, 'ana')

    def test_report_and_export_write_numbers_as_the_pages_do(self):
        from app import logbook
        from app.logbook import run_report
        self.assertEqual(run_report._plain(9.921e-4), '0.0009921')
        self.assertEqual(run_report._plain(167.5581), '167.6')
        self.assertEqual(run_report._duration(108.9), '1 min 48 s')
        self.assertEqual(logbook._charge(1237.0), '1.237 mC')
        self.assertEqual(logbook._charge(334.6), '334.60 µC')

    def test_roi_edges_carry_their_unit(self):
        from app.logbook import run_report
        from app.runs import files as run_data
        os.makedirs(run_data.run_dir(9), exist_ok=True)
        with open(os.path.join(run_data.run_dir(9), 'V1730_0.cal'), 'w') as f:
            f.write('2.0 0.5\n0.0 1.0\n')
        self.assertEqual(run_report._roi_unit(9, '0', 0), 'keV')
        self.assertEqual(run_report._roi_unit(9, '0', 1), 'ADC')
        self.assertEqual(run_report._roi_unit(9, '5', 0), 'ADC')
