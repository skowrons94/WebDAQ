"""
Accounts: who can log in, as what, and what each role is refused.

These are the promises a laboratory installing WebDAQ relies on:

* nothing can be done without a session, on any route, except what is
  deliberately public;
* there is no built-in account: the first administrator is created once, and
  that door then closes;
* a viewer reads and never changes; only an administrator manages accounts;
* an installation can never be left without an administrator;
* a changed password, or a deactivated account, ends the sessions it had;
* an installation that is upgraded keeps the accounts and the run attribution
  it had.
"""

import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)

from app import create_app, db                         # noqa: E402
from app.models.run_metadata import RunMetadata        # noqa: E402
from app.models.user import User                       # noqa: E402
from app.services import accounts                      # noqa: E402
from app.services.accounts import AccountError, LoginThrottle   # noqa: E402
from app.utils import instance                         # noqa: E402
from app.utils.jwt_utils import ACTING_GETS, PUBLIC_ENDPOINTS, VIEWER_MAY_POST  # noqa: E402
from config import Config                              # noqa: E402

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASSWORD = 'correct horse battery'


class FreshInstallation(unittest.TestCase):
    """An app whose accounts database is its own, and starts empty."""

    RUN_DB_SETUP = None      # SQL run on the run database before the app is created

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        run_db = os.path.join(self.tmp.name, 'app.db')
        if self.RUN_DB_SETUP:
            con = sqlite3.connect(run_db)
            con.executescript(self.RUN_DB_SETUP)
            con.commit()
            con.close()

        class _Config(Config):
            SQLALCHEMY_DATABASE_URI = 'sqlite:///' + run_db
            SQLALCHEMY_BINDS = {'accounts': 'sqlite:///' + os.path.join(self.tmp.name, 'accounts.db')}
            TESTING = True

        self.app = create_app(_Config)
        with self.app.app_context():
            db.create_all(bind_key=None)     # the run tables (a no-op where they exist)
        self.client = self.app.test_client()
        # One address per test, so the guessing limit of one never meets another.
        accounts.login_throttle._failures.clear()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            for engine in db.engines.values():
                engine.dispose()
        self.tmp.cleanup()

    # ── helpers ──
    def make(self, username, role='operator', password=PASSWORD):
        with self.app.app_context():
            return accounts.create(username, password, role=role).id

    def login(self, username, password=PASSWORD):
        response = self.client.post('/login', json={'username': username, 'password': password})
        self.assertEqual(response.status_code, 200, response.get_json())
        return {'Authorization': f"Bearer {response.get_json()['token']}"}

    def account(self, username):
        with self.app.app_context():
            user = accounts.find(username)
            return None if user is None else user.to_dict()


