"""
The audit trail: who did what, and when.

What a laboratory relies on it for:

* everything that changes something is recorded, with the account — also when
  it was refused, since "who tried" matters;
* nothing secret ever reaches the file, however the request spells it;
* reading is not recorded, and neither is anything on the short list of
  requests that only look;
* the experiment's file and the installation's each get what is theirs;
* the files stay bounded and readable, also with ten requests at once;
* a viewer cannot read it, and a broken disk does not break the DAQ;
* a route added later cannot go unnoticed.
"""

import csv
import io
import json
import os
import threading
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)

from app import db                                     # noqa: E402
from app.models.run_metadata import RunMetadata        # noqa: E402
from app.services import audit                         # noqa: E402
from app.utils.jwt_utils import ACTING_GETS            # noqa: E402
from tests.test_accounts import PASSWORD, FreshInstallation as _FreshInstallation   # noqa: E402

SECRETS = ('hunter2-secret', 'tok-0123456789', 'zulip-key-98765', 'nested-secret-1',
           'list-secret-2', 'query-secret-3', 'camel-secret-4', 'spaced-secret-5',
           'header-secret-6', 'bearer-secret-7abcdef', PASSWORD)


class AuditedInstallation(_FreshInstallation):
    """A fresh installation whose two audit files are its own."""

    def setUp(self):
        super().setUp()
        self.experiment_file = os.path.join(self.tmp.name, 'conf', 'audit.jsonl')
        self.home = os.path.join(self.tmp.name, 'home')
        os.makedirs(self.home)
        patches = [mock.patch.object(audit, 'EXPERIMENT_FILE', self.experiment_file),
                   mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.home})]
        # The DAQ behind the routes is one for the whole test run, with its
        # settings in the suite's working directory. These tests are about what
        # is written down, so what the requests would change is held still.
        from app.readers.current import service as current
        from app.routes import elog, experiment, notifications
        from app.boards import routes_caen as digitizer
        from app.runs import routes as run_routes
        patches += [
            mock.patch.object(run_routes.daq_mgr, 'set_run_number'),
            mock.patch.object(experiment.run_fields, 'save', return_value={}),
            mock.patch.object(digitizer, 'save_board_config', return_value=True),
            mock.patch.object(current, 'controller', mock.MagicMock()),
            mock.patch.object(notifications.daq_mgr.telegram, 'set_settings'),
            mock.patch.object(notifications.zulip, 'set_settings'),
            mock.patch.object(elog.elog_client, 'set_settings'),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        audit.anonymous_limit.clear()
        audit.refused_limit.clear()
        self.make('ana', 'admin')
        self.make('oleg', 'operator')
        self.make('vera', 'viewer')
        self.ana, self.oleg, self.vera = self.login('ana'), self.login('oleg'), self.login('vera')
        # The three logins above are not what the tests are about.
        self.forget()

    def forget(self):
        for log in (audit.experiment_log, audit.installation_log):
            for path in log.paths():
                if os.path.exists(path):
                    os.remove(path)

    def experiment(self):
        return list(audit.experiment_log.entries())

    def installation(self):
        return list(audit.installation_log.entries())

    def raw(self):
        text = ''
        for log in (audit.experiment_log, audit.installation_log):
            for path in log.paths():
                if os.path.exists(path):
                    with open(path, 'r', encoding='utf-8') as f:
                        text += f.read()
        return text

    def add_run(self, number):
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=number, username='oleg'))
            db.session.commit()


