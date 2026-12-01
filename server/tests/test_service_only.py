"""
The server is a service; the pages neither start nor stop it.

* The supervisor every supported way of starting runs (scripts/webdaq_deploy.py
  supervise): what it starts again, and when its watchdog ends a server that
  no longer answers — decided with a clock and processes made here.
* What the service is installed as on each system runs that supervisor, and
  says so to the server (WEBDAQ_SUPERVISED), so the System page tells the
  service from a window.
* `service status` says the same things on every system; `service logs`.
* "Restart server" (POST /diagnostics/restart): administrators of the
  installation, only where something starts the server again, and during a
  run only when that was confirmed.
* Nothing of the launcher is left: no start or stop from a page, no list of
  working directories, no Next.js route that started processes.

That it works with real processes is server/tests/smoke_standalone.py.
"""

import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account
from tests.test_control_token import deploy_module

from app import create_app                                   # noqa: E402
from app.services import server_restart                      # noqa: E402
from app.utils import supervision                            # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402

deploy = deploy_module()
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class WatchdogTests(unittest.TestCase):
    def dog(self, **kwargs):
        clock = Clock()
        return deploy.Watchdog(clock=clock, **{'grace': 300, 'window': 120, 'failures': 6, 'every': 15, **kwargs}), clock

    def checks(self, dog, clock, answers):
        """One check every `every` seconds; the decisions."""
        decided = []
        for answered in answers:
            clock.now += dog.every
            self.assertTrue(dog.due())
            decided.append(dog.note(answered))
            self.assertFalse(dog.due())
        return decided

    def test_nothing_counts_during_the_first_minutes_after_a_start(self):
        dog, clock = self.dog()
        self.assertFalse(dog.due())
        # 19 checks of 15 s: 285 s, all without an answer.
        self.assertEqual(self.checks(dog, clock, [False] * 19), [False] * 19)
        self.assertEqual(dog.missed, 0)

    def test_it_takes_both_enough_misses_and_enough_time(self):
        dog, clock = self.dog()
        clock.now += 300
        # 120 s after the first miss is the ninth check: 8 intervals later.
        self.assertEqual(self.checks(dog, clock, [False] * 9), [False] * 8 + [True])
        # Fewer checks spread over a long time are not enough either.
        dog, clock = self.dog(failures=6, every=100)
        clock.now += 300
        self.assertEqual(self.checks(dog, clock, [False] * 6), [False] * 5 + [True])

    def test_one_answer_starts_the_count_again(self):
        dog, clock = self.dog()
        clock.now += 300
        self.assertEqual(self.checks(dog, clock, [False] * 8 + [True] + [False] * 8), [False] * 17)
        self.assertEqual(self.checks(dog, clock, [False]), [True])

    def test_a_new_server_gets_its_own_first_minutes(self):
        dog, clock = self.dog()
        clock.now += 300
        self.checks(dog, clock, [False] * 5)
        dog.started()
        self.assertEqual(self.checks(dog, clock, [False] * 19), [False] * 19)

    def test_it_is_set_and_switched_off_from_the_environment(self):
        for off in ('off', 'OFF', '0', 'no', 'false'):
            self.assertIsNone(deploy.watchdog_from({'WEBDAQ_WATCHDOG': off}))
        default = deploy.watchdog_from({})
        self.assertEqual((default.grace, default.window, default.failures, default.every), (300, 120, 6, 15))
        slow = deploy.watchdog_from({'WEBDAQ_WATCHDOG_MINUTES': '10', 'WEBDAQ_WATCHDOG_GRACE_MINUTES': '30'})
        self.assertEqual((slow.grace, slow.window), (1800, 600))
        # Never trigger-happy, whatever is written there.
        hasty = deploy.watchdog_from({'WEBDAQ_WATCHDOG_MINUTES': '0', 'WEBDAQ_WATCHDOG_GRACE_MINUTES': 'x'})
        self.assertEqual((hasty.window, hasty.grace), (30, 300))
        self.assertGreaterEqual(hasty.failures, 2)

    def test_any_answer_is_an_answer_and_only_silence_is_not(self):
        import urllib.error
        asked = []

        def opened(answer):
            def _open(request, timeout):
                asked.append(request.full_url)
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return _open

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(deploy, '_open', opened(Response(b'ok\n'))):
            self.assertTrue(deploy.healthy(5099))
        self.assertTrue(asked[0].endswith(':5099/healthz'))
        error = urllib.error.HTTPError('http://x', 500, 'broken', {}, io.BytesIO(b''))
        with mock.patch.object(deploy, '_open', opened(error)):
            self.assertTrue(deploy.healthy(5099), 'a server that answers with an error is not a hung one')
        for silence in (ConnectionRefusedError(), TimeoutError(), OSError('reset')):
            with mock.patch.object(deploy, '_open', opened(silence)):
                self.assertFalse(deploy.healthy(5099))