class SetupTests(FreshInstallation):
    def test_a_new_installation_asks_for_its_first_administrator(self):
        self.assertEqual(self.client.get('/auth/status').get_json(),
                         {'setup_required': True, 'setup_code_required': False})

        created = self.client.post('/auth/setup', json={'username': 'ana', 'password': PASSWORD})
        self.assertEqual(created.status_code, 201, created.get_json())
        self.assertEqual(created.get_json()['role'], 'admin')
        self.assertFalse(self.client.get('/auth/status').get_json()['setup_required'])

        # The session it hands back works straight away.
        auth = {'Authorization': f"Bearer {created.get_json()['token']}"}
        self.assertEqual(self.client.get('/me', headers=auth).get_json()['username'], 'ana')

    def test_setup_closes_once_there_is_an_account(self):
        self.make('ana', 'admin')
        again = self.client.post('/auth/setup', json={'username': 'mallory', 'password': PASSWORD})
        self.assertEqual(again.status_code, 409)
        self.assertIsNone(self.account('mallory'))

    def test_setup_refuses_a_weak_password_or_a_bad_name(self):
        for body in ({'username': 'ana', 'password': 'short'},
                     {'username': 'a', 'password': PASSWORD},
                     {'username': 'ana maria', 'password': PASSWORD},
                     {'username': 'ana'}, {}):
            response = self.client.post('/auth/setup', json=body)
            self.assertEqual(response.status_code, 400, body)
        self.assertTrue(self.client.get('/auth/status').get_json()['setup_required'])

    # From another computer, whoever gets to a new installation first must not
    # become its administrator just by being first.
    ELSEWHERE = {'REMOTE_ADDR': '192.168.1.50'}

    def _code(self):
        with self.app.app_context(), mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.tmp.name}):
            return accounts.setup_code()

    def test_from_another_computer_the_setup_needs_the_code(self):
        with mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.tmp.name}):
            status = self.client.get('/auth/status', environ_base=self.ELSEWHERE).get_json()
            self.assertEqual(status, {'setup_required': True, 'setup_code_required': True})
            for body in ({'username': 'mallory', 'password': PASSWORD},
                         {'username': 'mallory', 'password': PASSWORD, 'setup_code': 'AAAA-AAAA'}):
                refused = self.client.post('/auth/setup', json=body, environ_base=self.ELSEWHERE)
                self.assertEqual(refused.status_code, 403)
                self.assertEqual(refused.get_json()['code'], 'setup_code')
            self.assertIsNone(self.account('mallory'))

            code = self._code()
            # As it is typed: lower case, without the dash.
            typed = code.replace('-', '').lower()
            created = self.client.post('/auth/setup', environ_base=self.ELSEWHERE,
                                       json={'username': 'ana', 'password': PASSWORD, 'setup_code': typed})
            self.assertEqual(created.status_code, 201, created.get_json())
            # Used once: the file is gone with the need for it.
            self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'setup.code')))

    def test_a_declared_proxy_or_a_page_opened_elsewhere_is_never_this_computer(self):
        # A proxy that adds no header makes every visitor look local: declared,
        # nobody is; and a browser says where the page it is on was opened.
        self.assertTrue(accounts.is_this_computer('127.0.0.1', origin='http://localhost:5001'))
        self.assertFalse(accounts.is_this_computer('127.0.0.1', origin='https://daq.example.org'))
        self.assertFalse(accounts.is_this_computer('127.0.0.1', forwarded='for=203.0.113.9'))
        with mock.patch.dict(os.environ, {'WEBDAQ_BEHIND_PROXY': '1', 'WEBDAQ_HOME': self.tmp.name}):
            self.assertFalse(accounts.is_this_computer('127.0.0.1'))
            self.assertTrue(self.client.get('/auth/status').get_json()['setup_code_required'])
            self.assertEqual(self.client.post('/auth/setup', json={'username': 'mallory',
                                                                  'password': PASSWORD}).status_code, 403)
            # Wrong passwords are counted per visitor, not all against the proxy.
            # ...by the address the proxy itself added: the last one. What comes
            # before it is whatever the client sent.
            self.assertEqual(accounts.client_address('127.0.0.1', '6.6.6.6, 203.0.113.9'), '203.0.113.9')
        self.assertEqual(accounts.client_address('127.0.0.1', '203.0.113.9'), '127.0.0.1')
        with mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.tmp.name}):
            refused = self.client.post('/auth/setup', json={'username': 'mallory', 'password': PASSWORD},
                                       headers={'Origin': 'https://daq.example.org'})
        self.assertEqual(refused.status_code, 403)

    def test_a_request_through_a_proxy_is_never_this_computer(self):
        self.assertTrue(accounts.is_this_computer('127.0.0.1'))
        self.assertTrue(accounts.is_this_computer('::1'))
        self.assertFalse(accounts.is_this_computer('127.0.0.1', forwarded_for='203.0.113.9'))
        self.assertFalse(accounts.is_this_computer('192.168.1.50'))
        self.assertFalse(accounts.is_this_computer(None))
        with mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.tmp.name}):
            refused = self.client.post('/auth/setup', json={'username': 'mallory', 'password': PASSWORD},
                                       headers={'X-Forwarded-For': '203.0.113.9'})
        self.assertEqual(refused.status_code, 403)

    def test_guessing_the_code_is_slowed_down(self):
        with mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.tmp.name}):
            answers = [self.client.post('/auth/setup', environ_base=self.ELSEWHERE,
                                        json={'username': 'mallory', 'password': PASSWORD,
                                              'setup_code': f'{n:08d}'}).status_code
                       for n in range(LoginThrottle.MAX_FAILURES + 1)]
        self.assertEqual(answers, [403] * LoginThrottle.MAX_FAILURES + [429])

    def test_there_is_no_built_in_account(self):
        for username, password in (('luna', 'assergi'), ('admin', 'admin')):
            response = self.client.post('/login', json={'username': username, 'password': password})
            self.assertEqual(response.status_code, 401)

    def test_anyone_registering_themselves_is_gone(self):
        response = self.client.post('/register', json={'username': 'mallory', 'email': 'm@x.org',
                                                       'password': PASSWORD})
        self.assertIn(response.status_code, (404, 405))      # no such address any more


