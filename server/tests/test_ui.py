"""
The DAQ server serving its own pages (routes/ui.py).

* With a build of the pages, every address the DAQ's routes do not claim is a
  page, a file of the build, or a 404 — never a file from outside it.
* The DAQ's own routes are not shadowed, and stay closed without a session.
* The addresses the pages ask their web server for answer the same way here,
  except that this server cannot be started or stopped from a page.
* Without a build, the server behaves as it always did.
"""

import gzip
import os
import time
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app                              # noqa: E402
from app.routes import ui                               # noqa: E402
from app.utils.jwt_utils import generate_token          # noqa: E402

BIG = 'x' * 5000


class WithABuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = os.path.join(cls.tmp.name, 'out')
        files = {
            'index.html': '<html>home</html>',
            'dashboard.html': '<html>dashboard ' + BIG + '</html>',
            'dashboard.txt': 'rsc',
            '404.html': '<html>not found page</html>',
            'auth/login.html': '<html>login</html>',
            'logbook/run.html': '<html>run</html>',
            '_next/static/chunks/app-abc123.js': 'console.log("chunk");' + BIG,
            'api/jsroot': '// jsroot ' + BIG,
            'favicon.ico': 'icon',
        }
        for name, content in files.items():
            path = os.path.join(cls.out, *name.split('/'))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                f.write(content)
        with open(os.path.join(cls.tmp.name, 'secret.txt'), 'w') as f:
            f.write('outside the build')
        cls.env = mock.patch.dict(os.environ, {'WEBDAQ_UI_DIR': cls.out})
        cls.env.start()
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.viewer = {'Authorization': f"Bearer {generate_token(test_account('viewer'))}"}
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.tmp.cleanup()

    def html(self, url, **kwargs):
        return self.client.get(url, headers={'Accept': 'text/html'}, **kwargs)

    def test_pages_are_served_by_their_address_without_a_session(self):
        for url, text in (('/', 'home'), ('/dashboard', 'dashboard'), ('/dashboard/', 'dashboard'),
                          ('/auth/login', 'login'), ('/logbook/run?n=41', 'run')):
            response = self.html(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertIn(text, response.get_data(as_text=True), url)
            self.assertEqual(response.headers['Cache-Control'], 'no-cache', url)

    def test_files_of_the_build_are_cached_for_good_and_compressed(self):
        response = self.client.get('/_next/static/chunks/app-abc123.js', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('immutable', response.headers['Cache-Control'])
        self.assertEqual(response.headers['Content-Encoding'], 'gzip')
        self.assertIn('javascript', response.headers['Content-Type'])
        self.assertTrue(gzip.decompress(response.get_data()).startswith(b'console.log'))
        # A client that does not take gzip gets the file as it is.
        plain = self.client.get('/_next/static/chunks/app-abc123.js')
        self.assertNotIn('Content-Encoding', plain.headers)
        self.assertTrue(plain.get_data().startswith(b'console.log'))

    def test_jsroot_is_served_as_a_script(self):
        response = self.client.get('/api/jsroot')
        self.assertEqual(response.status_code, 200)
        self.assertIn('javascript', response.headers['Content-Type'])

    def test_an_old_run_address_is_sent_to_the_new_one(self):
        response = self.html('/logbook/41')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/logbook/run?n=41'))

    def test_what_is_not_there_is_a_404_page_for_a_browser_and_json_for_a_program(self):
        page = self.html('/no/such/page')
        self.assertEqual(page.status_code, 404)
        self.assertIn('not found page', page.get_data(as_text=True))
        program = self.client.get('/experiment/no_such_route')
        self.assertEqual(program.status_code, 404)
        self.assertEqual(program.get_json(), {'message': 'Not found'})

    def test_nothing_outside_the_build_is_served(self):
        for url in ('/../secret.txt', '/..%2fsecret.txt', '/%2e%2e/secret.txt', '/_next/../../secret.txt',
                    '/auth/../../secret.txt'):
            response = self.client.get(url)
            self.assertNotIn('outside the build', response.get_data(as_text=True), url)
            self.assertIn(response.status_code, (404, 308, 301), url)

    def test_the_daq_routes_are_not_shadowed_and_stay_closed(self):
        self.assertEqual(self.client.get('/experiment/get_run_metadata').status_code, 401)
        self.assertEqual(self.client.get('/stats/paths').status_code, 401)
        self.assertEqual(self.client.get('/experiment/get_run_metadata', headers=self.auth).status_code, 200)
        self.assertEqual(self.client.get('/experiment/run_active').status_code, 200)
        self.assertIn('setup_required', self.client.get('/auth/status').get_json())

    def test_the_page_is_told_the_server_runs_and_where(self):
        status = self.client.get('/api/server-control').get_json()
        self.assertTrue(status['running'])
        self.assertEqual(status['currentDirectory'], os.getcwd())
        self.assertNotIn('log', status)
        # Says only "the same server as a moment ago", for a page that lost it.
        self.assertRegex(status['instance'], r'^[0-9a-f]{16}$')
        self.assertEqual(self.client.get('/api/server-control').get_json()['instance'], status['instance'])
        # Nothing is started from a page.
        self.assertEqual(self.client.post('/api/server-control', json={'action': 'start'}).status_code, 400)

    def test_nobody_stops_it_from_a_page(self):
        stopped = []
        with mock.patch.object(ui, 'shutdown', lambda: stopped.append(True)):
            for headers in ({}, self.viewer, self.auth):
                answer = self.client.post('/api/server-control', json={'action': 'stop'}, headers=headers)
                self.assertEqual(answer.status_code, 401)
                self.assertIn('DAQ computer', answer.get_json()['error'])
            time.sleep(0.7)
        self.assertEqual(stopped, [])

    def test_whether_it_answers_is_asked_without_a_session_and_says_nothing(self):
        answer = self.client.get('/healthz')
        self.assertEqual((answer.status_code, answer.get_data(as_text=True)), (200, 'ok\n'))
        self.assertEqual(answer.headers['Cache-Control'], 'no-store')
        from app.services import audit
        from app.utils.jwt_utils import PUBLIC_ENDPOINTS
        self.assertIn('ui.healthz', PUBLIC_ENDPOINTS)
        self.assertFalse(audit.should_record('ui.healthz', 'GET'))

    def test_the_working_directories_of_the_launcher_are_gone(self):
        self.assertEqual(self.client.get('/api/cache?type=working-directories', headers=self.auth).status_code, 400)
        self.assertEqual(self.client.post('/api/cache', headers=self.auth,
                                          json={'type': 'working-directories', 'data': {'directories': []}}
                                          ).status_code, 400)

    def test_the_log_is_for_an_operator(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = os.path.join(tmp, 'server.log')
            with open(log, 'w') as f:
                f.write('first line\nlast line\n')
            with mock.patch.dict(os.environ, {'WEBDAQ_LOG_FILE': log}):
                self.assertEqual(self.client.get('/api/server-control?logs=1').status_code, 401)
                self.assertEqual(self.client.get('/api/server-control?logs=1', headers=self.viewer).status_code, 401)
                body = self.client.get('/api/server-control?logs=1', headers=self.auth).get_json()
        self.assertIn('last line', body['log'])
        self.assertFalse(body['truncated'])

    def test_a_body_that_is_not_an_object_is_not_a_server_error(self):
        for body in ([1], 'x', 5, None):
            self.assertEqual(self.client.post('/api/server-control', json=body).status_code, 400, body)

    def test_view_preferences_are_read_with_a_login_and_saved_by_an_operator(self):
        self.assertEqual(self.client.get('/api/cache?type=wave-config').status_code, 401)
        got = self.client.get('/api/cache?type=wave-config', headers=self.viewer).get_json()
        self.assertEqual(got, {'success': True, 'data': {'selectedWaveform': {}}})
        body = {'type': 'wave-config', 'data': {'selectedWaveform': {'0': 2}}}
        self.assertEqual(self.client.post('/api/cache', json=body).status_code, 401)
        self.assertEqual(self.client.post('/api/cache', json=body, headers=self.viewer).status_code, 403)
        self.assertEqual(self.client.post('/api/cache', json=body, headers=self.auth).status_code, 200)
        self.assertEqual(self.client.get('/api/cache?type=wave-config', headers=self.auth).get_json()['data'],
                         {'selectedWaveform': {'0': 2}})
        for bad in ({'type': '../../etc/passwd', 'data': {}}, {'type': 'wave-config', 'data': 'x'}, {},
                    [1], 'x', {'type': ['wave-config'], 'data': {}}):
            self.assertEqual(self.client.post('/api/cache', json=bad, headers=self.auth).status_code, 400, bad)
        self.assertEqual(self.client.get('/api/cache?type=../../secret', headers=self.auth).status_code, 400)


class WithoutABuild(unittest.TestCase):
    def test_the_server_does_not_pretend_to_have_pages(self):
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, {'WEBDAQ_UI_DIR': empty}):
            self.assertIsNone(ui.ui_dir())
            client = create_app().test_client()
            self.assertEqual(client.get('/', headers={'Accept': 'text/html'}).status_code, 404)
            self.assertEqual(client.get('/dashboard').status_code, 404)
            # The DAQ's routes are as they were.
            self.assertEqual(client.get('/experiment/run_active').status_code, 200)
            self.assertEqual(client.get('/experiment/get_run_metadata').status_code, 401)


if __name__ == '__main__':
    unittest.main()


class MalformedRequestTests(unittest.TestCase):
    """A request no page would send is refused; it is never a server error."""

    @classmethod
    def setUpClass(cls):
        from app import create_app, db
        from app.services import accounts
        from app.utils.jwt_utils import generate_token
        cls.app = create_app()
        with cls.app.app_context():
            db.create_all()
            user = accounts.find('malformed') or accounts.create('malformed', 'a long password 1', role='admin')
            cls.auth = {'Authorization': 'Bearer ' + generate_token(user)}
        cls.client = cls.app.test_client()

    def post(self, url, body):
        return self.client.post(url, json=body, headers=self.auth)

    def test_a_body_that_is_not_an_object_is_refused_everywhere(self):
        for url in ('/experiment/add_note', '/experiment/remove_board', '/experiment/set_save_data',
                    '/experiment/update_run_flag', '/histograms/rebin', '/notifications/settings',
                    '/elog/settings', '/stats/sampling'):
            for body in ([], 'x', 5):
                response = self.post(url, body)
                self.assertEqual(response.status_code, 400, (url, body))
                self.assertIn('JSON object', response.get_json()['message'])

    def test_missing_fields_are_refused(self):
        for url in ('/experiment/add_note', '/experiment/remove_board', '/experiment/set_save_data',
                    '/experiment/update_run_flag'):
            self.assertEqual(self.post(url, {}).status_code, 400, url)

    def test_a_run_number_no_database_holds_is_refused(self):
        for url, body in (('/experiment/add_note', {'note': 'x'}),
                          ('/experiment/append_run_note', {'text': 'x'}),
                          ('/experiment/update_run_notes', {'notes': 'x'}),
                          ('/experiment/add_run_metadata', {})):
            for number in (10**30, -1, 'x', True, 1.5):
                response = self.post(url, dict(body, run_number=number))
                self.assertEqual(response.status_code, 400, (url, number))

    def test_a_path_piece_that_is_not_a_number_is_not_found(self):
        self.assertEqual(self.client.get('/calib/get/x/x/x', headers=self.auth).status_code, 404)
        # A run number that is not one matches no address: 404, or 405 where the
        # same address exists for a GET (the generic register reader).
        self.assertIn(self.client.post('/current/start/x', headers=self.auth).status_code, (404, 405))
        # The digitizer's routes answer -1 to what they cannot use.
        response = self.client.get('/digitizer/polarity/0/x', headers=self.auth)
        self.assertEqual((response.status_code, response.get_json()), (200, -1))
        for url, value in (('/digitizer/polarity/0/x', 1), ('/digitizer/polarity/0/0', 'x'),
                           ('/digitizer/channel/0/x', 1), ('/digitizer/channel/0/0', 7)):
            response = self.client.post(url, headers=self.auth, json={'value': value})
            self.assertEqual(response.status_code, 400, url)
            self.assertIn('message', response.get_json(), url)

    def test_a_board_configuration_must_be_one(self):
        self.assertEqual(self.post('/digitizer/0/config', {'run_number': 'x'}).status_code, 400)
        self.assertEqual(self.post('/digitizer/nope/config', {'registers': {}}).status_code, 404)

    def test_a_request_without_a_body_is_answered_in_json(self):
        response = self.client.post('/stats/paths', headers=self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.get_json())
