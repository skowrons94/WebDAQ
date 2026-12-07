"""
The alarm routes: who may do what, and one alarm followed from its rule to
its line in the logbook.

Viewers see; operators acknowledge and mute; an administrator of the
experiment edits the rules, the transports and the routing. Every one of
those actions leaves a sentence in the audit trail, and nothing secret — a
mail password, a webhook's secret, the address of a chat webhook — reaches
it, a viewer's screen, or a backup made "without credentials".

The application here is the real one in a scratch experiment directory. The
mail and chat servers are the small ones of test_alarm_transports.py.
"""

import json
import os
import time
import unittest
import zipfile
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

import tests  # noqa: F401,E402  (scratch installation directory and run database)
from tests import test_experiment_access as base                    # noqa: E402
from tests.test_alarm_transports import HookServer, MailServer      # noqa: E402

from app import db                                                  # noqa: E402
from app.models.log_entry import LogEntry                           # noqa: E402
from app.models.run_metadata import RunMetadata                     # noqa: E402
from app.services import (alert_log, alerting, audit, backup, metric_store,   # noqa: E402
                          metrics)
from app.services.alarms import AlarmStore                          # noqa: E402
from app.services.alert_delivery import Delivery                    # noqa: E402
from app.services.email_notifier import EmailNotifier               # noqa: E402
from app.services.webhook_notifier import WebhookNotifier           # noqa: E402


# A time as an alarm's story writes it: 14:02, with the date once midnight has
# passed since the alarm started (these tests move the clock by an hour).
CLOCK = r'(\d{4}-\d\d-\d\d )?\d\d:\d\d'


class Quiet:
    """Telegram and Zulip, switched off: nothing here may reach the outside."""
    enabled = False

    def is_configured(self):
        return False

    def send_message(self, message):
        raise AssertionError('a test tried to send a real message')

    def get_settings(self):
        return {'enabled': False, 'configured': False}