class LoginTests(FreshInstallation):
    def test_login_says_who_and_what(self):
        self.make('ana', 'admin')
        body = self.client.post('/login', json={'username': 'ana', 'password': PASSWORD}).get_json()
        self.assertEqual((body['username'], body['role'], body['default_password']),
                         ('ana', 'admin', False))

    def test_the_name_is_matched_whatever_its_capitals(self):
        self.make('Ana')
        self.login('ana')
        with self.app.app_context(), self.assertRaises(AccountError):
            accounts.create('ANA', PASSWORD)

    def test_wrong_name_and_wrong_password_look_the_same_a_switched_off_account_is_told(self):
        self.make('ana', 'admin')
        gone = self.make('bruno')
        with self.app.app_context():
            accounts.update(db.session.get(User, gone), active=False)
        answers = [self.client.post('/login', json=body) for body in (
            {'username': 'nobody', 'password': PASSWORD},
            {'username': 'ana', 'password': 'not the password'},
            {'username': 'bruno', 'password': 'not the password'})]
        self.assertEqual([a.status_code for a in answers], [401, 401, 401])
        self.assertEqual(len({a.get_json()['message'] for a in answers}), 1)
        # Only with the right password is it said that the account is off.
        told = self.client.post('/login', json={'username': 'bruno', 'password': PASSWORD})
        self.assertEqual(told.status_code, 403)
        self.assertIn('switched off', told.get_json()['message'])

    def test_a_body_that_is_not_what_was_asked_for_is_a_400(self):
        for body in (None, [], 'text', {'username': 'ana'}, {'password': 'x'}):
            self.assertEqual(self.client.post('/login', json=body).status_code, 400, body)

    def test_guessing_is_slowed_down_and_a_good_login_is_not(self):
        self.make('ana')
        for _ in range(LoginThrottle.MAX_FAILURES):
            self.assertEqual(self.client.post(
                '/login', json={'username': 'ana', 'password': 'guess'}).status_code, 401)
        refused = self.client.post('/login', json={'username': 'ana', 'password': PASSWORD})
        self.assertEqual(refused.status_code, 429)
        self.assertGreater(int(refused.headers['Retry-After']), 0)
        # Another account from the same address is not held up by it.
        self.make('bruno')
        self.login('bruno')

    def test_the_limit_forgets_after_its_window_and_after_a_success(self):
        now = [0.0]
        throttle = LoginThrottle(clock=lambda: now[0])
        for _ in range(LoginThrottle.MAX_FAILURES):
            throttle.failed('10.0.0.1', 'Ana')
        self.assertGreater(throttle.retry_after('10.0.0.1', 'ana'), 0)
        self.assertEqual(throttle.retry_after('10.0.0.2', 'ana'), 0)   # another address
        now[0] = LoginThrottle.WINDOW_S + 1
        self.assertEqual(throttle.retry_after('10.0.0.1', 'ana'), 0)

        for _ in range(LoginThrottle.MAX_FAILURES - 1):
            throttle.failed('10.0.0.1', 'ana')
        throttle.succeeded('10.0.0.1', 'ana')
        throttle.failed('10.0.0.1', 'ana')
        self.assertEqual(throttle.retry_after('10.0.0.1', 'ana'), 0)