class WhatIsRecordedTests(AuditedInstallation):
    def test_automatic_tuner_actions_are_recorded_as_board_changes(self):
        manager = mock.Mock()
        for action in ('start', 'stop', 'freeze', 'resume'):
            getattr(manager, action).return_value = {'status': 'accepted'}
        manager.external_busy.return_value = False
        manager.job.return_value = None
        board_manager = mock.Mock()
        board_manager.is_running.return_value = False
        board_manager.get_boards.return_value = []
        actions = [('start', 'Started an automatic tuning scan or target queue'),
                   ('stop', 'Requested automatic tuning to stop after cleanup'),
                   ('freeze', 'Requested a checkpoint of the automatic tuning scan'),
                   ('resume/freeze-20261218-120000', 'Resumed automatic tuning from checkpoint freeze-20261218-120000'),
                   ('reconnect', 'Refreshed board connections from the automatic tuner')]
        with mock.patch('app.routes.autotune.manager', return_value=manager), \
                mock.patch('app.routes.autotune.get_daq_manager', return_value=board_manager):
            for path, summary in actions:
                self.forget()
                response = self.client.post('/autotune/' + path, headers=self.oleg, json={})
                self.assertIn(response.status_code, (200, 202), response.get_json())
                (entry,) = self.experiment()
                self.assertEqual(entry['action'], 'autotune.' + path.split('/')[0])
                self.assertEqual((entry['user'], entry['kind'], entry['summary']), ('oleg', 'boards', summary))

    def test_starting_and_stopping_a_run_say_who_and_which_run(self):
        from app.routes import experiment
        from app.runs import controller
        with self.app.app_context():
            pass
        ok = lambda *args, **kwargs: ({'message': 'done'}, 200)
        with mock.patch.object(controller, 'start', side_effect=ok), \
                mock.patch.object(controller, 'stop', side_effect=ok), \
                mock.patch.object(controller.daq_mgr, 'get_run_number', return_value=412), \
                mock.patch.object(controller.daq_mgr, 'is_running', return_value=True):
            self.assertEqual(self.client.post('/experiment/start_run', headers=self.oleg).status_code, 200)
            self.assertEqual(self.client.post('/experiment/stop_run', headers=self.ana,
                                              environ_base={'REMOTE_ADDR': '10.0.0.7'}).status_code, 200)
        stop, start = self.experiment()
        self.assertEqual((start['user'], start['role'], start['action'], start['summary'], start['run']),
                         ('oleg', 'operator', 'experiment.start_run', 'Started run 412', 412))
        self.assertEqual((stop['user'], stop['role'], stop['summary'], stop['run'], stop['address']),
                         ('ana', 'admin', 'Stopped run 412', 412, '10.0.0.7'))
        for entry in (start, stop):
            self.assertEqual((entry['method'], entry['status'], entry['kind']), ('POST', 200, 'run'))
            # Local time with its offset from UTC.
            self.assertRegex(entry['at'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$')
        self.assertEqual(self.installation(), [])

    def test_stopping_when_nothing_runs_names_no_run(self):
        from app.routes import experiment
        from app.runs import controller
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=False), \
                mock.patch.object(controller.acq, 'is_running', return_value=False):
            self.client.post('/experiment/stop_run', headers=self.oleg)
        (entry,) = self.experiment()
        self.assertIsNone(entry['run'])
        self.assertNotIn('412', entry['summary'])

    def test_a_register_write_says_which_register_of_which_board_and_the_value(self):
        self.client.post('/digitizer/0/setting/reg_1080', headers=self.oleg, json={'value': 42})
        (entry,) = self.experiment()
        self.assertEqual((entry['user'], entry['action'], entry['method'], entry['kind']),
                         ('oleg', 'digitizer.set_setting_online', 'POST', 'boards'))
        self.assertEqual(entry['summary'], 'Set register reg_1080 of board 0 to 42')
        self.assertEqual(entry['path'], '/digitizer/0/setting/reg_1080')

    def test_a_note_edit_is_recorded_against_its_run(self):
        self.add_run(412)
        response = self.client.post('/experiment/update_run_notes', headers=self.oleg,
                                    json={'run_number': 412, 'notes': 'Beam off at 03:10.'})
        self.assertEqual(response.status_code, 200, response.get_json())
        (entry,) = self.experiment()
        self.assertEqual((entry['user'], entry['summary'], entry['run'], entry['status']),
                         ('oleg', 'Edited the notes of run 412', 412, 200))
        self.assertEqual(entry['details']['body']['notes'], 'Beam off at 03:10.')

    def test_an_account_change_goes_to_the_installation_and_names_the_account(self):
        created = self.client.post('/users', headers=self.ana,
                                   json={'username': 'nina', 'password': PASSWORD, 'role': 'viewer'})
        self.assertEqual(created.status_code, 201)
        ident = created.get_json()['user']['id']
        self.client.patch(f'/users/{ident}', headers=self.ana, json={'role': 'operator'})
        self.client.delete(f'/users/{ident}', headers=self.ana)

        removed, changed, made = self.installation()
        self.assertEqual(made['summary'], 'Created the account nina (viewer)')
        self.assertEqual(changed['summary'], 'Changed the account nina (role operator)')
        self.assertEqual(removed['summary'], 'Removed the account nina')
        for entry in (removed, changed, made):
            self.assertEqual((entry['user'], entry['role'], entry['kind']), ('ana', 'admin', 'accounts'))
        self.assertEqual(self.experiment(), [])

    def test_a_login_and_a_failed_login_are_recorded_without_the_password(self):
        self.login('oleg')
        wrong = self.client.post('/login', json={'username': 'oleg', 'password': 'hunter2-secret'},
                                 environ_base={'REMOTE_ADDR': '192.168.1.50'})
        self.assertEqual(wrong.status_code, 401)
        failed, good = self.installation()
        self.assertEqual((good['user'], good['role'], good['summary'], good['status']),
                         ('oleg', 'operator', 'Logged in', 200))
        # Nobody was logged in: the name that was tried is in the sentence.
        self.assertEqual((failed['user'], failed['summary'], failed['status'], failed['address']),
                         (None, "Failed login as 'oleg'", 401, '192.168.1.50'))
        self.assertEqual(failed['details']['body'], {'username': 'oleg', 'password': audit.REDACTED})
        self.assertEqual(failed['message'], 'Invalid username or password')
        self.assertNotIn('hunter2-secret', self.raw())
        self.assertNotIn(PASSWORD, self.raw())
        # The session handed back is not kept either.
        self.assertNotIn('eyJ', self.raw())

    def test_the_first_run_setup_and_a_password_change_are_recorded(self):
        with self.app.app_context():
            from app.models.user import User
            User.query.delete()
            db.session.commit()
        made = self.client.post('/auth/setup', json={'username': 'first', 'password': PASSWORD})
        self.assertEqual(made.status_code, 201, made.get_json())
        auth = {'Authorization': f"Bearer {made.get_json()['token']}"}
        changed = self.client.post('/me/password', headers=auth,
                                   json={'current_password': PASSWORD, 'new_password': 'another long one'})
        self.assertEqual(changed.status_code, 200)
        password, setup = self.installation()
        self.assertEqual((setup['user'], setup['role'], setup['action']), ('first', 'admin', 'auth.setup'))
        self.assertIn('first administrator first', setup['summary'])
        self.assertEqual((password['user'], password['summary']), ('first', 'Changed their own password'))
        self.assertNotIn('another long one', self.raw())
        self.assertNotIn(PASSWORD, self.raw())

    def test_the_server_starting_and_stopping_are_in_both_files(self):
        audit.record_server_event('server.start', 'Server started in /data/experiment', pid=1)
        audit.record_server_event('server.stop', 'Server stopped')
        for entries in (self.experiment(), self.installation()):
            self.assertEqual([e['summary'] for e in entries],
                             ['Server stopped', 'Server started in /data/experiment'])
            self.assertEqual({e['kind'] for e in entries}, {'server'})
            self.assertIsNone(entries[0]['user'])

    def test_trying_to_stop_the_server_from_a_page_is_recorded_as_refused(self):
        from app.routes import ui
        with mock.patch.object(ui, 'shutdown', None):
            self.client.post('/api/server-control', headers=self.oleg, json={'action': 'start'})
            self.assertEqual(self.experiment(), [])
            self.client.post('/api/server-control', headers=self.oleg, json={'action': 'stop'})
        (entry,) = self.experiment()
        self.assertEqual((entry['user'], entry['summary'], entry['status']),
                         ('oleg', 'Tried to stop the DAQ server without the control token of the DAQ computer', 401))

    def test_a_restart_from_the_system_page_has_its_sentence(self):
        self.assertEqual(audit.sentence('diagnostics.restart_server', 202, {}, {}), 'Restarted the DAQ server')
        self.assertEqual(audit.sentence('diagnostics.restart_server', 202, {}, {'confirm_run': True},
                                        {'during_run': 'yes'}),
                         'Restarted the DAQ server: the run in progress was closed first')
        self.assertEqual(audit.sentence('diagnostics.restart_server', 409, {}, {}),
                         'Asked to restart the DAQ server; it was refused')


class RefusalTests(AuditedInstallation):
    def test_a_viewer_who_tries_is_recorded_as_having_tried(self):
        refused = self.client.post('/experiment/start_run', headers=self.vera)
        self.assertEqual(refused.status_code, 403)
        (entry,) = self.experiment()
        self.assertEqual((entry['user'], entry['role'], entry['status'], entry['action']),
                         ('vera', 'viewer', 403, 'experiment.start_run'))
        self.assertIn('can look but not change', entry['message'])

    def test_a_request_without_a_session_is_recorded_with_where_it_came_from(self):
        refused = self.client.post('/experiment/stop_run', environ_base={'REMOTE_ADDR': '10.1.2.3'})
        self.assertEqual(refused.status_code, 401)
        (entry,) = self.experiment()
        self.assertEqual((entry['user'], entry['role'], entry['status'], entry['address']),
                         (None, None, 401, '10.1.2.3'))

    def test_a_bad_request_is_recorded_with_what_the_server_said(self):
        refused = self.client.post('/experiment/update_run_flag', headers=self.oleg,
                                   json={'run_number': 3, 'flag': 'purple'})
        self.assertEqual(refused.status_code, 400)
        (entry,) = self.experiment()
        self.assertEqual((entry['user'], entry['status'], entry['run']), ('oleg', 400, 3))
        self.assertIn('Invalid flag', entry['message'])

    def test_an_operator_refused_an_administrators_job_is_recorded(self):
        refused = self.client.post('/users', headers=self.oleg,
                                   json={'username': 'mallory', 'password': PASSWORD, 'role': 'admin'})
        self.assertEqual(refused.status_code, 403)
        (entry,) = self.installation()
        self.assertEqual((entry['user'], entry['status']), ('oleg', 403))
        self.assertEqual(entry['summary'], 'Created the account mallory (admin)')

    def test_unknown_addresses_and_wrong_methods_are_not_recorded(self):
        self.assertEqual(self.client.delete('/experiment/start_run', headers=self.oleg).status_code, 405)
        self.client.post('/no/such/address', headers=self.oleg)
        self.client.post('/wp-login.php', json={'log': 'admin'})
        self.assertEqual(self.experiment() + self.installation(), [])

    def test_someone_without_an_account_cannot_flood_the_history_away(self):
        elsewhere = {'REMOTE_ADDR': '10.9.9.9'}
        for _ in range(audit.anonymous_limit.PER_MINUTE + 15):
            self.client.post('/experiment/stop_run', environ_base=elsewhere)
        self.assertEqual(len(self.experiment()), audit.anonymous_limit.PER_MINUTE)
        # Someone with a session, and another address, are not held back by it.
        self.client.post('/experiment/set_run_number', headers=self.oleg, json={'value': 'x'},
                         environ_base=elsewhere)
        self.client.post('/experiment/stop_run', environ_base={'REMOTE_ADDR': '10.9.9.10'})
        self.assertEqual(len(self.experiment()), audit.anonymous_limit.PER_MINUTE + 2)

    def test_what_was_left_out_is_said_when_recording_resumes(self):
        now = [1000.0]
        limit = audit._AnonymousLimit(clock=lambda: now[0])
        self.assertEqual([limit.allow('a') for _ in range(limit.PER_MINUTE)], [0] * limit.PER_MINUTE)
        self.assertIsNone(limit.allow('a'))
        self.assertIsNone(limit.allow('a'))
        now[0] += 61
        self.assertEqual(limit.allow('a'), 2)


class NotRecordedTests(AuditedInstallation):
    def test_reads_are_not_recorded(self):
        for url in ('/me', '/users', '/experiment/get_run_number', '/notifications/rules',
                    '/audit', '/audit/installation', '/audit/export', '/site/settings',
                    '/auth/status', '/digitizer/boards'):
            self.client.get(url, headers=self.ana)
        self.client.get('/audit', headers=self.vera)       # refused, and still only a read
        self.client.get('/users')
        self.assertEqual(self.experiment() + self.installation(), [])

    def test_requests_that_only_look_are_not_recorded_though_they_are_posts(self):
        self.client.post('/calib/solve', headers=self.oleg, json={'points': []})
        self.client.post('/analysis/query', headers=self.oleg, json={})
        self.client.post('/notifications/events/seen', headers=self.oleg, json={'ids': ['none']})
        self.client.post('/api/cache', headers=self.oleg,
                         json={'type': 'wave-config', 'data': {'selectedWaveform': {}}})
        self.client.put('/histograms/config/histograms/h1/zoom', headers=self.oleg, json={})
        self.assertEqual(self.experiment() + self.installation(), [])

    def test_every_exclusion_names_a_real_endpoint_and_gives_its_reason(self):
        endpoints = {rule.endpoint for rule in self.app.url_map.iter_rules()}
        for endpoint, reason in audit.NOT_RECORDED.items():
            self.assertIn(endpoint, endpoints, f'{endpoint} is excluded but is not a route')
            self.assertGreater(len(reason), 20, f'{endpoint} is excluded without a reason')
        # Nothing about runs, boards or accounts is on the list.
        for endpoint in ('experiment.start_run', 'experiment.stop_run', 'digitizer.set_setting',
                         'auth.login', 'auth.update_user', 'ui.server_control'):
            self.assertNotIn(endpoint, audit.NOT_RECORDED)


class CoverageTests(AuditedInstallation):
    def _state_changing(self):
        found = set()
        for rule in self.app.url_map.iter_rules():
            if (rule.methods - {'GET', 'HEAD', 'OPTIONS'}) or rule.endpoint in ACTING_GETS:
                found.add(rule.endpoint)
        return found

    def test_every_route_that_changes_something_has_been_thought_about(self):
        """A route added later: give it a sentence in audit.SENTENCES, or a
        line with the reason in audit.NOT_RECORDED."""
        endpoints = self._state_changing()
        self.assertGreater(len(endpoints), 80)
        missing = sorted(e for e in endpoints if not audit.covered(e))
        self.assertEqual(missing, [], 'routes that change something but have neither a sentence in '
                                      'app/services/audit.py (SENTENCES) nor a reason not to be '
                                      'recorded (NOT_RECORDED)')

    def test_every_route_that_changes_something_is_recorded_unless_excluded(self):
        for rule in self.app.url_map.iter_rules():
            for method in rule.methods - {'HEAD', 'OPTIONS'}:
                acts = method != 'GET' or rule.endpoint in ACTING_GETS
                expected = acts and rule.endpoint not in audit.NOT_RECORDED
                self.assertEqual(audit.should_record(rule.endpoint, method), expected,
                                 f'{method} {rule.rule}')

    def test_the_sentences_are_about_routes_that_exist(self):
        endpoints = self._state_changing()
        self.assertEqual(sorted(set(audit.SENTENCES) - endpoints), [])

    def test_a_name_that_does_not_read_as_an_action_is_noticed(self):
        self.assertTrue(audit.covered('stats.set_something_new'))
        self.assertFalse(audit.covered('experiment.frobnicate'))
        self.assertFalse(audit.covered('boards.calibrate_all'))
        # Recorded all the same: a missing sentence never loses an entry.
        self.assertTrue(audit.should_record('experiment.frobnicate', 'POST'))
        self.assertEqual(audit.sentence('experiment.frobnicate', 200, {}, {}), 'Experiment: frobnicate')

    def test_every_sentence_can_be_made_from_an_empty_request(self):
        for endpoint in self._state_changing():
            for status in (200, 400, 401):
                text = audit.sentence(endpoint, status, {}, None)
                self.assertTrue(text and '{' not in text, f'{endpoint}: {text!r}')


class SecretsTests(AuditedInstallation):
    def test_names_of_secrets_however_they_are_spelled(self):
        for name in ('password', 'Password', 'new_password', 'current_password', 'PASSWD', 'bot_token',
                     'botToken', 'access-token', 'client_secret', 'api_key', 'apiKey', 'API-KEY',
                     'apikey', 'X-Api-Key', 'key', 'Key', 'private key', 'ssh.key', 'Authorization',
                     'proxy_authorization', 'setup_code', 'Pass Word', 'pwd'):
            self.assertTrue(audit.is_secret_name(name), name)
        for name in ('username', 'keyboard', 'monkey', 'keys_pressed', 'run_number', 'notes',
                     'author', 'high_pass', 'passes', 'topic', 'stream', 'value', 'enabled'):
            self.assertFalse(audit.is_secret_name(name), name)

    def test_secrets_never_reach_the_file(self):
        self.client.post('/notifications/transports/telegram', headers=self.oleg,
                         json={'enabled': True, 'bot_token': 'tok-0123456789', 'chat_id': '-100'})
        self.client.post('/notifications/transports/zulip', headers=self.oleg,
                         json={'site': 'https://chat.example.org', 'api_key': 'zulip-key-98765',
                               'clear_api_key': False})
        self.client.post('/elog/settings', headers=self.oleg,
                         json={'url': 'https://elog.example.org', 'user': 'shift',
                               'password': 'hunter2-secret'})
        # Nested, in lists, oddly spelled, and where no route expects them.
        self.client.post('/experiment/add_run_metadata', headers=self.oleg, json={
            'run_number': 5,
            'parameters': {'deep': {'deeper': [{'Client-Secret': 'nested-secret-1'}]}},
            'things': [{'apiKey': 'camel-secret-4'}, ['x', {'PASS WORD': 'spaced-secret-5'}]],
            'tokens': ['list-secret-2'],
            'note': 'sent with Authorization: Bearer bearer-secret-7abcdef to the proxy',
            'header': 'X-Api-Key: header-secret-6',
        })
        self.client.post('/experiment/set_run_number?password=query-secret-3&value=7',
                         headers=self.oleg, json={'value': 7})
        self.client.put('/site/settings', headers=self.ana,
                        json={'name': 'Lab', 'smtp': {'password': 'hunter2-secret'}})

        raw = self.raw()
        self.assertGreaterEqual(len(self.experiment()), 5)
        self.assertEqual(len(self.installation()), 1)
        for secret in SECRETS:
            self.assertNotIn(secret, raw)
        self.assertNotIn(self.oleg['Authorization'].split()[1], raw)
        self.assertIn(audit.REDACTED, raw)

        by_action = {e['action']: e for e in self.experiment()}
        telegram = by_action['notifications.set_telegram']['details']['body']
        self.assertEqual(telegram, {'enabled': True, 'bot_token': audit.REDACTED, 'chat_id': '-100'})
        # What is not secret stays readable: that a key was *not* cleared.
        zulip = by_action['notifications.set_zulip']['details']['body']
        self.assertEqual(zulip['clear_api_key'], False)
        self.assertEqual(zulip['site'], 'https://chat.example.org')
        query = by_action['experiment.set_run_number']
        self.assertEqual(query['details']['query'], {'password': audit.REDACTED, 'value': '7'})
        self.assertEqual(query['path'], '/experiment/set_run_number')

    def test_a_setting_called_like_a_secret_keeps_its_value_out_of_the_address_too(self):
        self.client.post('/current/set/password', headers=self.oleg, json={'value': 'query-secret-3'})
        self.client.post('/digitizer/0/setting/api_key', headers=self.oleg,
                         json={'value': 'hunter2-secret'})
        self.assertEqual(len(self.experiment()), 2)
        for secret in SECRETS:
            self.assertNotIn(secret, self.raw())

    def test_a_secret_inside_a_text_is_removed_and_the_text_kept(self):
        cleaned = audit.sanitise({'notes': 'see https://shift:hunter2-secret@elog.example.org/x and '
                                           'token=tok-0123456789 then eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc'})
        for secret in ('hunter2-secret', 'tok-0123456789', 'eyJhbGci'):
            self.assertNotIn(secret, cleaned['notes'])
        self.assertIn('elog.example.org/x', cleaned['notes'])

    def test_long_values_are_cut_and_the_whole_detail_is_bounded(self):
        self.add_run(9)
        self.client.post('/experiment/update_run_notes', headers=self.oleg,
                         json={'run_number': 9, 'notes': 'n' * 50000})
        # No such run: refused, and recorded all the same.
        self.client.post('/experiment/update_run_notes', headers=self.oleg,
                         json={'run_number': 999999, 'notes': 'x',
                               'histograms': [{'id': f'h{i}', 'title': 't' * 190,
                                               'rois': [{'name': 'r' * 190}] * 30} for i in range(40)]})
        entries = self.experiment()
        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertLess(len(json.dumps(entry)), audit.MAX_DETAIL_BYTES + 1500)
        notes = entries[1]['details']['body']['notes']
        self.assertLess(len(notes), audit.MAX_TEXT + 40)
        self.assertIn('50000 characters', notes)
        self.assertTrue(entries[0]['details'].get('truncated'))

    def test_a_very_large_body_is_not_read_into_the_trail_at_all(self):
        self.client.post('/experiment/update_run_notes', headers=self.oleg,
                         json={'run_number': 999999, 'notes': 'x',
                               'histograms': [{'title': 't' * 1000}] * 800})
        (entry,) = self.experiment()
        self.assertRegex(entry['details']['body']['_body'], r'^\d+ bytes, not kept$')
        self.assertLess(len(json.dumps(entry)), 1500)

    def test_a_body_that_is_not_json_is_not_kept_and_not_an_error(self):
        for data, kind in ((b'\xff\xfe\x00 not json', 'application/json'),
                           (b'password=hunter2-secret', 'application/x-www-form-urlencoded'),
                           (b'[1, 2', 'application/json')):
            response = self.client.post('/experiment/set_run_number', headers=self.oleg,
                                        data=data, content_type=kind)
            self.assertLess(response.status_code, 500)
        self.assertEqual(len(self.experiment()), 3)
        self.assertNotIn('hunter2-secret', self.raw())


class TwoFilesTests(AuditedInstallation):
    def test_each_file_gets_what_is_its_own(self):
        self.client.post('/experiment/set_run_number', headers=self.oleg, json={'value': 12})
        self.client.put('/experiment/run_fields', headers=self.oleg, json={'fields': []})
        self.client.put('/site/settings', headers=self.ana, json={})
        self.client.delete('/backups/nothing.zip', headers=self.ana)
        self.client.post('/users', headers=self.ana, json={'username': 'x'})
        self.login('ana')

        self.assertEqual({e['action'].split('.')[0] for e in self.experiment()}, {'experiment'})
        self.assertEqual({e['action'].split('.')[0] for e in self.installation()},
                         {'site', 'backup', 'auth'})
        self.assertEqual(len(self.experiment()), 2)
        self.assertEqual(len(self.installation()), 4)
        self.assertTrue(os.path.samefile(os.path.dirname(audit.installation_log.path), self.home))

    @unittest.skipUnless(os.name == 'posix', 'file modes are POSIX')
    def test_the_installations_file_is_private(self):
        self.login('ana')
        self.assertEqual(os.stat(audit.installation_log.path).st_mode & 0o077, 0)

    def test_the_files_are_json_lines_in_utf8(self):
        self.add_run(3)
        self.client.post('/experiment/update_run_notes', headers=self.oleg,
                         json={'run_number': 3, 'notes': 'Fascio spento — 3 µA\nseconda riga'})
        with open(self.experiment_file, 'rb') as f:
            data = f.read()
        self.assertTrue(data.endswith(b'\n'))
        lines = data.decode('utf-8').splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn('µA', json.loads(lines[0])['details']['body']['notes'])


class FileTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'deep', 'audit.jsonl')

    def log(self, **kwargs):
        return audit.AuditFile(lambda: self.path, **kwargs)

    def test_rotation_keeps_the_entries_readable_in_order(self):
        log = self.log(max_bytes=2000, generations=5)
        for n in range(200):
            self.assertTrue(log.append({'id': f'{n:04x}', 'ts': float(n), 'summary': 'x' * 40}))
        files = sorted(os.listdir(os.path.dirname(self.path)))
        self.assertEqual(files, ['audit.jsonl'] + [f'audit.jsonl.{n}' for n in range(1, 6)])
        for name in files:
            self.assertLess(os.path.getsize(os.path.join(os.path.dirname(self.path), name)), 2200)
        numbers = [int(e['id'], 16) for e in log.entries()]
        # Newest first, without a gap, back to where the oldest generation ends.
        self.assertEqual(numbers[0], 199)
        self.assertEqual(numbers, list(range(199, 199 - len(numbers), -1)))
        self.assertGreater(len(numbers), 100)
        self.assertLess(len(numbers), 200)       # the oldest have gone, as meant

    def test_concurrent_writers_produce_whole_lines(self):
        log = self.log(max_bytes=20000, generations=5)
        each, threads = 150, 10

        def write(worker):
            for n in range(each):
                log.append({'id': f'{worker}-{n}', 'ts': 1.0, 'summary': 'é' * (20 + worker)})

        workers = [threading.Thread(target=write, args=(w,)) for w in range(threads)]
        readers_saw = []
        for worker in workers:
            worker.start()
        readers_saw.append(sum(1 for _ in log.entries()))      # a read in the middle
        for worker in workers:
            worker.join()

        seen = set()
        for path in log.paths():
            if not os.path.exists(path):
                continue
            with open(path, 'rb') as f:
                data = f.read()
            self.assertTrue(data.endswith(b'\n'))
            for line in data.decode('utf-8').splitlines():
                seen.add(json.loads(line)['id'])          # every line parses whole
        entries = list(log.entries())
        self.assertEqual(len(entries), len(seen))
        # Nothing rotated away here beyond the five generations.
        self.assertLessEqual(len(seen), each * threads)
        self.assertGreater(len(seen), 500)

    def test_a_damaged_line_does_not_hide_the_others(self):
        log = self.log()
        log.append({'id': 'a', 'ts': 1.0})
        with open(self.path, 'ab') as f:
            f.write(b'{"id": "half\n\xff\xfe\n[1, 2]\n\n')
        log.append({'id': 'b', 'ts': 2.0})
        self.assertEqual([e['id'] for e in log.entries()], ['b', 'a'])

    def test_a_file_that_cannot_be_written_is_said_once_and_never_raises(self):
        blocked = os.path.join(self.tmp.name, 'a-file')
        with open(blocked, 'w', encoding='utf-8') as f:
            f.write('in the way')
        log = audit.AuditFile(lambda: os.path.join(blocked, 'audit.jsonl'))
        with self.assertLogs(audit.logger, level='ERROR') as logged:
            self.assertFalse(log.append({'id': 'a'}))
            self.assertFalse(log.append({'id': 'b'}))
            self.assertFalse(log.append({'id': object()}))
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(list(log.entries()), [])


