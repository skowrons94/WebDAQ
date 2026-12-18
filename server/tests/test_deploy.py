"""
Stopping, the service and the pages of a release (scripts/webdaq_deploy.py,
behind scripts/standalone.py).

What is handed to the system is built as data and checked here on any system:

* the Task Scheduler task of Windows — its XML and the schtasks command lines;
* the systemd unit of Linux and the systemctl command lines;
* the stop command when nothing runs, or something that is not ours does;
* the pages of a release are unpacked only when their checksum is right, and
  never outside the pages directory.

Running them for real is the CI's part (.github/workflows/tests.yml, the
install jobs) and, for the stop, server/tests/smoke_standalone.py.
"""

import hashlib
import http.server
import io
import os
import socket
import stat
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stdout
from unittest import mock
from xml.etree import ElementTree

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_control_token import deploy_module

deploy = deploy_module()
NS = {'t': 'http://schemas.microsoft.com/windows/2004/02/mit/task'}
PYTHON = r'C:\WebDAQ\.venv\Scripts\python.exe'


def quiet(function, *args, **kwargs):
    out = io.StringIO()
    with redirect_stdout(out):
        result = function(*args, **kwargs)
    return result, out.getvalue()


class WhatTheServiceRuns(unittest.TestCase):
    def test_it_is_what_serve_runs(self):
        main = os.path.join(deploy.SERVER, 'main.py')
        self.assertEqual(deploy.server_arguments('/data/exp'), ['-X', 'utf8', main, '--default-dir', '/data/exp'])
        self.assertEqual(deploy.server_arguments('/data/exp', test=True, port=8080),
                         ['-X', 'utf8', main, '--default-dir', '/data/exp', '--test', '--port', '8080'])

    def test_the_port_is_read_back_from_what_was_installed(self):
        self.assertEqual(deploy.installed_port('ExecStart=/x/python -X utf8 /x/main.py --default-dir /d --port 8080'), 8080)
        self.assertEqual(deploy.installed_port('<Arguments>-X utf8 main.py --default-dir "C:\\a b" --test --port 5099</Arguments>'), 5099)
        self.assertEqual(deploy.installed_port('ExecStart=/x/python /x/main.py --default-dir /d'), 5001)
        self.assertEqual(deploy.installed_port(''), 5001)