class ClosedByDefaultTests(FreshInstallation):
    def _url(self, rule):
        values = {}
        for name in rule.arguments:
            converter = rule._converters[name].__class__.__name__
            values[name] = 1 if converter in ('IntegerConverter', 'FloatConverter') else 'x'
        with self.app.test_request_context():
            from flask import url_for
            return url_for(rule.endpoint, **values)

    def test_every_route_needs_a_session_unless_listed_as_public(self):
        checked = 0
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in PUBLIC_ENDPOINTS:
                continue
            for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
                response = self.client.open(self._url(rule), method=method)
                self.assertEqual(response.status_code, 401,
                                 f'{method} {rule.rule} ({rule.endpoint}) answered without a session')
                checked += 1
        self.assertGreater(checked, 200)    # the whole surface, not a handful

    def test_the_public_list_is_only_what_it_says(self):
        self.assertEqual(PUBLIC_ENDPOINTS, {'auth.login', 'auth.status', 'auth.setup', 'auth.register',
                                            'experiment.run_active', 'site.get_site', 'site.get_logo', 'static',
                                            'ui.page', 'ui.healthz', 'ui.server_status', 'ui.server_control',
                                            'ui.read_cache', 'ui.write_cache'})

    def test_a_session_signed_with_the_key_that_used_to_be_in_the_source_is_refused(self):
        import jwt as pyjwt
        self.make('ana', 'admin')
        forged = pyjwt.encode({'sub': '1', 'type': 'access', 'fresh': False, 'jti': 'x',
                               'iat': 0, 'nbf': 0},
                              'jwt-secret-string-that-is-at-least-32-bytes-long', algorithm='HS256')
        response = self.client.get('/me', headers={'Authorization': f'Bearer {forged}'})
        self.assertIn(response.status_code, (401, 422))

    def test_the_names_in_the_guard_are_routes_that_exist(self):
        # A renamed view would silently drop out of these lists.
        endpoints = {rule.endpoint for rule in self.app.url_map.iter_rules()}
        for name in ACTING_GETS | VIEWER_MAY_POST | (PUBLIC_ENDPOINTS - {'static'}):
            self.assertIn(name, endpoints)


class RoleTests(FreshInstallation):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('olga', 'operator')
        self.make('victor', 'viewer')
        self.admin, self.operator, self.viewer = (self.login(n) for n in ('ana', 'olga', 'victor'))

    def test_a_viewer_reads(self):
        for url in ('/me', '/experiment/get_run_metadata', '/experiment/run_active'):
            self.assertEqual(self.client.get(url, headers=self.viewer).status_code, 200, url)

    def test_a_viewer_changes_nothing(self):
        for method, url in (('POST', '/experiment/start_run'), ('POST', '/experiment/stop_run'),
                            ('POST', '/experiment/add_note'), ('POST', '/users'),
                            ('POST', '/current/connect'), ('POST', '/digitizer/polarity/0/1')):
            response = self.client.open(url, method=method, headers=self.viewer, json={})
            self.assertEqual(response.status_code, 403, f'{method} {url}')
            self.assertEqual(response.get_json()['code'], 'read_only')

    def test_every_route_that_is_not_a_read_refuses_a_viewer(self):
        allowed = VIEWER_MAY_POST | PUBLIC_ENDPOINTS
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in allowed:
                continue
            for method in sorted(rule.methods - {'GET', 'HEAD', 'OPTIONS'}):
                url = ClosedByDefaultTests._url(self, rule)
                response = self.client.open(url, method=method, headers=self.viewer, json={})
                self.assertEqual(response.status_code, 403, f'{method} {rule.rule}')

    def test_an_operator_is_not_held_back_by_the_viewer_rule(self):
        # 400 for the missing fields: the request got as far as the route.
        response = self.client.post('/experiment/append_run_note', headers=self.operator, json={})
        self.assertEqual(response.status_code, 400)

    def test_only_an_administrator_manages_accounts(self):
        for auth in (self.operator, self.viewer):
            self.assertEqual(self.client.get('/users', headers=auth).status_code, 403)
        response = self.client.post('/users', headers=self.operator,
                                    json={'username': 'mallory', 'password': PASSWORD, 'role': 'admin'})
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.account('mallory'))

    def test_whether_a_session_may_operate_can_be_asked(self):
        ask = lambda auth, role: self.client.get(f'/protected?role={role}', headers=auth).status_code
        self.assertEqual([ask(self.viewer, 'operator'), ask(self.operator, 'operator'),
                          ask(self.admin, 'operator'), ask(self.operator, 'admin')],
                         [403, 200, 200, 403])
        self.assertEqual(self.client.get('/protected', headers=self.viewer).status_code, 200)
        self.assertEqual(ask(self.admin, 'emperor'), 400)

    def test_a_viewer_can_change_their_own_password(self):
        response = self.client.post('/me/password', headers=self.viewer,
                                    json={'current_password': PASSWORD, 'new_password': PASSWORD + '!'})
        self.assertEqual(response.status_code, 200, response.get_json())


