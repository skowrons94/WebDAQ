"""
E-mail and webhooks, against servers that live inside the test.

No message leaves this computer. The mail goes to a few dozen lines of SMTP
on a socket of 127.0.0.1 (enough of the protocol for smtplib to hold a
conversation: EHLO, AUTH PLAIN, MAIL, RCPT, DATA); the webhooks go to an
``http.server`` that keeps what it was sent and answers as the test tells it
to. Both let a test be the mail server that refuses a password, or the chat
server that is down twice and then answers.
"""

import base64
import hashlib
import hmac
import json
import os
import shutil
import socket
import socketserver
import tempfile
import threading
import unittest
from email import message_from_bytes
from email.header import decode_header, make_header
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.services.email_notifier import EmailNotifier, EmailSettingsError, clean_addresses
from app.services.webhook_notifier import (SIGNATURE_HEADER, WebhookNotifier, WebhookSettingsError,
                                           build_request, check_url)

ALARM = {'kind': 'alarm', 'severity': 'critical', 'title': 'Pressure',
         'lines': ['Lab.pressure is 9 mbar, above 5 mbar', 'Run: 42 (running)'],
         'rule_name': 'Pressure', 'subject': '', 'run_number': 42, 'value': 9.0,
         'at': 1773486000.0, 'alarm_id': 'abc123', 'experiment': 'Li7 campaign'}


# ── A mail server in a thread ────────────────────────────────────────────────

class _Smtp(socketserver.StreamRequestHandler):
    def reply(self, line):
        self.wfile.write((line + '\r\n').encode('ascii'))

    def handle(self):
        box = self.server
        if box.silent:
            # Accepts the connection and never says a word.
            box.release.wait(10)
            return
        self.reply('220 test.invalid ESMTP')
        sender, recipients = None, []
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode('utf-8', 'replace').rstrip('\r\n')
            verb = line.split(' ', 1)[0].upper()
            box.commands.append(line if verb != 'AUTH' else 'AUTH …')
            if verb in ('EHLO', 'HELO'):
                extensions = ['test.invalid'] + (['AUTH PLAIN'] if box.password else []) \
                    + (['STARTTLS'] if box.offer_starttls else [])
                for extension in extensions[:-1]:
                    self.reply(f'250-{extension}')
                self.reply(f'250 {extensions[-1]}')
            elif verb == 'AUTH':
                given = base64.b64decode(line.split(' ', 2)[2]).split(b'\x00')
                ok = given[1:] == [box.username.encode(), box.password.encode()]
                box.logins.append(ok)
                self.reply('235 welcome' if ok else '535 5.7.8 authentication failed')
            elif verb == 'MAIL':
                sender = line.split(':', 1)[1].split(' ')[0].strip('<>')
                self.reply('250 ok')
            elif verb == 'RCPT':
                address = line.split(':', 1)[1].strip('<>')
                if address in box.refuse:
                    self.reply('550 5.1.1 no such user')
                else:
                    recipients.append(address)
                    self.reply('250 ok')
            elif verb == 'DATA':
                self.reply('354 go ahead')
                body = b''
                while not body.endswith(b'\r\n.\r\n'):
                    chunk = self.rfile.readline()
                    if not chunk:
                        return
                    body += chunk
                box.mails.append({'from': sender, 'to': list(recipients),
                                  'message': message_from_bytes(body[:-5])})
                sender, recipients = None, []
                self.reply('250 queued')
            elif verb == 'RSET':
                sender, recipients = None, []
                self.reply('250 ok')
            elif verb == 'QUIT':
                self.reply('221 bye')
                return
            else:
                self.reply('502 not implemented')


class MailServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, username='', password='', offer_starttls=False, refuse=(), silent=False):
        super().__init__(('127.0.0.1', 0), _Smtp)
        self.username, self.password = username, password
        self.offer_starttls = offer_starttls
        self.refuse = set(refuse)
        self.silent = silent
        self.release = threading.Event()
        self.mails, self.commands, self.logins = [], [], []
        self.port = self.server_address[1]
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def handle_error(self, request, client_address):
        pass        # a client that hangs up mid-sentence is part of the tests

    def close(self):
        self.release.set()
        self.shutdown()
        self.server_close()


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class InScratch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-transports-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


class EmailTests(InScratch):
    def notifier(self, server=None, **settings):
        notifier = EmailNotifier(path=os.path.join(self.tmp, 'email_settings.json'))
        base = {'enabled': True, 'host': '127.0.0.1', 'security': 'none',
                'port': server.port if server else closed_port(), 'sender': 'daq@lab.example',
                'recipients': {'critical': ['shift@lab.example', 'boss@lab.example'],
                               'warning': ['shift@lab.example'], 'info': []}}
        base.update(settings)
        notifier.set_settings(base)
        return notifier

    def server(self, **options):
        server = MailServer(**options)
        self.addCleanup(server.close)
        return server

    def test_an_alarm_is_mailed_to_the_recipients_of_its_severity(self):
        server = self.server()
        notifier = self.notifier(server)
        self.assertIs(notifier.send_alert(ALARM), True)
        self.assertEqual(len(server.mails), 1)
        mail = server.mails[0]
        self.assertEqual(mail['from'], 'daq@lab.example')
        self.assertEqual(mail['to'], ['shift@lab.example', 'boss@lab.example'])
        message = mail['message']
        self.assertEqual(str(make_header(decode_header(message['Subject']))),
                         'WebDAQ [Li7 campaign] CRITICAL: Pressure')
        self.assertEqual(message['To'], 'shift@lab.example, boss@lab.example')
        self.assertEqual(message['Auto-Submitted'], 'auto-generated')
        body = message.get_payload(decode=True).decode(message.get_content_charset() or 'utf-8')
        self.assertIn('Lab.pressure is 9 mbar, above 5 mbar', body)
        self.assertIn('Run: 42 (running)', body)

        self.assertIs(notifier.send_alert(dict(ALARM, severity='warning')), True)
        self.assertEqual(server.mails[1]['to'], ['shift@lab.example'])

    def test_a_severity_with_no_recipient_is_nobody_not_a_failure(self):
        server = self.server()
        notifier = self.notifier(server)
        self.assertIsNone(notifier.send_alert(dict(ALARM, severity='info')))
        self.assertEqual(server.mails, [])

    def test_units_and_accents_arrive_whole(self):
        server = self.server()
        notifier = self.notifier(server)
        notifier.send_alert(dict(ALARM, title='Strom über 5 µA', lines=['Beam current is 7 µA — too high']))
        message = server.mails[0]['message']
        self.assertEqual(str(make_header(decode_header(message['Subject']))),
                         'WebDAQ [Li7 campaign] CRITICAL: Strom über 5 µA')
        body = message.get_payload(decode=True).decode(message.get_content_charset())
        self.assertIn('Beam current is 7 µA — too high', body)

    def test_it_logs_in_when_the_server_asks(self):
        server = self.server(username='daq', password='s3cret pass')
        notifier = self.notifier(server, username='daq', password='s3cret pass')
        self.assertIs(notifier.send_alert(ALARM), True)
        self.assertEqual(server.logins, [True])

    def test_a_wrong_password_is_said_in_words(self):
        server = self.server(username='daq', password='right')
        notifier = self.notifier(server, username='daq', password='wrong')
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertEqual(notifier.last_error, 'the mail server refused the user name or password')
        self.assertEqual(server.mails, [])
        result = notifier.test_connection()
        self.assertFalse(result['success'])
        self.assertIn('refused the user name or password', result['message'])

    def test_a_refused_recipient_is_a_failure_that_names_it(self):
        server = self.server(refuse=['boss@lab.example'])
        notifier = self.notifier(server)
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertIn('boss@lab.example', notifier.last_error)

    def test_starttls_is_never_given_up_for_a_plain_connection(self):
        server = self.server(username='daq', password='right')      # offers no STARTTLS
        notifier = self.notifier(server, security='starttls', username='daq', password='right')
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertIn('does not offer STARTTLS', notifier.last_error)
        # The password was never sent.
        self.assertEqual(server.logins, [])
        self.assertEqual(server.mails, [])

    def test_ssl_against_a_server_that_speaks_plainly_fails_quickly_and_quietly(self):
        server = self.server()
        notifier = self.notifier(server, security='ssl')
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertTrue(notifier.last_error)

    def test_a_server_that_is_not_there(self):
        notifier = self.notifier(None)
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertIn('cannot be reached', notifier.last_error)

    def test_a_server_that_never_answers_is_given_up_on(self):
        from unittest import mock
        from app.services import email_notifier
        server = self.server(silent=True)
        notifier = self.notifier(server)
        with mock.patch.object(email_notifier, '_TIMEOUT', 0.3):
            self.assertIs(notifier.send_alert(ALARM), False)
        self.assertIn('did not answer in time', notifier.last_error)

    def test_switched_off_nothing_is_sent(self):
        server = self.server()
        notifier = self.notifier(server, enabled=False)
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertEqual(server.commands, [])

    def test_send_a_test(self):
        server = self.server()
        notifier = self.notifier(server, enabled=False)
        result = notifier.test_connection()
        self.assertTrue(result['success'])
        self.assertIn('2 addresses', result['message'])
        self.assertIn('switched off', result['message'])
        self.assertEqual(server.mails[0]['to'], ['shift@lab.example', 'boss@lab.example'])
        one = notifier.test_connection('me@lab.example')
        self.assertIn('me@lab.example', one['message'])
        self.assertEqual(server.mails[1]['to'], ['me@lab.example'])
        self.assertFalse(notifier.test_connection('not an address')['success'])
        self.assertEqual(len(server.mails), 2)

    def test_a_test_needs_a_server_and_someone_to_send_to(self):
        empty = EmailNotifier(path=os.path.join(self.tmp, 'none.json'))
        self.assertIn('mail server', empty.test_connection()['message'])
        empty.set_settings({'host': '127.0.0.1', 'sender': 'daq@lab.example'})
        self.assertIn('recipient', empty.test_connection()['message'])

    def test_the_password_is_stored_but_never_shown(self):
        notifier = self.notifier(None, username='daq', password='s3cret pass')
        self.assertEqual(notifier.get_settings()['password'], '********')
        self.assertNotIn('s3cret', json.dumps(notifier.get_settings()))
        # Saving the form again (the mask, or nothing) keeps it.
        notifier.set_settings({'password': '', 'host': 'smtp.lab.example'})
        again = EmailNotifier(path=os.path.join(self.tmp, 'email_settings.json'))
        self.assertEqual((again.password, again.host), ('s3cret pass', 'smtp.lab.example'))
        again.set_settings({'clear_password': True})
        self.assertEqual(EmailNotifier(path=os.path.join(self.tmp, 'email_settings.json')).password, '')

    def test_settings_are_checked_before_anything_is_stored(self):
        notifier = self.notifier(None)
        before = notifier.get_settings()
        for given in ({'host': 'smtp.example.org/inbox'}, {'security': 'rot13'}, {'port': 0},
                      {'port': 'smtp'}, {'port': True}, {'sender': 'DAQ <daq@lab.example>'},
                      {'recipients': ['a@b.example']}, {'recipients': {'critical': 'nobody'}},
                      {'recipients': {'critical': ['a@b.example\nBcc: x@evil.example']}},
                      {'host': 'new.example.org', 'recipients': {'info': [5]}}):
            with self.assertRaises(EmailSettingsError, msg=given):
                notifier.set_settings(given)
        self.assertEqual(notifier.get_settings(), before)

    def test_addresses_can_be_typed_as_one_line(self):
        self.assertEqual(clean_addresses('a@lab.example, b@lab.example;c@lab.example a@lab.example', 'x'),
                         ['a@lab.example', 'b@lab.example', 'c@lab.example'])

    def test_a_title_cannot_add_headers(self):
        server = self.server()
        notifier = self.notifier(server)
        notifier.send_alert(dict(ALARM, title='Pressure\r\nBcc: someone@evil.example'))
        message = server.mails[0]['message']
        self.assertIsNone(message['Bcc'])
        self.assertEqual(server.mails[0]['to'], ['shift@lab.example', 'boss@lab.example'])

    def test_the_port_follows_the_protection_when_left_empty(self):
        notifier = EmailNotifier(path=os.path.join(self.tmp, 'ports.json'))
        notifier.set_settings({'security': 'ssl', 'port': ''})
        self.assertEqual(notifier.port, 465)