class AlarmRoutesCase(base.InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        from app.routes import notifications
        self.notifications = notifications
        self.alerts = notifications.alerts
        self.offset = 0.0
        self.email = EmailNotifier()
        self.webhook = WebhookNotifier(sleep=lambda seconds: None)
        metric_store.close_store()
        alert_log._log = None
        audit.refused_limit.clear()
        clock = lambda: time.time() + self.offset      # noqa: E731
        transports = {'telegram': Quiet(), 'zulip': Quiet(), 'email': self.email, 'webhook': self.webhook}
        # The manager behind the routes is one for the process. For the length
        # of a test it is given this experiment's files, the test's transports
        # and a clock the test can move; in line, so that what an alarm set
        # off has happened when the call returns.
        patches = [
            mock.patch.object(audit, 'EXPERIMENT_FILE', os.path.join(os.getcwd(), 'conf', 'audit.jsonl')),
            mock.patch.object(notifications, 'email', self.email),
            mock.patch.object(notifications, 'webhook', self.webhook),
            mock.patch.object(self.alerts, '_transports', transports),
            mock.patch.object(self.alerts, 'clock', clock),
            mock.patch.object(self.alerts, 'rules', []),
            mock.patch.object(self.alerts, 'state', {}),
            mock.patch.object(self.alerts, 'alarms', AlarmStore()),
            mock.patch.object(self.alerts, 'delivery', Delivery(lambda: transports, clock=clock, inline=True)),
            mock.patch.object(self.alerts._aside, 'inline', True),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(metric_store.close_store)
        self.addCleanup(setattr, alert_log, '_log', None)
        self.make('ana', 'admin')
        self.make('oleg', 'operator')
        self.make('vera', 'viewer')
        self.ana, self.oleg, self.vera = (self.login(name) for name in ('ana', 'oleg', 'vera'))

    # ── helpers ──
    def post(self, url, auth, body=None, expect=200):
        response = self.client.post(url, headers=auth, json=body if body is not None else {})
        self.assertEqual(response.status_code, expect, response.get_json())
        return response.get_json()

    def get(self, url, auth=None):
        response = self.client.get(url, headers=auth or self.vera)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def rule(self, auth=None, expect=201, **given):
        params = given.pop('params', {})
        if isinstance(params, dict):
            params = dict({'source': 'metric', 'metric': 'lab.pressure', 'condition': 'above',
                           'threshold': 5, 'seconds': 0, 'poll_seconds': 2, 'unit': 'mbar'}, **params)
        body = dict({'type': 'measurement', 'name': 'Pressure', 'severity': 'critical',
                     'transports': ['email', 'webhook'], 'params': params}, **given)
        return self.post('/notifications/rules', auth or self.ana, body, expect)

    def measure(self, value, name='lab.pressure'):
        """A new point in the experiment's own store, then one pass of the watcher."""
        self.offset += 10.0
        metrics.write_builtin([(name, value, time.time())])
        self.assertTrue(metric_store.get_store().flush())
        return self.alerts.evaluate()

    def audit_sentences(self):
        try:
            with open(audit.EXPERIMENT_FILE, encoding='utf-8') as f:
                return [json.loads(line)['summary'] for line in f if line.strip()]
        except OSError:
            return []

    def audit_text(self):
        with open(audit.EXPERIMENT_FILE, encoding='utf-8') as f:
            return f.read()


class RoleTests(AlarmRoutesCase):
    def test_everyone_sees(self):
        self.rule()
        for auth in (self.vera, self.oleg, self.ana):
            for url in ('/notifications/rules', '/notifications/rules/options', '/notifications/alarms',
                        '/notifications/alarms/summary', '/notifications/transports',
                        '/notifications/delivery', '/notifications/status', '/notifications/events'):
                self.assertEqual(self.client.get(url, headers=auth).status_code, 200, url)

    def test_nothing_is_shown_without_a_session(self):
        for url in ('/notifications/alarms', '/notifications/alarms/summary', '/notifications/delivery',
                    '/notifications/rules/options'):
            self.assertEqual(self.client.get(url).status_code, 401, url)
        for url in ('/notifications/mute', '/notifications/unmute', '/notifications/alarms/x/acknowledge',
                    '/notifications/routing', '/notifications/transports/email',
                    '/notifications/transports/webhook', '/notifications/rules/preview'):
            self.assertEqual(self.client.post(url, json={}).status_code, 401, url)

    def test_only_an_administrator_edits_rules_transports_and_routing(self):
        rule = self.rule()['rule']
        attempts = [
            ('post', '/notifications/rules', {'type': 'measurement', 'params': {'source': 'beam_current'}}),
            ('put', f"/notifications/rules/{rule['id']}", {'enabled': False}),
            ('delete', f"/notifications/rules/{rule['id']}", None),
            ('post', '/notifications/settings', {'notify_recovery': False}),
            ('post', '/notifications/transports/telegram', {'enabled': True}),
            ('post', '/notifications/transports/zulip', {'enabled': True}),
            ('post', '/notifications/transports/email', {'host': 'smtp.evil.example'}),
            ('post', '/notifications/transports/webhook', {'endpoints': []}),
            ('post', '/notifications/transports/email/test', {}),
            ('post', '/notifications/routing', {'logbook': False}),
            ('delete', '/notifications/events', None),
            ('post', '/experiment/set_telegram_settings', {'enabled': True}),
        ]
        for auth in (self.oleg, self.vera):
            for method, url, body in attempts:
                response = getattr(self.client, method)(url, headers=auth, json=body)
                self.assertEqual(response.status_code, 403, (method, url, response.get_json()))
        # Nothing changed.
        self.assertEqual(self.get('/notifications/rules')['rules'], [rule])
        self.assertEqual(self.email.host, '')
        self.assertTrue(self.alerts.delivery.logbook)
        self.assertTrue(self.alerts.notify_recovery)

    def test_an_operator_acknowledges_and_mutes_and_a_viewer_does_neither(self):
        self.rule()
        self.measure(9)
        alarm = self.get('/notifications/alarms')['active'][0]
        for url, body in ((f"/notifications/alarms/{alarm['id']}/acknowledge", {'comment': 'mine'}),
                          ('/notifications/mute', {'minutes': 60}), ('/notifications/unmute', {})):
            self.assertEqual(self.client.post(url, headers=self.vera, json=body).status_code, 403, url)
        self.assertEqual(self.get('/notifications/alarms')['active'][0]['state'], 'active')
        self.assertIsNone(self.get('/notifications/alarms/summary')['mute'])

        taken = self.post(f"/notifications/alarms/{alarm['id']}/acknowledge", self.oleg, {'comment': 'mine'})
        self.assertEqual((taken['alarm']['state'], taken['alarm']['acknowledged_by']), ('acknowledged', 'oleg'))
        muted = self.post('/notifications/mute', self.oleg, {'minutes': 60, 'reason': 'target change'})
        self.assertEqual(muted['mute']['by'], 'oleg')
        self.post('/notifications/unmute', self.oleg)

    def test_an_api_token_cannot_edit_what_an_administrator_edits(self):
        created = self.post('/me/tokens', self.ana, {'name': 'script', 'role': 'operator', 'read_only': False},
                            expect=201)
        token = {'Authorization': f"Bearer {created['token']}"}
        self.assertEqual(self.client.get('/notifications/alarms/summary', headers=token).status_code, 200)
        self.assertEqual(self.client.post('/notifications/mute', headers=token,
                                          json={'minutes': 10}).status_code, 200)
        for url, body in (('/notifications/rules', {'type': 'board_failure'}),
                          ('/notifications/transports/webhook', {'endpoints': []}),
                          ('/notifications/routing', {'logbook': False})):
            self.assertEqual(self.client.post(url, headers=token, json=body).status_code, 403, url)
        # The mute names the account behind the token.
        self.assertEqual(self.get('/notifications/alarms/summary')['mute']['by'], 'ana')


class RuleRouteTests(AlarmRoutesCase):
    def test_the_builder_is_given_what_it_offers(self):
        options = self.get('/notifications/rules/options')
        self.assertEqual({source['key'] for source in options['sources']},
                         {'metric', 'board_rate', 'channel_rate', 'beam_current', 'run_state', 'run_duration',
                          'disk_free', 'since_last_event', 'since_last_backup', 'board_link', 'slow_control', 'current_monitor'})
        self.assertEqual(options['conditions'], ['above', 'below', 'outside', 'no_data', 'changed', 'equals'])
        self.assertEqual(options['severities'], ['info', 'warning', 'critical'])
        self.assertEqual(options['applies'], ['always', 'run', 'no_run', 'run_types'])
        self.assertEqual([t['key'] for t in options['transports']], ['telegram', 'zulip', 'email', 'webhook'])
        self.assertEqual(len(options['templates']), 5)
        self.assertTrue(options['run_types'])
        self.assertIn('value', [field['key'] for field in options['message_fields']])
        self.assertIsInstance(options['boards'], list)

    def test_every_ready_made_rule_can_be_saved_as_it_is(self):
        for template in self.get('/notifications/rules/options')['templates']:
            saved = self.post('/notifications/rules', self.ana,
                              dict(template['rule'], type='measurement', transports=['email']), expect=201)
            self.assertEqual(saved['rule']['name'], template['rule']['name'])
        self.assertEqual(len(self.get('/notifications/rules')['rules']), 5)
        # And watched, with what this server has, without a failure.
        self.alerts.evaluate()

    def test_a_rule_is_saved_changed_and_deleted(self):
        rule = self.rule(repeat_seconds=600, on_critical='mark_run')['rule']
        self.assertEqual((rule['severity'], rule['repeat_seconds'], rule['on_critical']),
                         ('critical', 600, 'mark_run'))
        with open('conf/alerts.json', encoding='utf-8') as f:
            self.assertEqual(json.load(f)['rules'], [rule])
        changed = self.client.put(f"/notifications/rules/{rule['id']}", headers=self.ana,
                                  json={'severity': 'warning', 'params': {'threshold': 8}}).get_json()['rule']
        self.assertEqual((changed['severity'], changed['params']['threshold'], changed['on_critical']),
                         ('warning', 8.0, 'none'))
        self.assertEqual(changed['params']['metric'], 'lab.pressure')
        self.assertEqual(self.client.delete(f"/notifications/rules/{rule['id']}", headers=self.ana).status_code, 200)
        self.assertEqual(self.get('/notifications/rules')['rules'], [])

    def test_a_wrong_rule_is_a_400_with_a_sentence(self):
        for given in ({'params': {'source': 'metric', 'metric': ''}},
                      {'params': {'condition': 'outside', 'low': 5, 'high': 1}},
                      {'severity': 'loud'}, {'repeat_seconds': 'often'}, {'transports': ['pigeon']},
                      {'params': 'above 5'}, {'transports': 5}, {'name': 'x' * 300}):
            answer = self.rule(expect=400, **given)
            self.assertTrue(answer.get('error'), given)
        self.assertEqual(self.client.post('/notifications/rules', headers=self.ana, data='[1]',
                                          content_type='application/json').status_code, 400)

    def test_the_preview_counts_what_the_store_holds(self):
        now = int(time.time())
        points = [('lab.pressure', 9.0 if (2400 <= age <= 3000 or 600 <= age <= 900) else 1.0, now - age)
                  for age in range(7200, 0, -10)]
        metrics.write_builtin(points)
        self.assertTrue(metric_store.get_store().flush())
        body = {'type': 'measurement', 'name': 'Pressure',
                'params': {'source': 'metric', 'metric': 'lab.pressure', 'condition': 'above',
                           'threshold': 5, 'seconds': 120}}
        result = self.post('/notifications/rules/preview', self.oleg, body)
        self.assertTrue(result['available'])
        self.assertEqual((result['fired'], result['hours']), (2, 24))
        self.assertEqual(len(result['episodes']), 2)
        self.assertFalse(result['active_at_end'])
        # A longer duration, and only the long excursion is left.
        body['params']['seconds'] = 450
        self.assertEqual(self.post('/notifications/rules/preview', self.oleg, body)['fired'], 1)
        # Nothing was saved, and nothing was written down as an action.
        self.assertEqual(self.get('/notifications/rules')['rules'], [])
        self.assertEqual(self.audit_sentences(), [])

    def test_the_preview_knows_the_runs(self):
        from datetime import datetime, timedelta
        now = datetime.now().replace(microsecond=0)
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=7, start_time=now - timedelta(hours=5),
                                       end_time=now - timedelta(hours=2), run_type='longrun'))
            db.session.add(RunMetadata(run_number=8, start_time=now - timedelta(minutes=30), run_type='scan'))
            db.session.commit()
        body = {'type': 'measurement', 'params': {'source': 'run_duration', 'condition': 'above',
                                                  'threshold': 120, 'seconds': 0, 'applies': 'run'}}
        result = self.post('/notifications/rules/preview', self.ana, body)
        self.assertEqual(result['fired'], 1)
        self.assertAlmostEqual(result['episodes'][0]['start'], (now - timedelta(hours=3)).timestamp(), delta=90)

    def test_a_source_without_a_past_answers_so_and_a_wrong_rule_is_refused(self):
        answer = self.post('/notifications/rules/preview', self.ana,
                           {'type': 'measurement', 'params': {'source': 'disk_free', 'condition': 'below'}})
        self.assertFalse(answer['available'])
        self.assertIn('cannot be tried on the past', answer['reason'])
        older = self.post('/notifications/rules/preview', self.ana, {'type': 'beam_current'})
        self.assertFalse(older['available'])
        self.post('/notifications/rules/preview', self.ana,
                  {'type': 'measurement', 'params': {'source': 'metric'}}, expect=400)
        self.post('/notifications/rules/preview', self.ana,
                  {'type': 'measurement', 'hours': 100000, 'params': {'source': 'beam_current'}}, expect=400)


