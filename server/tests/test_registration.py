"""
People making their own accounts, and asking to join an experiment.

* Settings → Installation decides: registration off, with approval (default),
  or open (a viewer at once). A new account is never more than a viewer;
* a pending account cannot log in, and is told why (not "wrong password");
  an installation administrator approves it with a role, or removes it;
* registrations from one computer are limited; names and passwords are checked;
* on a restricted experiment, an account that is not a member can ask to join;
  the experiment's administrators take it in with a role or turn it down.
"""

import unittest

import tests  # noqa: F401  (scratch installation directory and run database)

from app.services import accounts, audit, site                # noqa: E402
from app.routes import auth as auth_routes                    # noqa: E402
from tests import test_experiment_access as access_base       # noqa: E402

PASSWORD = 'a long password 1'


class Registration(access_base.InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')
        auth_routes._registrations.clear()
        audit.anonymous_limit.clear()
        self.policy('approval')
        self.addCleanup(self.policy, 'approval')

    def policy(self, value):
        with self.app.app_context():
            site.save({**site.load(), 'registration': value})

    def register(self, expect=201, **body):
        body.setdefault('password', PASSWORD)
        r = self.client.post('/auth/register', json=body)
        self.assertEqual(r.status_code, expect, r.get_json())
        return r.get_json()

    def test_with_approval_it_waits_then_logs_in_with_the_role_given(self):
        self.assertEqual(self.client.get('/site').get_json()['registration'], 'approval')
        out = self.register(username='beppe', full_name='Beppe Rossi', email='b@example.org',
                            note='LUNA shifter, 7Be campaign')
        self.assertEqual(out['status'], 'pending')
        r = self.client.post('/login', json={'username': 'beppe', 'password': PASSWORD})
        self.assertEqual((r.status_code, r.get_json()['code']), (403, 'pending'))
        # A wrong password is still just wrong.
        r = self.client.post('/login', json={'username': 'beppe', 'password': 'not it at all'})
        self.assertEqual(r.status_code, 401)
        users = self.client.get('/users', headers=self.ana).get_json()['users']
        beppe = next(u for u in users if u['username'] == 'beppe')
        self.assertEqual((beppe['pending'], beppe['role'], beppe['full_name'], beppe['request_note']),
                         (True, 'viewer', 'Beppe Rossi', 'LUNA shifter, 7Be campaign'))
        r = self.client.post(f"/users/{beppe['id']}/approve", headers=self.ana, json={'role': 'operator'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.me(self.login('beppe', PASSWORD))['role'], 'operator')
        r = self.client.post(f"/users/{beppe['id']}/approve", headers=self.ana, json={'role': 'operator'})
        self.assertEqual(r.status_code, 409)

    def test_open_gives_a_viewer_logged_in_at_once(self):
        self.policy('open')
        out = self.register(username='cleo')
        self.assertIn('token', out)
        auth = {'Authorization': f"Bearer {out['token']}"}
        self.assertEqual(self.me(auth)['role'], 'viewer')
        # A viewer changes nothing.
        self.assertEqual(self.client.post('/experiment/start_run', headers=auth, json={}).status_code, 403)

    def test_off_refuses_and_nobody_registers_as_more_than_a_viewer(self):
        self.policy('off')
        self.assertEqual(self.register(expect=403, username='dino')['code'], 'registration_off')
        self.policy('open')
        out = self.register(username='eva', role='admin')
        self.assertEqual(out['role'], 'viewer')

    def test_names_passwords_and_flooding(self):
        self.register(expect=400, username='x')
        self.register(expect=400, username='frank', password='short')
        self.register(expect=409, username='ANA')
        self.register(expect=400, username='gino', email='not an address')
        self.register(expect=400, username='gino', note='n' * 400)
        for i in range(5 - 0):
            self.register(username=f'user{i}')
        self.register(expect=429, username='one-too-many')

    def test_only_an_installation_admin_approves(self):
        self.register(username='hugo')
        self.make('olga', 'operator')
        olga = self.login('olga')
        with self.app.app_context():
            hugo = accounts.find('hugo').id
        self.assertEqual(self.client.post(f'/users/{hugo}/approve', headers=olga, json={}).status_code, 403)
        self.assertEqual(self.client.delete(f'/users/{hugo}', headers=self.ana).status_code, 200)

    def test_in_the_audit_trail(self):
        for endpoint in ('auth.register', 'auth.approve_user', 'access.ask_to_join',
                         'access.withdraw_request', 'access.answer_request'):
            self.assertTrue(audit.covered(endpoint), endpoint)


class JoiningAnExperiment(access_base.InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('eli', 'operator')
        self.make('nick', 'operator')
        self.restrict(eli='admin')
        self.eli, self.nick = self.login('eli'), self.login('nick')

    def test_ask_then_be_taken_in(self):
        self.assertEqual(self.client.get('/experiment/stats', headers=self.nick).status_code, 403)
        r = self.client.post('/experiment/access/request', headers=self.nick, json={'note': 'New in the group'})
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertEqual(self.client.get('/experiment/access/request', headers=self.nick).get_json()['request']['note'],
                         'New in the group')
        page = self.client.get('/experiment/access', headers=self.eli).get_json()
        self.assertEqual([q['username'] for q in page['requests']], ['nick'])
        r = self.client.post('/experiment/access/requests/nick', headers=self.eli, json={'role': 'viewer'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()['requests'], [])
        self.assertEqual(self.me(self.nick)['role'], 'viewer')
        self.assertEqual(self.client.get('/experiment/stats', headers=self.nick).status_code, 200)

    def test_turned_down_or_withdrawn(self):
        self.client.post('/experiment/access/request', headers=self.nick, json={})
        r = self.client.post('/experiment/access/requests/nick', headers=self.eli, json={'role': None})
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(self.me(self.nick)['role'])
        self.client.post('/experiment/access/request', headers=self.nick, json={})
        self.client.delete('/experiment/access/request', headers=self.nick)
        self.assertEqual(self.client.get('/experiment/access', headers=self.eli).get_json()['requests'], [])

    def test_a_member_cannot_ask_and_a_non_admin_cannot_answer(self):
        self.assertEqual(self.client.post('/experiment/access/request', headers=self.eli, json={}).status_code, 409)
        self.client.post('/experiment/access/request', headers=self.nick, json={})
        self.restrict(eli='admin', olga='operator')
        self.make('olga', 'operator')
        olga = self.login('olga')
        self.assertEqual(self.client.post('/experiment/access/requests/nick', headers=olga,
                                          json={'role': 'admin'}).status_code, 403)
        self.assertEqual(self.client.post('/experiment/access/requests/zed', headers=self.eli,
                                          json={'role': 'viewer'}).status_code, 404)


if __name__ == '__main__':
    unittest.main()