# ── A chat server in a thread ────────────────────────────────────────────────

class _Hook(BaseHTTPRequestHandler):
    def do_POST(self):
        box = self.server
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        box.requests.append({'path': self.path, 'headers': {k.lower(): v for k, v in self.headers.items()},
                             'body': body})
        status = box.answers.pop(0) if box.answers else 200
        if status == 'hang':
            box.release.wait(10)
            return
        self.send_response(status)
        if status in (301, 302, 307):
            self.send_header('Location', box.redirect_to)
        self.send_header('Content-Length', '2')
        self.end_headers()
        self.wfile.write(b'ok')

    def log_message(self, *args):
        pass


class HookServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, answers=()):
        super().__init__(('127.0.0.1', 0), _Hook)
        self.answers = list(answers)
        self.requests = []
        self.redirect_to = ''
        self.release = threading.Event()
        self.url = f'http://127.0.0.1:{self.server_address[1]}'
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.release.set()
        self.shutdown()
        self.server_close()


class WebhookTests(InScratch):
    def server(self, answers=()):
        server = HookServer(answers)
        self.addCleanup(server.close)
        return server

    def notifier(self, *endpoints, **options):
        self.pauses = []
        notifier = WebhookNotifier(path=os.path.join(self.tmp, 'webhook_settings.json'),
                                   sleep=self.pauses.append, **options)
        notifier.set_settings({'enabled': True, 'endpoints': list(endpoints)})
        return notifier

    def test_the_plain_format_carries_every_field(self):
        server = self.server()
        notifier = self.notifier({'url': server.url + '/hook', 'format': 'json'})
        self.assertIs(notifier.send_alert(ALARM), True)
        request = server.requests[0]
        self.assertEqual(request['path'], '/hook')
        self.assertEqual(request['headers']['content-type'], 'application/json; charset=utf-8')
        sent = json.loads(request['body'])
        self.assertEqual(sent['source'], 'WebDAQ')
        self.assertEqual((sent['kind'], sent['severity'], sent['title']), ('alarm', 'critical', 'Pressure'))
        self.assertEqual(sent['experiment'], 'Li7 campaign')
        self.assertEqual((sent['run_number'], sent['value'], sent['alarm_id']), (42, 9.0, 'abc123'))
        self.assertEqual(sent['lines'], ALARM['lines'])
        self.assertEqual(sent['text'], '\n'.join(ALARM['lines']))
        self.assertRegex(sent['time'], r'^2026-03-1\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$')

    def test_the_ready_formats(self):
        endpoint = lambda kind: {'format': kind, 'secret': '', 'secret_mode': 'none'}   # noqa: E731
        slack = json.loads(build_request(endpoint('slack'), ALARM)[0])
        self.assertEqual(slack, {'text': '*CRITICAL [Li7 campaign]: Pressure*\n'
                                         'Lab.pressure is 9 mbar, above 5 mbar\nRun: 42 (running)'})
        mattermost = json.loads(build_request(endpoint('mattermost'), ALARM)[0])
        self.assertTrue(mattermost['text'].startswith('#### CRITICAL [Li7 campaign]: Pressure\n* Lab.pressure'))
        teams = json.loads(build_request(endpoint('teams'), ALARM)[0])
        self.assertEqual((teams['@type'], teams['title'], teams['themeColor']),
                         ('MessageCard', 'CRITICAL [Li7 campaign]: Pressure', 'D13438'))
        self.assertIn('Run: 42 (running)', teams['text'])
        self.assertEqual(json.loads(build_request(endpoint('teams'), dict(ALARM, kind='cleared'))[0])['themeColor'],
                         '107C10')
        body, headers = build_request(endpoint('ntfy'), ALARM)
        self.assertEqual(body.decode(), 'Lab.pressure is 9 mbar, above 5 mbar\nRun: 42 (running)')
        self.assertEqual((headers['Title'], headers['Priority'], headers['Tags']),
                         ('CRITICAL [Li7 campaign]: Pressure', '5', 'rotating_light'))
        self.assertEqual(headers['Content-Type'], 'text/plain; charset=utf-8')
        _, headers = build_request(endpoint('ntfy'), dict(ALARM, severity='info', title='Strom über 5 µA'))
        self.assertEqual(headers['Priority'], '3')
        headers['Title'].encode('ascii')        # what cannot go in a header is replaced, not sent

    def test_ntfy_is_posted_as_text_with_its_headers(self):
        server = self.server()
        notifier = self.notifier({'url': server.url + '/daq-alarms', 'format': 'ntfy'})
        self.assertIs(notifier.send_alert(ALARM), True)
        request = server.requests[0]
        self.assertEqual(request['path'], '/daq-alarms')
        self.assertEqual(request['headers']['priority'], '5')
        self.assertEqual(request['body'].decode(), '\n'.join(ALARM['lines']))

    def test_a_secret_in_a_header(self):
        server = self.server()
        notifier = self.notifier({'url': server.url, 'format': 'ntfy', 'secret_mode': 'header',
                                  'secret': 'Bearer tk_abc123', 'header_name': 'Authorization'})
        notifier.send_alert(ALARM)
        self.assertEqual(server.requests[0]['headers']['authorization'], 'Bearer tk_abc123')
        self.assertNotIn(SIGNATURE_HEADER.lower(), server.requests[0]['headers'])

    def test_a_signature_the_other_side_can_check(self):
        server = self.server()
        notifier = self.notifier({'url': server.url, 'format': 'json', 'secret_mode': 'hmac',
                                  'secret': 'shared-secret'})
        notifier.send_alert(ALARM)
        request = server.requests[0]
        expected = hmac.new(b'shared-secret', request['body'], hashlib.sha256).hexdigest()
        self.assertEqual(request['headers'][SIGNATURE_HEADER.lower()], f'sha256={expected}')
        self.assertNotIn('authorization', request['headers'])
        self.assertNotIn(b'shared-secret', request['body'])

    def test_each_address_gets_the_severities_it_wants(self):
        everything, grave = self.server(), self.server()
        notifier = self.notifier({'url': everything.url, 'format': 'slack'},
                                 {'url': grave.url, 'format': 'ntfy', 'severities': ['critical']})
        self.assertIs(notifier.send_alert(dict(ALARM, severity='warning')), True)
        self.assertEqual((len(everything.requests), len(grave.requests)), (1, 0))
        self.assertIs(notifier.send_alert(ALARM), True)
        self.assertEqual((len(everything.requests), len(grave.requests)), (2, 1))

    def test_no_address_for_a_severity_is_nobody_not_a_failure(self):
        server = self.server()
        notifier = self.notifier({'url': server.url, 'severities': ['critical']})
        self.assertIsNone(notifier.send_alert(dict(ALARM, severity='info')))
        self.assertEqual(server.requests, [])

    def test_a_server_in_trouble_is_tried_again_with_growing_pauses(self):
        server = self.server([503, 502, 200])
        notifier = self.notifier({'url': server.url})
        self.assertIs(notifier.send_alert(ALARM), True)
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(self.pauses, [1.0, 3.0])
        # The same body every time: a signature stays valid.
        self.assertEqual(len({request['body'] for request in server.requests}), 1)

    def test_the_tries_are_bounded(self):
        server = self.server([500] * 10)
        notifier = self.notifier({'url': server.url, 'name': 'Control room'})
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(notifier.last_error, 'Control room answered 500')

    def test_a_request_the_server_calls_wrong_is_not_repeated(self):
        for status in (400, 401, 403, 404):
            server = self.server([status])
            notifier = self.notifier({'url': server.url})
            self.assertIs(notifier.send_alert(ALARM), False)
            self.assertEqual(len(server.requests), 1, status)
            self.assertEqual(self.pauses, [])

    def test_slow_down_is_obeyed_once_more(self):
        server = self.server([429, 200])
        notifier = self.notifier({'url': server.url})
        self.assertIs(notifier.send_alert(ALARM), True)
        self.assertEqual(len(server.requests), 2)

    def test_a_server_that_is_not_there(self):
        notifier = self.notifier({'url': f'http://127.0.0.1:{closed_port()}/hook', 'name': 'Chat'})
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertIn('Chat cannot be reached', notifier.last_error)
        self.assertEqual(self.pauses, [1.0, 3.0])

    def test_a_server_that_never_answers_is_given_up_on(self):
        import time
        server = self.server(['hang', 'hang', 'hang'])
        notifier = self.notifier({'url': server.url}, timeout=0.2)
        started = time.monotonic()
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(len(server.requests), 3)

    def test_a_redirect_is_not_followed(self):
        elsewhere = self.server()
        server = self.server([302])
        server.redirect_to = elsewhere.url + '/stolen'
        notifier = self.notifier({'url': server.url, 'secret_mode': 'header', 'secret': 'Bearer x'})
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertEqual(elsewhere.requests, [])
        self.assertEqual(len(server.requests), 1)
        self.assertIn('redirect', notifier.last_error)

    def test_only_http_and_https_addresses_are_accepted(self):
        for url in ('file:///etc/passwd', 'ftp://example.org/x', 'gopher://example.org', 'javascript:alert(1)',
                    'smtp://mail.example.org', 'example.org/hook', '//example.org/hook', 'http://', 'https:///x',
                    'http://exa mple.org', 'http://example.org:port/', '', None, 'http://example.org/\nX: y'):
            with self.assertRaises(WebhookSettingsError, msg=url):
                check_url(url)
        self.assertEqual(check_url(' https://hooks.example.org/services/T0/B0/xyz '),
                         'https://hooks.example.org/services/T0/B0/xyz')
        self.assertEqual(check_url('HTTP://127.0.0.1:8080/hook'), 'HTTP://127.0.0.1:8080/hook')

    def test_a_file_edited_by_hand_cannot_make_it_open_a_file(self):
        path = os.path.join(self.tmp, 'webhook_settings.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'enabled': True, 'endpoints': [
                {'id': 'aaaaaaaaaaaa', 'url': 'file:///etc/passwd', 'format': 'json'}]}, f)
        notifier = WebhookNotifier(path=path)
        self.assertEqual(notifier.endpoints, [])
        # And if one were slipped in after loading, it is refused when sending.
        ok, error = notifier.post({'name': 'x', 'url': 'file:///etc/passwd', 'format': 'json'}, ALARM)
        self.assertFalse(ok)
        self.assertIn('http://', error)

    def test_settings_are_checked(self):
        notifier = self.notifier()
        for endpoint in ({'url': 'https://x.example', 'format': 'carrier-pigeon'},
                         {'url': 'https://x.example', 'secret_mode': 'hmac'},
                         {'url': 'https://x.example', 'secret_mode': 'rot13', 'secret': 'x'},
                         {'url': 'https://x.example', 'secret_mode': 'header', 'secret': 'x', 'header_name': 'Host'},
                         {'url': 'https://x.example', 'secret_mode': 'header', 'secret': 'x', 'header_name': 'A B'},
                         {'url': 'https://x.example', 'secret_mode': 'header', 'secret': 'x\r\nX-Evil: 1'},
                         {'url': 'https://x.example', 'severities': ['loud']},
                         'https://x.example'):
            with self.assertRaises(WebhookSettingsError, msg=endpoint):
                notifier.set_settings({'endpoints': [endpoint]})
        with self.assertRaises(WebhookSettingsError):
            notifier.set_settings({'endpoints': [{'url': 'https://x.example'}] * 9})
        with self.assertRaises(WebhookSettingsError):
            notifier.set_settings({'endpoints': 'https://x.example'})
        self.assertEqual(notifier.endpoints, [])

    def test_the_secret_is_stored_but_never_shown_and_kept_when_left_empty(self):
        notifier = self.notifier({'url': 'https://ntfy.example/daq', 'format': 'ntfy',
                                  'secret_mode': 'header', 'secret': 'Bearer tk_abc123'})
        shown = notifier.get_settings()
        self.assertNotIn('tk_abc123', json.dumps(shown))
        self.assertTrue(shown['endpoints'][0]['secret_set'])
        ident = shown['endpoints'][0]['id']
        # The form comes back without the secret: it is kept. A new webhook has none.
        notifier.set_settings({'endpoints': [dict(shown['endpoints'][0], name='Phones'),
                                             {'url': 'https://chat.example/hook', 'format': 'slack'}]})
        again = WebhookNotifier(path=os.path.join(self.tmp, 'webhook_settings.json'))
        self.assertEqual([(e['id'] == ident, e['secret']) for e in again.endpoints],
                         [(True, 'Bearer tk_abc123'), (False, '')])
        self.assertEqual(again.endpoints[0]['name'], 'Phones')
        again.set_settings({'endpoints': [dict(again.get_settings()['endpoints'][0],
                                               clear_secret=True, secret_mode='none')]})
        self.assertEqual(again.endpoints[0]['secret'], '')

    def test_the_address_is_hidden_from_who_may_not_change_it(self):
        notifier = self.notifier({'url': 'https://hooks.slack.example/services/T0/B0/verysecret', 'format': 'slack'})
        shown = notifier.get_settings(with_addresses=False)['endpoints'][0]
        self.assertEqual(shown['url'], 'https://hooks.slack.example/…')
        self.assertTrue(shown['url_hidden'])
        self.assertNotIn('verysecret', json.dumps(notifier.get_settings(with_addresses=False)))
        # Saved back as it was shown, the real address stays.
        notifier.set_settings({'endpoints': [dict(shown, name='Chat')]})
        self.assertEqual(notifier.endpoints[0]['url'], 'https://hooks.slack.example/services/T0/B0/verysecret')

    def test_switched_off_nothing_is_posted_but_a_test_is(self):
        server = self.server()
        notifier = self.notifier({'url': server.url, 'name': 'Chat'})
        notifier.set_settings({'enabled': False})
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertEqual(server.requests, [])
        result = notifier.test_connection()
        self.assertTrue(result['success'])
        self.assertIn('Chat', result['message'])
        self.assertIn('switched off', result['message'])
        self.assertEqual(json.loads(server.requests[0]['body'])['kind'], 'test')

    def test_a_test_of_one_address_and_a_test_that_fails(self):
        good, bad = self.server(), self.server([404])
        notifier = self.notifier({'url': good.url, 'name': 'Good'}, {'url': bad.url, 'name': 'Bad'})
        ids = [e['id'] for e in notifier.endpoints]
        self.assertTrue(notifier.test_connection(ids[0])['success'])
        self.assertEqual((len(good.requests), len(bad.requests)), (1, 0))
        failed = notifier.test_connection(ids[1])
        self.assertFalse(failed['success'])
        self.assertIn('Bad answered 404', failed['message'])
        self.assertFalse(notifier.test_connection('no-such-id')['success'])
        self.assertFalse(WebhookNotifier(path=os.path.join(self.tmp, 'none.json')).test_connection()['success'])

    def test_one_address_failing_does_not_keep_the_other_from_its_message(self):
        bad, good = self.server([404]), self.server()
        notifier = self.notifier({'url': bad.url, 'name': 'Bad'}, {'url': good.url, 'name': 'Good'})
        self.assertIs(notifier.send_alert(ALARM), False)
        self.assertEqual(len(good.requests), 1)
        self.assertEqual(notifier.last_error, 'Bad answered 404')

    def test_a_proxy_in_the_environment_is_not_used(self):
        from unittest import mock
        server = self.server()
        notifier = self.notifier({'url': server.url})
        with mock.patch.dict(os.environ, {'http_proxy': f'http://127.0.0.1:{closed_port()}',
                                          'HTTP_PROXY': f'http://127.0.0.1:{closed_port()}'}):
            self.assertIs(notifier.send_alert(ALARM), True)