class TransportRouteTests(AlarmRoutesCase):
    def test_email_is_set_shown_masked_and_tested(self):
        server = MailServer(username='daq', password='mail-secret-123')
        self.addCleanup(server.close)
        saved = self.post('/notifications/transports/email', self.ana, {
            'enabled': True, 'host': '127.0.0.1', 'port': server.port, 'security': 'none',
            'username': 'daq', 'password': 'mail-secret-123', 'sender': 'daq@lab.example',
            'recipients': {'critical': ['shift@lab.example'], 'warning': 'shift@lab.example, pi@lab.example'}})
        self.assertEqual(saved['settings']['password'], '********')
        self.assertEqual(saved['settings']['recipients']['warning'], ['shift@lab.example', 'pi@lab.example'])
        for auth in (self.vera, self.ana):
            self.assertNotIn('mail-secret-123', json.dumps(self.get('/notifications/transports', auth)))
        result = self.post('/notifications/transports/email/test', self.ana, {'to': 'ana@lab.example'})
        self.assertTrue(result['success'], result)
        self.assertEqual(server.mails[0]['to'], ['ana@lab.example'])
        self.assertNotIn('mail-secret-123', self.audit_text())
        self.assertIn('Changed the e-mail settings of the alarms', self.audit_sentences())
        self.assertIn('Sent a test message through email', self.audit_sentences())

    def test_wrong_email_settings_are_a_400(self):
        for body in ({'port': 99999}, {'security': 'rot13'}, {'sender': 'not an address'},
                     {'recipients': {'critical': ['x']}}):
            self.assertTrue(self.post('/notifications/transports/email', self.ana, body, expect=400)['message'])
        self.post('/notifications/transports/email/test', self.ana, {'to': ['a@b.example']}, expect=400)

    def test_a_test_that_fails_shows_on_the_transport(self):
        self.post('/notifications/transports/email', self.ana, {
            'host': '127.0.0.1', 'port': 1, 'security': 'none', 'sender': 'daq@lab.example',
            'recipients': {'critical': ['shift@lab.example']}})
        for _ in range(3):
            self.assertFalse(self.post('/notifications/transports/email/test', self.ana)['success'])
        health = self.get('/notifications/delivery')['health']['email']
        self.assertTrue(health['failing'])
        self.assertIn('cannot be reached', health['last_error'])
        self.assertEqual(self.get('/notifications/alarms/summary')['failing_transports'], ['email'])

    def test_webhooks_are_set_tested_and_their_secrets_kept_from_everyone(self):
        server = HookServer()
        self.addCleanup(server.close)
        saved = self.post('/notifications/transports/webhook', self.ana, {'enabled': True, 'endpoints': [
            {'name': 'Control room', 'url': server.url + '/services/T0/B0/hook-path-secret', 'format': 'slack',
             'secret_mode': 'hmac', 'secret': 'hook-secret-456', 'severities': ['critical']}]})
        endpoint = saved['settings']['endpoints'][0]
        self.assertTrue(endpoint['secret_set'])
        self.assertNotIn('secret', {k for k in endpoint if k != 'secret_set' and k != 'secret_mode'})

        # The administrator sees the address; nobody else does; nobody sees the secret.
        admin = json.dumps(self.get('/notifications/transports', self.ana))
        self.assertIn('hook-path-secret', admin)
        self.assertNotIn('hook-secret-456', admin)
        for auth in (self.vera, self.oleg):
            shown = json.dumps(self.get('/notifications/transports', auth))
            self.assertNotIn('hook-path-secret', shown)
            self.assertNotIn('hook-secret-456', shown)
            self.assertIn('Control room', shown)

        result = self.post('/notifications/transports/webhook/test', self.ana, {'endpoint': endpoint['id']})
        self.assertTrue(result['success'], result)
        self.assertEqual(server.requests[0]['path'], '/services/T0/B0/hook-path-secret')
        self.assertIn('x-webdaq-signature', server.requests[0]['headers'])

        # Neither the secret nor the address (which is one) is in the audit trail.
        trail = self.audit_text()
        self.assertNotIn('hook-secret-456', trail)
        self.assertNotIn('hook-path-secret', trail)
        self.assertIn('127.0.0.1', trail)
        self.assertIn('Changed the webhooks of the alarms', self.audit_sentences())

    def test_a_webhook_to_anything_but_http_is_refused(self):
        for url in ('file:///etc/passwd', 'ftp://example.org/x', 'javascript:alert(1)', 'chat.example.org/hook'):
            answer = self.post('/notifications/transports/webhook', self.ana,
                               {'endpoints': [{'url': url}]}, expect=400)
            self.assertIn('http', answer['message'])
        self.assertEqual(self.webhook.endpoints, [])
        self.post('/notifications/transports/webhook/test', self.ana, {'endpoint': 5}, expect=400)

    def test_routing_is_set_and_checked(self):
        saved = self.post('/notifications/routing', self.ana, {'transports': {
            'email': {'severities': ['critical'], 'max_per_hour': 10,
                      'quiet': {'enabled': True, 'start': '22:00', 'end': '07:00'}}}, 'logbook': False})
        self.assertEqual(saved['routing']['transports']['email']['severities'], ['critical'])
        self.assertFalse(saved['routing']['logbook'])
        shown = self.get('/notifications/delivery')
        self.assertEqual(shown['routing']['transports']['email']['quiet']['start'], '22:00')
        self.assertEqual(shown['routing']['transports']['telegram']['severities'], ['info', 'warning', 'critical'])
        self.assertEqual(set(shown['health']), {'telegram', 'zulip', 'email', 'webhook'})
        for body in ({'transports': {'pigeon': {}}}, {'transports': {'email': {'max_per_hour': 0}}},
                     {'transports': {'email': {'quiet': {'start': 'late'}}}}, {'logbook': 'no'}):
            self.assertTrue(self.post('/notifications/routing', self.ana, body, expect=400)['message'])
        self.assertIn('Changed which alarms go to which transport', self.audit_sentences())

    def test_a_backup_without_credentials_leaves_the_mail_and_webhook_files_out(self):
        self.post('/notifications/transports/email', self.ana, {'host': 'smtp.lab.example', 'password': 'p'})
        self.post('/notifications/transports/webhook', self.ana,
                  {'endpoints': [{'url': 'https://chat.example/hook', 'secret_mode': 'header', 'secret': 's'}]})
        self.post('/notifications/routing', self.ana, {'logbook': True})
        self.rule()
        self.measure(9)
        for name in ('email_settings.json', 'webhook_settings.json'):
            self.assertIn(name, backup.CREDENTIAL_FILES)
            self.assertTrue(os.path.isfile(os.path.join('conf', name)), name)
        database = os.path.join(self.tmp.name, 'app.db')
        made = backup.create('.', database=database, with_credentials=False)
        with zipfile.ZipFile(backup.path_of(made['name'], '.')) as archive:
            names = set(archive.namelist())
        self.assertFalse({'conf/email_settings.json', 'conf/webhook_settings.json'} & names)
        # What holds no secret travels: the rules, the routing, the alarms.
        self.assertTrue({'conf/alerts.json', 'conf/alert_delivery.json', 'conf/alarms.json'} <= names)
        made = backup.create('.', database=database, kind='manual')
        with zipfile.ZipFile(backup.path_of(made['name'], '.')) as archive:
            self.assertTrue({'conf/email_settings.json', 'conf/webhook_settings.json'} <= set(archive.namelist()))


