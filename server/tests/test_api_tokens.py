"""
API tokens: how a script gets in without a person's password.

What a laboratory relies on when it hands one to a cron job:

* the token is shown once and only its hash is kept;
* it acts as its owner, with a role that is never higher than the owner's and
  never administrator, and "only reads" means that;
* it stops working at once when revoked, when it expires, and when its owner
  is deactivated, removed or demoted below it;
* whatever its role it cannot make tokens, change passwords, manage accounts,
  the installation or the backups, or stop the server;
* guessing is slowed down, and nothing a client can send is a server error;
* the audit trail says which token did what;
* doc/api.md describes routes that exist, and its examples run.
"""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import unittest
import unittest.mock
from datetime import datetime, timedelta

import tests  # noqa: F401  (scratch installation directory and run database)

from app import db                                          # noqa: E402
from app.models.run_metadata import RunMetadata             # noqa: E402
from app.models.user import ApiToken                        # noqa: E402
from app.services import accounts, api_tokens, audit        # noqa: E402
from app.utils import jwt_utils                             # noqa: E402
from app.utils.jwt_utils import (ACTING_GETS, PUBLIC_ENDPOINTS, VIEWER_MAY_POST, closed_to_tokens)  # noqa: E402
from tests import test_accounts as base                     # noqa: E402
from tests import test_experiment_access as access_base     # noqa: E402

SERVER_DIR = base.SERVER_DIR
DOC = os.path.join(os.path.dirname(SERVER_DIR), 'doc', 'api.md')
PASSWORD = base.PASSWORD


def bearer(text):
    return {'Authorization': f'Bearer {text}'}


class WithTokens(access_base.InItsOwnExperiment):
    """ana administers the installation, olga operates, victor views."""

    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('olga', 'operator')
        self.make('victor', 'viewer')
        self.ana, self.olga, self.victor = (self.login(n) for n in ('ana', 'olga', 'victor'))
        # What the audit trail keeps back of repeated refusals is counted per
        # account id, and every test's accounts have the same ids.
        audit.anonymous_limit.clear()
        audit.refused_limit.clear()

    def new_token(self, auth, expect=201, **body):
        body.setdefault('name', 'night-shift monitor')
        response = self.client.post('/me/tokens', headers=auth, json=body)
        self.assertEqual(response.status_code, expect, response.get_json())
        return response.get_json()

    def token(self, auth, **body):
        """A new token, as the header a script would send."""
        return bearer(self.new_token(auth, **body)['token'])

    def row(self, name='night-shift monitor'):
        with self.app.app_context():
            return ApiToken.query.filter_by(name=name).first()

    def change_row(self, name='night-shift monitor', **values):
        with self.app.app_context():
            ApiToken.query.filter_by(name=name).update(values)
            db.session.commit()

    def refused(self, response, status, code):
        self.assertEqual(response.status_code, status, response.get_json())
        self.assertEqual(response.get_json().get('code'), code, response.get_json())


# ── Making one ───────────────────────────────────────────────────────────────