class WindowsTaskTests(unittest.TestCase):
    def task(self, **kwargs):
        arguments = deploy.server_arguments(r'C:\experiments\run 1 & 2', test=True, port=5099)
        text = deploy.task_xml(PYTHON, arguments, **kwargs)
        self.assertTrue(text.startswith('<?xml version="1.0" encoding="UTF-16"?>'))
        # Parsed as the Task Scheduler will: well-formed, whatever the paths hold.
        return ElementTree.fromstring(text.split('?>', 1)[1]), arguments

    def find(self, root, path):
        return root.find(path, NS)

    def test_it_starts_with_the_computer_as_system_with_nobody_logged_in(self):
        root, _ = self.task()
        self.assertIsNotNone(self.find(root, 't:Triggers/t:BootTrigger'))
        self.assertEqual(self.find(root, 't:Triggers/t:BootTrigger/t:Enabled').text, 'true')
        principal = self.find(root, 't:Principals/t:Principal')
        self.assertEqual(self.find(principal, 't:UserId').text, 'S-1-5-18')
        self.assertIsNone(self.find(principal, 't:LogonType'))

    def test_it_runs_the_server_in_utf8_mode_in_the_working_directory(self):
        root, arguments = self.task()
        action = self.find(root, 't:Actions/t:Exec')
        self.assertEqual(self.find(action, 't:Command').text, PYTHON)
        main = os.path.join(deploy.SERVER, 'main.py')
        self.assertEqual(self.find(action, 't:Arguments').text,
                         f'-X utf8 {main} --default-dir "C:\\experiments\\run 1 & 2" --test --port 5099')
        self.assertEqual(self.find(action, 't:WorkingDirectory').text, deploy.REPO)

    def test_it_is_restarted_after_a_failure_and_never_ended_for_running_long(self):
        root, _ = self.task()
        settings = self.find(root, 't:Settings')
        self.assertEqual(self.find(settings, 't:RestartOnFailure/t:Interval').text, 'PT1M')
        self.assertEqual(self.find(settings, 't:RestartOnFailure/t:Count').text, '999')
        # The default would end the task after 72 hours of a campaign.
        self.assertEqual(self.find(settings, 't:ExecutionTimeLimit').text, 'PT0S')
        self.assertEqual(self.find(settings, 't:MultipleInstancesPolicy').text, 'IgnoreNew')
        self.assertEqual(self.find(settings, 't:DisallowStartIfOnBatteries').text, 'false')
        self.assertEqual(self.find(settings, 't:StopIfGoingOnBatteries').text, 'false')
        self.assertEqual(self.find(settings, 't:Priority').text, '4')

    def test_another_account_is_named_and_its_password_asked_by_windows(self):
        root, _ = self.task(user='LAB\\daq <x>')
        principal = self.find(root, 't:Principals/t:Principal')
        self.assertEqual(self.find(principal, 't:UserId').text, 'LAB\\daq <x>')
        self.assertEqual(self.find(principal, 't:LogonType').text, 'Password')
        command = deploy.schtasks('create', 'WebDAQ', r'C:\Temp\task.xml', user='LAB\\daq')
        self.assertEqual(command, ['schtasks', '/Create', '/TN', 'WebDAQ', '/XML', r'C:\Temp\task.xml', '/F',
                                   '/RU', 'LAB\\daq'])
        self.assertNotIn('/RP', command)             # never a password on a command line

    def test_the_schtasks_command_lines(self):
        self.assertEqual(deploy.schtasks('create', 'WebDAQ', r'C:\Temp\task.xml'),
                         ['schtasks', '/Create', '/TN', 'WebDAQ', '/XML', r'C:\Temp\task.xml', '/F'])
        self.assertEqual(deploy.schtasks('run'), ['schtasks', '/Run', '/TN', 'WebDAQ'])
        self.assertEqual(deploy.schtasks('end'), ['schtasks', '/End', '/TN', 'WebDAQ'])
        self.assertEqual(deploy.schtasks('delete'), ['schtasks', '/Delete', '/TN', 'WebDAQ', '/F'])
        self.assertEqual(deploy.schtasks('query', 'Second'), ['schtasks', '/Query', '/TN', 'Second', '/XML'])
        with self.assertRaises(ValueError):
            deploy.schtasks('format')

    def test_stopping_the_task_asks_for_a_clean_stop_before_ending_it(self):
        calls = []
        definition = deploy.task_xml(PYTHON, deploy.server_arguments(r'C:\exp', port=5099))
        with mock.patch.object(deploy, '_task_definition', return_value=definition), \
                mock.patch.object(deploy, 'clean_stop',
                                  side_effect=lambda port, timeout: calls.append(('clean stop', port)) or ('stopped', 'ok')), \
                mock.patch.object(deploy, '_run',
                                  side_effect=lambda command, **k: calls.append(tuple(command)) or (True, '')):
            code, _ = quiet(deploy._windows_stop, 'WebDAQ', 60)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [('clean stop', 5099), ('schtasks', '/End', '/TN', 'WebDAQ')])

    def test_a_task_that_had_to_be_ended_is_not_reported_as_a_clean_stop(self):
        definition = deploy.task_xml(PYTHON, deploy.server_arguments(r'C:\exp'))
        with mock.patch.object(deploy, '_task_definition', return_value=definition), \
                mock.patch.object(deploy, 'clean_stop', return_value=('timeout', 'still there')), \
                mock.patch.object(deploy, '_run', return_value=(True, '')), \
                mock.patch.object(deploy, 'port_open', return_value=False):
            code, said = quiet(deploy._windows_stop, 'WebDAQ', 60)
        self.assertEqual(code, 1)
        self.assertIn('without a clean stop', said)


