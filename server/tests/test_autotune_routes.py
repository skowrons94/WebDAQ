"""Adaptive tuner integration with the dev backend and account guards."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import create_app
from app.utils.jwt_utils import generate_token
from tests import test_account


class AdaptiveRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.app = create_app()
        cls.app.config['AUTOTUNE_ROOT'] = str(Path(cls.directory.name))
        cls.client = cls.app.test_client()
        with cls.app.app_context():
            cls.operator = {'Authorization': 'Bearer ' + generate_token(test_account('operator'))}
            cls.viewer = {'Authorization': 'Bearer ' + generate_token(test_account('viewer'))}

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_api_is_registered_and_requires_authentication(self):
        self.assertEqual(self.client.get('/autotune/status').status_code, 401)
        response = self.client.get('/autotune/status', headers=self.operator)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json['available'])
        self.assertIn('boards', response.json)

    def test_viewers_cannot_control_hardware(self):
        for action in ['start', 'stop', 'reconnect', 'freeze', 'resume/freeze-20261216-120000']:
            with self.subTest(action=action):
                self.assertEqual(self.client.post('/autotune/' + action, headers=self.viewer, json={}).status_code, 403)

    def test_reconnect_uses_dev_board_manager(self):
        daq = Mock()
        daq.is_running.return_value = False
        daq.get_boards.return_value = [{'id': 0}, {'id': 2}]
        daq.refresh_board_connection.side_effect = [True, False]
        tuner = Mock()
        tuner.external_busy.return_value = False
        tuner.job.return_value = None
        with patch('app.routes.autotune.get_daq_manager', return_value=daq), patch('app.routes.autotune.manager', return_value=tuner):
            response = self.client.post('/autotune/reconnect', headers=self.operator, json={})
        self.assertEqual(response.status_code, 207)
        self.assertEqual(response.json['refreshed'], 1)
        self.assertEqual(response.json['failed'], ['2'])