class MakingTokens(WithTokens):
    def test_the_token_is_shown_once_and_only_its_hash_is_kept(self):
        made = self.new_token(self.olga, role='operator')
        text = made['token']
        self.assertRegex(text, r'^wdq_[0-9a-f]{12}_[0-9a-f]{64}$')
        self.assertEqual(made['details']['prefix'], text[:16])
        secret = text.rsplit('_', 1)[1]

        listing = self.client.get('/me/tokens', headers=self.olga)
        self.assertEqual(listing.status_code, 200)
        self.assertNotIn(secret, listing.get_data(as_text=True))
        self.assertNotIn(secret, self.client.get('/tokens', headers=self.ana).get_data(as_text=True))

        # Nowhere in the accounts database either: not as text, not in any column.
        row = self.row()
        self.assertNotEqual(row.secret_hash, secret)
        self.assertRegex(row.secret_hash, r'^[0-9a-f]{64}$')
        with self.app.app_context():
            path = db.engines['accounts'].url.database
        with open(path, 'rb') as f:
            self.assertNotIn(secret.encode(), f.read())

    def test_two_tokens_never_share_an_id_or_a_secret(self):
        texts = {self.new_token(self.olga, name=f'job {n}')['token'] for n in range(20)}
        self.assertEqual(len(texts), 20)
        self.assertEqual(len({t.split('_')[1] for t in texts}), 20)
        self.assertEqual(len({t.split('_')[2] for t in texts}), 20)

    def test_it_expires_after_a_year_unless_told_otherwise(self):
        made = self.new_token(self.olga)['details']
        # Sent with its offset from UTC (utils/times.py); compared as the same clock.
        ends = datetime.fromisoformat(made['expires_at'])
        self.assertIsNotNone(ends.tzinfo)
        ends = ends.replace(tzinfo=None)
        self.assertLess(abs((ends - datetime.now()) - timedelta(days=365)), timedelta(minutes=5))
        self.assertEqual(made['role'], 'viewer', 'the least a token can be, unless more is asked for')
        self.assertFalse(made['read_only'])

        short = self.new_token(self.olga, name='a week', expires_in_days=7)['details']
        self.assertLess(datetime.fromisoformat(short['expires_at']).replace(tzinfo=None), datetime.now() + timedelta(days=8))

    def test_never_expiring_has_to_be_said_in_so_many_words(self):
        for body in ({'expires_in_days': None}, {'expires_in_days': 0}, {'expires_in_days': 'never'},
                     {'expires_in_days': -1}, {'expires_in_days': 10 ** 9}, {'expires_in_days': True},
                     {'expires_in_days': 1.5}, {'never_expires': 'yes'}, {'never_expires': 1},
                     {'never_expires': True, 'expires_in_days': 30}):
            if body == {'expires_in_days': None}:
                # Nothing said: a year, not never.
                self.assertIsNotNone(self.new_token(self.olga, name='nothing said', **body)['details']['expires_at'])
                continue
            self.assertIn('message', self.new_token(self.olga, expect=400, name='x', **body), body)
        made = self.new_token(self.olga, name='for good', never_expires=True)['details']
        self.assertIsNone(made['expires_at'])

    def test_a_token_is_never_more_than_its_owner_and_never_an_administrator(self):
        self.new_token(self.victor, expect=403, role='operator')
        self.assertEqual(self.new_token(self.victor, role='viewer')['details']['role'], 'viewer')
        for auth in (self.ana, self.olga):
            self.assertIn('no administrator tokens', self.new_token(auth, expect=400, role='admin')['message'])
        self.assertEqual(self.new_token(self.ana, role='operator')['details']['role'], 'operator')
        # What the page offers is what the server would accept.
        self.assertEqual(self.client.get('/me/tokens', headers=self.victor).get_json()['roles'], ['viewer'])
        self.assertEqual(self.client.get('/me/tokens', headers=self.ana).get_json()['roles'],
                         ['viewer', 'operator'])

    def test_malformed_requests_are_refused_not_server_errors(self):
        for body in ({'name': ''}, {'name': None}, {'name': 5}, {'name': ['a']}, {'name': 'x' * 65},
                     {'name': 'tab\there\x00'}, {'name': 'ok', 'role': 'root'}, {'name': 'ok', 'role': 7},
                     {'name': 'ok', 'role': None}, {'name': 'ok', 'read_only': 'yes'},
                     {'name': 'ok', 'read_only': None}):
            response = self.client.post('/me/tokens', headers=self.olga, json=body)
            self.assertEqual(response.status_code, 400, (body, response.get_json()))
            self.assertIn('message', response.get_json())
        for raw in ('[]', '"text"', 'not json', ''):
            response = self.client.post('/me/tokens', headers=self.olga, data=raw,
                                        content_type='application/json')
            self.assertEqual(response.status_code, 400, raw)
        for ident in ('0', '99999', '9' * 30):
            self.assertEqual(self.client.delete(f'/me/tokens/{ident}', headers=self.olga).status_code, 404)
            self.assertEqual(self.client.delete(f'/tokens/{ident}', headers=self.ana).status_code, 404)

    def test_a_name_is_used_once_per_account_and_there_is_a_limit(self):
        self.new_token(self.olga, name='Monitor')
        self.new_token(self.olga, expect=409, name='monitor')
        self.new_token(self.ana, name='monitor')          # somebody else's: fine
        with self.app.app_context():
            olga = accounts.find('olga')
            with unittest.mock.patch.object(api_tokens, 'MAX_PER_ACCOUNT', 3):
                api_tokens.create(olga, 'two')
                api_tokens.create(olga, 'three')
                with self.assertRaises(accounts.AccountError):
                    api_tokens.create(olga, 'four')

    def test_a_viewer_account_manages_its_own_tokens(self):
        made = self.new_token(self.victor)
        self.assertEqual(self.client.delete(f"/me/tokens/{made['details']['id']}",
                                            headers=self.victor).status_code, 200)

    def test_an_older_accounts_database_gains_the_table(self):
        with self.app.app_context():
            engine = db.engines['accounts']
            path = engine.url.database
            db.session.remove()
            engine.dispose()
        con = sqlite3.connect(path)
        con.execute('DROP TABLE api_token')
        con.commit()
        con.close()
        accounts.ensure_ready(self.app)
        self.assertEqual(self.client.get('/me', headers=self.token(self.olga)).status_code, 200)


# ── Using one ────────────────────────────────────────────────────────────────

class UsingTokens(WithTokens):
    def test_it_is_its_owner_with_the_tokens_role(self):
        me = self.client.get('/me', headers=self.token(self.ana, role='operator')).get_json()
        self.assertEqual((me['username'], me['role'], me['installation_role']), ('ana', 'operator', 'operator'))
        self.assertFalse(me['installation_admin'])
        self.assertFalse(me['experiment_admin'])
        self.assertEqual(me['token']['name'], 'night-shift monitor')
        self.assertNotIn('token', self.client.get('/me', headers=self.ana).get_json())

    def test_it_works_on_routes_written_for_a_session(self):
        token = self.token(self.olga, role='operator')
        for url in ('/data/runs', '/experiment/get_run_metadata', '/experiment/get_run_number',
                    '/experiment/get_run_status', '/experiment/info', '/experiment/access'):
            self.assertEqual(self.client.get(url, headers=token).status_code, 200, url)
        # A route that asks flask-jwt-extended whose session this is.
        with self.app.test_request_context('/data/runs', headers=token):
            self.assertIsNone(self.app.preprocess_request())
            self.assertEqual(jwt_utils.get_current_user(), self.account('olga')['id'])
            self.assertEqual(jwt_utils.current_account().username, 'olga')

    def test_an_operator_token_acts_and_a_note_carries_the_owners_name(self):
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=7, start_time=datetime.now()))
            db.session.commit()
        response = self.client.post('/experiment/append_run_note', headers=self.token(self.olga, role='operator'),
                                    json={'run_number': 7, 'text': 'Cooling water 18.2 C'})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertRegex(response.get_json()['notes'], r'\[.* olga\] Cooling water')

    def test_a_viewer_token_and_a_read_only_token_change_nothing(self):
        for token in (self.token(self.olga, name='viewer', role='viewer'),
                      self.token(self.olga, name='reader', role='operator', read_only=True),
                      self.token(self.ana, name='reader', role='operator', read_only=True)):
            for method, url in (('POST', '/experiment/start_run'), ('POST', '/experiment/append_run_note'),
                                ('PUT', '/experiment/info'), ('POST', '/current/connect'),
                                ('POST', '/digitizer/channel/0/1')):
                self.refused(self.client.open(url, method=method, headers=token, json={}), 403, 'read_only')
            self.assertEqual(self.client.get('/data/runs', headers=token).status_code, 200)

    def test_every_route_that_acts_refuses_a_read_only_token(self):
        token = self.token(self.olga, role='operator', read_only=True)
        checked = 0
        for rule in self.app.url_map.iter_rules():
            # /live only reads: each of its items is checked as the GET it is.
            if rule.endpoint in PUBLIC_ENDPOINTS or rule.endpoint in ('live.live', 'calib.fit', 'snoozes.set_snooze', 'snoozes.clear_snooze',
                                                                  'analysis.execute', 'analysis.query_runs'):
                continue
            for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
                if method == 'GET' and rule.endpoint not in ACTING_GETS:
                    continue
                response = self.client.open(base.ClosedByDefaultTests._url(self, rule), method=method,
                                            headers=token, json={})
                self.assertEqual(response.status_code, 403, f'{method} {rule.rule}')
                self.assertIn(response.get_json()['code'], ('read_only', 'token_not_allowed'), rule.rule)
                checked += 1
        self.assertGreater(checked, 100)

    def test_a_session_is_still_a_session(self):
        # Nothing about tokens changes what a JWT or its absence gets.
        self.assertEqual(self.client.get('/data/runs').status_code, 401)
        self.assertEqual(self.client.get('/data/runs', headers=bearer('not.a.jwt')).status_code, 422)
        self.assertEqual(self.client.get('/data/runs', headers=self.victor).status_code, 200)
        self.assertEqual(self.client.get('/data/runs', headers={'Authorization': 'Basic abc'}).status_code, 401)