class ManagingAccountsTests(FreshInstallation):
    def setUp(self):
        super().setUp()
        self.ana = self.make('ana', 'admin')
        self.admin = self.login('ana')

    def test_create_list_change_and_remove(self):
        created = self.client.post('/users', headers=self.admin,
                                   json={'username': 'olga', 'password': PASSWORD})
        self.assertEqual(created.status_code, 201, created.get_json())
        olga = created.get_json()['user']
        self.assertEqual((olga['role'], olga['active']), ('operator', True))   # the default
        self.assertNotIn('password_hash', olga)

        listing = self.client.get('/users', headers=self.admin).get_json()
        self.assertEqual([u['username'] for u in listing['users']], ['ana', 'olga'])
        self.assertEqual(listing['roles'], ['viewer', 'operator', 'admin'])

        changed = self.client.patch(f"/users/{olga['id']}", headers=self.admin, json={'role': 'viewer'})
        self.assertEqual(changed.get_json()['user']['role'], 'viewer')

        self.assertEqual(self.client.delete(f"/users/{olga['id']}", headers=self.admin).status_code, 200)
        self.assertIsNone(self.account('olga'))
        self.assertEqual(self.client.delete(f"/users/{olga['id']}", headers=self.admin).status_code, 404)

    def test_what_is_refused_when_creating(self):
        post = lambda body: self.client.post('/users', headers=self.admin, json=body).status_code
        self.assertEqual(post({'username': 'ana', 'password': PASSWORD}), 409)       # taken
        self.assertEqual(post({'username': 'olga', 'password': 'short'}), 400)
        self.assertEqual(post({'username': 'olga', 'password': PASSWORD, 'role': 'root'}), 400)
        self.assertEqual(post({'username': '../x', 'password': PASSWORD}), 400)
        self.assertIsNone(self.account('olga'))

    def test_the_last_administrator_cannot_be_lost(self):
        for body in ({'role': 'operator'}, {'active': False}):
            response = self.client.patch(f'/users/{self.ana}', headers=self.admin, json=body)
            self.assertEqual(response.status_code, 409, body)
        self.assertEqual(self.client.delete(f'/users/{self.ana}', headers=self.admin).status_code, 409)
        self.assertEqual((self.account('ana')['role'], self.account('ana')['active']), ('admin', True))

    def test_a_deactivated_administrator_does_not_count_as_one(self):
        bruno = self.make('bruno', 'admin')
        self.assertEqual(self.client.patch(f'/users/{bruno}', headers=self.admin,
                                           json={'active': False}).status_code, 200)
        response = self.client.patch(f'/users/{self.ana}', headers=self.admin, json={'role': 'operator'})
        self.assertEqual(response.status_code, 409)

    def test_with_a_second_administrator_the_first_can_step_down(self):
        self.make('bruno', 'admin')
        response = self.client.patch(f'/users/{self.ana}', headers=self.admin, json={'role': 'operator'})
        self.assertEqual(response.status_code, 200)
        # ...and from then on is one no longer.
        self.assertEqual(self.client.get('/users', headers=self.admin).status_code, 403)

    def test_one_does_not_remove_oneself(self):
        self.make('bruno', 'admin')
        self.assertEqual(self.client.delete(f'/users/{self.ana}', headers=self.admin).status_code, 409)

    def test_deactivating_ends_the_sessions_and_the_logins(self):
        olga = self.make('olga')
        session = self.login('olga')
        self.client.patch(f'/users/{olga}', headers=self.admin, json={'active': False})
        self.assertEqual(self.client.get('/me', headers=session).status_code, 401)
        # Refused, and told why (the password was right).
        self.assertEqual(self.client.post('/login', json={'username': 'olga',
                                                          'password': PASSWORD}).status_code, 403)
        self.client.patch(f'/users/{olga}', headers=self.admin, json={'active': True})
        self.assertEqual(self.client.get('/me', headers=session).status_code, 200)

    def test_removing_an_account_ends_its_sessions(self):
        olga = self.make('olga')
        session = self.login('olga')
        self.client.delete(f'/users/{olga}', headers=self.admin)
        self.assertEqual(self.client.get('/me', headers=session).status_code, 401)

    def test_a_removed_accounts_session_is_not_the_next_accounts(self):
        # SQLite hands a new account the row number of the one removed before it.
        victor = self.make('victor', 'viewer')
        old_session = self.login('victor')
        self.client.delete(f'/users/{victor}', headers=self.admin)
        carol = self.make('carol', 'admin')
        self.assertEqual(carol, victor, 'the row number is expected to be reused')
        self.assertEqual(self.client.get('/me', headers=old_session).status_code, 401)
        self.assertEqual(self.client.get('/users', headers=old_session).status_code, 401)
        self.assertEqual(self.client.get('/me', headers=self.login('carol')).get_json()['username'], 'carol')

    def test_two_administrators_cannot_demote_each_other_into_none(self):
        import threading
        bruno = self.make('bruno', 'admin')
        other = self.login('bruno')
        answers = []

        def demote(target, auth):
            with self.app.test_client() as client:
                answers.append(client.patch(f'/users/{target}', headers=auth,
                                            json={'role': 'operator'}).status_code)
        threads = [threading.Thread(target=demote, args=(bruno, self.admin)),
                   threading.Thread(target=demote, args=(self.ana, other))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(answers)[0], 200)
        with self.app.app_context():
            self.assertGreaterEqual(User.query.filter_by(role='admin', active=True).count(), 1)

    def test_wrong_types_are_refusals_not_server_errors(self):
        olga = self.make('olga')
        for method, url, body in (
                ('POST', '/me/password', {'current_password': 5, 'new_password': 'another long one'}),
                ('POST', '/me/password', {'current_password': ['x'], 'new_password': 'another long one'}),
                ('POST', '/users', {'username': 'pat', 'password': PASSWORD, 'email': 5}),
                ('PATCH', f'/users/{olga}', {'email': 5}),
                ('PATCH', '/users/999999999999999999999999999999', {'role': 'viewer'}),
                ('DELETE', '/users/999999999999999999999999999999', None)):
            response = self.client.open(url, method=method, headers=self.admin, json=body)
            self.assertIn(response.status_code, (400, 403, 404, 405), f'{method} {url} {body}')

    def test_a_reset_password_ends_the_sessions_and_the_old_password(self):
        olga = self.make('olga')
        session = self.login('olga')
        response = self.client.patch(f'/users/{olga}', headers=self.admin, json={'password': 'a new one for olga'})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(self.client.get('/me', headers=session).status_code, 401)
        self.assertEqual(self.client.post('/login', json={'username': 'olga',
                                                          'password': PASSWORD}).status_code, 401)
        self.login('olga', 'a new one for olga')

    def test_changing_ones_own_password(self):
        other_browser = self.login('ana')
        wrong = self.client.post('/me/password', headers=self.admin,
                                 json={'current_password': 'not it', 'new_password': 'another long one'})
        self.assertEqual(wrong.status_code, 403)
        weak = self.client.post('/me/password', headers=self.admin,
                                json={'current_password': PASSWORD, 'new_password': 'short'})
        self.assertEqual(weak.status_code, 400)

        changed = self.client.post('/me/password', headers=self.admin,
                                   json={'current_password': PASSWORD, 'new_password': 'another long one'})
        self.assertEqual(changed.status_code, 200, changed.get_json())
        # This browser carries on with the session it is handed; the other one is out.
        carried_on = {'Authorization': f"Bearer {changed.get_json()['token']}"}
        self.assertEqual(self.client.get('/me', headers=carried_on).status_code, 200)
        self.assertEqual(self.client.get('/me', headers=self.admin).status_code, 401)
        self.assertEqual(self.client.get('/me', headers=other_browser).status_code, 401)
        self.login('ana', 'another long one')


