"""
The metrics an experiment pins to the top of the Stats page.

* A new experiment pins nothing: no accelerator's readings are built in.
* An experiment from before the list existed keeps the three cards it had, but
  only those it actually monitors.
* A pin is one of the monitored metrics, and takes its name and unit from it.
* What cannot be used is refused with a sentence, with nothing changed.
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app                                   # noqa: E402
from app.services import pinned_metrics, site                # noqa: E402
from app.services.pinned_metrics import PinnedMetricError    # noqa: E402
from app.services.stats_manager import StatsManager          # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402

PATHS = [
    {'path': 'accelerator.terminal_voltage', 'alias': 'Terminal voltage', 'unit': 'kV', 'enabled': True},
    {'path': 'lab.vacuum', 'alias': 'Vacuum', 'unit': 'mbar', 'enabled': False},
    {'path': 'lab.temperature', 'alias': '', 'unit': '', 'enabled': True},
]


class WhatMayBePinnedTests(unittest.TestCase):
    def test_a_pin_is_a_monitored_path_with_or_without_decimals(self):
        self.assertEqual(
            pinned_metrics.clean(['lab.vacuum', {'path': ' lab.temperature ', 'decimals': 2}], PATHS),
            [{'path': 'lab.vacuum', 'decimals': None}, {'path': 'lab.temperature', 'decimals': 2}])

    def test_the_order_given_is_the_order_kept(self):
        order = ['lab.temperature', 'accelerator.terminal_voltage', 'lab.vacuum']
        self.assertEqual([p['path'] for p in pinned_metrics.clean(order, PATHS)], order)

    def test_refusals_say_what_is_wrong(self):
        for bad, said in (
            ('lab.vacuum', 'are a list'),
            (None, 'are a list'),
            ([5], 'given by its path'),
            ([{'decimals': 1}], 'given by its path'),
            (['not.monitored'], 'add it on the Stats page first'),
            ([''], 'not among the monitored metrics'),
            (['lab.vacuum', 'lab.vacuum'], 'pinned twice'),
            ([{'path': 'lab.vacuum', 'decimals': 2.5}], 'whole number'),
            ([{'path': 'lab.vacuum', 'decimals': True}], 'whole number'),
            ([{'path': 'lab.vacuum', 'decimals': 'two'}], 'whole number'),
            ([{'path': 'lab.vacuum', 'decimals': -1}], 'from 0 to'),
            ([{'path': 'lab.vacuum', 'decimals': 10}], 'from 0 to'),
            (['lab.vacuum'] * (pinned_metrics.MAX_PINNED + 1), 'At most'),
        ):
            with self.assertRaises(PinnedMetricError, msg=bad) as refused:
                pinned_metrics.clean(bad, PATHS)
            self.assertIn(said, str(refused.exception))

    def test_a_card_takes_its_name_and_unit_from_the_monitored_metric(self):
        cards = pinned_metrics.resolve(
            [{'path': 'accelerator.terminal_voltage', 'decimals': 1}, {'path': 'lab.vacuum'},
             {'path': 'lab.temperature'}], PATHS)
        self.assertEqual(cards[0], {'path': 'accelerator.terminal_voltage', 'label': 'Terminal voltage',
                                    'unit': 'kV', 'decimals': 1, 'enabled': True})
        self.assertFalse(cards[1]['enabled'])
        # No name given: the path is the name.
        self.assertEqual(cards[2]['label'], 'lab.temperature')

    def test_a_file_edited_into_nonsense_loses_pins_not_the_page(self):
        for stored in (None, 'text', 7, {'path': 'lab.vacuum'}):
            self.assertEqual(pinned_metrics.resolve(stored, PATHS), [])
        cards = pinned_metrics.resolve(
            ['lab.vacuum', {'path': 'gone.metric'}, 5, {'path': 'lab.vacuum'},
             {'path': 'lab.temperature', 'decimals': 'many'}], PATHS)
        self.assertEqual([(c['path'], c['decimals']) for c in cards],
                         [('lab.vacuum', None), ('lab.temperature', None)])
        self.assertEqual(pinned_metrics.resolve(['lab.vacuum'], 'not a list'), [])


class WhatAnOlderExperimentKeepsTests(unittest.TestCase):
    def test_the_three_old_cards_are_kept_where_they_are_monitored(self):
        paths = [{'path': p} for p in reversed(pinned_metrics.LEGACY_PINNED)] + [{'path': 'lab.vacuum'}]
        self.assertEqual([p['path'] for p in pinned_metrics.seed(paths)],
                         list(pinned_metrics.LEGACY_PINNED))

    def test_only_those_that_are_monitored(self):
        self.assertEqual(pinned_metrics.seed(PATHS),
                         [{'path': 'accelerator.terminal_voltage', 'decimals': None}])

    def test_an_experiment_that_monitors_none_of_them_gets_none(self):
        self.assertEqual(pinned_metrics.seed([{'path': 'lab.vacuum'}]), [])
        self.assertEqual(pinned_metrics.seed([]), [])
        self.assertEqual(pinned_metrics.seed(None), [])


class InAScratchExperiment(unittest.TestCase):
    """conf/stats.json in a temporary working directory."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-pinned-')
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        os.makedirs('conf')

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, config):
        with open(os.path.join('conf', 'stats.json'), 'w') as f:
            json.dump(config, f)

    def stored(self):
        with open(os.path.join('conf', 'stats.json')) as f:
            return json.load(f)

    def manager(self):
        return StatsManager(graphite_host='localhost', graphite_port=80)