class TokensAndExperimentAccess(WithTokens):
    def test_a_token_gets_in_only_where_its_owner_does(self):
        token = self.token(self.olga, role='operator')
        self.restrict(victor='operator')
        self.refused(self.client.get('/data/runs', headers=token), 403, 'not_member')
        # /me still explains, as it does to the person.
        me = self.client.get('/me', headers=token).get_json()
        self.assertFalse(me['member'])
        self.restrict(olga='operator')
        self.assertEqual(self.client.get('/data/runs', headers=token).status_code, 200)

    def test_the_role_here_is_the_lower_of_the_tokens_and_the_owners(self):
        operator = self.token(self.olga, name='op', role='operator')
        viewer = self.token(self.olga, name='view', role='viewer')
        self.restrict(olga='viewer')
        self.refused(self.client.post('/experiment/append_run_note', headers=operator, json={}), 403, 'read_only')
        self.restrict(olga='admin')
        self.assertEqual(self.client.get('/me', headers=operator).get_json()['role'], 'operator')
        self.assertEqual(self.client.get('/me', headers=viewer).get_json()['role'], 'viewer')
        # An administrator of this experiment, through a token, still cannot change its list.
        self.refused(self.client.put('/experiment/access', headers=operator, json={'restricted': False}),
                     403, 'token_not_allowed')
        self.assertTrue(self.stored()['restricted'])


# ── When it stops working ────────────────────────────────────────────────────