class UpgradedInstallationTests(FreshInstallation):
    """A measurement directory from before accounts were installation-wide."""

    from werkzeug.security import generate_password_hash as _hash
    RUN_DB_SETUP = f"""
        CREATE TABLE user (id INTEGER NOT NULL PRIMARY KEY, username VARCHAR(64),
                           email VARCHAR(120), password_hash VARCHAR(128));
        INSERT INTO user VALUES (1, 'luna', 'luna@local', '{_hash('assergi')}');
        INSERT INTO user VALUES (2, 'shift', NULL, '{_hash('whatever it was')}');
        CREATE TABLE run_metadata (id INTEGER NOT NULL PRIMARY KEY, run_number INTEGER,
            start_time DATETIME, end_time DATETIME, notes TEXT, accumulated_charge FLOAT,
            target_name VARCHAR(64), terminal_voltage FLOAT, probe_voltage FLOAT,
            run_type VARCHAR(64), flag VARCHAR(32), user_id INTEGER, board_info TEXT,
            software_versions TEXT, sync_mode VARCHAR(32), username VARCHAR(64),
            parameters TEXT, identifier VARCHAR(36), doi VARCHAR(255), stopped_by VARCHAR(64));
        INSERT INTO run_metadata (id, run_number, user_id) VALUES (1, 41, 2);
        INSERT INTO run_metadata (id, run_number, user_id, username) VALUES (2, 42, 2, 'renamed since');
        INSERT INTO run_metadata (id, run_number) VALUES (3, 43);
    """

    def test_the_accounts_it_had_still_log_in_and_are_administrators(self):
        self.assertFalse(self.client.get('/auth/status').get_json()['setup_required'])
        body = self.client.post('/login', json={'username': 'luna', 'password': 'assergi'}).get_json()
        self.assertEqual(body['role'], 'admin')
        self.login('shift', 'whatever it was')

    def test_the_published_password_is_pointed_out(self):
        body = self.client.post('/login', json={'username': 'luna', 'password': 'assergi'}).get_json()
        self.assertTrue(body['default_password'])
        self.assertFalse(self.client.post('/login', json={
            'username': 'shift', 'password': 'whatever it was'}).get_json()['default_password'])

    def test_they_are_taken_over_once_not_on_every_start(self):
        with self.app.app_context():
            accounts.delete(accounts.find('shift'))
            self.assertEqual(accounts.ensure_ready(self.app), [])
            self.assertIsNone(accounts.find('shift'))

    def test_old_runs_keep_the_name_of_who_started_them(self):
        # 41: only an id, into the old table. Today's account 2 is someone else
        # in general — the name must come from the run database.
        auth = self.login('luna', 'assergi')
        runs = {r['run_number']: r for r in
                self.client.get('/experiment/get_run_metadata', headers=auth).get_json()}
        self.assertEqual(runs[41]['username'], 'shift')
        self.assertEqual(runs[42]['username'], 'renamed since')
        self.assertIsNone(runs[43]['username'])
        self.assertEqual(self.client.get('/experiment/get_run_metadata/41', headers=auth)
                         .get_json()['username'], 'shift')


