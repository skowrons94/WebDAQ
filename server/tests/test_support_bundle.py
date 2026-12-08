"""
The support bundle (services/support_bundle.py) and what it never carries
(services/redaction.py).

* A secret planted in every settings file — under every kind of name, nested,
  in lists — and in log lines, the audit trail and the environment appears
  nowhere in the zip: not in a settings file, not in the log, not in the
  diagnostics.
* The files that are nothing but a secret (the session key, the setup code,
  the control token) and the databases are not in it, and neither is what they
  hold when it was written somewhere else.
* Closed by default: a file nobody listed is left out and named.
* Every settings file the code writes has a policy; this fails when a new one
  is added to the server without one.
* The page says what is in it before the download; administrators only.
* It can be made from a terminal with nothing but Python.
"""

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app                                  # noqa: E402
from app.services import redaction, support_bundle          # noqa: E402
from app.utils.jwt_utils import generate_token              # noqa: E402

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# One distinct secret per place it is planted, each recognisable in the zip.
def secret(n: int) -> str:
    return f'PLANTED{n:03d}xq7Zk9'


SESSION_KEY = 'ab' * 32
SETUP_CODE = '3F9A-11C2'
CONTROL_TOKEN = 'ctrl-PLANTED900-token-value'
API_TOKEN = 'wdq_0123456789abcdef_' + 'c0ffee' * 8
BOT_KEY = '123456789:AAF' + 'k' * 32
JWT = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.PLANTED901signaturepart'