class EndingTokens(WithTokens):
    def works(self, token):
        return self.client.get('/data/runs', headers=token).status_code == 200

    def test_revoked_by_its_owner_it_stops_at_once(self):
        made = self.new_token(self.olga, role='operator')
        token = bearer(made['token'])
        self.assertTrue(self.works(token))
        self.assertEqual(self.client.delete(f"/me/tokens/{made['details']['id']}", headers=self.olga).status_code, 200)
        self.refused(self.client.get('/data/runs', headers=token), 401, 'token_revoked')
        self.assertEqual(self.client.get('/me/tokens', headers=self.olga).get_json()['tokens'], [])
        self.assertEqual(self.row().revoked_by, 'olga')
        # Revoking it again is "no such token", not an error.
        self.assertEqual(self.client.delete(f"/me/tokens/{made['details']['id']}", headers=self.olga).status_code, 404)

    def test_nobody_revokes_somebody_elses_through_their_own_list(self):
        made = self.new_token(self.olga)
        for auth in (self.victor, self.ana):
            self.assertEqual(self.client.delete(f"/me/tokens/{made['details']['id']}", headers=auth).status_code, 404)
        self.assertTrue(self.works(bearer(made['token'])))

    def test_it_expires(self):
        token = self.token(self.olga, expires_in_days=1)
        self.assertTrue(self.works(token))
        self.change_row(expires_at=datetime.now() - timedelta(seconds=1))
        response = self.client.get('/data/runs', headers=token)
        self.refused(response, 401, 'token_expired')
        self.assertIn('expired on', response.get_json()['message'])
        self.assertEqual(self.client.get('/me/tokens', headers=self.olga).get_json()['tokens'][0]['state'], 'expired')

    def test_one_that_never_expires_does_not(self):
        token = self.token(self.olga, never_expires=True)
        with self.app.app_context():
            row = ApiToken.query.one()
            far = datetime.now() + timedelta(days=36500)
            self.assertIsNone(api_tokens.refusal(row, api_tokens.owner_of(row), now=far))
        self.assertTrue(self.works(token))

    def test_a_deactivated_owner_ends_it_and_reactivating_brings_it_back(self):
        token = self.token(self.olga)
        ident = self.account('olga')['id']
        self.client.patch(f'/users/{ident}', headers=self.ana, json={'active': False})
        self.refused(self.client.get('/data/runs', headers=token), 401, 'token_owner')
        self.client.patch(f'/users/{ident}', headers=self.ana, json={'active': True})
        self.assertTrue(self.works(token))

    def test_a_removed_owner_ends_it_and_a_new_account_does_not_inherit_it(self):
        token = self.token(self.olga, role='operator')
        ident = self.account('olga')['id']
        self.assertEqual(self.client.delete(f'/users/{ident}', headers=self.ana).status_code, 200)
        self.refused(self.client.get('/data/runs', headers=token), 401, 'token_invalid')
        with self.app.app_context():
            self.assertEqual(ApiToken.query.count(), 0, 'the tokens go with the account')

        # Even a row left behind (an account removed by other means) opens
        # nothing for whoever gets the row number next.
        token = self.token(self.victor)
        victor = self.account('victor')['id']
        with self.app.app_context():
            con = db.engines['accounts'].raw_connection()
            con.execute('DELETE FROM user WHERE id = ?', (victor,))
            con.commit()
            con.close()
            db.session.expire_all()
        self.refused(self.client.get('/data/runs', headers=token), 401, 'token_owner')
        with self.app.app_context():
            con = db.engines['accounts'].raw_connection()
            con.execute("INSERT INTO user (id, username, role, active, session_version, key) "
                        "VALUES (?, 'mallory', 'admin', 1, 0, 'another key')", (victor,))
            con.commit()
            con.close()
            db.session.expire_all()
        self.refused(self.client.get('/data/runs', headers=token), 401, 'token_owner')
        self.assertEqual(self.client.get('/tokens', headers=self.ana).get_json()['tokens'][0]['owner'], None)

    def test_an_owner_who_loses_the_role_ends_it(self):
        operator = self.token(self.olga, name='op', role='operator')
        viewer = self.token(self.olga, name='view', role='viewer')
        ident = self.account('olga')['id']
        self.client.patch(f'/users/{ident}', headers=self.ana, json={'role': 'viewer'})
        response = self.client.get('/data/runs', headers=operator)
        self.refused(response, 401, 'token_role')
        self.assertIn('olga', response.get_json()['message'])
        self.assertTrue(self.works(viewer), 'a token within the new role carries on')
        # Not quietly back as soon as the role is: it is the same token, and it is.
        self.client.patch(f'/users/{ident}', headers=self.ana, json={'role': 'operator'})
        self.assertTrue(self.works(operator))

    def test_a_password_change_does_not_end_it(self):
        token = self.token(self.olga)
        response = self.client.post('/me/password', headers=self.olga,
                                    json={'current_password': PASSWORD, 'new_password': 'another long one'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get('/data/runs', headers=self.olga).status_code, 401)
        self.assertTrue(self.works(token))


# ── What a token is kept from ────────────────────────────────────────────────

class ClosedToTokens(WithTokens):
    def test_the_closed_routes_are_these(self):
        """The list, written out: a route that moves in or out of it is a
        decision someone has to make here."""
        closed = sorted(rule.endpoint for rule in self.app.url_map.iter_rules()
                        if rule.endpoint not in PUBLIC_ENDPOINTS and closed_to_tokens(rule.endpoint))
        expected = {
            # passwords, accounts, the tokens themselves, the launcher's question
            'auth.change_password', 'auth.protected', 'auth.list_users', 'auth.create_user',
            'auth.update_user', 'auth.delete_user', 'auth.list_tokens', 'auth.create_token',
            'auth.revoke_token', 'auth.list_all_tokens', 'auth.revoke_any_token',
            # the installation: settings, template, updates, backups
            'site.get_settings', 'site.set_settings', 'site.save_template', 'site.clear_template',
            'site.set_logo', 'site.delete_logo',
            # plug-ins are code: installing one is a person's decision
            'site.list_plugins', 'site.install_plugin', 'site.remove_plugin',
            'updates.get_updates', 'updates.check_updates', 'updates.set_update_settings',
            'updates.install_update', 'updates.upload_update', 'updates.go_back',
            'updates.set_schedule', 'updates.delete_schedule',
            'backup.list_backups', 'backup.set_backup_settings', 'backup.create_backup', 'backup.download_backup', 'backup.delete_backup',
            # who may open this experiment
            'access.set_access',
            # depositing in a data repository, and publishing there (a token may export)
            'deposits.get_repository', 'deposits.set_repository', 'deposits.test_repository',
            'deposits.list_deposits', 'deposits.prefill_deposit', 'deposits.create_deposit',
            'deposits.get_deposit', 'deposits.resume_deposit', 'deposits.stop_deposit',
            'deposits.refresh_deposit', 'deposits.publish_deposit', 'deposits.discard_deposit',
            'deposits.delete_deposit',
            # taking in a registration: an account, like making one
            'auth.approve_user',
        }
        found = set(closed)
        experiments = {e for e in found if e.startswith('experiments.')}
        self.assertEqual(found - experiments, expected)

    def test_every_closed_route_refuses_even_an_administrators_operator_token(self):
        token = self.token(self.ana, role='operator')
        checked = 0
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in PUBLIC_ENDPOINTS or not closed_to_tokens(rule.endpoint):
                continue
            for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
                response = self.client.open(base.ClosedByDefaultTests._url(self, rule), method=method,
                                            headers=token, json={})
                self.refused(response, 403, 'token_not_allowed')
                checked += 1
        self.assertGreaterEqual(checked, 22)

    def test_every_administrators_route_is_closed_whatever_blueprint_it_is_in(self):
        """Both guards refuse a token themselves, so a route that gets one
        later needs no entry in any list."""
        @jwt_utils.installation_admin_required
        def of_the_installation():
            return 'done'

        @jwt_utils.experiment_admin_required
        def of_the_experiment():
            return 'done'

        token = self.token(self.ana, role='operator')
        self.restrict(ana='admin')
        with self.app.test_request_context('/data/runs', headers=token):
            self.assertIsNone(self.app.preprocess_request())
            for view in (of_the_installation, of_the_experiment):
                response, status = view()
                self.assertEqual((status, response.get_json()['code']), (403, 'token_not_allowed'))
        with self.app.test_request_context('/data/runs', headers=self.ana):
            self.assertIsNone(self.app.preprocess_request())
            self.assertEqual((of_the_installation(), of_the_experiment()), ('done', 'done'))

    def test_a_token_cannot_make_or_see_tokens_or_touch_passwords_and_accounts(self):
        token = self.token(self.ana, role='operator')
        for method, url, body in (
                ('POST', '/me/tokens', {'name': 'offspring', 'never_expires': True}),
                ('GET', '/me/tokens', None), ('GET', '/tokens', None),
                ('POST', '/me/password', {'current_password': PASSWORD, 'new_password': 'x' * 12}),
                ('GET', '/users', None),
                ('POST', '/users', {'username': 'mallory', 'password': PASSWORD, 'role': 'admin'}),
                ('PATCH', f"/users/{self.account('olga')['id']}", {'role': 'admin'}),
                ('DELETE', f"/users/{self.account('olga')['id']}", None),
                ('PUT', '/site/settings', {'name': 'Mine now'}), ('GET', '/site/settings', None),
                ('POST', '/site/template', None), ('POST', '/backups', None), ('GET', '/backups', None),
                ('GET', '/protected?role=operator', None)):
            self.refused(self.client.open(url, method=method, headers=token, json=body), 403, 'token_not_allowed')
        with self.app.app_context():
            self.assertEqual(ApiToken.query.count(), 1)
            self.assertIsNone(accounts.find('mallory'))
            self.assertEqual(accounts.find('olga').role, 'operator')
        self.assertEqual(self.client.post('/login', json={'username': 'ana', 'password': PASSWORD}).status_code, 200)

    def test_the_servers_own_controls_only_know_sessions(self):
        token = self.token(self.ana, role='operator')
        self.assertEqual(self.client.get('/api/server-control?logs=1', headers=token).status_code, 401)
        self.assertEqual(self.client.post('/api/server-control', headers=token, json={'action': 'stop'}).status_code, 401)
        response = self.client.post('/api/cache', headers=token,
                                    json={'type': 'wave-config', 'data': {'selectedWaveform': {}}})
        self.assertEqual(response.status_code, 401)

    def test_the_account_a_token_request_sees_cannot_be_changed(self):
        token = self.token(self.ana, role='operator')
        with self.app.test_request_context('/data/runs', headers=token):
            self.app.preprocess_request()
            account = jwt_utils.current_account()
            self.assertEqual((account.username, account.role), ('ana', 'operator'))
            self.assertTrue(account.has_role('operator'))
            self.assertFalse(account.has_role('admin'))
            self.assertEqual(account.to_dict()['role'], 'operator')
            self.assertFalse(jwt_utils.is_installation_admin())
            with self.assertRaises(AttributeError):
                account.role = 'admin'
        self.assertEqual(self.account('ana')['role'], 'admin')


# ── Hostile and wrong tokens ─────────────────────────────────────────────────

class WrongTokens(WithTokens):
    HOSTILE = (
        'wdq_', 'wdq__', 'wdq_x', 'wdq_' + 'a' * 12, 'wdq_' + 'a' * 12 + '_', 'wdq_' + 'a' * 12 + '_' + 'b' * 63,
        'wdq_' + 'a' * 12 + '_' + 'b' * 65, 'wdq_' + 'A' * 12 + '_' + 'B' * 64, 'wdq_' + 'a' * 100000,
        "wdq_' OR 1=1 --", 'wdq_%_%', 'wdq_' + 'a' * 12 + '_' + 'b' * 64 + '\n', 'wdq_../../etc/passwd',
        'wdq_' + 'a' * 12 + '_' + 'b' * 64 + ' extra', 'wdq_\x00\x00', 'wdq_' + 'g' * 12 + '_' + 'h' * 64,
        'wdq_éé', 'wdq_' + '1' * 12 + '_' + '2' * 64 + '_' + '3' * 64,
    )

    def test_nothing_that_starts_like_a_token_is_a_server_error(self):
        self.token(self.olga)
        for text in self.HOSTILE:
            accounts.login_throttle._failures.clear()
            try:
                headers = {'Authorization': 'Bearer ' + text}
                response = self.client.get('/data/runs', headers=headers)
            except (ValueError, UnicodeError):
                continue          # the HTTP layer itself refuses to send it (a newline in a header)
            self.assertEqual(response.status_code, 401, repr(text[:40]))
            self.assertEqual(response.get_json().get('code'), 'token_invalid', (repr(text[:40]), response.get_json()))
            self.assertEqual(self.client.post('/experiment/start_run', headers=headers, json={}).status_code, 401)

    def test_the_right_id_with_a_wrong_secret_opens_nothing(self):
        text = self.new_token(self.olga, role='operator')['token']
        ident = text.split('_')[1]
        for secret in ('0' * 64, text.split('_')[2][:-1] + ('0' if text[-1] != '0' else '1'),
                       self.row().secret_hash):
            accounts.login_throttle._failures.clear()
            self.refused(self.client.get('/data/runs', headers=bearer(f'wdq_{ident}_{secret}')), 401, 'token_invalid')
        accounts.login_throttle._failures.clear()
        self.assertEqual(self.client.get('/data/runs', headers=bearer(text)).status_code, 200)

    def test_the_parser_takes_only_the_exact_shape(self):
        self.assertEqual(api_tokens.parse('wdq_' + 'a' * 12 + '_' + 'b' * 64), ('a' * 12, 'b' * 64))
        for text in self.HOSTILE + (None, 5, b'wdq_', ['wdq_'], ''):
            self.assertIsNone(api_tokens.parse(text), repr(text)[:40])

    def test_wrong_secrets_for_one_token_are_slowed_down_like_wrong_passwords(self):
        good = self.new_token(self.olga)['token']
        other = bearer(self.new_token(self.olga, name='another job')['token'])
        wrong = bearer(good[:-8] + ('0' * 8 if not good.endswith('0' * 8) else '1' * 8))
        limit = accounts.LoginThrottle.MAX_FAILURES
        for _ in range(limit):
            self.refused(self.client.get('/data/runs', headers=wrong), 401, 'token_invalid')
        response = self.client.get('/data/runs', headers=wrong)
        self.refused(response, 429, 'token_throttled')
        self.assertGreater(int(response.headers['Retry-After']), 0)
        # The right secret is refused too while that token is being guessed at…
        self.refused(self.client.get('/data/runs', headers=bearer(good)), 429, 'token_throttled')
        # …but not from another address, and other tokens are not held up.
        self.assertEqual(self.client.get('/data/runs', headers=bearer(good),
                                         environ_base={'REMOTE_ADDR': '10.1.2.3'}).status_code, 200)
        self.assertEqual(self.client.get('/data/runs', headers=other).status_code, 200)
        self.assertEqual(self.client.get('/data/runs', headers=self.olga).status_code, 200)

    def test_an_address_that_keeps_sending_nonsense_is_told_to_stop(self):
        good = self.token(self.olga)
        limit = accounts.LoginThrottle.MAX_FAILURES
        for n in range(limit):
            self.refused(self.client.get('/data/runs', headers=bearer(f'wdq_{n:012x}_' + 'c' * 64)), 401, 'token_invalid')
        self.refused(self.client.get('/data/runs', headers=bearer('wdq_nonsense')), 429, 'token_throttled')
        self.refused(self.client.get('/data/runs', headers=bearer('wdq_' + 'd' * 12 + '_' + 'c' * 64)), 429, 'token_throttled')
        self.assertEqual(self.client.get('/data/runs', headers=good).status_code, 200,
                         'a script with a good token on the same computer carries on')

    def test_a_wrong_token_is_in_the_installations_audit_trail_without_the_token(self):
        secret = 'c' * 64
        self.client.get('/data/runs', headers=bearer('wdq_' + 'a' * 12 + '_' + secret))
        entries = list(audit.search('installation', audit.parse_filters({}))[0])
        entry = next(e for e in entries if e['action'] == 'auth.token_refused')
        self.assertEqual(entry['status'], 401)
        self.assertIn('wdq_' + 'a' * 12, entry['summary'])
        self.assertNotIn(secret, json.dumps(entry))

    def test_revoked_and_expired_tokens_are_not_counted_as_guesses(self):
        token = self.token(self.olga)
        self.change_row(expires_at=datetime.now() - timedelta(days=1))
        for _ in range(accounts.LoginThrottle.MAX_FAILURES + 3):
            self.refused(self.client.get('/data/runs', headers=token), 401, 'token_expired')


# ── Last use, the audit trail, administrators ────────────────────────────────

class WatchingTokens(WithTokens):
    def test_last_use_is_recorded_but_not_on_every_request(self):
        token = self.token(self.olga)
        self.assertIsNone(self.client.get('/me/tokens', headers=self.olga).get_json()['tokens'][0]['last_used_at'])
        writes = []
        real = api_tokens.note_use

        def counting(*args, **kwargs):
            done = real(*args, **kwargs)
            writes.append(done)
            return done

        with unittest.mock.patch.object(api_tokens, 'note_use', counting):
            for _ in range(25):
                self.assertEqual(self.client.get('/data/runs', headers=token).status_code, 200)
        self.assertEqual(writes.count(True), 1, 'one write for a burst of requests')
        seen = self.client.get('/me/tokens', headers=self.olga).get_json()['tokens'][0]
        self.assertEqual(seen['last_used_address'], '127.0.0.1')
        self.assertLess(abs(datetime.fromisoformat(seen['last_used_at']).replace(tzinfo=None) - datetime.now()),
                        timedelta(minutes=1))

    def test_the_write_is_throttled_by_time_and_a_new_address_is_noted_sooner(self):
        self.token(self.olga)
        with self.app.app_context():
            row = ApiToken.query.one()
            start = datetime(2026, 1, 1, 12, 0, 0)
            self.assertTrue(api_tokens.note_use(row, '10.0.0.1', now=start))
            self.assertFalse(api_tokens.note_use(row, '10.0.0.1', now=start + timedelta(seconds=299)))
            self.assertFalse(api_tokens.note_use(row, '10.0.0.2', now=start + timedelta(seconds=30)))
            self.assertTrue(api_tokens.note_use(row, '10.0.0.2', now=start + timedelta(seconds=61)))
            self.assertEqual(ApiToken.query.one().last_used_address, '10.0.0.2')
            self.assertTrue(api_tokens.note_use(row, '10.0.0.2', now=start + timedelta(seconds=61 + 300)))
            # A clock set back must not freeze the record in the future.
            self.assertTrue(api_tokens.note_use(row, '10.0.0.2', now=start - timedelta(days=1)))

    def test_the_audit_trail_names_the_token(self):
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=7, start_time=datetime.now()))
            db.session.commit()
        token = self.token(self.olga, role='operator')
        self.client.post('/experiment/append_run_note', headers=token, json={'run_number': 7, 'text': 'by a script'})
        self.client.post('/experiment/append_run_note', headers=self.olga, json={'run_number': 7, 'text': 'by hand'})
        entries = [e for e in audit.search('experiment', audit.parse_filters({'user': 'olga'}))[0]
                   if e['action'] == 'experiment.append_run_note']
        by_hand, by_script = entries[0], entries[1]
        self.assertEqual((by_script['user'], by_script['role'], by_script['via']),
                         ('olga', 'operator', 'token night-shift monitor'))
        self.assertEqual(audit.who(by_script), 'olga via token night-shift monitor')
        self.assertNotIn('via', by_hand)
        self.assertEqual(audit.who(by_hand), 'olga')
        rows = list(audit.csv_rows([by_script]))
        self.assertEqual(rows[1][rows[0].index('user')], 'olga via token night-shift monitor')
        # A refusal too: who tried, and with what.
        viewer = self.token(self.olga, name='reader')
        self.client.post('/experiment/start_run', headers=viewer, json={})
        refused = next(e for e in audit.search('experiment', audit.parse_filters({}))[0]
                       if e['action'] == 'experiment.start_run')
        self.assertEqual((refused['status'], refused['via']), (403, 'token reader'))

    def test_making_and_revoking_are_recorded_by_name_and_never_with_the_token(self):
        made = self.new_token(self.olga, role='operator', read_only=True)
        self.client.delete(f"/tokens/{made['details']['id']}", headers=self.ana)
        second = self.new_token(self.olga, name='second')
        self.client.delete(f"/me/tokens/{second['details']['id']}", headers=self.olga)
        entries = list(audit.search('installation', audit.parse_filters({}))[0])
        summaries = [e['summary'] for e in entries]
        self.assertIn('Made the API token night-shift monitor (operator, read-only)', summaries)
        self.assertIn('Revoked the API token night-shift monitor of olga', summaries)
        self.assertIn('Revoked their API token second', summaries)
        text = json.dumps(entries)
        for token in (made['token'], second['token']):
            self.assertNotIn(token, text)
            self.assertNotIn(token.rsplit('_', 1)[1], text)

    def test_administrators_see_and_revoke_everyones(self):
        olgas = self.new_token(self.olga, role='operator')
        self.new_token(self.victor, name='display in the hall')
        for auth in (self.olga, self.victor):
            self.assertEqual(self.client.get('/tokens', headers=auth).status_code, 403)
            self.assertEqual(self.client.delete(f"/tokens/{olgas['details']['id']}", headers=auth).status_code, 403)
        listing = self.client.get('/tokens', headers=self.ana).get_json()['tokens']
        self.assertEqual(sorted((t['owner'], t['name'], t['role']) for t in listing),
                         [('olga', 'night-shift monitor', 'operator'), ('victor', 'display in the hall', 'viewer')])
        self.assertEqual(self.client.delete(f"/tokens/{olgas['details']['id']}", headers=self.ana).status_code, 200)
        self.refused(self.client.get('/data/runs', headers=bearer(olgas['token'])), 401, 'token_revoked')
        self.assertEqual(self.row().revoked_by, 'ana')
        self.assertEqual(len(self.client.get('/tokens', headers=self.ana).get_json()['tokens']), 1)