class RunOwnerTests(FreshInstallation):
    def test_a_run_carries_its_name_after_the_account_is_gone(self):
        with self.app.app_context():
            olga = accounts.create('olga', PASSWORD)
            db.session.add(RunMetadata(run_number=7, user_id=olga.id, username=olga.username))
            db.session.commit()
            accounts.delete(olga)
            self.assertEqual(accounts.run_username(RunMetadata.query.filter_by(run_number=7).first()),
                             'olga')


class MigrationTests(unittest.TestCase):
    def test_the_migration_names_the_runs_already_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'app.db')
            con = sqlite3.connect(path)
            con.executescript("""
                CREATE TABLE user (id INTEGER NOT NULL PRIMARY KEY, username VARCHAR(64),
                                   email VARCHAR(120), password_hash VARCHAR(128));
                INSERT INTO user VALUES (1, 'luna', NULL, 'x');
                CREATE TABLE run_metadata (id INTEGER NOT NULL PRIMARY KEY, run_number INTEGER,
                    start_time DATETIME, end_time DATETIME, notes TEXT, accumulated_charge FLOAT,
                    target_name VARCHAR(64), terminal_voltage FLOAT, probe_voltage FLOAT,
                    run_type VARCHAR(64), flag VARCHAR(32), user_id INTEGER, board_info TEXT,
                    software_versions TEXT, sync_mode VARCHAR(32));
                INSERT INTO run_metadata (id, run_number, user_id) VALUES (1, 41, 1);
                INSERT INTO run_metadata (id, run_number) VALUES (2, 42);
                CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY);
                INSERT INTO alembic_version VALUES ('b1c4e7a90f31');
            """)
            con.commit()
            con.close()
            env = dict(os.environ, DATABASE_URL=f'sqlite:///{path}', TEST_FLAG='True')
            res = subprocess.run([sys.executable, os.path.join(SERVER_DIR, 'scripts', 'ensure_db.py'),
                                  os.path.join(SERVER_DIR, 'migrations')],
                                 env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            con = sqlite3.connect(path)
            rows = con.execute('SELECT run_number, username FROM run_metadata ORDER BY run_number').fetchall()
            con.close()
            self.assertEqual(rows, [(41, 'luna'), (42, None)])


class SessionKeyTests(unittest.TestCase):
    def test_the_key_is_generated_once_and_kept_private(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'WEBDAQ_HOME': tmp}):
            first = instance.secret_key()
            self.assertGreaterEqual(len(first), 64)
            self.assertEqual(instance.secret_key(), first)
            path = os.path.join(tmp, 'secret.key')
            if os.name == 'posix':
                self.assertEqual(os.stat(path).st_mode & 0o077, 0)
            # A file cut short by a crash, or holding something else, is
            # replaced, not used and not a crash.
            for damaged in (b'', b'short', b'\xff\xfe not a key at all, but long enough to pass a length check'):
                with open(path, 'wb') as f:
                    f.write(damaged)
                replaced = instance.secret_key()
                self.assertRegex(replaced, r'^[0-9a-f]{64}$')
                self.assertEqual(instance.secret_key(), replaced)

    def test_two_installations_do_not_share_a_key(self):
        keys = set()
        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'WEBDAQ_HOME': tmp}):
                keys.add(instance.secret_key())
        self.assertEqual(len(keys), 2)

    def test_nothing_in_the_configuration_is_a_key(self):
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop('SECRET_KEY', None)
            os.environ.pop('JWT_SECRET_KEY', None)
            import importlib
            import config
            fresh = importlib.reload(config)
            try:
                self.assertIsNone(fresh.Config.SECRET_KEY)
                self.assertIsNone(fresh.Config.JWT_SECRET_KEY)
            finally:
                importlib.reload(config)


