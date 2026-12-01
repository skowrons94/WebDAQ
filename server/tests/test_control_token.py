"""
A clean stop asked by this computer, without a session (utils/control_token.py,
routes/ui.py).

* At start the server writes a random token to a private file in the
  installation directory, one per port; it is removed at a clean exit, and
  only by the server that wrote it.
* POST /api/server-control {"action": "stop"} is accepted without a session
  when it comes from this computer AND carries that token. From another
  address, through a proxy, or with a wrong token, the rules are what they
  were: an operator's session.
* scripts/webdaq_deploy.py, which reads the file without importing the
  server, looks for it in the same place.
"""

import importlib.util
import os
import stat
import tempfile
import time
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app                              # noqa: E402
from app.routes import ui                               # noqa: E402
from app.utils import control_token                     # noqa: E402
from app.utils.jwt_utils import generate_token          # noqa: E402

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'scripts')


def deploy_module():
    spec = importlib.util.spec_from_file_location('webdaq_deploy', os.path.join(_SCRIPTS, 'webdaq_deploy.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InItsOwnInstallation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self._tmp.name, 'home')
        self._env = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.home})
        self._env.start()
        os.environ.pop('WEBDAQ_BEHIND_PROXY', None)

    def tearDown(self):
        control_token.stop()
        self._env.stop()
        self._tmp.cleanup()


class TokenFileTests(InItsOwnInstallation):
    def test_the_token_is_written_privately_in_the_installation_directory(self):
        token = control_token.start(5001)
        path = os.path.join(self.home, 'control-5001.token')
        self.assertEqual(control_token.path(5001), path)
        with open(path) as f:
            self.assertEqual(f.read().strip(), token)
        self.assertEqual(len(token), 64)
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_every_start_makes_a_new_one(self):
        first = control_token.start(5001)
        second = control_token.start(5001)
        self.assertNotEqual(first, second)
        self.assertEqual(control_token.read(5001), second)
        self.assertFalse(control_token.matches(first))
        self.assertTrue(control_token.matches(second))

    def test_a_file_someone_left_readable_is_replaced_not_reused(self):
        os.makedirs(self.home)
        path = os.path.join(self.home, 'control-5001.token')
        with open(path, 'w') as f:
            f.write('left by a crash\n')
        os.chmod(path, 0o644)
        control_token.start(5001)
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertTrue(control_token.matches(control_token.read(5001)))

    def test_each_port_has_its_own(self):
        control_token.start(5001)
        self.assertIsNone(control_token.read(8080))
        self.assertNotEqual(control_token.path(5001), control_token.path(8080))

    def test_it_is_removed_at_a_clean_exit(self):
        token = control_token.start(5001)
        control_token.stop()
        self.assertFalse(os.path.exists(control_token.path(5001)))
        self.assertFalse(control_token.matches(token))

    def test_a_server_does_not_remove_the_token_of_the_one_that_replaced_it(self):
        control_token.start(5001)
        with open(control_token.path(5001), 'w') as f:
            f.write('b' * 64 + '\n')          # another server, started on the port since
        control_token.stop()
        self.assertEqual(control_token.read(5001), 'b' * 64)

    def test_nothing_matches_before_a_token_exists_and_nothing_but_text_ever(self):
        for given in (None, '', 'x', 5, [], '0' * 64):
            self.assertFalse(control_token.matches(given))
        token = control_token.start(5001)
        for given in (None, '', token[:-1], token + '0', 'é' * 64, 5, [token]):
            self.assertFalse(control_token.matches(given), given)
        self.assertTrue(control_token.matches(token))

    def test_a_damaged_file_is_no_token(self):
        os.makedirs(self.home)
        with open(os.path.join(self.home, 'control-5001.token'), 'w') as f:
            f.write('not a token\n')
        self.assertIsNone(control_token.read(5001))

    def test_a_directory_that_cannot_be_written_is_said_not_fatal(self):
        with mock.patch('os.open', side_effect=PermissionError('read-only')):
            with self.assertLogs('app.utils.control_token', level='WARNING'):
                self.assertIsNone(control_token.start(5001))
        self.assertFalse(control_token.matches('anything'))

    def test_the_stop_command_looks_where_the_server_writes(self):
        deploy = deploy_module()
        token = control_token.start(5055)
        self.assertEqual(os.path.realpath(deploy.token_path(5055)), os.path.realpath(control_token.path(5055)))
        self.assertEqual(deploy.read_token(5055), (token, ''))
        self.assertEqual(deploy.CONTROL_HEADER, control_token.HEADER)
        self.assertEqual(deploy.read_token(5056), (None, 'missing'))