# ── From a terminal ──────────────────────────────────────────────────────────

class CommandLineTokens(WithTokens):
    def run_tool(self, *args):
        with self.app.app_context():
            url = str(db.engines['accounts'].url)
        env = dict(os.environ, WEBDAQ_ACCOUNTS_DATABASE_URL=url)
        return subprocess.run([sys.executable, os.path.join(SERVER_DIR, 'scripts', 'users.py'), 'token', *args],
                              env=env, capture_output=True, text=True, timeout=120)

    def test_create_list_and_revoke(self):
        made = self.run_tool('create', 'olga', 'night-shift monitor', '--role', 'operator', '--days', '30')
        self.assertEqual(made.returncode, 0, made.stderr)
        text = made.stdout.strip()
        self.assertRegex(text, r'^wdq_[0-9a-f]{12}_[0-9a-f]{64}$', 'the token alone on stdout')
        self.assertIn('shown this once', made.stderr)
        with self.app.app_context():
            db.session.expire_all()
        self.assertEqual(self.client.get('/me', headers=bearer(text)).get_json()['role'], 'operator')

        listing = self.run_tool('list')
        self.assertRegex(listing.stdout, r'olga\s+night-shift monitor\s+operator')
        self.assertNotIn(text.rsplit('_', 1)[1], listing.stdout)
        self.assertIn('No API tokens.', self.run_tool('list', 'victor').stdout)

        self.assertEqual(self.run_tool('revoke', 'olga', 'Night-Shift Monitor').returncode, 0)
        with self.app.app_context():
            db.session.expire_all()
        self.refused(self.client.get('/me', headers=bearer(text)), 401, 'token_revoked')

    def test_the_same_rules_as_the_page(self):
        for args in (('create', 'victor', 'too much', '--role', 'operator'),
                     ('create', 'nobody', 'x'), ('revoke', 'olga', 'never made'),
                     ('create', 'olga', 'x' * 80)):
            result = self.run_tool(*args)
            self.assertEqual(result.returncode, 1, args)
            self.assertEqual(result.stdout.strip(), '', args)
        self.assertNotEqual(self.run_tool('create', 'olga', 'x', '--role', 'admin').returncode, 0)
        self.assertNotEqual(self.run_tool('create', 'olga', 'x', '--days', '3', '--never').returncode, 0)
        never = self.run_tool('create', 'olga', 'for good', '--never', '--read-only')
        self.assertEqual(never.returncode, 0, never.stderr)
        self.assertIn('no end date', never.stderr)
        self.assertRegex(self.run_tool('list', 'olga').stdout, r'viewer, read-only\s+expires never')