class WriteFailureTests(AuditedInstallation):
    def test_a_write_failure_does_not_break_the_request(self):
        self.add_run(4)
        with mock.patch.object(audit.os, 'open', side_effect=OSError('disk full')), \
                self.assertLogs(audit.logger, level='ERROR'):
            response = self.client.post('/experiment/update_run_notes', headers=self.oleg,
                                        json={'run_number': 4, 'notes': 'kept'})
            again = self.client.post('/login', json={'username': 'oleg', 'password': PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(again.status_code, 200)
        with self.app.app_context():
            self.assertEqual(RunMetadata.query.filter_by(run_number=4).first().notes, 'kept')

    def test_a_fault_in_the_recording_itself_does_not_break_the_request(self):
        with mock.patch.object(audit, 'sentence', side_effect=RuntimeError('a bug')), \
                mock.patch.object(audit, '_note_before', side_effect=RuntimeError('unused')):
            response = self.client.post('/experiment/set_run_number', headers=self.oleg, json={'value': 3})
        self.assertEqual(response.status_code, 200)


class ReadingTests(AuditedInstallation):
    def fill(self):
        """Six entries, one a second from 2026-03-14 08:00:00 local time."""
        from datetime import datetime
        self.t0 = datetime(2026, 3, 14, 8, 0, 0).timestamp()
        rows = [('oleg', 'operator', 'experiment.start_run', 'Started run 412', 200, 412),
                ('oleg', 'operator', 'digitizer.set_setting', 'Set register reg_1080 of board 0 to 42', 200, None),
                ('vera', 'viewer', 'experiment.stop_run', 'Stopped run 412', 403, 412),
                ('ana', 'admin', 'experiment.update_run_notes', 'Edited the notes of run 412', 200, 412),
                ('ana', 'admin', 'experiment.stop_run', 'Stopped run 412', 200, 412),
                ('Oleg', 'operator', 'experiment.start_run', 'Started run 413', 200, 413)]
        for n, (user, role, action, summary, status, run) in enumerate(rows):
            audit.record(action, summary, user=user, role=role, address='10.0.0.1', method='POST',
                         path='/x', status=status, run=run, at=self.t0 + n,
                         details={'body': {'threshold': 55}} if n == 1 else None)
        audit.record('auth.login', 'Logged in', user='ana', role='admin', scope='installation')

    def get(self, query='', who=None, url='/audit'):
        return self.client.get(f'{url}{"?" if query else ""}{query}', headers=who or self.oleg)

    def summaries(self, query=''):
        response = self.get(query)
        self.assertEqual(response.status_code, 200, response.get_json())
        return [e['summary'] for e in response.get_json()['entries']]

    def test_the_experiments_entries_come_newest_first(self):
        self.fill()
        body = self.get().get_json()
        self.assertEqual([e['summary'] for e in body['entries']][:2],
                         ['Started run 413', 'Stopped run 412'])
        self.assertEqual(len(body['entries']), 6)
        self.assertIsNone(body['next_cursor'])
        self.assertNotIn('Logged in', [e['summary'] for e in body['entries']])

    def test_filters(self):
        self.fill()
        self.assertEqual(len(self.summaries('user=oleg')), 3)           # whatever the capitals
        self.assertEqual(self.summaries('user=vera'), ['Stopped run 412'])
        self.assertEqual(self.summaries('action=digitizer.'), ['Set register reg_1080 of board 0 to 42'])
        self.assertEqual(len(self.summaries('action=experiment.st')), 4)
        self.assertEqual(self.summaries('action=experiment.stop_run&user=ana'), ['Stopped run 412'])
        self.assertEqual(len(self.summaries('run=412')), 4)
        self.assertEqual(self.summaries('run=413'), ['Started run 413'])
        self.assertEqual(self.summaries('run=1'), [])
        self.assertEqual(self.summaries('q=THRESHOLD'), ['Set register reg_1080 of board 0 to 42'])
        self.assertEqual(self.summaries('q=notes'), ['Edited the notes of run 412'])
        self.assertEqual(self.summaries('kind=boards'), ['Set register reg_1080 of board 0 to 42'])
        self.assertEqual(self.summaries('refused=1'), ['Stopped run 412'])
        self.assertEqual(len(self.summaries('since=2026-03-14T08:00:02')), 4)
        self.assertEqual(len(self.summaries('until=2026-03-14T08:00:02')), 3)
        self.assertEqual(self.summaries('since=2026-03-14T08:00:01&until=2026-03-14T08:00:01'),
                         ['Set register reg_1080 of board 0 to 42'])
        # With an offset or as UTC, the same instants.
        from datetime import datetime, timezone
        utc = datetime.fromtimestamp(self.t0 + 4, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.assertEqual(len(self.summaries(f'since={utc}')), 2)
        self.assertEqual(self.summaries('since=2030-01-01'), [])

    def test_the_cursor_walks_back_through_older_entries_without_repeats(self):
        self.fill()
        seen, cursor, pages = [], '', 0
        while True:
            body = self.get(f'limit=4&cursor={cursor}' if cursor else 'limit=4').get_json()
            seen += [e['id'] for e in body['entries']]
            pages += 1
            cursor = body['next_cursor']
            if not cursor:
                break
        self.assertEqual(pages, 2)
        self.assertEqual(len(seen), 6)
        self.assertEqual(len(set(seen)), 6)
        # With a filter, and when the page ends exactly at the last entry.
        body = self.get('limit=2&run=412').get_json()
        self.assertEqual(len(body['entries']), 2)
        rest = self.get(f"limit=2&run=412&cursor={body['next_cursor']}").get_json()
        self.assertEqual(len(rest['entries']), 2)
        self.assertIsNone(rest['next_cursor'])

    def test_the_cursor_still_finds_its_place_after_its_entry_is_gone(self):
        self.fill()
        body = self.get('limit=2').get_json()
        ts = body['next_cursor'].split('~')[0]
        rest = self.get(f'cursor={ts}~deadbeef').get_json()
        self.assertEqual(len(rest['entries']), 4)

    def test_the_limit_is_bounded(self):
        self.fill()
        self.assertEqual(len(self.summaries('limit=100000')), 6)
        self.assertEqual(audit.parse_limit('100000'), audit.MAX_LIMIT)
        self.assertEqual(len(self.summaries('limit=1')), 1)

    def test_malformed_query_parameters_are_400(self):
        self.fill()
        for query in ('since=yesterday', 'until=2026-13-45', 'since=2026-03-15&until=2026-03-14',
                      'limit=many', 'limit=0', 'limit=-3', 'limit=1e3', 'run=abc', 'run=-1', 'run=1.5',
                      'cursor=nonsense', 'cursor=1~', 'cursor=x~abc', 'cursor=nan~abc',
                      'cursor=1~../../etc', 'kind=everything', 'q=' + 'x' * 300,
                      'user=' + 'u' * 100, 'action=' + 'a' * 200, 'since=%00', 'run=%F0%9F%92%A5',
                      'since=99999999999999999999'):
            for url in ('/audit', '/audit/installation', '/audit/export'):
                response = self.get(query, who=self.ana, url=url)
                self.assertEqual(response.status_code, 400, f'{url}?{query}')
                self.assertTrue(response.get_json()['error'])
        self.assertEqual(self.get('scope=elsewhere', url='/audit/export').status_code, 400)

    def test_viewers_cannot_read_it_and_only_administrators_the_installations(self):
        self.fill()
        for url in ('/audit', '/audit/installation', '/audit/export',
                    '/audit/export?scope=installation'):
            self.assertEqual(self.client.get(url).status_code, 401, url)
            self.assertEqual(self.get(who=self.vera, url=url).status_code, 403, url)
        self.assertEqual(self.get(who=self.oleg, url='/audit').status_code, 200)
        self.assertEqual(self.get(who=self.oleg, url='/audit/export').status_code, 200)
        self.assertEqual(self.get(who=self.oleg, url='/audit/installation').status_code, 403)
        self.assertEqual(self.get(who=self.oleg, url='/audit/export?scope=installation').status_code, 403)
        installation = self.get(who=self.ana, url='/audit/installation').get_json()
        self.assertEqual([e['summary'] for e in installation['entries']], ['Logged in'])
        self.assertEqual(self.get(who=self.ana, url='/audit/export?scope=installation').status_code, 200)

    def test_the_csv_holds_the_filtered_entries_and_is_named_for_the_period(self):
        self.fill()
        audit.record('experiment.add_note', '=HYPERLINK("http://evil")', user='oleg', status=200,
                     at=self.t0 + 86400 * 2)
        response = self.get('run=412', url='/audit/export')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.mimetype.startswith('text/csv'))
        directory = os.path.basename(os.getcwd())
        self.assertRegex(response.headers['Content-Disposition'],
                         r'^attachment; filename="audit-[A-Za-z0-9._-]+-2026-03-14\.csv"$')
        self.assertIn(directory.strip('-.')[:10], response.headers['Content-Disposition'])
        rows = list(csv.reader(io.StringIO(response.get_data(as_text=True).lstrip('\ufeff'))))
        self.assertEqual(rows[0], list(audit.CSV_COLUMNS))
        self.assertEqual(len(rows), 1 + 4)
        first = dict(zip(rows[0], rows[1]))
        self.assertEqual((first['user'], first['summary'], first['status'], first['run']),
                         ('ana', 'Stopped run 412', '200', '412'))
        self.assertRegex(first['time'], r'^2026-03-14T08:00:04')

        everything = self.get(url='/audit/export')
        self.assertIn('2026-03-14_2026-03-16.csv', everything.headers['Content-Disposition'])
        cells = list(csv.reader(io.StringIO(everything.get_data(as_text=True))))
        self.assertEqual(len(cells), 1 + 7)
        # A cell a spreadsheet would run as a formula is made plain text.
        self.assertEqual(cells[1][6], '\'=HYPERLINK("http://evil")')

        asked = self.get('since=2026-03-01T00:00&until=2026-03-31T23:59', url='/audit/export')
        self.assertIn('2026-03-01_2026-03-31.csv', asked.headers['Content-Disposition'])
        empty = self.get('run=99999', url='/audit/export')
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(len(empty.get_data(as_text=True).strip().splitlines()), 1)

    def test_reading_spans_the_rotated_generations(self):
        with mock.patch.object(audit.experiment_log, 'max_bytes', 1500):
            for n in range(60):
                audit.record('experiment.set_run_number', f'Set the next run number to {n}',
                             user='oleg', status=200, at=1_700_000_000 + n)
        self.assertTrue(os.path.exists(self.experiment_file + '.2'))
        found, cursor = [], ''
        while True:
            body = self.get(f'limit=7&cursor={cursor}' if cursor else 'limit=7').get_json()
            found += [e['summary'] for e in body['entries']]
            cursor = body['next_cursor']
            if not cursor:
                break
        newest = [f'Set the next run number to {n}' for n in range(59, 59 - len(found), -1)]
        self.assertEqual(found, newest)
        self.assertGreater(len(found), 20)


if __name__ == '__main__':
    unittest.main()


class ReviewFindings(unittest.TestCase):
    """What an independent review found in the trail itself."""

    def test_head_on_a_get_that_acts_is_recorded_like_the_get(self):
        from app.utils import jwt_utils
        # No GET acts any more; were one listed, its HEAD would be recorded too.
        with unittest.mock.patch.object(jwt_utils, 'ACTING_GETS', frozenset({'digitizer.set_polarity'})):
            self.assertTrue(audit.should_record('digitizer.set_polarity', 'HEAD'))
            self.assertTrue(audit.should_record('digitizer.set_polarity', 'GET'))
        self.assertFalse(audit.should_record('experiment.get_all_run_metadata', 'HEAD'))

    def test_an_account_refused_over_and_over_cannot_push_the_history_out(self):
        now = [0.0]
        limit = audit._AnonymousLimit(clock=lambda: now[0])
        answers = [limit.allow('account:7') for _ in range(audit._AnonymousLimit.PER_MINUTE + 50)]
        self.assertEqual(sum(a is not None for a in answers), audit._AnonymousLimit.PER_MINUTE)
        now[0] = 61.0
        self.assertEqual(limit.allow('account:7'), 50)       # and the next entry says how many were dropped
        self.assertIsNot(audit.refused_limit, audit.anonymous_limit)

    def test_a_very_long_address_is_not_written_whole(self):
        self.assertLessEqual(audit.MAX_PATH, 500)