class OneAlarmFromRuleToLogbookTests(AlarmRoutesCase):
    def setUp(self):
        super().setUp()
        self.mail = MailServer()
        self.hook = HookServer()
        self.addCleanup(self.mail.close)
        self.addCleanup(self.hook.close)
        self.post('/notifications/transports/email', self.ana, {
            'enabled': True, 'host': '127.0.0.1', 'port': self.mail.port, 'security': 'none',
            'sender': 'daq@lab.example', 'recipients': {'critical': ['shift@lab.example']}})
        self.post('/notifications/transports/webhook', self.ana, {'enabled': True, 'endpoints': [
            {'name': 'Chat', 'url': self.hook.url + '/hook', 'format': 'json'}]})

    def entries(self):
        with self.app.app_context():
            return [(e.entry_type, e.type_label, e.author, e.subject, e.text, e.run_number, e.get_tags(),
                     len(e.get_revisions()))
                    for e in LogEntry.query.order_by(LogEntry.id).all()]

    def test_its_whole_life(self):
        rule = self.rule(repeat_seconds=600,
                         params={'message': 'Pressure is {value} {unit} (run {run}).'})['rule']
        self.assertEqual(self.measure(1), [])
        self.assertEqual(self.get('/notifications/alarms')['active'], [])

        # ── it starts ──
        sent = self.measure(9)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['results'], {'email': True, 'webhook': True})
        self.assertEqual(self.mail.mails[0]['to'], ['shift@lab.example'])
        posted = json.loads(self.hook.requests[0]['body'])
        self.assertEqual((posted['kind'], posted['severity'], posted['title']), ('alarm', 'critical', 'Pressure'))
        self.assertEqual(posted['lines'][0], 'Pressure is 9 mbar (run none).')

        listed = self.get('/notifications/alarms')
        alarm = listed['active'][0]
        self.assertEqual((alarm['state'], alarm['rule_id'], alarm['severity']), ('active', rule['id'], 'critical'))
        self.assertTrue(listed['ready']['email'] and listed['ready']['webhook'])
        self.assertFalse(listed['ready']['telegram'])
        summary = self.get('/notifications/alarms/summary')
        self.assertEqual((summary['counts']['critical'], summary['unacknowledged']), (1, 1))
        status = [r for r in self.get('/notifications/status')['rules'] if r['id'] == rule['id']][0]
        self.assertTrue(status['alerting'])

        entries = self.entries()
        self.assertEqual(len(entries), 1)
        kind, label, author, subject, text, run, tags, revisions = entries[0]
        self.assertEqual((kind, label, author, subject, run), ('alarm', 'Alarm', 'WebDAQ', 'Alarm: Pressure', None))
        self.assertEqual(tags, ['alarm', 'critical'])
        self.assertRegex(text, r'Started \d\d:\d\d, still active\.')

        # ── it repeats while nobody takes it ──
        self.offset += 610
        self.alerts.evaluate()
        self.assertEqual(len(self.mail.mails), 2)
        self.assertIn('still active', str(self.mail.mails[1]['message']['Subject']))
        self.assertEqual(json.loads(self.hook.requests[1]['body'])['kind'], 'repeat')

        # ── an operator takes it ──
        taken = self.post(f"/notifications/alarms/{alarm['id']}/acknowledge", self.oleg,
                          {'comment': '  valve V3   was open '})
        self.assertEqual(taken['alarm']['comment'], 'valve V3 was open')
        self.offset += 3000
        self.alerts.evaluate()
        self.assertEqual(len(self.mail.mails), 2)             # no more repeats
        still = self.get('/notifications/alarms')['active'][0]
        self.assertEqual((still['state'], still['acknowledged_by']), ('acknowledged', 'oleg'))
        self.assertEqual(self.get('/notifications/alarms/summary')['unacknowledged'], 0)
        self.assertRegex(self.entries()[0][4], r'acknowledged by oleg at ' + CLOCK + r', still active\.')

        # ── it clears ──
        cleared = self.measure(1)
        self.assertTrue(cleared[0]['recovery'])
        self.assertEqual(json.loads(self.hook.requests[-1]['body'])['kind'], 'cleared')
        after = self.get('/notifications/alarms')
        self.assertEqual(after['active'], [])
        over = after['history'][0]
        self.assertEqual((over['id'], over['state'], over['acknowledged_by']), (alarm['id'], 'cleared', 'oleg'))
        self.assertIsNotNone(over['cleared_at'])

        # One logbook entry, finished; the program's own updates are not "edits".
        entries = self.entries()
        self.assertEqual(len(entries), 1)
        self.assertRegex(entries[0][4],
                         r'Started \d\d:\d\d, acknowledged by oleg at ' + CLOCK + ', cleared ' + CLOCK + r'\.')
        self.assertIn('Comment: valve V3 was open', entries[0][4])
        self.assertEqual(entries[0][7], 0)
        timeline = self.get('/logbook/timeline')
        shown = [item for item in timeline['items'] if item.get('kind') == 'entry'][0]['entry']
        self.assertEqual((shown['type'], shown['type_label'], shown['author']), ('alarm', 'Alarm', 'WebDAQ'))

        # The history of messages: the alarm and its end, not the repeat.
        events = [e for e in self.get('/notifications/events')['events'] if e['rule_id'] == rule['id']]
        self.assertEqual([e['kind'] for e in events], ['recovery', 'alert'])
        self.assertEqual(events[1]['deliveries'], {'email': True, 'webhook': True})
        self.assertEqual((events[1]['severity'], events[1]['alarm_id']), ('critical', alarm['id']))

        # And who did what.
        sentences = self.audit_sentences()
        self.assertIn('Added the alert rule "Pressure"', sentences)
        self.assertIn('Acknowledged the alarm "Pressure": valve V3 was open', sentences)

    def test_acknowledging_what_is_not_there(self):
        self.post('/notifications/alarms/nope/acknowledge', self.oleg, expect=404)
        self.rule()
        self.measure(9)
        alarm = self.get('/notifications/alarms')['active'][0]
        url = f"/notifications/alarms/{alarm['id']}/acknowledge"
        self.post(url, self.oleg, {'comment': 5}, expect=400)
        self.post(url, self.oleg, {'comment': 'x' * 501}, expect=400)
        self.assertEqual(self.client.post(url, headers=self.oleg, data='"mine"',
                                          content_type='application/json').status_code, 400)
        self.measure(1)
        self.post(url, self.oleg, expect=404)
        self.assertIn(f"Tried to acknowledge the alarm {alarm['id']}", self.audit_sentences())

    def test_a_mute_holds_the_messages_and_says_who(self):
        self.rule()
        muted = self.post('/notifications/mute', self.oleg, {'minutes': 60, 'reason': 'changing the target'})
        self.assertEqual((muted['mute']['by'], muted['mute']['reason']), ('oleg', 'changing the target'))
        self.measure(9)
        self.assertEqual((self.mail.mails, self.hook.requests), ([], []))
        listed = self.get('/notifications/alarms')
        self.assertEqual(len(listed['active']), 1)                 # raised and shown all the same
        self.assertEqual(listed['mute']['by'], 'oleg')
        self.assertEqual(self.get('/notifications/alarms/summary')['mute']['reason'], 'changing the target')
        event = self.get('/notifications/events')['events'][0]
        self.assertEqual(event['skipped'], {'email': 'muted', 'webhook': 'muted'})

        self.post('/notifications/unmute', self.oleg)
        self.assertIsNone(self.get('/notifications/alarms')['mute'])
        self.measure(1)
        self.assertEqual(len(self.mail.mails), 1)                  # "back to normal" is said again
        sentences = self.audit_sentences()
        self.assertIn('Muted the alarm messages for 60 minutes (changing the target)', sentences)
        self.assertIn('Switched the alarm messages back on', sentences)

    def test_a_mute_is_checked(self):
        for body in ({}, {'minutes': 0}, {'minutes': 'long'}, {'minutes': 10 ** 7}, {'until_run_end': 'yes'},
                     {'minutes': 5, 'reason': ['x']}):
            self.assertTrue(self.post('/notifications/mute', self.oleg, body, expect=400)['message'])
        # No run is going in this test.
        answer = self.post('/notifications/mute', self.oleg, {'until_run_end': True}, expect=400)
        self.assertIn('No run is going', answer['message'])

    def test_a_mute_until_the_run_ends(self):
        with mock.patch.object(self.alerts.sources, 'is_running', lambda: True), \
                mock.patch.object(self.alerts.sources, 'run_number', lambda: 12):
            muted = self.post('/notifications/mute', self.oleg, {'until_run_end': True})
            self.assertEqual((muted['mute']['until_run_end'], muted['mute']['run_number']), (True, 12))
            self.assertIsNotNone(self.get('/notifications/alarms/summary')['mute'])
        # The run is over (the sources read the real DAQ again: nothing is going).
        self.assertIsNone(self.get('/notifications/alarms/summary')['mute'])
        self.assertIn('Muted the alarm messages until the run ends', self.audit_sentences())

    def test_a_webhook_that_is_down_shows_amber_and_costs_nothing_else(self):
        self.hook.answers[:] = [500] * 30
        for index in range(3):
            self.rule(name=f'Rule {index}', params={'metric': f'lab.value{index}'})
        for index in range(3):
            metrics.write_builtin([(f'lab.value{index}', 9, time.time())])
        sent = self.measure(9)
        self.assertEqual([alert['results'] for alert in sent], [{'email': True, 'webhook': False}] * 3)
        self.assertEqual(len(self.mail.mails), 3)                  # the mail went all the same
        listed = self.get('/notifications/alarms')
        self.assertTrue(listed['health']['webhook']['failing'])
        self.assertEqual(listed['health']['webhook']['last_error'], 'Chat answered 500')
        self.assertFalse(listed['health']['email']['failing'])
        self.assertEqual(listed['failure_threshold'], 3)
        self.assertEqual(self.get('/notifications/alarms/summary')['failing_transports'], ['webhook'])

    def test_deleting_the_history_keeps_what_is_still_on(self):
        self.rule(name='Stays', params={'metric': 'lab.stays'})
        self.rule(name='Goes', params={'metric': 'lab.goes'})
        self.measure(9, name='lab.stays')
        self.measure(9, name='lab.goes')
        self.measure(1, name='lab.goes')
        before = self.get('/notifications/alarms')
        self.assertEqual(([a['rule_name'] for a in before['active']], [a['rule_name'] for a in before['history']]),
                         (['Stays'], ['Goes']))
        removed = self.client.delete('/notifications/events', headers=self.ana).get_json()
        self.assertEqual(removed['alarms_removed'], 1)
        after = self.get('/notifications/alarms')
        self.assertEqual(([a['rule_name'] for a in after['active']], after['history']), (['Stays'], []))

    def test_an_alarm_during_a_recorded_run_is_filed_under_it(self):
        from datetime import datetime
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=12, start_time=datetime.now(), run_type='longrun'))
            db.session.commit()
        self.rule()
        with mock.patch.object(self.alerts.sources, 'is_running', lambda: True), \
                mock.patch.object(self.alerts.sources, 'run_number', lambda: 12):
            self.measure(9)
        self.assertEqual(self.entries()[0][5], 12)
        self.assertEqual(self.entries()[0][4].lower().count('run 12'), 1)
        self.assertEqual(json.loads(self.hook.requests[0]['body'])['run_number'], 12)

    def test_no_logbook_entries_when_they_are_switched_off(self):
        self.post('/notifications/routing', self.ana, {'logbook': False})
        self.rule()
        self.measure(9)
        self.assertEqual(self.entries(), [])