# ── doc/api.md ───────────────────────────────────────────────────────────────

class TheDocumentation(WithTokens):
    """doc/api.md is written by hand and checked here against the server, so
    that an address renamed or removed makes a test fail, not a script."""

    def setUp(self):
        super().setUp()
        with open(DOC, 'r', encoding='utf-8') as f:
            self.text = f.read()

    def table(self):
        """(method, address, token) of every row of the table of addresses."""
        rows = re.findall(r'^\| `(GET|POST|PUT|PATCH|DELETE) (/[^`]*)` \| ([^|]+) \|', self.text, re.M)
        self.assertGreaterEqual(len(rows), 15)
        return [(method, address, who.strip()) for method, address, who in rows]

    def endpoint_of(self, method, address):
        adapter = self.app.url_map.bind('localhost')
        endpoint, _ = adapter.match(re.sub(r'<[^>]+>', '412', address), method=method)
        return endpoint

    def test_every_address_in_the_table_exists_and_needs_what_it_says(self):
        for method, address, who in self.table():
            endpoint = self.endpoint_of(method, address)        # raises where there is no such route
            self.assertFalse(closed_to_tokens(endpoint), f'{address} is closed to tokens')
            acts = (method != 'GET' and endpoint not in VIEWER_MAY_POST) or endpoint in ACTING_GETS
            if who == 'none needed':
                self.assertIn(endpoint, PUBLIC_ENDPOINTS, address)
            else:
                self.assertNotIn(endpoint, PUBLIC_ENDPOINTS, address)
                self.assertEqual(who, 'operator' if acts else 'viewer', address)

    def test_a_viewer_token_gets_every_viewer_row_and_no_operator_row(self):
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=412, start_time=datetime.now(), end_time=datetime.now()))
            db.session.commit()
        token = self.token(self.olga)
        for method, address, who in self.table():
            response = self.client.open(address.replace('<n>', '412'), method=method, headers=token, json={})
            if who == 'operator':
                self.refused(response, 403, 'read_only')
            elif '<n>/' in address:
                # What was recorded with a run: 404 where this run recorded none.
                self.assertIn(response.status_code, (200, 404), f'{method} {address}')
            else:
                self.assertEqual(response.status_code, 200, f'{method} {address}: {response.get_data(as_text=True)[:200]}')

    def test_every_address_mentioned_anywhere_exists(self):
        mentioned = set(re.findall(r'\b(GET|POST|PUT|PATCH|DELETE) (/[A-Za-z0-9_/<>-]+)', self.text))
        mentioned |= {('GET', path) for path in re.findall(r'\$WEBDAQ_URL(/[A-Za-z0-9_/]+)"\s*$', self.text, re.M)}
        mentioned |= {(m, p) for m, p in re.findall(r"call\('(GET|POST)', '(/[^']+)'", self.text)}
        self.assertGreaterEqual(len(mentioned), 18)
        for method, address in sorted(mentioned):
            if (method, address) == ('GET', '/experiment/append_run_note'):
                method = 'POST'      # the curl line: -X POST is on the line before the address
            self.endpoint_of(method, address)

    def test_the_answers_it_lists_are_the_codes_the_server_gives(self):
        listed = set(re.findall(r'`((?:token_|read_only|not_member)[a-z_]*)`', self.text))
        source = ''
        for name in ('app/utils/jwt_utils.py', 'app/services/api_tokens.py'):
            with open(os.path.join(SERVER_DIR, name), 'r', encoding='utf-8') as f:
                source += f.read()
        given = set(re.findall(r"'(token_[a-z_]+|read_only|not_member)'", source))
        self.assertEqual(listed, given)

    def test_the_commands_it_shows_are_ones_the_tool_has(self):
        for line in re.findall(r'^python server/scripts/users\.py (token .*)$', self.text, re.M):
            words = line.replace('"night-shift monitor"', 'job').split()
            result = subprocess.run([sys.executable, os.path.join(SERVER_DIR, 'scripts', 'users.py'),
                                     *words[:2], '--help'], capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, line)
            for option in (w for w in words if w.startswith('--')):
                self.assertIn(option, result.stdout, line)

    def _serve(self):
        from werkzeug.serving import make_server
        server = make_server('127.0.0.1', 0, self.app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def _a_run(self):
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=412, start_time=datetime.now(), run_type='physics'))
            db.session.commit()

    def _notes(self):
        with self.app.app_context():
            db.session.expire_all()
            return RunMetadata.query.filter_by(run_number=412).one().notes or ''

    def test_the_python_example_runs_as_written(self):
        example = re.search(r'```python\n(.*?)```', self.text, re.S).group(1)
        self._a_run()
        env = dict(os.environ, WEBDAQ_URL=self._serve(),
                   WEBDAQ_TOKEN=self.new_token(self.olga, role='operator')['token'])
        result = subprocess.run([sys.executable, '-c', example], env=env, capture_output=True,
                                text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('412', result.stdout)
        self.assertRegex(self._notes(), r'\[.* slow control\] Cooling water 18\.2 C')

    @unittest.skipUnless(shutil.which('curl') and shutil.which('sh') and os.name == 'posix',
                         'needs curl and a POSIX shell')
    def test_the_curl_example_runs_as_written(self):
        example = re.search(r'```sh\n(.*?)```', self.text, re.S).group(1)
        self._a_run()
        token = self.new_token(self.olga, role='operator')['token']
        script = example.replace('export WEBDAQ_URL=http://localhost:5001', f'export WEBDAQ_URL={self._serve()}')
        script = script.replace('export WEBDAQ_TOKEN=wdq_...', f'export WEBDAQ_TOKEN={token}')
        self.assertNotEqual(script, example)
        result = subprocess.run(['sh', '-e', '-c', script], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"run_number": 412', result.stdout.replace('":4', '": 4'))
        self.assertRegex(self._notes(), r'\[.* slow control\] Cooling water 18\.2 C')


if __name__ == '__main__':
    unittest.main()
