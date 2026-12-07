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


class CurrentMonitors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
        cls.client = cls.app.test_client()

    def setUp(self):
        from app.routes import current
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


if __name__ == '__main__':
    unittest.main()