class Planted(unittest.TestCase):
    """An experiment and an installation directory with secrets everywhere."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.work = os.path.join(self._tmp.name, 'exp')
        self.home = os.path.join(self._tmp.name, 'home')
        os.makedirs(os.path.join(self.work, 'conf'))
        os.makedirs(self.home)
        self._env = mock.patch.dict(os.environ, {
            'WEBDAQ_HOME': self.home, 'WEBDAQ_LOG_FILE': os.path.join(self.work, 'server.log'),
            'WEBDAQ_API_TOKEN': secret(70), 'WEBDAQ_SOMETHING': f'https://user:{secret(71)}@host/x'})
        self._env.start()
        self._cwd = os.getcwd()
        os.chdir(self.work)
        self.secrets = [SESSION_KEY, SETUP_CODE, CONTROL_TOKEN, API_TOKEN, BOT_KEY, JWT,
                        secret(70), secret(71)]
        self.before_planting()
        self.plant()

    def before_planting(self):
        pass

    def tearDown(self):
        os.chdir(self._cwd)
        self._env.stop()
        self._tmp.cleanup()

    def write(self, folder, name, content):
        with open(os.path.join(folder, name), 'w', encoding='utf-8') as f:
            f.write(content if isinstance(content, str) else json.dumps(content, indent=2))

    def plant(self):
        conf = os.path.join(self.work, 'conf')
        number = 0

        def new():
            nonlocal number
            number += 1
            self.secrets.append(secret(number))
            return secret(number)

        # Every file that has a policy today gets secrets under several names,
        # at several depths; what is kept of it must come out clean.
        for name in sorted(set(redaction.known_names('experiment')) | {'V1730_0.json', 'SIS3316_2.json'}):
            if not name.endswith('.json'):
                continue
            self.write(conf, name, {
                'enabled': True, 'host': 'daq-pc', 'port': 2003,
                'password': new(), 'api_key': new(), 'bot_token': new(), 'apiKey': new(),
                'webhook_url': f'https://hooks.example.org/services/{new()}',
                'Session-Key': new(), 'setup_code': new(), 'token_hash': new(),
                'nested': {'deeper': [{'secret': new(), 'name': 'kept'}],
                           'credentials': {'user': 'ana', 'anything': new()}},
                'rules': [{'name': 'rule', 'params': {'auth': new()}}],
                'url': f'https://ana:{new()}@elog.example.org/demo',
                'note': f'call https://api.telegram.org/bot{BOT_KEY}/sendMessage with Bearer {new()}xyz',
                'chat_id': new() if name == 'telegram_settings.json' else 'not-in-this-file',
                'user': new() if name == 'elog_settings.json' else 'ana',
                'bot_email': new() if name == 'zulip_settings.json' else 'x',
            })
        self.write(conf, 'run_fields.json', {'fields': [{'key': 'terminal_voltage', 'label': 'TV',
                                                         'token': new()}]})
        # Files nobody listed: left out whole.
        self.write(conf, 'something_new.json', {'harmless': new()})
        self.write(conf, 'notes.txt', f'the password is {new()}')
        self.write(conf, 'demo.json', '{"password": "' + new() + '", ')        # a known file, damaged
        with open(os.path.join(conf, 'audit.jsonl'), 'w', encoding='utf-8') as f:
            f.write(json.dumps({'ts': 1, 'user': 'ana', 'summary': f'Logged in with token={new()}',
                                'details': {'body': {'new_password': new(), 'name': 'ok'}}}) + '\n')
            f.write('{"torn line with ' + new() + '\n')

        # The installation directory.
        if os.path.exists(os.path.join(self.home, 'secret.key')):
            # A real application was made here (the route tests): its own key
            # and its own accounts are what must not leave.
            with open(os.path.join(self.home, 'secret.key'), encoding='ascii') as f:
                self.secrets.append(f.read().strip())
        else:
            self.write(self.home, 'secret.key', SESSION_KEY + '\n')
            self.write(self.home, 'accounts.db', 'SQLite format 3\x00 ' + new())
        self.write(self.home, 'setup.code', SETUP_CODE + '\n')
        self.write(self.home, 'control-5001.token', CONTROL_TOKEN + '\n')
        self.write(self.home, 'site.json', {'name': 'Lab', 'update_check': True, 'api_token': new()})
        self.write(self.home, 'experiments.json', {'open': self.work, 'experiments': [],
                                                   'password': new()})
        self.write(self.home, 'setup_guide.json', {'status': 'done', 'secret': new()})
        self.write(self.home, 'unknown.cfg', new())
        self.write(self.home, 'audit.jsonl', json.dumps({'ts': 2, 'summary': 'x',
                                                         'details': {'api_key': new()}}) + '\n')
        os.makedirs(os.path.join(self.home, 'backups'))
        self.write(os.path.join(self.home, 'backups'), 'accounts-20260101T000000Z.db', new())

        # The log: secrets known from the files above, written by a careless
        # line, and secrets seen nowhere else, recognisable only by their form.
        self.write(self.work, 'server.log', '\n'.join([
            '2026-11-30 14:05:09,123 INFO:app:Serving',
            f'2026-11-30 14:05:10,000 WARNING:app.auth:refused Authorization: Bearer {API_TOKEN}',
            f'2026-11-30 14:05:11,000 ERROR:app.telegram:POST https://api.telegram.org/bot{BOT_KEY}/sendMessage failed',
            f'2026-11-30 14:05:12,000 WARNING:app:it asks for the setup code {SETUP_CODE}. (Or, in a terminal…)',
            f'2026-11-30 14:05:13,000 ERROR:app.elog:login failed for password={secret(1)} at elog',
            f'2026-11-30 14:05:14,000 ERROR:app.x:the session key {SESSION_KEY} was printed',
            f'2026-11-30 14:05:15,000 ERROR:app.x:session {JWT} expired',
            f'2026-11-30 14:05:16,000 ERROR:app.x:control token {CONTROL_TOKEN} shown',
            f'2026-11-30 14:05:17,000 ERROR:app.x:stray {secret(3)} in a traceback',
            'Traceback (most recent call last):',
            f'  File "x.py", line 1, in f  # {secret(2)}',
        ]) + '\n')

    def unzip(self, data):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return {name: archive.read(name).decode('utf-8') for name in archive.namelist()}


class NothingSecretLeaves(Planted):
    def test_no_planted_secret_is_anywhere_in_the_zip(self):
        data, manifest = support_bundle.build_bytes(directory='.', live=False)
        members = self.unzip(data)
        self.assertGreater(len(self.secrets), 300)
        for name, text in members.items():
            for planted in self.secrets:
                self.assertNotIn(planted, text, f'{planted} is in {name}')
        # Nor in the compressed file itself, under any name.
        whole = '\n'.join(members.values()) + '\n'.join(members)
        self.assertNotRegex(whole, r'PLANTED\d{3}')
        self.assertIsNone(re.search(rb'PLANTED\d{3}', data))

    def test_what_is_kept_is_still_useful(self):
        members = self.unzip(support_bundle.build_bytes(directory='.', live=False)[0])
        stats = json.loads(members['conf/stats.json'])
        self.assertEqual((stats['host'], stats['port'], stats['enabled']), ('daq-pc', 2003, True))
        self.assertEqual(stats['password'], redaction.REMOVED)
        self.assertEqual(stats['nested']['deeper'][0], {'secret': redaction.REMOVED, 'name': 'kept'})
        self.assertEqual(stats['nested']['credentials'], redaction.REMOVED)
        self.assertIn('elog.example.org', stats['url'])
        # The files that exist to hold a credential keep only what is named.
        self.assertEqual({k for k, v in json.loads(members['conf/telegram_settings.json']).items()
                          if v != redaction.REMOVED}, {'enabled'})
        self.assertEqual(json.loads(members['conf/elog_settings.json'])['user'], redaction.REMOVED)
        # A run parameter's "key" is its name, in that file only.
        fields = json.loads(members['conf/run_fields.json'])['fields'][0]
        self.assertEqual((fields['key'], fields['token']), ('terminal_voltage', redaction.REMOVED))
        # The log keeps its lines; the secrets in them are gone.
        self.assertIn('app.telegram:POST https://api.telegram.org/', members['server.log'])
        self.assertIn('refused Authorization:', members['server.log'])
        self.assertEqual(json.loads(members['installation/site.json'])['name'], 'Lab')
        self.assertIn('audit-experiment.jsonl', members)
        self.assertEqual(len(members['audit-experiment.jsonl'].splitlines()), 1)   # the torn line is dropped
        self.assertIn('flask', members['packages.txt'].lower())
        self.assertEqual(json.loads(members['system.json'])['environment']['WEBDAQ_API_TOKEN'], redaction.REMOVED)

    def test_an_empty_secret_stays_visibly_empty(self):
        self.write(os.path.join(self.work, 'conf'), 'grafana_settings.json', {'url': 'http://g:3000', 'api_key': ''})
        members = self.unzip(support_bundle.build_bytes(directory='.', live=False)[0])
        self.assertEqual(json.loads(members['conf/grafana_settings.json']), {'url': 'http://g:3000', 'api_key': ''})

    def test_unknown_files_secret_files_and_databases_are_left_out_and_named(self):
        data, manifest = support_bundle.build_bytes(directory='.', live=False)
        names = set(self.unzip(data))
        # A damaged settings file is left out: as it is, or (when the server
        # read it while making the bundle) as the copy it set aside.
        left = [entry['file'] for entry in manifest['left_out']]
        self.assertTrue('conf/demo.json' in left or any(f.startswith('conf/demo.json.unreadable-') for f in left), left)
        for absent in ('conf/something_new.json', 'conf/notes.txt', 'conf/audit.jsonl',
                       'installation/secret.key', 'installation/setup.code', 'installation/control-5001.token',
                       'installation/accounts.db', 'installation/unknown.cfg', 'installation/audit.jsonl'):
            self.assertNotIn(absent, names)
            self.assertIn(absent, [entry['file'] for entry in manifest['left_out']], absent)
        self.assertFalse([n for n in names if n.endswith('.db') or 'backups' in n or n.startswith('data')])
        why = {entry['file']: entry['why'] for entry in manifest['left_out']}
        if 'conf/demo.json' in why:
            self.assertIn('not valid JSON', why['conf/demo.json'])
        self.assertIn('left out', why['conf/something_new.json'])
        self.assertIn('installation/backups/', why)
        # And the README inside says the same to a person.
        readme = self.unzip(data)['README.txt']
        self.assertIn('conf/something_new.json', readme)
        self.assertIn('no password', readme)

    def test_the_plan_names_the_same_files_without_reading_them(self):
        plan = support_bundle.plan('.')
        _data, manifest = support_bundle.build_bytes(directory='.', live=False)
        # The plan reads no content, so it cannot know that demo.json is damaged.
        self.assertEqual(sorted(set(plan['settings_files']) - {'conf/demo.json'}),
                         sorted(manifest['settings_files']))
        self.assertIn('conf/something_new.json', [entry['file'] for entry in plan['left_out']])
        self.assertTrue(plan['never'] and plan['contents'])

    def test_it_is_made_from_a_terminal_without_the_application(self):
        out = os.path.join(self._tmp.name, 'bundle.zip')
        # -S -I: without site-packages, so without Flask: Python alone.
        done = subprocess.run([sys.executable, '-I', '-S', os.path.join(SERVER, 'scripts', 'support_bundle.py'),
                               '--dir', self.work, '--out', out], capture_output=True, text=True,
                              env={**os.environ, 'WEBDAQ_HOME': self.home}, cwd=self._tmp.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(out, 'rb') as f:
            data = f.read()
        members = self.unzip(data)
        self.assertIn('diagnostics.txt', members)
        self.assertIn('without the running server', members['diagnostics.txt'])
        self.assertIn('server.log', members)
        for planted in self.secrets:
            for name, text in members.items():
                self.assertNotIn(planted, text, f'{planted} is in {name}')
        self.assertNotIn('PLANTED', done.stdout + done.stderr)

    def test_the_terminal_can_also_just_print(self):
        done = subprocess.run([sys.executable, '-I', '-S', os.path.join(SERVER, 'scripts', 'support_bundle.py'),
                               '--dir', self.work, '--print'], capture_output=True, text=True,
                              env={**os.environ, 'WEBDAQ_HOME': self.home}, cwd=self._tmp.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Disk space for the data', done.stdout)
        self.assertIn('app.telegram', done.stdout)
        self.assertNotIn('PLANTED', done.stdout)
        self.assertNotIn(BOT_KEY, done.stdout)


class Redaction(unittest.TestCase):
    def test_secret_names_however_they_are_spelled(self):
        for name in ('password', 'Password', 'new_password', 'bot_token', 'apiKey', 'api-key', 'X-Api-Key',
                     'webhook', 'webhook_url', 'Webhook URL', 'secret', 'client_secret', 'SECRET_KEY',
                     'jwt_secret_key', 'session_key', 'setup_code', 'setupCode', 'token_hash', 'password_hash',
                     'authorization', 'auth', 'credentials', 'key', 'pwd', 'passphrase', 'cookie'):
            self.assertTrue(redaction.is_secret_key(name), name)
        for name in ('keyboard', 'author', 'monkeys', 'host', 'port', 'enabled', 'name', 'url', 'stream',
                     'graphite_host', 'threshold', 'passes', 'hashing_disabled_note', 7, None):
            self.assertFalse(redaction.is_secret_key(name), name)

    def test_tokens_are_scrubbed_from_log_lines(self):
        scrub = redaction.Scrubber().text
        for line, gone in (
                (f'refused Authorization: Bearer {API_TOKEN}', API_TOKEN),
                (f'token {API_TOKEN} used from 10.0.0.2', API_TOKEN),
                ('GET /x?token=abcdef123456&run=3', 'abcdef123456'),
                (f'POST https://api.telegram.org/bot{BOT_KEY}/sendMessage', BOT_KEY),
                ('https://hooks.slack.com/services/T000/B000/XXXXXXXX posted', 'T000/B000/XXXXXXXX'),
                ('https://zulip.example.org/api/v1/external/webhook?api_key=zzzzzzzz', 'zzzzzzzz'),
                (f'session {JWT} expired', JWT),
                ('the setup code 3F9A-11C2. (Or', '3F9A-11C2'),
                ('opening http://ana:hunter2secret@elog/demo', 'hunter2secret'),
                ('password: "correct horse"', 'correct'),
                (f'key {SESSION_KEY} loaded', SESSION_KEY),
                ('Basic YW5hOmh1bnRlcjI= sent', 'YW5hOmh1bnRlcjI='),
        ):
            cleaned = scrub(line)
            self.assertNotIn(gone, cleaned, line)
            self.assertIn(redaction.REMOVED, cleaned, line)
        # And an ordinary line is left alone.
        plain = '2026-11-30 14:05:09,123 ERROR:app.daq:Board 1 at 0x32100000 raised FAIL after 1234 blocks'
        self.assertEqual(scrub(plain), plain)

    def test_a_known_secret_is_removed_wherever_it_is(self):
        scrubber = redaction.Scrubber()
        scrubber.learn({'a': ['correct-horse-battery'], 'b': 'x'})      # 'x' is too short to look for
        self.assertEqual(scrubber.text('said correct-horse-battery twice: correct-horse-battery, x'),
                         f'said {redaction.REMOVED} twice: {redaction.REMOVED}, x')
        self.assertEqual(scrubber.known(), ('correct-horse-battery',))

    def test_an_unknown_file_has_no_policy(self):
        for area, name in (('experiment', 'new_feature.json'), ('experiment', 'x.txt'), ('experiment', '.env'),
                           ('installation', 'tokens.json'), ('installation', 'id_rsa'), ('nowhere', 'site.json')):
            self.assertFalse(redaction.included(redaction.policy_for(area, name)), (area, name))
        for area, name in (('experiment', 'metrics.db'), ('installation', 'accounts.db'),
                           ('installation', 'secret.key'), ('installation', 'setup.code'),
                           ('installation', 'control-5001.token'), ('installation', 'listener.db-wal')):
            self.assertFalse(redaction.included(redaction.policy_for(area, name)), (area, name))
        self.assertTrue(redaction.included(redaction.policy_for('experiment', 'V1730_0.json')))

    def test_every_settings_file_the_server_writes_has_a_policy(self):
        """Read from the source: a conf/ file or an installation file the code
        names and this list does not is a decision somebody has to make in
        services/redaction.py — included and cleaned, or never."""
        conf = re.compile(r'''['"]conf[/'",\s]+['"]?([A-Za-z0-9_.-]+\.jsonl?)['"]''')
        named = set()
        for root, _dirs, files in os.walk(os.path.join(SERVER, 'app')):
            for name in files:
                if name.endswith('.py'):
                    with open(os.path.join(root, name), encoding='utf-8') as f:
                        named.update(conf.findall(f.read()))
        self.assertIn('telegram_settings.json', named)       # the search finds what it should
        self.assertGreater(len(named), 10)
        missing = sorted(n for n in named if n not in redaction.EXPERIMENT_FILES)
        self.assertEqual(missing, [], 'no policy in services/redaction.py for these conf/ files')

        instance = re.compile(r'''instance_dir\(\),\s*f?['"]([A-Za-z0-9_.{}()-]+)['"]''')
        files_there = set()
        for path in ([os.path.join(SERVER, 'experiment_choice.py')] +
                     [os.path.join(root, n) for root, _d, fs in os.walk(os.path.join(SERVER, 'app'))
                      for n in fs if n.endswith('.py')]):
            with open(path, encoding='utf-8') as f:
                files_there.update(instance.findall(f.read()))
        files_there = {n for n in files_there if '.' in n}
        self.assertIn('secret.key', files_there)
        for name in files_there:
            name = name.replace('{int(port)}', '5001')
            policy = redaction.policy_for('installation', name)
            self.assertIsNot(policy, redaction.UNKNOWN, f'no policy for the installation file {name}')


class Routes(Planted):
    def before_planting(self):
        # The application reads conf/ as it is made; the planted files (which
        # are not settings it could read) come after.
        self.app = create_app()
        with self.app.app_context():
            self.admin = {'Authorization': f'Bearer {generate_token(test_account())}'}
            self.operator = {'Authorization': f"Bearer {generate_token(test_account('operator'))}"}
        self.client = self.app.test_client()

    def test_only_an_administrator_of_the_installation_gets_it(self):
        for method in (self.client.get, self.client.post):
            self.assertEqual(method('/diagnostics/bundle').status_code, 401)
            self.assertEqual(method('/diagnostics/bundle', headers=self.operator).status_code, 403)

    def test_the_page_is_told_what_is_in_it_before_the_download(self):
        plan = self.client.get('/diagnostics/bundle', headers=self.admin).get_json()
        self.assertIn('conf/stats.json', plan['settings_files'])
        self.assertIn('conf/something_new.json', [entry['file'] for entry in plan['left_out']])
        self.assertTrue(any('accounts' in line.lower() for line in plan['never']))

    def test_the_download_is_a_clean_zip_and_is_in_the_audit_trail(self):
        answer = self.client.post('/diagnostics/bundle', headers=self.admin, json={})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.mimetype, 'application/zip')
        self.assertIn('webdaq-support-', answer.headers['Content-Disposition'])
        members = self.unzip(answer.data)
        for needed in ('README.txt', 'manifest.json', 'diagnostics.json', 'diagnostics.txt', 'server.log',
                       'packages.txt', 'system.json', 'conf/stats.json', 'installation/site.json'):
            self.assertIn(needed, members)
        report = json.loads(members['diagnostics.json'])
        self.assertTrue(report['live'])
        self.assertEqual(report['detail'], 'full')
        # The session that asked for it, and the key that signed it, included.
        mine = self.admin['Authorization'].split()[1]
        for name, text in members.items():
            self.assertNotIn(mine, text, name)
            for planted in self.secrets:
                self.assertNotIn(planted, text, f'{planted} is in {name}')
        with open(os.path.join(self.work, 'conf', 'audit.jsonl'), encoding='utf-8') as f:
            self.assertIn('Downloaded a support bundle', f.read())


if __name__ == '__main__':
    unittest.main()