class ThroughTheDispatcherTests(InScratch):
    """The two transports as the alert manager uses them: handed over to a
    thread, with what happened noted against the transport."""

    def test_a_webhook_that_retries_does_not_hold_the_caller_and_is_counted(self):
        import time
        from app.services.alert_delivery import Delivery
        server = HookServer([500, 500, 500, 200])
        self.addCleanup(server.close)
        gate = threading.Event()
        notifier = WebhookNotifier(path=os.path.join(self.tmp, 'w.json'), sleep=lambda s: gate.wait(5))
        notifier.set_settings({'enabled': True, 'endpoints': [{'url': server.url, 'name': 'Chat'}]})
        delivery = Delivery(lambda: {'webhook': notifier}, path=os.path.join(self.tmp, 'd.json'))
        done = []
        started = time.monotonic()
        results, skipped = delivery.send(['webhook'], ALARM, lambda name, ok: done.append((name, ok)))
        self.assertLess(time.monotonic() - started, 0.5)       # the watcher is already back
        self.assertEqual((results, skipped), ({}, {}))
        gate.set()
        self.assertTrue(delivery.wait_idle())
        self.assertEqual(done, [('webhook', False)])
        health = delivery.health()['webhook']
        self.assertEqual((health['failures'], health['last_error']), (1, 'Chat answered 500'))
        # The next one gets through and the count starts again.
        delivery.send(['webhook'], ALARM, lambda name, ok: done.append((name, ok)))
        self.assertTrue(delivery.wait_idle())
        self.assertEqual(done[-1], ('webhook', True))
        self.assertEqual(delivery.health()['webhook']['failures'], 0)

    def test_mail_with_nobody_for_the_severity_is_skipped_not_failed(self):
        from app.services.alert_delivery import Delivery
        server = MailServer()
        self.addCleanup(server.close)
        notifier = EmailNotifier(path=os.path.join(self.tmp, 'e.json'))
        notifier.set_settings({'enabled': True, 'host': '127.0.0.1', 'port': server.port, 'security': 'none',
                               'sender': 'daq@lab.example', 'recipients': {'critical': ['shift@lab.example']}})
        delivery = Delivery(lambda: {'email': notifier}, path=os.path.join(self.tmp, 'd.json'), inline=True)
        results, skipped = delivery.send(['email'], dict(ALARM, severity='warning'))
        self.assertEqual((results, skipped), ({}, {'email': 'nobody set for this severity'}))
        self.assertEqual(delivery.health()['email']['failures'], 0)
        results, skipped = delivery.send(['email'], ALARM)
        self.assertEqual((results, skipped), ({'email': True}, {}))
        self.assertEqual(len(server.mails), 1)


if __name__ == '__main__':
    unittest.main()