class FakeServer:
    """A server process for the supervisor: `life` is what it does.

    ('exit', code)   ends by itself with this code
    ('hang',)        stays, and never answers; ends when it is terminated
    ('deaf',)        as hang, and ignores terminate(): only kill() ends it
    """
    pid = 4242

    def __init__(self, life, clock, log):
        self.life, self.clock, self.log = life, clock, log
        self.code = None

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        if self.code is not None:
            return self.code
        if self.life[0] == 'exit':
            self.clock.now += self.life[2] if len(self.life) > 2 else 1
            self.code = self.life[1]
            return self.code
        if timeout is None:
            raise AssertionError('the supervisor waits forever for a server that hangs')
        self.clock.now += timeout
        raise subprocess.TimeoutExpired('server', timeout)

    def terminate(self):
        self.log.append('terminate')
        if self.life[0] == 'hang':
            self.code = -15

    def kill(self):
        self.log.append('kill')
        self.code = -9


class SupervisorDecisions(unittest.TestCase):
    """deploy.supervise with processes and a clock made here."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.tmp.name})
        home.start()
        self.addCleanup(home.stop)

    def run_lives(self, lives, watchdog=True, **kwargs):
        clock, log, started, waits, said = Clock(), [], [], [], []
        lives = list(lives)

        def popen(command, env=None):
            started.append((list(command), env.get(deploy.SUPERVISED_ENV)))
            return FakeServer(lives[len(started) - 1], clock, log)

        def sleep(seconds):
            waits.append(seconds)
            clock.now += seconds

        dog = deploy.Watchdog(clock=clock) if watchdog else None
        code = deploy.supervise('python', ['main.py', '--port', '5099'], popen=popen, clock=clock, sleep=sleep,
                                watchdog=dog, probe=lambda: False, say_line=said.append, **kwargs)
        return code, started, log, waits, said, clock

    def test_a_server_that_hangs_is_ended_and_started_again(self):
        code, started, log, waits, said, clock = self.run_lives([('hang',), ('exit', 0)])
        self.assertEqual(code, 0)
        self.assertEqual(len(started), 2)
        self.assertEqual(log, ['terminate'])
        # Not before the first minutes plus the two minutes without an answer.
        self.assertGreaterEqual(clock.now - 1000.0, 300 + 120)
        self.assertLess(clock.now - 1000.0, 300 + 120 + 60)
        self.assertEqual(waits, [5.0], 'started again after the short pause, not a growing one')
        self.assertTrue(any('has not answered' in line for line in said), said)

    def test_one_that_does_not_even_take_the_signal_is_ended_by_force(self):
        code, started, log, _, _, _ = self.run_lives([('deaf',), ('exit', 0)])
        self.assertEqual((code, len(started), log), (0, 2, ['terminate', 'kill']))

    def test_without_a_watchdog_a_hanging_server_is_left_alone(self):
        with self.assertRaises(AssertionError):
            self.run_lives([('hang',)], watchdog=False)

    def test_a_server_that_answers_is_never_ended(self):
        clock, log = Clock(), []
        lives = iter([('hang',)])
        polls = []

        def probe():
            polls.append(clock.now)
            if len(polls) >= 200:                 # some fifty minutes: enough
                server.code = 0
            return True

        def popen(command, env=None):
            nonlocal server
            server = FakeServer(next(lives), clock, log)
            return server
        server = None
        code = deploy.supervise('python', ['main.py'], popen=popen, clock=clock, watchdog=deploy.Watchdog(clock=clock),
                                probe=probe, say_line=lambda text: None)
        self.assertEqual((code, log), (0, []))
        self.assertGreaterEqual(len(polls), 200)

    def test_a_restart_that_was_asked_for_is_at_once_and_a_stop_stays_stopped(self):
        code, started, log, waits, said, _ = self.run_lives(
            [('exit', deploy.RESTART_EXIT_CODE), ('exit', deploy.RESTART_EXIT_CODE), ('exit', 0)],
            after_restart=['main.py', '--default-dir', '/d'], marker='service')
        self.assertEqual((code, waits, log), (0, [], []))
        self.assertEqual(started, [(['python', 'main.py', '--port', '5099'], 'service'),
                                   (['python', 'main.py', '--default-dir', '/d'], 'service'),
                                   (['python', 'main.py', '--default-dir', '/d'], 'service')])

    def test_a_crash_is_started_again_with_a_pause_that_grows_while_it_fails_at_once(self):
        code, started, _, waits, _, _ = self.run_lives([('exit', 1), ('exit', -9), ('exit', 3), ('exit', 0)])
        self.assertEqual((code, len(started), waits), (0, 4, [5.0, 10.0, 20.0]))
        # One that ran for a while before it failed is not "failing at once".
        _, _, _, waits, _, _ = self.run_lives([('exit', 1), ('exit', 1, 500), ('exit', 1), ('exit', 0)])
        self.assertEqual(waits, [5.0, 5.0, 10.0])

    def test_what_happened_is_written_down_for_service_status(self):
        self.run_lives([('exit', 1), ('hang',), ('exit', 0)], record=True, marker='service')
        state = deploy.read_state(5099)
        self.assertEqual((state['restarts'], state['running'], state['marker'], state['port'], state['watchdog']),
                         (2, False, 'service', 5099, True))
        self.assertEqual((state['last_exit']['code'], state['last_exit']['why']), (0, 'stopped'))
        self.assertRegex(state['since'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$')
        # Each ending had its reason while it was the last.
        seen = []
        real = deploy._write_state
        with mock.patch.object(deploy, '_write_state', side_effect=lambda port, s: (seen.append(json.loads(json.dumps(s))), real(port, s))):
            self.run_lives([('exit', 1), ('hang',), ('exit', 75), ('exit', 0)], record=True)
        whys = [s['last_exit']['why'] for s in seen if not s['running'] and s['last_exit']]
        self.assertEqual(whys, ['ended unexpectedly', 'did not answer', 'asked to restart', 'stopped'])

    def test_a_state_that_cannot_be_written_stops_nothing(self):
        with mock.patch.object(deploy, 'instance_dir', return_value=os.path.join(self.tmp.name, 'file', 'below')):
            with open(os.path.join(self.tmp.name, 'file'), 'w') as f:
                f.write('not a directory')
            code, started, _, _, _, _ = self.run_lives([('exit', 1), ('exit', 0)], record=True)
        self.assertEqual((code, len(started)), (0, 2))
        self.assertEqual(deploy.read_state(5098), {})

    def test_the_port_it_watches_is_the_servers(self):
        self.assertEqual(deploy.supervised_port(['-X', 'utf8', 'main.py', '--port', '5077'], {}), 5077)
        self.assertEqual(deploy.supervised_port(['main.py'], {'WEBDAQ_PORT': '5078'}), 5078)
        self.assertEqual(deploy.supervised_port(['main.py'], {'WEBDAQ_PORT': 'x'}), 5001)
        self.assertEqual(deploy.supervised_port(['main.py'], {}), 5001)


class SupervisorCommandTests(unittest.TestCase):
    """`python webdaq_deploy.py supervise …` with real processes."""

    SCRIPT = os.path.join(REPO, 'scripts', 'webdaq_deploy.py')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, WEBDAQ_HOME=self.tmp.name, WEBDAQ_PORT='5097')
        self.env.pop(deploy.SUPERVISED_ENV, None)

    def test_it_says_what_it_is_and_restarts_in_the_experiment_that_is_open_then(self):
        seen = os.path.join(self.tmp.name, 'seen')
        child = ("import os, sys\n"
                 f"with open({seen!r}, 'a') as f:\n"
                 f"    f.write(os.environ.get({deploy.SUPERVISED_ENV!r}, 'no') + ' ' + ' '.join(sys.argv[1:]) + '\\n')\n"
                 f"sys.exit(75 if sum(1 for _ in open({seen!r})) < 2 else 0)\n")
        done = subprocess.run([sys.executable, self.SCRIPT, 'supervise', '--as', 'service', '--no-watchdog',
                               '-c', child, '--open', '/data/a'],
                              env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(seen) as f:
            self.assertEqual(f.read().splitlines(), ['service --open /data/a', 'service --default-dir /data/a'])
        state = deploy_state(self.tmp.name, 5097)
        self.assertEqual((state['restarts'], state['watchdog'], state['marker']), (1, False, 'service'))

    def test_a_kind_it_does_not_know_is_not_passed_on(self):
        done = subprocess.run([sys.executable, self.SCRIPT, 'supervise', '--as', 'nonsense', '--no-watchdog', '-c',
                               f"import os; print(os.environ[{deploy.SUPERVISED_ENV!r}])"],
                              env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, '1'))

    @unittest.skipIf(os.name == 'nt', 'a service is stopped with the control token on Windows, not a signal')
    def test_stopping_the_service_stops_the_server_cleanly_and_is_not_a_failure(self):
        mark = os.path.join(self.tmp.name, 'stopped-cleanly')
        ready = os.path.join(self.tmp.name, 'ready')
        child = ("import signal, sys, time\n"
                 "def stop(*a):\n"
                 f"    open({mark!r}, 'w').write('closed the run')\n"
                 "    sys.exit(0)\n"
                 "signal.signal(signal.SIGTERM, stop)\n"
                 f"open({ready!r}, 'w').write('up')\n"
                 "time.sleep(120)\n")
        supervisor = subprocess.Popen([sys.executable, self.SCRIPT, 'supervise', '--as', 'service', '-c', child],
                                      env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            deadline = time.time() + 60
            while not os.path.exists(ready) and time.time() < deadline:
                time.sleep(0.1)
            self.assertTrue(os.path.exists(ready))
            # What systemd (KillMode=mixed) and "docker stop" do: the supervisor alone is told.
            supervisor.send_signal(signal.SIGTERM)
            self.assertEqual(supervisor.wait(timeout=60), 0, 'a stop that was asked for must not look like a failure')
        finally:
            if supervisor.poll() is None:
                supervisor.kill()
            supervisor.stdout.close()
        self.assertTrue(os.path.exists(mark), 'the server was not given the chance to close its run')
        self.assertEqual(deploy_state(self.tmp.name, 5097)['last_exit']['why'], 'stopped')


def deploy_state(home, port):
    with open(os.path.join(home, f'supervisor-{port}.json'), encoding='utf-8') as f:
        return json.load(f)


class WhatIsInstalledTests(unittest.TestCase):
    def test_the_service_runs_the_supervisor_and_names_itself(self):
        server_args = deploy.server_arguments('/data/exp', port=5099)
        arguments = deploy.supervisor_arguments(server_args, 'service')
        self.assertEqual(arguments[:4], [os.path.join(REPO, 'scripts', 'webdaq_deploy.py'), 'supervise', '--as', 'service'])
        self.assertEqual(arguments[4:], server_args)
        self.assertEqual(deploy.supervisor_arguments(server_args, 'service', watchdog=False)[4], '--no-watchdog')
        # The port and the directory are still read back from what was installed.
        text = ' '.join(arguments)
        self.assertEqual(deploy.installed_port(text), 5099)
        self.assertEqual(deploy.experiment_directory(5099, text, running={}), '/data/exp')

    def test_the_windows_task_and_the_unit_are_installed_with_it(self):
        made = {}
        with mock.patch.object(deploy, '_need_administrator', return_value=True), \
                mock.patch.object(deploy, 'remember_experiment'), \
                mock.patch.object(deploy, 'task_xml', side_effect=lambda python, arguments, user: made.update(a=arguments) or '<Task/>'), \
                mock.patch.object(deploy, '_run', return_value=(True, '')), redirect_stdout(io.StringIO()):
            self.assertEqual(deploy._windows_install('python', r'C:\exp', False, None, None, 'WebDAQ'), 0)
        self.assertEqual(made['a'][1:4], ['supervise', '--as', 'service'])
        with open(os.path.join(REPO, 'scripts', 'webdaq.service'), encoding='utf-8') as f:
            template = f.read()
        self.assertRegex(template, r'\nExecStart=\S+ \S+webdaq_deploy\.py supervise --as service -X utf8 \S+main\.py --default-dir ')
        self.assertIn('\nKillMode=mixed\n', template)

    def test_the_container_runs_it_too_and_starts_with_the_computer(self):
        with open(os.path.join(REPO, 'Dockerfile'), encoding='utf-8') as f:
            dockerfile = f.read()
        entry = dockerfile[dockerfile.index('ENTRYPOINT'):]
        self.assertIn('"/opt/webdaq/scripts/webdaq_deploy.py", "supervise", "--as", "container"', entry)
        self.assertIn('COPY scripts/webdaq_deploy.py /opt/webdaq/scripts/webdaq_deploy.py', dockerfile)
        self.assertIn('/healthz', dockerfile)
        with open(os.path.join(REPO, 'docker-compose.yml'), encoding='utf-8') as f:
            self.assertIn('restart: unless-stopped', f.read())

    def test_lunadaq_starts_the_server_through_the_supervisor_and_never_through_a_page(self):
        with open(os.path.join(REPO, 'scripts', 'lunadaq'), encoding='utf-8') as f:
            script = f.read()
        self.assertNotIn('/api/server-control', script)
        self.assertIn('webdaq_deploy.py" supervise --as background', script)
        self.assertIn('webdaq_deploy.py" supervise --as terminal', script)
        # Only "backend" without a directory is main.py by hand.
        self.assertEqual(script.count('exec python main.py'), 1)

    def test_the_same_words_on_every_system(self):
        sys.path.insert(0, os.path.join(REPO, 'scripts'))
        import standalone
        for action in ('install', 'uninstall', 'start', 'stop', 'restart', 'status', 'logs', 'remove'):
            seen = {}
            with mock.patch.object(standalone.deploy, 'service', side_effect=lambda a, *args, **kw: seen.update(a=a, **kw) or 0), \
                    mock.patch.object(standalone, 'pages_built', return_value=True), \
                    mock.patch.object(standalone.subprocess, 'run', return_value=mock.Mock(returncode=0)):
                self.assertEqual(standalone.main(['service', action] + (['/data/exp'] if action == 'install' else [])), 0)
            self.assertEqual(seen['a'], action)
        with mock.patch.object(standalone.deploy, 'service', side_effect=lambda a, *args, **kw: seen.update(kw) or 0):
            standalone.main(['service', 'logs', '-f', '--lines', '7'])
        self.assertEqual((seen['follow'], seen['lines']), (True, 7))

    @unittest.skipIf(os.name == 'nt', 'the systemd half')
    def test_uninstall_is_remove_and_restart_and_logs_exist_on_linux(self):
        done = []
        with mock.patch.object(deploy, '_linux_do', side_effect=lambda action, name, timeout: done.append(action) or 0), \
                mock.patch.object(deploy, 'WINDOWS', False), mock.patch.object(deploy.sys, 'platform', 'linux'):
            for action in ('uninstall', 'remove', 'restart'):
                self.assertEqual(deploy.service(action, 'python'), 0)
        self.assertEqual(done, ['remove', 'remove', 'restart'])
        self.assertEqual(deploy.systemctl('restart', False), [['systemctl', '--user', 'restart', 'webdaq.service']])

    def test_on_windows_restart_is_a_clean_stop_and_a_start(self):
        done = []
        with mock.patch.object(deploy, 'WINDOWS', True), mock.patch.object(deploy.sys, 'platform', 'win32'), \
                mock.patch.object(deploy, '_task_definition', return_value='<Task/>'), \
                mock.patch.object(deploy, '_windows_stop', side_effect=lambda name, timeout: done.append('stop') or 0), \
                mock.patch.object(deploy, '_windows_start', side_effect=lambda name: done.append('start') or 0), \
                mock.patch.object(deploy, '_windows_remove', side_effect=lambda name, timeout: done.append('remove') or 0):
            self.assertEqual(deploy.service('restart', 'python'), 0)
            self.assertEqual(deploy.service('uninstall', 'python'), 0)
        self.assertEqual(done, ['stop', 'start', 'remove'])


class ServiceStatusTests(unittest.TestCase):
    NOW = time.mktime(time.strptime('2026-12-01T15:00:00', '%Y-%m-%dT%H:%M:%S'))

    def said(self, **kwargs):
        lines, running = deploy.status_report(5001, kwargs.pop('definition', 'x --default-dir /data/exp'),
                                              kwargs.pop('installed', 'installed (the unit)'), now=self.NOW, **kwargs)
        return '\n'.join(f'{mark} {text}' for mark, text in lines), running

    def test_installed_and_running_says_since_when_where_and_how_it_went(self):
        state = {'running': True, 'since': '2026-12-01T12:00:00', 'supervisor_since': '2026-11-30T08:00:00',
                 'restarts': 2, 'last_exit': {'code': -9, 'at': '2026-12-01T11:59:50', 'why': 'ended unexpectedly'},
                 'watchdog': True}
        text, running = self.said(running=True, state=state, directory='/data/exp')
        self.assertTrue(running)
        self.assertEqual(text.splitlines(), [
            '+ Service: installed (the unit)',
            '+ Server: running since 2026-12-01 12:00:00 (3 h)',
            '· Experiment directory: /data/exp',
            '· Port: 5001  (http://localhost:5001)',
            '· Last exit: 2026-12-01 11:59:50, ended unexpectedly (exit code -9)',
            '· Started again 2 time(s) since 2026-11-30 08:00:00'])

    def test_stopped_on_purpose_and_not_installed_are_said_plainly(self):
        state = {'running': False, 'since': '2026-12-01T12:00:00', 'supervisor_since': '2026-12-01T12:00:00',
                 'restarts': 0, 'last_exit': {'code': 0, 'at': '2026-12-01T14:00:00', 'why': 'stopped'}, 'watchdog': False}
        text, running = self.said(running=False, state=state, directory='/data/exp')
        self.assertFalse(running)
        self.assertIn('- Server: not running', text)
        self.assertIn('· Last exit: 2026-12-01 14:00:00, stopped\n', text)
        self.assertIn('the watchdog is switched off', text)
        text, _ = self.said(running=False, state={}, directory='', definition='', installed='not installed')
        self.assertEqual(text.splitlines()[0], '- Service: not installed')
        self.assertIn('Experiment directory: not known', text)
        self.assertIn('Last exit: not known', text)

    def test_a_state_left_by_a_supervisor_that_is_gone_does_not_claim_a_running_server(self):
        state = {'running': True, 'since': '2026-11-01T12:00:00', 'restarts': 0, 'last_exit': None}
        text, running = self.said(running=False, state=state, directory='/d')
        self.assertFalse(running)
        self.assertNotIn('since 2026-11-01', text)
        self.assertIn('Last exit: none since the service was started', text)

    def test_which_experiment_it_is_in(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        with mock.patch.dict(os.environ, {'WEBDAQ_HOME': home.name}):
            ask = lambda definition, running={}: deploy.experiment_directory(5001, definition, running=running)
            # What the running server says comes first.
            self.assertEqual(ask('main.py --dir /pinned', {'currentDirectory': '/now'}), '/now')
            self.assertEqual(ask('main.py --default-dir /installed'), '/installed')
            self.assertEqual(ask('main.py --default-dir "/with space/exp" --test'), '/with space/exp')
            # As the task's XML holds it.
            self.assertEqual(ask(r'<Arguments>main.py --default-dir C:\exp</Arguments>'), r'C:\exp')
            self.assertEqual(ask(r'<Arguments>main.py --dir &quot;C:\a &amp; b&quot;</Arguments>'.replace('&quot;', '"')),
                             r'C:\a & b')
            with open(os.path.join(home.name, 'experiments.json'), 'w', encoding='utf-8') as f:
                json.dump({'open': '/opened/from/the/page'}, f)
            self.assertEqual(ask('main.py --default-dir /installed'), '/opened/from/the/page')
            self.assertEqual(ask('main.py --dir /pinned'), '/pinned', 'a pinned service ignores the choice')

    @unittest.skipIf(os.name == 'nt', 'the systemd half')
    def test_status_without_a_unit_still_answers(self):
        out = io.StringIO()
        with mock.patch.object(deploy, '_linux_scope', return_value=(None, '')), \
                mock.patch.object(deploy, 'answers', return_value=False), \
                mock.patch.object(deploy, 'read_state', return_value={}), \
                mock.patch.object(deploy, 'experiment_directory', return_value=''), redirect_stdout(out):
            self.assertEqual(deploy._linux_do('status', 'WebDAQ', 60), 3)
        self.assertIn('Service: not installed', out.getvalue())
        self.assertIn('Server: not running', out.getvalue())

    def test_the_log_is_shown_from_its_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = os.path.join(tmp, 'server.log')
            with open(log, 'w', encoding='utf-8') as f:
                f.write(''.join(f'line {n}\n' for n in range(1, 501)))
            out = io.StringIO()
            self.assertEqual(deploy.tail(log, lines=3, out=out), 0)
            self.assertEqual(out.getvalue(), 'line 498\nline 499\nline 500\n')
            missing = io.StringIO()
            with redirect_stdout(missing):
                self.assertEqual(deploy.tail(os.path.join(tmp, 'none.log')), 1)
            self.assertIn('could not be read', missing.getvalue())


class HowItIsKeptRunning(unittest.TestCase):
    def test_the_kinds(self):
        self.assertEqual(supervision.SUPERVISED_ENV, deploy.SUPERVISED_ENV)
        with mock.patch('os.path.exists', return_value=False):
            for marker, kind in (('service', 'service'), ('container', 'container'), ('terminal', 'terminal'),
                                 ('background', 'background'), ('1', 'terminal'), ('', 'hand')):
                self.assertEqual(supervision.kind({deploy.SUPERVISED_ENV: marker}), kind)
                self.assertEqual(supervision.restarted_when_it_exits({deploy.SUPERVISED_ENV: marker}), bool(marker))
            self.assertEqual(supervision.kind({'INVOCATION_ID': 'x'}), 'service')
            self.assertTrue(supervision.restarted_when_it_exits({'INVOCATION_ID': 'x'}))
            self.assertFalse(supervision.restarted_when_it_exits({'container': 'docker'}))
        self.assertEqual([m for m in deploy.MARKERS if m != '1'],
                         [supervision.SERVICE, supervision.CONTAINER, supervision.TERMINAL, supervision.BACKGROUND])
        self.assertTrue(supervision.starts_with_the_computer({deploy.SUPERVISED_ENV: 'service'}))
        self.assertFalse(supervision.starts_with_the_computer({deploy.SUPERVISED_ENV: 'terminal'}))


class RestartFromTheSystemPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.admin = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.operator = {'Authorization': f"Bearer {generate_token(test_account('operator'))}"}
            cls.viewer = {'Authorization': f"Bearer {generate_token(test_account('viewer'))}"}
        cls.client = cls.app.test_client()

    def setUp(self):
        self.restarted = []
        self.going = mock.patch('app.routes.diagnostics._run_going', return_value=False)
        self.going_mock = self.going.start()
        self.addCleanup(self.going.stop)
        self.addCleanup(server_restart.configure, None)
        from app.routes.experiment import _run_lock
        self.lock = _run_lock

        def free():
            if self.lock.locked():
                self.lock.release()
        self.addCleanup(free)

    def supervised(self):
        server_restart.configure(lambda: self.restarted.append(True))

    def wait(self):
        for _ in range(40):
            if self.restarted:
                break
            time.sleep(0.05)
        return self.restarted

    def test_only_administrators_of_the_installation(self):
        self.supervised()
        for who in ({}, self.viewer, self.operator):
            self.assertIn(self.client.get('/diagnostics/restart', headers=who).status_code, (401, 403))
            self.assertIn(self.client.post('/diagnostics/restart', headers=who, json={}).status_code, (401, 403))
        time.sleep(0.7)
        self.assertEqual(self.restarted, [])
        self.assertFalse(self.lock.locked())

    def test_a_server_started_by_hand_says_why_not_and_how_to_install_the_service(self):
        with mock.patch.object(supervision, 'kind', return_value='hand'), \
                mock.patch.object(supervision, 'restarted_when_it_exits', return_value=False):
            state = self.client.get('/diagnostics/restart', headers=self.admin).get_json()
            answer = self.client.post('/diagnostics/restart', headers=self.admin, json={})
        self.assertEqual((state['possible'], state['kind'], state['run_going']), (False, 'hand', False))
        self.assertIn('started by hand', state['message'])
        self.assertIn('service install', state['command'])
        self.assertIn(os.getcwd(), state['command'])
        self.assertEqual((answer.status_code, answer.get_json()['code']), (409, 'not_supervised'))
        self.assertFalse(self.lock.locked())

    def test_a_supervised_server_stops_itself_and_holds_the_runs_back_meanwhile(self):
        self.supervised()
        self.assertEqual(self.client.get('/diagnostics/restart', headers=self.admin).get_json()['possible'], True)
        answer = self.client.post('/diagnostics/restart', headers=self.admin, json={})
        self.assertEqual((answer.status_code, answer.get_json()), (202, {'restarting': True, 'during_run': False}))
        self.assertTrue(self.lock.locked(), 'no run may be started in a server that is about to stop')
        self.assertEqual(self.wait(), [True])
        # While one restart is on its way a second is not begun.
        again = self.client.post('/diagnostics/restart', headers=self.admin, json={})
        self.assertEqual((again.status_code, again.get_json()['code']), (409, 'busy'))

    def test_during_a_run_only_when_that_was_confirmed(self):
        self.supervised()
        self.going_mock.return_value = True
        self.assertTrue(self.client.get('/diagnostics/restart', headers=self.admin).get_json()['run_going'])
        for body in ({}, {'confirm_run': 'yes'}, {'confirm_run': 1}):
            refused = self.client.post('/diagnostics/restart', headers=self.admin, json=body)
            self.assertEqual(refused.status_code, 409, body)
            self.assertEqual(refused.get_json()['code'], 'run_going')
            self.assertIn('closes it first', refused.get_json()['message'])
        time.sleep(0.7)
        self.assertEqual(self.restarted, [])
        self.assertFalse(self.lock.locked())
        confirmed = self.client.post('/diagnostics/restart', headers=self.admin, json={'confirm_run': True})
        self.assertEqual((confirmed.status_code, confirmed.get_json()['during_run']), (202, True))
        self.assertEqual(self.wait(), [True])

    def test_a_restart_that_could_not_begin_lets_the_runs_go_again(self):
        def broken():
            self.restarted.append('tried')
            raise RuntimeError('no')
        server_restart.configure(broken)
        self.assertEqual(self.client.post('/diagnostics/restart', headers=self.admin, json={}).status_code, 202)
        self.assertEqual(self.wait(), ['tried'])
        for _ in range(40):
            if not self.lock.locked():
                break
            time.sleep(0.05)
        self.assertFalse(self.lock.locked())

    def test_it_is_in_the_audit_trail_and_closed_to_tokens(self):
        from app.services import audit
        from app.utils import jwt_utils
        self.assertTrue(audit.covered('diagnostics.restart_server'))
        self.assertTrue(audit.should_record('diagnostics.restart_server', 'POST'))
        self.assertNotIn('diagnostics.restart_server', jwt_utils.PUBLIC_ENDPOINTS)


class WhatThePagesSayWhenTheServerIsAway(unittest.TestCase):
    """The commands shown while the server cannot be asked are shipped with
    the pages; they are the ones utils/platform_hints.py gives."""

    def test_the_commands_shipped_with_the_pages_are_the_servers(self):
        from app.utils import platform_hints as hints
        path = os.path.join(REPO, 'frontend', 'src', 'lib', 'service-commands.ts')
        if not os.path.isfile(path):
            self.skipTest('no frontend sources here')
        with open(path, encoding='utf-8') as f:
            shipped = f.read()
        for system in (hints.LINUX, hints.WINDOWS):
            for action in ('status', 'start', 'logs'):
                self.assertIn(f"command: '{hints.service_command(action, system)}'", shipped)
            self.assertIn(f"command: '{hints.service_install_command(system=system)}'", shipped)
            self.assertIn(f"where: '{hints.service_shell(system)}'", shipped)

    def test_the_same_words_on_both_systems(self):
        from app.utils import platform_hints as hints
        for action in hints.SERVICE_ACTIONS:
            self.assertEqual(hints.service_command(action, hints.LINUX), f'python scripts/standalone.py service {action}')
            self.assertEqual(hints.service_command(action, hints.WINDOWS), f'webdaq service {action}')
        with self.assertRaises(ValueError):
            hints.service_command('explode')
        # Every one of them is an action the command line takes.
        sys.path.insert(0, os.path.join(REPO, 'scripts'))
        import standalone
        with mock.patch.object(standalone.deploy, 'service', return_value=0) as called:
            for action in hints.SERVICE_ACTIONS:
                self.assertEqual(standalone.main(['service', action]), 0)
        self.assertEqual([c.args[0] for c in called.call_args_list], list(hints.SERVICE_ACTIONS))


class NothingOfTheLauncherIsLeft(unittest.TestCase):
    def test_main_no_longer_follows_a_launcher(self):
        with open(os.path.join(REPO, 'server', 'main.py'), encoding='utf-8') as f:
            source = f.read()
        for gone in ('LAUNCHER_PID', '_launcher_watchdog', "'launcher'"):
            self.assertNotIn(gone, source)

    def test_the_pages_have_no_route_that_starts_processes(self):
        frontend = os.path.join(REPO, 'frontend', 'src')
        if not os.path.isdir(frontend):
            self.skipTest('no frontend sources here')
        self.assertFalse(os.path.exists(os.path.join(frontend, 'app', 'api', 'server-control')))
        self.assertFalse(os.path.exists(os.path.join(frontend, 'lib', 'launcher-auth.ts')))
        with open(os.path.join(frontend, 'components', 'server-status.tsx'), encoding='utf-8') as f:
            status = f.read()
        for gone in ("action: 'start'", "action: 'stop'", 'working-directories', 'Stop server'):
            self.assertNotIn(gone, status)

    def test_the_health_route_the_supervisor_asks_exists(self):
        app = create_app()
        rules = {rule.rule for rule in app.url_map.iter_rules()}
        self.assertIn(deploy.HEALTH_PATH, rules)


if __name__ == '__main__':
    unittest.main()