class WhatACriticalAlarmDoesToTheRunTests(AlarmRoutesCase):
    def record(self, run, flag='unknown'):
        from datetime import datetime
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=run, start_time=datetime.now(), flag=flag))
            db.session.commit()

    def flag(self, run):
        with self.app.app_context():
            return RunMetadata.query.filter_by(run_number=run).first().flag

    def test_marking_flags_the_run_bad_unless_someone_judged_it(self):
        self.record(12)
        self.record(13, flag='good')
        self.assertEqual(alerting._live_run_action('mark_run', {'run_number': 12}), 'Run 12 was flagged bad.')
        self.assertEqual(self.flag(12), 'bad')
        self.assertEqual(alerting._live_run_action('mark_run', {'run_number': 13}),
                         'Run 13 was already flagged good.')
        self.assertEqual(self.flag(13), 'good')
        self.assertIn('no record', alerting._live_run_action('mark_run', {'run_number': 99}))
        self.assertEqual(alerting._live_run_action('mark_run', {'run_number': None}), '')

    def test_stopping_stops_the_run_the_alarm_belongs_to_and_no_other(self):
        from app.routes import experiment
        from app.services.daq_manager import get_daq_manager
        daq = get_daq_manager()
        with mock.patch.object(experiment, '_stop_run') as stop:
            # Nothing is going: nothing to stop.
            self.assertEqual(alerting._live_run_action('stop_run', {'run_number': 12}), '')
            with mock.patch.object(daq, 'is_running', lambda: True), \
                    mock.patch.object(daq, 'get_run_number', lambda: 13):
                # Run 12's alarm arrives when run 13 is already going.
                self.assertEqual(alerting._live_run_action('stop_run', {'run_number': 12}), '')
                stop.assert_not_called()
                self.assertEqual(alerting._live_run_action('stop_run', {'run_number': 13}), 'Run 13 was stopped.')
                stop.assert_called_once()

    def test_the_whole_way_from_a_rule(self):
        self.record(12)
        self.rule(on_critical='mark_run')
        with mock.patch.object(self.alerts.sources, 'is_running', lambda: True), \
                mock.patch.object(self.alerts.sources, 'run_number', lambda: 12):
            self.measure(9)
        self.assertEqual(self.flag(12), 'bad')
        alarm = self.get('/notifications/alarms')['active'][0]
        self.assertEqual(alarm['action'], 'Run 12 was flagged bad.')
        events = self.get('/notifications/events')['events']
        self.assertIn('Run 12 was flagged bad.', [event['title'] for event in events])
        with self.app.app_context():
            self.assertIn('Run 12 was flagged bad.', LogEntry.query.first().text)


if __name__ == '__main__':
    unittest.main()