@unittest.skipIf(os.name == 'nt', 'systemd units are written on Linux: the paths in them are this system\'s')
class SystemdUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(deploy.REPO, 'scripts', 'webdaq.service'), encoding='utf-8') as f:
            cls.template = f.read()

    def unit(self, directory='/data/exp', **kwargs):
        return deploy.unit_text(self.template, '/opt/WebDAQ/.venv/bin/python',
                                deploy.server_arguments(directory, port=8080), **kwargs)

    def test_a_system_unit_runs_as_the_named_account_and_starts_with_the_computer(self):
        text = self.unit(user='daq')
        main = os.path.join(deploy.SERVER, 'main.py')
        self.assertIn(f'\nExecStart=/opt/WebDAQ/.venv/bin/python -X utf8 {main} --default-dir /data/exp --port 8080\n', text)
        self.assertIn('\nUser=daq\n', text)
        self.assertIn('\nWantedBy=multi-user.target\n', text)
        self.assertEqual(text.count('ExecStart='), 1)

    def test_it_keeps_the_clean_stop_and_the_restart_of_the_template(self):
        text = self.unit(user='daq')
        for line in ('KillSignal=SIGTERM', 'KillMode=mixed', 'TimeoutStopSec=150', 'Restart=on-failure', 'RestartSec=5',
                     '[Unit]', '[Service]', '[Install]'):
            self.assertIn(f'\n{line}\n', text)
        self.assertNotIn('sudo cp', text)            # the instructions for adapting it by hand are gone

    def test_a_users_own_unit_names_no_account_and_starts_with_the_session(self):
        text = self.unit()
        self.assertNotIn('\nUser=', text)
        self.assertIn('\nWantedBy=default.target\n', text)

    def test_paths_with_spaces_and_systemds_own_characters_are_quoted(self):
        text = self.unit(directory='/data/my exp/50% $HOME "x"', user='daq')
        self.assertIn('--default-dir "/data/my exp/50%% $$HOME \\"x\\"" --port 8080\n', text)

    def test_what_the_installing_shell_had_set_is_kept_for_the_service(self):
        text = self.unit(user='daq', environment={'WEBDAQ_HOME': '/var/lib/web daq', 'WEBDAQ_BEHIND_PROXY': '1'})
        service = text.split('[Service]')[1].split('[Install]')[0]
        self.assertIn('\nEnvironment=WEBDAQ_BEHIND_PROXY=1\n', service)
        self.assertIn('\nEnvironment="WEBDAQ_HOME=/var/lib/web daq"\n', service)

    def test_where_it_is_installed(self):
        self.assertEqual(deploy.unit_path(True), '/etc/systemd/system/webdaq.service')
        with mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': '/home/ana/.config'}):
            self.assertEqual(deploy.unit_path(False), '/home/ana/.config/systemd/user/webdaq.service')
            self.assertEqual(deploy.unit_path(False, 'Second'), '/home/ana/.config/systemd/user/second.service')

    def test_the_systemctl_command_lines(self):
        self.assertEqual(deploy.systemctl('install', True),
                         [['systemctl', 'daemon-reload'], ['systemctl', 'enable', 'webdaq.service']])
        self.assertEqual(deploy.systemctl('install', False),
                         [['systemctl', '--user', 'daemon-reload'], ['systemctl', '--user', 'enable', 'webdaq.service']])
        self.assertEqual(deploy.systemctl('start', True), [['systemctl', 'start', 'webdaq.service']])
        self.assertEqual(deploy.systemctl('stop', False), [['systemctl', '--user', 'stop', 'webdaq.service']])
        self.assertEqual(deploy.systemctl('status', True), [['systemctl', 'status', '--no-pager', 'webdaq.service']])
        self.assertEqual(deploy.systemctl('remove', True), [['systemctl', 'disable', '--now', 'webdaq.service']])

    @unittest.skipIf(os.name == 'nt', 'systemd is Linux')
    def test_where_it_cannot_be_installed_it_says_exactly_what_to_run(self):
        with mock.patch.object(deploy, '_is_root', return_value=False), \
                mock.patch.object(deploy.shutil, 'which', return_value=None), \
                mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': '/home/ana/.config', 'USER': 'ana'}):
            code, said = quiet(deploy.service, 'install', '/opt/WebDAQ/.venv/bin/python', directory='/data/exp')
        self.assertEqual(code, 1)
        self.assertIn('/home/ana/.config/systemd/user/webdaq.service', said)
        # The supervisor, which runs the server in UTF-8 mode.
        self.assertRegex(said, r'ExecStart=/opt/WebDAQ/\.venv/bin/python \S*webdaq_deploy\.py supervise --as service -X utf8 ')
        self.assertIn('systemctl --user daemon-reload', said)
        self.assertIn('systemctl --user enable webdaq.service', said)

    @unittest.skipIf(os.name == 'nt', 'systemd is Linux')
    def test_only_root_installs_it_for_another_account(self):
        with mock.patch.object(deploy, '_is_root', return_value=False), \
                mock.patch.dict(os.environ, {'USER': 'ana'}):
            code, said = quiet(deploy.service, 'install', '/x/python', directory='/data/exp', user='daq')
        self.assertEqual(code, 1)
        self.assertIn('sudo', said)

    def test_on_macos_it_says_it_is_not_supported(self):
        with mock.patch.object(deploy.sys, 'platform', 'darwin'):
            for action in ('install', 'start', 'stop', 'status', 'remove'):
                code, said = quiet(deploy.service, action, '/x/python', directory='/data/exp')
                self.assertEqual(code, 2)
                self.assertIn('not supported on macOS', said)

    def test_a_name_that_is_not_one_is_refused(self):
        for name in ('', 'a b', '../x', 'x' * 41, 'a;b'):
            self.assertEqual(quiet(deploy.service, 'status', '/x/python', name=name)[0], 2, name)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class StopCommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self._tmp.name,
                                                 'http_proxy': 'http://127.0.0.1:9', 'HTTP_PROXY': 'http://127.0.0.1:9'})
        self._env.start()
        os.environ.pop('no_proxy', None)
        os.environ.pop('NO_PROXY', None)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def serve(self, status):
        """Something on a port that answers a POST with this status and notes what it was sent."""
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, self.headers.get(deploy.CONTROL_HEADER),
                             self.rfile.read(int(self.headers.get('Content-Length') or 0))))
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"success": false, "error": "Log in first."}')

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, seen

    def test_nothing_running_is_said_and_is_not_a_success(self):
        port = free_port()
        code, said = quiet(deploy.stop, port, 2)
        self.assertEqual(code, 1)
        self.assertIn(f'No WebDAQ server is running on port {port}', said)

    def test_a_token_left_by_a_crash_does_not_make_it_think_a_server_runs(self):
        port = free_port()
        with open(deploy.token_path(port), 'w') as f:
            f.write('a' * 64 + '\n')
        self.assertEqual(quiet(deploy.stop, port, 2)[0], 1)

    def test_something_on_the_port_without_a_token_is_left_alone(self):
        server, seen = self.serve(200)
        code, said = quiet(deploy.stop, server.server_port, 2)
        self.assertEqual(code, 2)
        self.assertEqual(seen, [])                   # nothing was sent to a program that may not be ours
        self.assertIn('no control token', said)

    def test_the_token_goes_to_this_computer_only_never_through_a_proxy(self):
        server, seen = self.serve(401)
        with open(deploy.token_path(server.server_port), 'w') as f:
            f.write('a' * 64 + '\n')
        code, said = quiet(deploy.stop, server.server_port, 2)
        # http_proxy is set to a dead address above: it arrived, so it went direct.
        self.assertEqual(seen, [('/api/server-control', 'a' * 64, b'{"action": "stop"}')])
        self.assertEqual(code, 2)
        self.assertIn('did not accept the control token', said)

    def test_a_server_that_accepts_and_stays_is_reported(self):
        server, _ = self.serve(200)
        with open(deploy.token_path(server.server_port), 'w') as f:
            f.write('a' * 64 + '\n')
        code, said = quiet(deploy.stop, server.server_port, 1)
        self.assertEqual(code, 3)
        self.assertIn('still there', said)

    @unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                     'permissions of a file do not stop root, and mean something else on Windows')
    def test_a_token_of_another_account_says_who_can_read_it(self):
        server, seen = self.serve(200)
        path = deploy.token_path(server.server_port)
        with open(path, 'w') as f:
            f.write('a' * 64 + '\n')
        os.chmod(path, 0)
        code, said = quiet(deploy.stop, server.server_port, 2)
        self.assertEqual((code, seen), (2, []))
        self.assertIn('cannot be read by this account', said)


class PagesOfAReleaseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.out = os.path.join(self.tmp, 'frontend', 'out')
        self.archive = os.path.join(self.tmp, 'webdaq-pages-v6.1.zip')
        self.make({'index.html': '<html>new</html>', 'VERSION': 'v6.1\n', '_next/static/a.js': 'x'})

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, files, path=None):
        with zipfile.ZipFile(path or self.archive, 'w') as z:
            for name, content in files.items():
                z.writestr(name, content)

    def checksum(self):
        with open(self.archive, 'rb') as f:
            return hashlib.sha256(f.read()).hexdigest()

    def sums(self, text):
        path = os.path.join(self.tmp, 'SHA256SUMS')
        with open(path, 'w') as f:
            f.write(text)
        return path

    def old_pages(self):
        os.makedirs(self.out)
        with open(os.path.join(self.out, 'index.html'), 'w') as f:
            f.write('<html>old</html>')
        with open(os.path.join(self.out, 'gone-in-the-new-version.js'), 'w') as f:
            f.write('old')

    def index(self):
        with open(os.path.join(self.out, 'index.html')) as f:
            return f.read()

    def test_with_the_right_checksum_the_pages_replace_the_old_ones(self):
        self.old_pages()
        self.assertEqual(deploy.unpack_pages(self.archive, self.out, sha256=self.checksum().upper()), self.checksum())
        self.assertEqual(self.index(), '<html>new</html>')
        self.assertTrue(os.path.isfile(os.path.join(self.out, '_next', 'static', 'a.js')))
        self.assertFalse(os.path.exists(os.path.join(self.out, 'gone-in-the-new-version.js')))
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.out))), ['out'])   # nothing left beside them

    def test_a_wrong_checksum_unpacks_nothing_and_keeps_the_pages_that_were_there(self):
        self.old_pages()
        with self.assertRaises(deploy.PagesError) as refused:
            deploy.unpack_pages(self.archive, self.out, sha256='0' * 64)
        self.assertIn('does not match', str(refused.exception))
        self.assertIn(self.checksum(), str(refused.exception))
        self.assertEqual(self.index(), '<html>old</html>')

    def test_the_checksum_is_found_in_the_sums_file_of_the_release_by_name(self):
        sums = self.sums(f"{'1' * 64}  other-file.zip\n{self.checksum()}  webdaq-pages-v6.1.zip\n")
        deploy.unpack_pages(self.archive, self.out, sums_file=sums)
        self.assertEqual(self.index(), '<html>new</html>')
        # As `sha256sum -b` writes it.
        deploy.unpack_pages(self.archive, self.out, sums_file=self.sums(f'{self.checksum()} *webdaq-pages-v6.1.zip\n'))

    def test_a_sums_file_that_does_not_name_the_archive_or_disagrees_is_a_refusal(self):
        for text in ('', f"{self.checksum()}  webdaq-pages-v6.0.zip\n", f"{'2' * 64}  webdaq-pages-v6.1.zip\n",
                     'not a sums file\n'):
            with self.assertRaises(deploy.PagesError):
                deploy.unpack_pages(self.archive, self.out, sums_file=self.sums(text))
        with self.assertRaises(deploy.PagesError):
            deploy.unpack_pages(self.archive, self.out, sums_file=os.path.join(self.tmp, 'missing'))
        self.assertFalse(os.path.exists(self.out))

    def test_a_checksum_that_is_not_one_is_said(self):
        for bad in ('abc', 'z' * 64, '0' * 63):
            with self.assertRaises(deploy.PagesError):
                deploy.unpack_pages(self.archive, self.out, sha256=bad)

    def test_an_entry_that_would_land_outside_the_pages_refuses_the_whole_archive(self):
        for name in ('../escaped.txt', 'a/../../escaped.txt', '/etc/escaped.txt', '..\\escaped.txt',
                     'C:/escaped.txt', 'a\\..\\..\\escaped.txt'):
            self.make({'index.html': '<html>new</html>', name: 'out of place'})
            with self.assertRaises(deploy.PagesError, msg=name) as refused:
                deploy.unpack_pages(self.archive, self.out, sha256=self.checksum())
            self.assertIn('outside the pages directory', str(refused.exception))
            self.assertFalse(os.path.exists(self.out), name)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, 'escaped.txt')), name)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, 'frontend', 'escaped.txt')), name)
            self.assertEqual(os.listdir(os.path.join(self.tmp, 'frontend')), [], name)

    def test_a_link_in_the_archive_refuses_it(self):
        with zipfile.ZipFile(self.archive, 'w') as z:
            z.writestr('index.html', '<html>new</html>')
            link = zipfile.ZipInfo('passwd')
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(link, '/etc/passwd')
        with self.assertRaises(deploy.PagesError) as refused:
            deploy.unpack_pages(self.archive, self.out)
        self.assertIn('link', str(refused.exception))

    def test_what_is_not_the_pages_of_a_release_is_refused(self):
        self.make({'README.txt': 'no index here'})
        with self.assertRaises(deploy.PagesError):
            deploy.unpack_pages(self.archive, self.out)
        with open(self.archive, 'w') as f:
            f.write('not a zip archive')
        with self.assertRaises(deploy.PagesError):
            deploy.unpack_pages(self.archive, self.out)
        with self.assertRaises(deploy.PagesError):
            deploy.unpack_pages(os.path.join(self.tmp, 'missing.zip'), self.out)

    def test_an_archive_far_larger_than_any_pages_is_refused(self):
        with mock.patch.object(deploy, 'MAX_UNPACKED_BYTES', 10):
            with self.assertRaises(deploy.PagesError):
                deploy.unpack_pages(self.archive, self.out)
        self.assertFalse(os.path.exists(self.out))

    def test_without_a_checksum_it_unpacks_and_returns_the_one_to_compare(self):
        self.assertEqual(deploy.unpack_pages(self.archive, self.out), self.checksum())