class StopRouteTests(InItsOwnInstallation):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        self.token = control_token.start(5001)
        self.stopped = []
        self._shutdown = mock.patch.object(ui, 'shutdown', lambda: self.stopped.append(True))
        self._shutdown.start()

    def tearDown(self):
        # A stop that was accepted calls the shutdown half a second later.
        time.sleep(0.7)
        self._shutdown.stop()
        super().tearDown()

    def stop(self, headers=None, address='127.0.0.1'):
        return self.client.post('/api/server-control', json={'action': 'stop'}, headers=headers or {},
                                environ_base={'REMOTE_ADDR': address})

    def wait_for_the_shutdown(self):
        for _ in range(40):
            if self.stopped:
                break
            time.sleep(0.05)
        return self.stopped

    def test_this_computer_with_the_token_stops_it_without_a_session(self):
        answer = self.stop({control_token.HEADER: self.token})
        self.assertEqual(answer.status_code, 200, answer.get_json())
        self.assertEqual(self.wait_for_the_shutdown(), [True])

    def test_this_computers_other_own_address_counts_too(self):
        self.assertEqual(self.stop({control_token.HEADER: self.token}, address='::1').status_code, 200)

    def test_the_token_from_another_address_is_refused(self):
        for address in ('192.168.1.20', '10.0.0.7', '8.8.8.8'):
            answer = self.stop({control_token.HEADER: self.token}, address=address)
            self.assertEqual(answer.status_code, 401, address)
            self.assertIn('DAQ computer', answer.get_json()['error'])
        time.sleep(0.7)
        self.assertEqual(self.stopped, [])

    def test_a_wrong_or_missing_token_is_refused(self):
        for headers in ({}, {control_token.HEADER: ''}, {control_token.HEADER: 'f' * 64},
                        {control_token.HEADER: self.token[:-1]}, {control_token.HEADER: self.token + 'a'}):
            self.assertEqual(self.stop(headers).status_code, 401, headers)
        time.sleep(0.7)
        self.assertEqual(self.stopped, [])

    def test_through_a_proxy_the_token_is_refused(self):
        for extra in ({'X-Forwarded-For': '127.0.0.1'}, {'X-Real-IP': '127.0.0.1'},
                      {'Forwarded': 'for=127.0.0.1'}, {'Origin': 'https://daq.example.org'}):
            answer = self.stop({control_token.HEADER: self.token, **extra})
            self.assertEqual(answer.status_code, 401, extra)
        with mock.patch.dict(os.environ, {'WEBDAQ_BEHIND_PROXY': '1'}):
            self.assertEqual(self.stop({control_token.HEADER: self.token}).status_code, 401)
        time.sleep(0.7)
        self.assertEqual(self.stopped, [])

    def test_the_token_of_a_server_that_has_exited_opens_nothing(self):
        control_token.stop()
        self.assertEqual(self.stop({control_token.HEADER: self.token}).status_code, 401)

    def test_a_session_does_not_stop_it_any_more(self):
        # The server runs as a service: no page stops it, whoever is logged in.
        for address in ('192.168.1.20', '127.0.0.1'):
            self.assertEqual(self.stop(self.auth, address=address).status_code, 401)
        self.assertEqual(self.stop({**self.auth, control_token.HEADER: 'f' * 64}).status_code, 401)
        time.sleep(0.7)
        self.assertEqual(self.stopped, [])
        # The token still does, also next to a session.
        self.assertEqual(self.stop({**self.auth, control_token.HEADER: self.token}).status_code, 200)
        self.assertEqual(self.wait_for_the_shutdown(), [True])

    def test_the_token_opens_nothing_else(self):
        headers = {control_token.HEADER: self.token}
        self.assertEqual(self.client.get('/api/server-control?logs=1', headers=headers).status_code, 401)
        self.assertEqual(self.client.get('/site/settings', headers=headers).status_code, 401)
        self.assertEqual(self.client.post('/api/cache', json={'type': 'wave-config', 'data': {}},
                                          headers=headers).status_code, 401)

    def test_a_server_that_registered_no_shutdown_says_so(self):
        self._shutdown.stop()
        try:
            with mock.patch.object(ui, 'shutdown', None):
                self.assertEqual(self.stop({control_token.HEADER: self.token}).status_code, 409)
        finally:
            self._shutdown.start()

    def test_malformed_requests_are_not_server_errors(self):
        headers = {control_token.HEADER: self.token}
        for body in (b'', b'[]', b'"stop"', b'{"action": 5}', b'{'):
            answer = self.client.post('/api/server-control', data=body, headers=headers,
                                      content_type='application/json')
            self.assertEqual(answer.status_code, 400, body)


if __name__ == '__main__':
    unittest.main()
