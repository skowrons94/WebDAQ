"""
Access per experiment: "this experiment is ours".

What a laboratory hosting several groups relies on:

* an experiment nobody restricted behaves exactly as before — every account,
  with its role in the installation;
* a restricted one opens only to its members, each with the role its list gives
  them here, lower or higher than their own;
* someone who is not a member is refused everything, on every route, except
  learning why and changing their own password;
* an administrator of an experiment changes its list, and nothing of the
  installation; an administrator of the installation always gets in;
* a list damaged by hand closes the experiment rather than opening it.
"""

import json
import os
import shutil
import tempfile

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_accounts as base

from app.services import accounts, experiment_access       # noqa: E402
from app.utils.jwt_utils import (NOT_MEMBER_MAY, PUBLIC_ENDPOINTS,  # noqa: E402
                                 VIEWER_MAY_POST)

PASSWORD = base.PASSWORD
ACCESS = os.path.join('conf', 'access.json')


class InItsOwnExperiment(base.FreshInstallation):
    """A working directory per test: the access list is a file in it."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._work = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self._work.name, 'conf'))
        # The board list the suite runs with, where there is one.
        settings = os.path.join(self._cwd, 'conf', 'settings.json')
        if os.path.isfile(settings):
            shutil.copy(settings, os.path.join(self._work.name, 'conf', 'settings.json'))
        os.chdir(self._work.name)
        try:
            super().setUp()
        except Exception:
            os.chdir(self._cwd)
            raise

    def tearDown(self):
        # What a test registered to close (a store, an archive, a stand-in
        # server) is closed BEFORE the directories go: clean-ups otherwise run
        # after tearDown, and Windows does not remove a file that is open.
        self.doCleanups()
        from app.services import metric_store
        metric_store.close_store()
        try:
            super().tearDown()
        finally:
            os.chdir(self._cwd)
            self._work.cleanup()

    def write(self, content):
        with open(ACCESS, 'w', encoding='utf-8') as f:
            f.write(content if isinstance(content, str) else json.dumps(content))

    def restrict(self, **members):
        self.write({'restricted': True, 'members': members})

    def stored(self):
        with open(ACCESS, 'r', encoding='utf-8') as f:
            return json.load(f)

    def me(self, auth):
        response = self.client.get('/me', headers=auth)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()


class ThePeople(InItsOwnExperiment):
    """ana administers the installation; olga is an operator of it, victor a
    viewer, eve an operator who belongs to another group."""

    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('olga', 'operator')
        self.make('victor', 'viewer')
        self.make('eve', 'operator')
        self.ana, self.olga, self.victor, self.eve = (
            self.login(n) for n in ('ana', 'olga', 'victor', 'eve'))


# ── Not restricted: as before ────────────────────────────────────────────────

class UnrestrictedWithNoFileTests(base.RoleTests, InItsOwnExperiment):
    """Every promise about roles made before experiments had lists, kept by an
    experiment that has none."""

    def test_there_is_no_file_and_everyone_is_a_member(self):
        self.assertFalse(os.path.exists(ACCESS))
        me = self.me(self.viewer)
        self.assertEqual((me['role'], me['installation_role'], me['member'], me['experiment_admin']),
                         ('viewer', 'viewer', True, False))
        self.assertTrue(self.me(self.admin)['experiment_admin'])
        self.assertFalse(os.path.exists(ACCESS))      # asking wrote nothing


class UnrestrictedWithAListTests(base.RoleTests, InItsOwnExperiment):
    """The same promises where a list exists but the restriction is off: the
    roles in it decide nothing."""

    def setUp(self):
        super().setUp()
        self.write({'restricted': False, 'members': {'victor': 'admin', 'olga': 'viewer'}})

    def test_the_list_gives_nobody_a_role_while_the_restriction_is_off(self):
        self.assertEqual(self.me(self.viewer)['role'], 'viewer')
        self.assertEqual(self.me(self.operator)['role'], 'operator')
        response = self.client.put('/experiment/access', headers=self.operator, json={'restricted': True})
        self.assertEqual(response.status_code, 403)


# ── Restricted ───────────────────────────────────────────────────────────────

class NotAMemberTests(ThePeople):
    def setUp(self):
        super().setUp()
        self.restrict(olga='admin', victor='operator')

    def test_someone_who_is_not_a_member_is_refused_and_told_whom_to_ask(self):
        for method, url in (('GET', '/experiment/get_run_metadata'), ('POST', '/experiment/start_run'),
                            ('GET', '/experiment/access'), ('GET', '/experiment/info'),
                            ('GET', '/protected'), ('GET', '/protected?role=operator')):
            response = self.client.open(url, method=method, headers=self.eve, json={})
            self.assertEqual(response.status_code, 403, f'{method} {url}')
            self.assertEqual(response.get_json()['code'], 'not_member')
            self.assertIn('Ask olga.', response.get_json()['message'])

    def test_with_no_experiment_administrator_the_message_says_an_administrator(self):
        self.restrict(victor='operator')
        message = self.client.get('/experiment/info', headers=self.eve).get_json()['message']
        self.assertIn('Ask an administrator.', message)

    def test_every_route_refuses_someone_who_is_not_a_member(self):
        checked = 0
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in PUBLIC_ENDPOINTS | NOT_MEMBER_MAY:
                continue
            for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
                response = self.client.open(base.ClosedByDefaultTests._url(self, rule), method=method,
                                            headers=self.eve, json={})
                self.assertEqual(response.status_code, 403, f'{method} {rule.rule} ({rule.endpoint})')
                self.assertEqual(response.get_json()['code'], 'not_member', f'{method} {rule.rule}')
                checked += 1
        self.assertGreater(checked, 200)

    def test_what_stays_open_to_them_is_only_what_it_says(self):
        self.assertEqual(NOT_MEMBER_MAY, {'auth.me', 'auth.change_password',
                                          'access.get_my_request', 'access.ask_to_join', 'access.withdraw_request'})
        endpoints = {rule.endpoint for rule in self.app.url_map.iter_rules()}
        self.assertLessEqual(NOT_MEMBER_MAY, endpoints)

    def test_me_explains_instead_of_refusing(self):
        self.client.put('/experiment/info', headers=self.olga, json={'title': 'Carbon burning'})
        me = self.me(self.eve)
        self.assertEqual((me['username'], me['role'], me['installation_role'], me['member'],
                          me['experiment_admin']), ('eve', None, 'operator', False, False))
        self.assertEqual(me['experiment'], {'title': 'Carbon burning',
                                            'directory': os.path.basename(os.getcwd())})
        self.assertEqual(me['ask'], ['olga'])
        self.assertIn('Carbon burning', me['message'])

    def test_they_can_still_change_their_own_password(self):
        response = self.client.post('/me/password', headers=self.eve,
                                    json={'current_password': PASSWORD, 'new_password': PASSWORD + '!'})
        self.assertEqual(response.status_code, 200, response.get_json())

    def test_what_the_page_server_asks_for_itself_is_refused_too(self):
        # /api/server-control and /api/cache check the session themselves.
        stop = self.client.post('/api/server-control', headers=self.eve, json={'action': 'stop'})
        self.assertEqual(stop.status_code, 401)
        self.assertEqual(self.client.get('/api/server-control?logs=1', headers=self.eve).status_code, 401)
        cache = self.client.post('/api/cache', headers=self.eve,
                                 json={'type': 'wave-config', 'data': {}})
        self.assertEqual(cache.status_code, 403)

    def test_becoming_a_member_opens_the_door_without_logging_in_again(self):
        self.restrict(olga='admin', eve='viewer')
        self.assertEqual(self.client.get('/experiment/info', headers=self.eve).status_code, 200)
        self.assertEqual(self.me(self.eve)['role'], 'viewer')


class MemberRoleTests(ThePeople):
    def setUp(self):
        super().setUp()
        # olga, an operator of the installation, only looks here; victor, a
        # viewer of the installation, operates here.
        self.restrict(olga='viewer', victor='operator', eve='admin')

    def test_an_operator_of_the_installation_who_is_a_viewer_here_cannot_start_a_run(self):
        self.assertEqual(self.me(self.olga)['role'], 'viewer')
        for method, url in (('POST', '/experiment/start_run'), ('POST', '/experiment/add_note'),
                            ('POST', '/current/connect'), ('PUT', '/experiment/info')):
            response = self.client.open(url, method=method, headers=self.olga, json={})
            self.assertEqual(response.status_code, 403, f'{method} {url}')
            self.assertEqual(response.get_json()['code'], 'read_only')
        self.assertEqual(self.client.get('/experiment/get_run_metadata', headers=self.olga).status_code, 200)

    def test_every_route_that_is_not_a_read_refuses_a_member_who_is_a_viewer_here(self):
        allowed = VIEWER_MAY_POST | PUBLIC_ENDPOINTS
        checked = 0
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in allowed:
                continue
            for method in sorted(rule.methods - {'GET', 'HEAD', 'OPTIONS'}):
                url = base.ClosedByDefaultTests._url(self, rule)
                response = self.client.open(url, method=method, headers=self.olga, json={})
                self.assertEqual(response.status_code, 403, f'{method} {rule.rule}')
                self.assertEqual(response.get_json()['code'], 'read_only', f'{method} {rule.rule}')
                checked += 1
        self.assertGreater(checked, 50)

    def test_a_viewer_of_the_installation_who_is_an_operator_here_can(self):
        self.assertEqual(self.me(self.victor)['role'], 'operator')
        # 400 for the missing fields: the request got as far as the route.
        response = self.client.post('/experiment/append_run_note', headers=self.victor, json={})
        self.assertEqual(response.status_code, 400)
        saved = self.client.put('/experiment/info', headers=self.victor, json={'title': 'Ours'})
        self.assertEqual(saved.status_code, 200, saved.get_json())

    def test_the_role_question_and_the_page_server_judge_the_role_here(self):
        ask = lambda auth, role: self.client.get(f'/protected?role={role}', headers=auth).status_code
        self.assertEqual([ask(self.olga, 'operator'), ask(self.victor, 'operator'),
                          ask(self.victor, 'admin'), ask(self.eve, 'admin'), ask(self.ana, 'admin')],
                         [403, 200, 403, 200, 200])
        write = lambda auth: self.client.post('/api/cache', headers=auth,
                                              json={'type': 'wave-config', 'data': {}}).status_code
        self.assertEqual([write(self.olga), write(self.victor)], [403, 200])
        logs = lambda auth: self.client.get('/api/server-control?logs=1', headers=auth).status_code
        self.assertEqual([logs(self.olga), logs(self.victor)], [401, 200])

    def test_an_experiment_administrator_changes_the_list_and_nothing_of_the_installation(self):
        me = self.me(self.eve)
        self.assertEqual((me['role'], me['experiment_admin'], me['installation_admin']),
                         ('admin', True, False))
        changed = self.client.put('/experiment/access', headers=self.eve,
                                  json={'members': {'eve': 'admin', 'olga': 'operator'}})
        self.assertEqual(changed.status_code, 200, changed.get_json())
        self.assertEqual(self.stored(), {'restricted': True, 'members': {'eve': 'admin', 'olga': 'operator'}})
        self.assertEqual(self.me(self.olga)['role'], 'operator')
        self.assertFalse(self.me(self.victor)['member'])

        for method, url in (('GET', '/users'), ('POST', '/users'), ('PATCH', '/users/1'),
                            ('DELETE', '/users/1'), ('GET', '/site/settings'), ('PUT', '/site/settings'),
                            ('POST', '/site/template'), ('DELETE', '/site/template'),
                            ('GET', '/backups'), ('POST', '/backups')):
            response = self.client.open(url, method=method, headers=self.eve,
                                        json={'username': 'mallory', 'password': PASSWORD, 'role': 'admin'})
            self.assertEqual(response.status_code, 403, f'{method} {url}')
            self.assertEqual(response.get_json()['code'], 'admin_only')
        self.assertIsNone(self.account('mallory'))
        self.assertEqual(self.account('ana')['role'], 'admin')

    def test_members_see_the_list_and_only_its_administrators_change_it(self):
        for auth in (self.olga, self.victor):
            seen = self.client.get('/experiment/access', headers=auth)
            self.assertEqual(seen.status_code, 200)
            self.assertFalse(seen.get_json()['can_edit'])
            self.assertEqual([m['username'] for m in seen.get_json()['members']], ['eve', 'olga', 'victor'])
        refused = self.client.put('/experiment/access', headers=self.victor, json={'restricted': False})
        self.assertEqual(refused.status_code, 403)
        self.assertTrue(self.stored()['restricted'])

    def test_an_installation_administrator_always_gets_in_and_can_do_everything(self):
        me = self.me(self.ana)
        self.assertEqual((me['role'], me['member'], me['experiment_admin'], me['installation_admin']),
                         ('admin', True, True, True))
        for url in ('/users', '/site/settings', '/backups', '/experiment/access',
                    '/experiment/get_run_metadata'):
            self.assertEqual(self.client.get(url, headers=self.ana).status_code, 200, url)
        self.assertEqual(self.client.post('/experiment/append_run_note', headers=self.ana, json={}).status_code, 400)
        # Even listed as a viewer: the list cannot hold the installation's administrator back.
        self.restrict(ana='viewer')
        self.assertEqual(self.me(self.ana)['role'], 'admin')
        opened = self.client.put('/experiment/access', headers=self.ana, json={'restricted': False})
        self.assertEqual(opened.status_code, 200, opened.get_json())
        self.assertEqual(self.me(self.eve)['role'], 'operator')

    def test_names_are_matched_whatever_their_capitals(self):
        self.restrict(OLGA='operator', Victor='viewer')
        self.assertEqual(self.me(self.olga)['role'], 'operator')
        self.assertEqual(self.me(self.victor)['role'], 'viewer')
        # Saved from the page, a name is written the way its account writes it.
        self.client.put('/experiment/access', headers=self.ana, json={'members': {'OLGA': 'viewer'}})
        self.assertEqual(self.stored()['members'], {'olga': 'viewer'})

    def test_a_name_listed_before_its_account_exists_gets_in_once_it_does(self):
        saved = self.client.put('/experiment/access', headers=self.ana,
                                json={'members': {'eve': 'admin', 'Nora': 'operator'}})
        self.assertEqual(saved.status_code, 200, saved.get_json())
        listed = {m['username']: m for m in saved.get_json()['members']}
        self.assertFalse(listed['Nora']['has_account'])
        self.assertTrue(listed['eve']['has_account'])

        self.make('nora', 'viewer')
        nora = self.login('nora')
        self.assertEqual(self.me(nora)['role'], 'operator')
        self.assertTrue(self.client.get('/experiment/access', headers=nora).get_json()['members'][1]['has_account'])

    def test_a_removed_account_needs_nothing_done_to_the_list(self):
        with self.app.app_context():
            accounts.delete(accounts.find('victor'))
        self.assertEqual(self.client.get('/me', headers=self.victor).status_code, 401)
        seen = self.client.get('/experiment/access', headers=self.eve).get_json()
        self.assertFalse({m['username']: m for m in seen['members']}['victor']['has_account'])

    def test_an_experiment_administrator_cannot_take_their_own_role_away(self):
        before = self.stored()
        for body in ({'members': {'olga': 'admin'}},                    # leaving
                     {'members': {'eve': 'operator', 'olga': 'admin'}},   # a lower role
                     {'restricted': False}):                            # what the role rests on
            response = self.client.put('/experiment/access', headers=self.eve, json=body)
            self.assertEqual(response.status_code, 409, body)
            self.assertEqual(self.stored(), before)
        # Another administrator can.
        self.client.put('/experiment/access', headers=self.eve,
                        json={'members': {'eve': 'admin', 'olga': 'admin'}})
        done = self.client.put('/experiment/access', headers=self.olga, json={'members': {'olga': 'admin'}})
        self.assertEqual(done.status_code, 200, done.get_json())
        self.assertFalse(self.me(self.eve)['member'])

    def test_malformed_bodies_are_refusals_not_server_errors(self):
        before = self.stored()
        for body in (None, [], 'x', 5, {'restricted': 'yes'}, {'restricted': 1}, {'members': []},
                     {'members': 'eve'}, {'members': {'eve': 'emperor'}}, {'members': {'eve': None}},
                     {'members': {'eve': ['admin']}}, {'members': {'a b': 'viewer'}},
                     {'members': {'': 'viewer'}}, {'members': {'x': 'viewer'}},
                     {'members': {'olga': 'viewer', 'OLGA': 'admin'}}, {'owner': 'eve'},
                     {'members': {f'user{i}': 'viewer' for i in range(experiment_access.MAX_MEMBERS + 1)}}):
            response = self.client.put('/experiment/access', headers=self.ana, json=body)
            self.assertEqual(response.status_code, 400, body if not isinstance(body, dict) else list(body)[:1])
            self.assertTrue(response.get_json()['message'])
        raw = self.client.put('/experiment/access', headers=self.ana, data='{not json',
                              content_type='application/json')
        self.assertEqual(raw.status_code, 400)
        self.assertEqual(self.stored(), before)

    def test_restricting_with_nobody_listed_leaves_the_installation_administrators(self):
        saved = self.client.put('/experiment/access', headers=self.ana, json={'restricted': True, 'members': {}})
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertEqual(saved.get_json()['installation_admins'], ['ana'])
        self.assertFalse(self.me(self.eve)['member'])
        self.assertEqual(self.client.get('/experiment/access', headers=self.ana).status_code, 200)


class DamagedFileTests(ThePeople):
    """Absent means nobody restricted it. Damaged means: restricted, members
    unknown — only the installation's administrators, until one saves it again."""

    def test_an_absent_file_is_an_open_experiment(self):
        self.assertFalse(os.path.exists(ACCESS))
        for auth, role in ((self.olga, 'operator'), (self.victor, 'viewer'), (self.eve, 'operator')):
            self.assertEqual(self.me(auth)['role'], role)

    def test_a_file_edited_into_nonsense_closes_the_experiment(self):
        for nonsense in ('{"restricted": true, "members": {"olga": "admin"',     # cut short
                         '', 'null', '[]', '"open"', '{}',
                         '{"restricted": "no", "members": {}}',
                         '{"restricted": false, "members": ["olga"]}',
                         '{"members": {"olga": "admin"}}',
                         b'\xff\xfe\x00 not text'):
            with open(ACCESS, 'wb') as f:
                f.write(nonsense if isinstance(nonsense, bytes) else nonsense.encode())
            for auth in (self.olga, self.victor, self.eve):
                response = self.client.get('/experiment/info', headers=auth)
                self.assertEqual(response.status_code, 403, nonsense)
                self.assertEqual(response.get_json()['code'], 'not_member')
            self.assertEqual(self.me(self.ana)['role'], 'admin', nonsense)
            self.assertTrue(self.client.get('/experiment/access', headers=self.ana).get_json()['problem'])

    def test_an_entry_that_is_not_a_role_opens_nothing_and_the_rest_stands(self):
        self.write({'restricted': True, 'members': {'olga': 'operator', 'victor': 'emperor', 'eve': 5}})
        self.assertEqual(self.me(self.olga)['role'], 'operator')
        self.assertFalse(self.me(self.victor)['member'])
        self.assertFalse(self.me(self.eve)['member'])

    def test_a_name_written_twice_by_hand_has_the_lower_role(self):
        self.write('{"restricted": true, "members": {"Olga": "admin", "olga": "viewer"}}')
        self.assertEqual(self.me(self.olga)['role'], 'viewer')

    def test_an_installation_administrator_repairs_it_and_the_damaged_file_is_kept(self):
        self.write('{"restricted": true, "members": {"olga": ')
        saved = self.client.put('/experiment/access', headers=self.ana,
                                json={'restricted': True, 'members': {'olga': 'admin'}})
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertIsNone(saved.get_json()['problem'])
        self.assertEqual(self.me(self.olga)['role'], 'admin')
        self.assertEqual(len([n for n in os.listdir('conf') if n.startswith('access.json.unreadable-')]), 1)
        self.assertEqual([n for n in os.listdir('conf') if n.endswith('.tmp')], [])


class NotInTheTemplateTests(InItsOwnExperiment):
    def test_who_belongs_to_an_experiment_is_not_what_the_next_one_starts_with(self):
        from app.services import site
        self.assertNotIn('access.json', site.TEMPLATE_FILES)