class TerminalToolTests(unittest.TestCase):
    """scripts/users.py: the way in when the page cannot be used."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, *args, password=None):
        env = dict(os.environ, WEBDAQ_HOME=self.tmp.name)
        env.pop('WEBDAQ_ACCOUNTS_DATABASE_URL', None)
        return subprocess.run([sys.executable, os.path.join(SERVER_DIR, 'scripts', 'users.py'), *args],
                              env=env, input=(password + '\n') if password is not None else None,
                              capture_output=True, text=True, timeout=120)

    def test_the_first_account_is_an_administrator_the_next_an_operator(self):
        self.assertEqual(self.run_tool('add', 'ana', password=PASSWORD).returncode, 0)
        self.assertEqual(self.run_tool('add', 'olga', password=PASSWORD).returncode, 0)
        listing = self.run_tool('list').stdout
        self.assertRegex(listing, r'ana\s+admin')
        self.assertRegex(listing, r'olga\s+operator')

    def test_a_forgotten_password_is_replaced(self):
        self.run_tool('add', 'ana', password=PASSWORD)
        self.assertEqual(self.run_tool('passwd', 'ana', password='the replacement one').returncode, 0)
        env_patch = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.tmp.name})
        with env_patch:
            import sqlite3 as _sqlite
            from werkzeug.security import check_password_hash
            con = _sqlite.connect(os.path.join(self.tmp.name, 'accounts.db'))
            stored, version = con.execute(
                'SELECT password_hash, session_version FROM user WHERE username = "ana"').fetchone()
            con.close()
        self.assertTrue(check_password_hash(stored, 'the replacement one'))
        self.assertEqual(version, 1)      # the sessions it had are ended

    def test_it_refuses_what_the_page_refuses(self):
        self.run_tool('add', 'ana', password=PASSWORD)
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        first = subprocess.run([sys.executable, os.path.join(SERVER_DIR, 'scripts', 'users.py'),
                                'add', 'victor', '--role', 'viewer'],
                               env=dict(os.environ, WEBDAQ_HOME=empty.name), input=PASSWORD + '\n',
                               capture_output=True, text=True, timeout=120)
        self.assertEqual(first.returncode, 1, 'the first account must be an administrator')
        for args, password in ((('add', 'bo'), PASSWORD), (('add', 'olga'), 'short'),
                               (('add', 'ana'), PASSWORD), (('role', 'ana', 'viewer'), None),
                               (('deactivate', 'ana'), None), (('remove', 'ana'), None),
                               (('passwd', 'nobody'), PASSWORD)):
            result = self.run_tool(*args, password=password)
            self.assertEqual(result.returncode, 1, args)
            self.assertTrue(result.stderr.strip())      # it says why


if __name__ == '__main__':
    unittest.main()
