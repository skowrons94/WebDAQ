"""
The setup guide's state (app/services/setup_guide.py) and its routes.

* An installation that never started a guide is not shown one; creating the
  first administrator starts it; finished or closed, it does not come back.
* The state is kept in the installation directory, validated on the way in
  and on the way out.
* The ready-made sets of run parameters are ones services/run_fields.py takes.
* The routes are for administrators of the installation only, reading
  included, and answer nonsense with a 400.
* Where the data go and how much room is left there.
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

import tests  # noqa: F401,E402  (scratch installation directory and run database)
from tests import test_account                                # noqa: E402

from app import create_app                                    # noqa: E402
from app.services import audit, run_fields, setup_guide       # noqa: E402
from app.utils.jwt_utils import generate_token                # noqa: E402


class InAScratchInstallation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix='webdaq-guide-')
        self._env = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self._tmp})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def stored(self):
        with open(os.path.join(self._tmp, 'setup_guide.json'), encoding='utf-8') as f:
            return json.load(f)


class StateTests(InAScratchInstallation):
    def test_an_installation_that_never_started_one_has_none(self):
        self.assertEqual(setup_guide.load(), {'status': 'never', 'step': 0, 'steps': {}})
        self.assertFalse(os.path.exists(os.path.join(self._tmp, 'setup_guide.json')))

    def test_the_first_administrator_starts_it_once(self):
        state = setup_guide.begin('ana')
        self.assertEqual((state['status'], state['step'], state['started_by']), ('pending', 0, 'ana'))
        self.assertEqual(self.stored()['status'], 'pending')
        setup_guide.update({'status': 'done'}, 'ana')
        # Never put back in front of anybody.
        self.assertEqual(setup_guide.begin('ben')['status'], 'done')
        setup_guide.update({'status': 'dismissed'})
        self.assertEqual(setup_guide.begin('ben')['status'], 'dismissed')

    def test_it_remembers_the_step_and_what_became_of_each(self):
        setup_guide.begin('ana')
        setup_guide.update({'step': 2, 'steps': {'names': 'done', 'modules': 'skipped'}}, 'ana')
        state = setup_guide.load()
        self.assertEqual(state['step'], 2)
        self.assertEqual(state['steps'], {'names': 'done', 'modules': 'skipped'})
        self.assertEqual(state['updated_by'], 'ana')
        setup_guide.update({'steps': {'modules': None, 'hardware': 'done'}})
        self.assertEqual(setup_guide.load()['steps'], {'names': 'done', 'hardware': 'done'})

    def test_running_it_again_starts_from_the_first_step(self):
        setup_guide.begin('ana')
        setup_guide.update({'step': 6, 'steps': {'test': 'done'}, 'status': 'done'})
        state = setup_guide.update({'status': 'pending', 'restart': True}, 'ben')
        self.assertEqual((state['status'], state['step'], state['steps']), ('pending', 0, {}))
        # Opened again without starting over: where it was.
        setup_guide.update({'step': 3, 'status': 'dismissed'})
        self.assertEqual(setup_guide.update({'status': 'pending'})['step'], 3)

    def test_what_is_not_a_state_is_refused(self):
        setup_guide.begin('ana')
        for change in (None, [], 'done', {'status': 'never'}, {'status': 'finished'}, {'step': -1},
                       {'step': len(setup_guide.STEPS)}, {'step': '2'}, {'step': True}, {'step': 1.5},
                       {'steps': ['names']}, {'steps': {'nowhere': 'done'}}, {'steps': {'names': 'yes'}},
                       {'restart': 'yes'}, {'colour': 'blue'}):
            with self.assertRaises(setup_guide.GuideError, msg=repr(change)):
                setup_guide.update(change)
        setup_guide.update({'status': 'done'})
        with self.assertRaises(setup_guide.GuideError):
            setup_guide.update({'restart': True})
        self.assertEqual(setup_guide.load()['status'], 'done')

    def test_a_file_edited_into_nonsense_is_no_guide_not_an_error(self):
        path = os.path.join(self._tmp, 'setup_guide.json')
        for content in ('', '{', '[1, 2]', '"pending"'):
            with open(path, 'w', encoding='utf-8') as f:
                f.write(content)
            self.assertEqual(setup_guide.load()['status'], 'never', content)
        with open(path, 'w', encoding='utf-8-sig') as f:
            json.dump({'status': 'pending', 'step': 99, 'steps': {'names': 'done', 'x': 'done',
                                                                 'modules': 'perhaps'}, 'extra': 1}, f)
        self.assertEqual(setup_guide.load(), {'status': 'pending', 'step': 0, 'steps': {'names': 'done'}})

    def test_the_ready_made_sets_are_run_parameters(self):
        keys = [item['key'] for item in setup_guide.RUN_FIELD_SETS]
        self.assertEqual(len(set(keys)), len(keys))
        self.assertIn('empty', keys)
        for item in setup_guide.RUN_FIELD_SETS:
            self.assertTrue(item['label'] and item['description'], item['key'])
            cleaned = run_fields.clean_fields(item['fields'])
            self.assertEqual([f['key'] for f in cleaned], [f['key'] for f in item['fields']])
        described = setup_guide.describe()
        self.assertEqual(described['order'], list(setup_guide.STEPS))
        self.assertEqual(len(described['run_field_sets']), len(setup_guide.RUN_FIELD_SETS))

    def test_where_the_data_go(self):
        work = os.path.join(self._tmp, 'experiment')
        os.makedirs(os.path.join(work, 'data'))
        found = setup_guide.storage(work)
        self.assertEqual(found['directory'], work)
        self.assertEqual(found['data_directory'], os.path.join(work, 'data'))
        self.assertEqual(found['backups_directory'], os.path.join(work, 'backups'))
        self.assertIs(found['automatic_backups'], True)
        self.assertTrue(0 < found['free_bytes'] <= found['total_bytes'])
        # A directory that is not there yet is not an error.
        missing = setup_guide.storage(os.path.join(self._tmp, 'not-yet', 'deeper'))
        self.assertIsNone(missing['free_bytes'])


class RouteTests(InAScratchInstallation):
    """The accounts stay the suite's (their database is opened once per
    process); only the guide's file is in the scratch directory."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.tokens = {role: generate_token(test_account(role))
                          for role in ('admin', 'operator', 'viewer')}
        cls.client = cls.app.test_client()

    def call(self, method, path, body=None, role='admin'):
        headers = {'Authorization': f'Bearer {self.tokens[role]}'} if role else {}
        response = self.client.open(path, method=method, json=body, headers=headers)
        return response.status_code, response.get_json(silent=True)

    def test_nobody_but_an_administrator_sees_or_moves_it(self):
        for role in ('operator', 'viewer'):
            self.assertEqual(self.call('GET', '/setup/guide', role=role)[0], 403, role)
            self.assertEqual(self.call('PUT', '/setup/guide', {'status': 'pending'}, role=role)[0], 403, role)
            self.assertEqual(self.call('GET', '/setup/storage', role=role)[0], 403, role)
        for method, path in (('GET', '/setup/guide'), ('PUT', '/setup/guide'), ('GET', '/setup/storage')):
            self.assertEqual(self.call(method, path, role=None)[0], 401, path)
        self.assertEqual(setup_guide.load()['status'], 'never')

    def test_the_guide_from_start_to_finish(self):
        status, body = self.call('GET', '/setup/guide')
        self.assertEqual((status, body['status'], body['step']), (200, 'never', 0))
        self.assertEqual(body['order'], list(setup_guide.STEPS))
        self.assertEqual([s['key'] for s in body['run_field_sets']],
                         [s['key'] for s in setup_guide.RUN_FIELD_SETS])
        status, body = self.call('PUT', '/setup/guide', {'status': 'pending', 'restart': True})
        self.assertEqual((status, body['status']), (200, 'pending'))
        for index, key in enumerate(setup_guide.STEPS):
            outcome = 'skipped' if key == 'people' else 'done'
            status, body = self.call('PUT', '/setup/guide', {
                'step': min(index + 1, len(setup_guide.STEPS) - 1), 'steps': {key: outcome}})
            self.assertEqual(status, 200, body)
        status, body = self.call('PUT', '/setup/guide', {'status': 'done'})
        self.assertEqual(body['status'], 'done')
        self.assertEqual(body['steps']['people'], 'skipped')
        self.assertEqual(len(body['steps']), len(setup_guide.STEPS))
        self.assertEqual(body['updated_by'], 'test-admin')
        self.assertEqual(self.stored()['status'], 'done')

    def test_nonsense_is_refused_not_an_error(self):
        for body in ({'status': 'never'}, {'step': 99}, {'steps': {'x': 'done'}}, {'other': 1}):
            status, answer = self.call('PUT', '/setup/guide', body)
            self.assertEqual(status, 400, body)
            self.assertIn('message', answer)
        headers = {'Authorization': f"Bearer {self.tokens['admin']}"}
        for raw in ('[1]', '"done"', 'not json'):
            response = self.client.put('/setup/guide', data=raw, content_type='application/json',
                                       headers=headers)
            self.assertEqual(response.status_code, 400, raw)
        self.assertEqual(self.client.put('/setup/guide', headers=headers).status_code, 400)

    def test_storage_is_this_experiments_directory(self):
        status, body = self.call('GET', '/setup/storage')
        self.assertEqual(status, 200)
        self.assertEqual(body['directory'], os.getcwd())
        self.assertGreater(body['free_bytes'], 0)

    def test_the_trail_says_what_was_done_with_it(self):
        self.assertTrue(audit.covered('setup.set_guide'))
        self.assertTrue(audit.covered('setup.set_demo'))
        self.assertTrue(audit.covered('backup.set_backup_settings'))
        self.assertEqual(audit.sentence('setup.set_guide', 200, {}, {'status': 'done'}),
                         'Finished the setup guide')
        self.assertEqual(audit.sentence('setup.set_guide', 200, {}, {'step': 2}),
                         'Went on with the setup guide')
        self.assertIn('demo mode on', audit.sentence('setup.set_demo', 200, {}, {'enabled': True}))
        self.assertIn('demo mode off', audit.sentence('setup.set_demo', 200, {}, {'enabled': False}))
        self.assertIn('backups off', audit.sentence('backup.set_backup_settings', 200, {},
                                                    {'automatic': False}))


