"""
What the UI sweep found, kept found:

* the built-in store opening fine is not enough: when its port is taken by
  another program the acquisition's rates never arrive, and the Stats light,
  Troubleshoot's "Re-check the trend store" and System status say so;
* a run going with no rate arriving for a minute is a warning;
* the TetrAMM address is not moved during a run.
"""

import time
import unittest
from datetime import datetime
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)


TAKEN = {'listening': False, 'enabled': True, 'running': True, 'port': 2003, 'last_point': None,
         'error': 'Port 2003 is already used by another program, often a Graphite server.'}


class ReceivingRates(unittest.TestCase):
    def setUp(self):
        from app.services import metrics
        self.metrics = metrics
        patch = mock.patch.object(metrics, 'settings', return_value={'backend': metrics.BUILTIN})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_taken_port_is_a_severe_problem(self):
        with mock.patch.object(self.metrics, 'listener_status', return_value=dict(TAKEN)):
            problem = self.metrics.receiving_problem()
        self.assertTrue(problem['severe'])
        self.assertIn('not receiving rates', problem['message'])
        self.assertIn('2003', problem['message'])

    def test_nothing_for_a_minute_of_a_run_is_a_warning(self):
        listening = dict(TAKEN, listening=True, error=None, last_point=time.time() - 300)
        daq = mock.Mock(is_running=lambda: True, test_flag=False,
                        get_boards=lambda: [{'id': '0', 'name': 'V1730', 'dpp': 'DPP-PHA'}],
                        get_start_time=lambda: datetime.fromtimestamp(time.time() - 600).isoformat())
        with mock.patch.object(self.metrics, 'listener_status', return_value=listening), \
                mock.patch('app.services.demo.enabled', return_value=False), \
                mock.patch('app.services.daq_manager.get_daq_manager', return_value=daq):
            problem = self.metrics.receiving_problem()
        self.assertFalse(problem['severe'])
        self.assertIn('No rates', problem['message'])

    def test_rates_arriving_or_no_run_is_fine(self):
        listening = dict(TAKEN, listening=True, error=None, last_point=time.time())
        daq = mock.Mock(is_running=lambda: True,
                        get_start_time=lambda: datetime.fromtimestamp(time.time() - 600).isoformat())
        with mock.patch.object(self.metrics, 'listener_status', return_value=listening), \
                mock.patch('app.services.daq_manager.get_daq_manager', return_value=daq):
            self.assertIsNone(self.metrics.receiving_problem())
        with mock.patch.object(self.metrics, 'listener_status', return_value=dict(TAKEN, enabled=False)):
            self.assertIsNone(self.metrics.receiving_problem())

    def test_recheck_and_status_say_so(self):
        from app.services import recovery
        client = mock.Mock(check_connection=lambda: True)
        with mock.patch.object(self.metrics, 'listener_status', return_value=dict(TAKEN)), \
                mock.patch.object(recovery, '_metric_client', return_value=(client, True)), \
                mock.patch.object(recovery, '_stats_manager', return_value=mock.Mock()):
            result = recovery._recheck_graphite()
            state = recovery._graphite_state()
        self.assertFalse(result['success'])
        self.assertIn('not receiving rates', result['message'])
        self.assertFalse(state['ok'])


from tests.test_experiment_access import InItsOwnExperiment


class TheTetrammAddress(InItsOwnExperiment):
    def test_not_moved_during_a_run(self):
        from app.routes import current
        self.make('ana', 'admin')
        ana = self.login('ana')
        with mock.patch.object(current, 'settings', {'module_type': 'tetramm', 'tetramm_ip': '192.168.0.10',
                                                     'tetramm_port': 10001}), \
                mock.patch.object(current.daq_mgr, 'is_running', return_value=True), \
                mock.patch.object(current, 'controller', mock.Mock()):
            moved = self.client.post('/current/set_ip_port', json={'ip': '10.0.0.9', 'port': 10001}, headers=ana)
            same = self.client.post('/current/set_ip_port', json={'ip': '192.168.0.10', 'port': '10001'},
                                    headers=ana)
        self.assertEqual(moved.status_code, 409)
        self.assertEqual(moved.get_json()['code'], 'run_going')
        self.assertEqual(same.status_code, 200)


if __name__ == '__main__':
    unittest.main()