if __name__ == '__main__':
    unittest.main()


class SupervisorTests(unittest.TestCase):
    """What the Windows task runs: the server, started again when it ends badly."""

    def run_children(self, codes):
        """Supervise a "server" that ends with these exit codes, one per start."""
        with tempfile.TemporaryDirectory() as tmp:
            counter = os.path.join(tmp, 'starts')
            child = ("import sys\n"
                     f"p = {counter!r}\n"
                     "try:\n    n = int(open(p).read())\nexcept OSError:\n    n = 0\n"
                     "open(p, 'w').write(str(n + 1))\n"
                     f"sys.exit({list(codes)!r}[n])\n")
            waits = []
            result = deploy.supervise(sys.executable, ['-c', child], sleep=waits.append)
            with open(counter) as f:
                return result, int(f.read()), waits

    def test_the_server_finds_its_environments_programs_first(self):
        # A service started at boot has no activated environment: ROOT's
        # interpreter then found no compiler on PATH and crashed the server.
        seen = {}

        def popen(command, env):
            seen['path'] = env['PATH']
            return mock.Mock(pid=1)

        with mock.patch.dict(os.environ, {'PATH': '/usr/bin'}), \
                mock.patch.object(deploy, '_watch', return_value=(0, False, False)):
            deploy.supervise('/opt/envs/daq/bin/python', ['main.py'], popen=popen)
        self.assertEqual(seen['path'].split(os.pathsep), [os.path.abspath('/opt/envs/daq/bin'), '/usr/bin'])

    def test_a_server_that_was_stopped_on_purpose_stays_stopped(self):
        self.assertEqual(self.run_children([0]), (0, 1, []))

    def test_a_server_that_was_killed_or_crashed_is_started_again(self):
        result, starts, waits = self.run_children([1, 137, 0])
        self.assertEqual((result, starts), (0, 3))
        self.assertEqual(len(waits), 2)

    def test_one_that_keeps_failing_at_once_is_given_longer_each_time_up_to_a_limit(self):
        _, starts, waits = self.run_children([1] * 7 + [0])
        self.assertEqual(starts, 8)
        self.assertEqual(waits, [5.0, 10.0, 20.0, 40.0, 60.0, 60.0, 60.0])