class FirstAdministratorTests(InAScratchInstallation):
    """A new installation: its own, empty, accounts."""

    def test_setting_up_the_installation_starts_the_guide(self):
        app = create_app()
        client = app.test_client()
        self.assertTrue(client.get('/auth/status').get_json()['setup_required'])
        response = client.post('/auth/setup', json={'username': 'ana', 'password': 'a long enough password'})
        self.assertEqual(response.status_code, 201, response.get_json())
        body = response.get_json()
        self.assertIs(body['setup_guide'], True)
        self.assertEqual(setup_guide.load()['status'], 'pending')
        self.assertEqual(setup_guide.load()['started_by'], 'ana')
        # Her session reads it; once she closes it, it is closed for everyone.
        headers = {'Authorization': f"Bearer {body['token']}"}
        self.assertEqual(client.get('/setup/guide', headers=headers).get_json()['status'], 'pending')
        closed = client.put('/setup/guide', json={'status': 'dismissed'}, headers=headers)
        self.assertEqual(closed.get_json()['status'], 'dismissed')
        self.assertEqual(setup_guide.begin('ben')['status'], 'dismissed')

    def test_an_installation_with_accounts_and_no_guide_is_left_alone(self):
        from app.services import accounts
        app = create_app()
        with app.app_context():
            accounts.create('old-admin', 'a long enough password', role='admin')
            token = generate_token(accounts.find('old-admin'))
        answer = app.test_client().get('/setup/guide', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(answer.get_json()['status'], 'never')


if __name__ == '__main__':
    unittest.main()