class SettingsFileTests(InAScratchExperiment):
    def test_a_new_experiment_pins_nothing(self):
        manager = self.manager()
        self.assertEqual(manager.get_pinned(), [])
        self.assertEqual(self.stored()['pinned'], [])

    def test_settings_from_before_the_list_keep_the_old_cards_they_monitor(self):
        self.write({'graphite_host': 'graphite.example', 'graphite_port': 80, 'paths': [
            {'path': 'accelerator.upcharge_current', 'alias': 'Column current', 'unit': 'uA', 'enabled': True},
            {'path': 'lab.vacuum', 'alias': 'Vacuum', 'unit': 'mbar', 'enabled': True}]})
        cards = self.manager().get_pinned()
        self.assertEqual([(c['path'], c['label'], c['unit']) for c in cards],
                         [('accelerator.upcharge_current', 'Column current', 'uA')])
        # Decided once and written down, with the rest of the file untouched.
        self.assertEqual(self.stored()['pinned'], [{'path': 'accelerator.upcharge_current', 'decimals': None}])
        self.assertEqual(self.stored()['graphite_host'], 'graphite.example')

    def test_settings_from_before_the_list_that_monitor_none_of_them_pin_nothing(self):
        self.write({'paths': [{'path': 'lab.vacuum', 'alias': 'Vacuum', 'unit': 'mbar', 'enabled': True}]})
        self.assertEqual(self.manager().get_pinned(), [])
        self.assertEqual(self.stored()['pinned'], [])

    def test_an_emptied_list_is_not_filled_again(self):
        self.write({'pinned': [], 'paths': [
            {'path': 'accelerator.terminal_voltage', 'alias': 'Terminal voltage', 'unit': 'kV', 'enabled': True}]})
        self.assertEqual(self.manager().get_pinned(), [])
        # Nor by monitoring one of the old three afterwards.
        manager = self.manager()
        manager.add_path('accelerator.extraction_voltage', 'Extraction', 'kV')
        self.assertEqual(self.manager().get_pinned(), [])

    def test_pinning_is_kept_across_a_restart(self):
        manager = self.manager()
        manager.add_path('lab.vacuum', 'Vacuum', 'mbar')
        manager.add_path('lab.temperature', 'Temperature', 'C')
        manager.set_pinned([{'path': 'lab.temperature', 'decimals': 1}, 'lab.vacuum'])
        self.assertEqual(
            self.manager().get_pinned(),
            [{'path': 'lab.temperature', 'label': 'Temperature', 'unit': 'C', 'decimals': 1, 'enabled': True},
             {'path': 'lab.vacuum', 'label': 'Vacuum', 'unit': 'mbar', 'decimals': None, 'enabled': True}])

    def test_a_refused_list_changes_nothing(self):
        manager = self.manager()
        manager.add_path('lab.vacuum', 'Vacuum', 'mbar')
        manager.set_pinned(['lab.vacuum'])
        with self.assertRaises(PinnedMetricError):
            manager.set_pinned(['lab.vacuum', 'not.monitored'])
        self.assertEqual(self.stored()['pinned'], [{'path': 'lab.vacuum', 'decimals': None}])

    def test_renaming_a_metric_renames_its_card(self):
        manager = self.manager()
        manager.add_path('lab.vacuum', 'Vacuum', 'mbar')
        manager.set_pinned(['lab.vacuum'])
        manager.update_path('lab.vacuum', alias='Beam line vacuum', unit='Pa')
        card = manager.get_pinned()[0]
        self.assertEqual((card['label'], card['unit']), ('Beam line vacuum', 'Pa'))

    def test_removing_a_metric_removes_its_pin(self):
        manager = self.manager()
        manager.add_path('lab.vacuum', 'Vacuum', 'mbar')
        manager.add_path('lab.temperature', 'Temperature', 'C')
        manager.set_pinned(['lab.vacuum', 'lab.temperature'])
        manager.remove_path('lab.vacuum')
        self.assertEqual(self.stored()['pinned'], [{'path': 'lab.temperature', 'decimals': None}])

    def test_the_pinned_list_travels_with_the_experiment_template(self):
        self.assertIn('stats.json', site.TEMPLATE_FILES)


class PinnedRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
        cls.client = cls.app.test_client()

    def setUp(self):
        from app.routes.stats import stats_manager
        self.manager = stats_manager
        self.before = json.loads(json.dumps(stats_manager.stats_config))
        stats_manager.stats_config['paths'] = [dict(p) for p in PATHS]
        stats_manager.stats_config['pinned'] = []
        # The laboratory these routes were written for reads from Graphite.
        stats_manager.stats_config['metric_backend'] = 'graphite'

    def tearDown(self):
        self.manager.stats_config.clear()
        self.manager.stats_config.update(self.before)
        self.manager._save_config(self.manager.stats_config)

    def put(self, payload=None, **kwargs):
        return self.client.put('/stats/pinned', headers=self.auth, json=payload, **kwargs)

    def test_the_list_needs_a_token(self):
        self.assertEqual(self.client.get('/stats/pinned').status_code, 401)
        self.assertEqual(self.client.put('/stats/pinned', json={'pinned': []}).status_code, 401)

    def test_what_is_pinned_comes_back_as_cards(self):
        response = self.put({'pinned': [{'path': 'accelerator.terminal_voltage', 'decimals': 0}, 'lab.vacuum']})
        self.assertEqual(response.status_code, 200)
        listed = self.client.get('/stats/pinned', headers=self.auth).get_json()['pinned']
        self.assertEqual(listed, response.get_json()['pinned'])
        self.assertEqual([(c['label'], c['unit'], c['decimals']) for c in listed],
                         [('Terminal voltage', 'kV', 0), ('Vacuum', 'mbar', None)])

    def test_a_metric_that_is_not_monitored_is_refused_with_what_to_do(self):
        response = self.put({'pinned': ['some.other.metric']})
        self.assertEqual(response.status_code, 400)
        self.assertIn('add it on the Stats page first', response.get_json()['error'])

    def test_malformed_requests_are_refused_not_crashed_on(self):
        for payload in (None, [], 'text', {}, {'pinned': 'lab.vacuum'}, {'pinned': [None]},
                        {'pinned': [{'path': ['lab.vacuum']}]}):
            response = self.put(payload)
            self.assertEqual(response.status_code, 400, payload)
            self.assertTrue(response.get_json()['error'])
        response = self.client.put('/stats/pinned', headers={**self.auth, 'Content-Type': 'application/json'},
                                   data='{not json')
        self.assertEqual(response.status_code, 400)

    def test_the_old_accelerator_routes_still_answer(self):
        # Without a Graphite server in the tests, the client is stood in for.
        asked = []

        def get_data(metric, *_):
            asked.append(metric)
            return [['2026-01-01T00:00:00', 1.5]]

        with mock.patch.object(self.manager.graphite_client, 'get_data', side_effect=get_data):
            for url in ('/stats/terminal_voltage', '/stats/extraction_voltage', '/stats/column_current'):
                response = self.client.get(url, headers=self.auth)
                self.assertEqual(response.status_code, 200, url)
                self.assertEqual(response.get_json(), [['2026-01-01T00:00:00', 1.5]])
        self.assertEqual(asked, list(pinned_metrics.LEGACY_PINNED))


if __name__ == '__main__':
    unittest.main()
