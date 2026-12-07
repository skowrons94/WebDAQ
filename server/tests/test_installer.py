"""
What the installers do (scripts/webdaq_installed.py, scripts/build_release.py,
packaging/), as far as it can be done without being an administrator:

* what is handed to Windows — the firewall rule, the access rights of the
  data folder, the files the Start menu opens — is built as data and read here;
* `configure` with no service: the data folders, webdaq.json, the link to the
  version, the command; an upgrade keeps the experiment that was open and the
  version before; `remove` leaves the data;
* the release builder copies the source without anything of a laboratory in
  it, and what it packs is what an installation accepts;
* the Linux scripts run for real into a folder of the test (not on Windows):
  install, upgrade keeping the choices, uninstall keeping the data, and the
  download script against a server on 127.0.0.1, with a right and a wrong
  checksum;
* the Inno Setup script is read for the promises the documentation makes.

Installing for real — the service, the firewall, the Start menu, the silent
installer — is the CI's part (.github/workflows/tests.yml, the package jobs).
"""

import functools
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import fake_release as fake

import update_engine as engine           # noqa: E402

sys.path.insert(0, os.path.join(fake.REPO, 'scripts'))
import build_release                     # noqa: E402
import webdaq_installed as installed     # noqa: E402

POSIX = os.name != 'nt'
PACKAGING = os.path.join(fake.REPO, 'packaging')


def quiet(function, *args, **kwargs):
    with redirect_stdout(io.StringIO()) as out:
        result = function(*args, **kwargs)
    return result, out.getvalue()


class InATemporaryFolder(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='webdaq-installer-test.'))
        self._env = mock.patch.dict(os.environ, {})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)


class HandedToWindowsTests(unittest.TestCase):
    def test_the_firewall_is_opened_only_when_asked_and_never_twice(self):
        closed = installed.firewall_commands(5001, lan=False)
        self.assertEqual(closed, [['netsh', 'advfirewall', 'firewall', 'delete', 'rule', 'name=WebDAQ']])
        opened = installed.firewall_commands(8080, lan=True)
        self.assertEqual(opened[0], closed[0])                       # the old rule goes first
        add = opened[1]
        self.assertEqual(add[:5], ['netsh', 'advfirewall', 'firewall', 'add', 'rule'])
        for part in ('name=WebDAQ', 'dir=in', 'action=allow', 'protocol=TCP', 'localport=8080',
                     'profile=domain,private'):
            self.assertIn(part, add)
        self.assertNotIn('public', ' '.join(add))

    def test_the_accounts_are_for_the_system_and_administrators_only(self):
        command = installed.home_access_command(r'C:\ProgramData\WebDAQ\home')
        self.assertEqual(command[:3], ['icacls', r'C:\ProgramData\WebDAQ\home', '/inheritance:r'])
        self.assertEqual(command[3:], ['/grant:r', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F'])

    def test_the_files_next_to_the_versions(self):
        files = installed.stub_files(r'C:\Program Files\WebDAQ', 8080, windows=True)
        names = sorted(os.path.basename(p.replace('\\', '/')) for p in files)
        self.assertEqual(names, ['Open WebDAQ.url', 'Start WebDAQ service.cmd', 'Stop WebDAQ service.cmd',
                                 'WebDAQ documentation.url', 'webdaq.cmd'])
        by_name = {os.path.basename(p.replace('\\', '/')): text for p, text in files.items()}
        # The command runs the version in use with its own Python, wherever it is installed.
        self.assertIn(r'"%~dp0current\python\python.exe" -X utf8 "%~dp0current\scripts\standalone.py" %*',
                      by_name['webdaq.cmd'])
        self.assertIn('URL=http://localhost:8080\r\n', by_name['Open WebDAQ.url'])
        self.assertIn('URL=http://localhost:8080/help', by_name['WebDAQ documentation.url'])
        for action in ('start', 'stop'):
            text = by_name[f'{action.capitalize()} WebDAQ service.cmd']
            self.assertIn('-Verb RunAs', text)                       # it asks for administrator rights itself
            self.assertIn(f'call "%~dp0webdaq.cmd" service {action}', text)
        for text in by_name.values():
            text.encode('ascii')
            self.assertNotIn('\n', text.replace('\r\n', ''))         # Windows line ends throughout

    def test_the_linux_command_finds_the_installation_through_its_link(self):
        (path, text), = installed.stub_files('/opt/webdaq', 5001, windows=False).items()
        self.assertEqual(path.replace(os.sep, '/'), '/opt/webdaq/bin/webdaq')    # written on Linux; the test also runs on Windows
        self.assertTrue(text.startswith('#!/bin/sh\n'))
        self.assertIn('exec "$root/current/python/bin/python3" -X utf8 "$root/current/scripts/standalone.py" "$@"', text)


class ConfigureTests(InATemporaryFolder):
    def version(self, name):
        return fake.make_tree(self.path('root', 'versions', name), name)

    def configure(self, version, **options):
        options.setdefault('service', False)
        return quiet(installed.configure, self.path('root'), version, 'linux-package' if POSIX else 'windows-installer',
                     self.path('data', 'home'), self.path('data', 'experiments'), **options)

    def test_a_first_installation(self):
        self.version('v6.0.0')
        with mock.patch.object(installed, '_run', return_value=True) as ran:
            code, said = self.configure('v6.0.0', port=8080)
        self.assertEqual(code, 0, said)
        root = self.path('root')
        self.assertEqual(engine.current_name(root), 'v6.0.0')
        self.assertEqual(engine.managed_root(os.path.join(root, 'current')), root)
        settings = engine.layout_settings(root)
        self.assertEqual((settings['home'], settings['experiments'], settings['port'], settings['host']),
                         (self.path('data', 'home'), self.path('data', 'experiments'), 8080, '127.0.0.1'))
        for path in installed.stub_files(root, 8080):
            self.assertTrue(os.path.isfile(path), path)
        # The data is outside the program folder, and nothing of it inside.
        self.assertTrue(os.path.isdir(self.path('data', 'experiments', installed.FIRST_EXPERIMENT)))
        self.assertFalse(os.path.commonpath([root, self.path('data', 'home')]) == root)
        self.assertEqual(sorted(os.listdir(root)), sorted(
            ['current', 'versions', 'webdaq.json'] + [os.path.relpath(p, root).split(os.sep)[0]
                                                      for p in installed.stub_files(root, 8080)]))
        with open(self.path('data', 'home', installed.RESULT_FILE), encoding='utf-8') as f:
            result = json.load(f)
        self.assertEqual((result['address'], result['version'], result['upgrade']),
                         ('http://localhost:8080', 'v6.0.0', False))
        self.assertIn('http://localhost:8080', said)
        self.assertIn('this computer only', said)
        if POSIX:
            ran.assert_not_called()                                  # no firewall, no icacls on Linux

    def test_reachable_from_other_computers_is_a_choice(self):
        self.version('v6.0.0')
        with mock.patch.object(installed, '_run', return_value=True):
            _, said = self.configure('v6.0.0', lan=True)
        self.assertEqual(engine.layout_settings(self.path('root'))['host'], '0.0.0.0')
        self.assertNotIn('this computer only', said)

    def test_an_upgrade_keeps_the_data_the_open_experiment_and_the_version_before(self):
        self.version('v6.0.0')
        with mock.patch.object(installed, '_run', return_value=True):
            self.configure('v6.0.0')
            home = self.path('data', 'home')
            mine = self.path('elsewhere', 'c12')
            os.makedirs(mine)
            with open(os.path.join(home, 'experiments.json'), 'wb') as f:
                f.write(json.dumps({'open': mine}).encode())
            with open(os.path.join(home, 'accounts.db'), 'wb') as f:
                f.write(b'the accounts')
            self.version('v6.1.0')
            self.assertEqual(installed._open_experiment(home, 'fallback'), mine)
            code, said = self.configure('v6.1.0')
        self.assertEqual(code, 0, said)
        root = self.path('root')
        self.assertEqual(engine.current_name(root), 'v6.1.0')
        self.assertEqual(engine.describe(root)['previous'], 'v6.0.0')
        with open(os.path.join(home, 'accounts.db'), 'rb') as f:
            self.assertEqual(f.read(), b'the accounts')
        self.assertIn('as they were', said)
        # A third version: the one before the last is removed, the last kept.
        self.version('v6.2.0')
        with mock.patch.object(installed, '_run', return_value=True):
            self.configure('v6.2.0')
        self.assertEqual([v['version'] for v in engine.installed_versions(root)], ['v6.1.0', 'v6.2.0'])

    def test_the_service_is_registered_through_the_documented_command(self):
        self.version('v6.0.0')
        with mock.patch.object(installed, '_run', return_value=True), \
                mock.patch.object(installed.subprocess, 'call', return_value=0) as called:
            code, _ = self.configure('v6.0.0', service=True, port=8080, user='webdaq' if POSIX else None)
        self.assertEqual(code, 0)
        install, start = [c.args[0] for c in called.call_args_list]
        current = os.path.join(self.path('root'), 'current')
        # Through `current`, so that the task or unit never names one version.
        self.assertEqual(install[0], engine.python_of(current))
        self.assertEqual(install[3], os.path.join(current, 'scripts', 'standalone.py'))
        self.assertEqual(install[4:7], ['service', 'install', self.path('data', 'experiments', installed.FIRST_EXPERIMENT)])
        self.assertIn('8080', install)
        self.assertEqual(start[4:6], ['service', 'start'])
        self.assertEqual('--user' in install, POSIX)

    @unittest.skipUnless(POSIX, 'the program is given back to root on Linux only')
    def test_as_root_the_service_started_is_the_one_installed(self):
        # The loop that gives the version trees back to root once reused the
        # variable holding the service name: the start was asked for a
        # service named after the last file walked, and refused.
        self.version('v6.0.0')
        with mock.patch.object(installed, '_run', return_value=True), \
                mock.patch.object(installed.os, 'geteuid', return_value=0), \
                mock.patch.object(installed.os, 'chown'), mock.patch.object(installed, '_own'), \
                mock.patch.object(installed.subprocess, 'call', return_value=0) as called:
            code, said = self.configure('v6.0.0', service=True, user='webdaq')
        self.assertEqual(code, 0, said)
        install, start = [c.args[0] for c in called.call_args_list]
        self.assertEqual(install[install.index('--name') + 1], 'WebDAQ')
        self.assertEqual(start[start.index('--name') + 1], 'WebDAQ')

    def test_an_incomplete_copy_is_refused_before_anything_is_changed(self):
        tree = self.version('v6.0.0')
        os.unlink(os.path.join(tree, 'server', 'main.py'))
        code, said = self.configure('v6.0.0')
        self.assertEqual(code, 1)
        self.assertIn('not a complete version', said)
        self.assertFalse(os.path.exists(self.path('root', 'webdaq.json')))
        self.assertFalse(os.path.exists(self.path('data')))

    def test_removing_takes_the_link_and_the_command_and_leaves_the_data(self):
        self.version('v6.0.0')
        with mock.patch.object(installed, '_run', return_value=True), \
                mock.patch.object(installed.subprocess, 'call', return_value=0) as called:
            self.configure('v6.0.0')
            home = self.path('data', 'home')
            with open(os.path.join(home, 'accounts.db'), 'wb') as f:
                f.write(b'the accounts')
            code, said = quiet(installed.remove, self.path('root'))
        self.assertEqual(code, 0)
        self.assertEqual(called.call_args.args[0][4:6], ['service', 'remove'])
        self.assertIsNone(engine.current_name(self.path('root')))
        self.assertTrue(os.path.isdir(self.path('root', 'versions', 'v6.0.0')))     # the uninstaller's to delete
        self.assertTrue(os.path.isfile(os.path.join(home, 'accounts.db')))
        self.assertTrue(os.path.isdir(self.path('data', 'experiments', installed.FIRST_EXPERIMENT)))
        self.assertIn('Kept', said)

    def test_purging_takes_the_accounts_and_never_the_experiments(self):
        self.version('v6.0.0')
        with mock.patch.object(installed, '_run', return_value=True), \
                mock.patch.object(installed.subprocess, 'call', return_value=0):
            self.configure('v6.0.0')
            quiet(installed.remove, self.path('root'), purge=True)
        self.assertFalse(os.path.exists(self.path('data', 'home')))
        self.assertTrue(os.path.isdir(self.path('data', 'experiments', installed.FIRST_EXPERIMENT)))


class BuilderTests(InATemporaryFolder):
    def checkout(self):
        """A small checkout with things in it that must not be published."""
        repo = self.path('repo')
        files = {
            ('server', 'main.py'): b'print("server")\n',
            ('server', 'app', '__init__.py'): b'',
            ('server', 'app', '__pycache__', 'x.pyc'): b'compiled',
            ('server', 'instance', 'accounts.db'): b'ACCOUNTS',
            ('server', 'instance', 'secret.key'): b'SECRET',
            ('server', 'app.db'): b'RUNS',
            ('server', 'server.log'): b'log',
            ('server', 'tests', 'test_x.py'): b'',
            ('server', 'native', 'caendaq', 'build', 'x.o'): b'object',
            ('scripts', 'webdaq_deploy.py'): b'# deploy\n',
            ('scripts', 'standalone.py'): b'# standalone\n',
            ('doc', 'installation.md'): b'# Installation\n',
            ('LICENSE',): b'licence\n',
            ('NOTICE',): b'notice\n',
            ('webdaq.bat',): b'@echo off\r\n',
            ('packaging', 'linux', 'webdaq.sh'): b'#!/bin/sh\n',
            ('packaging', 'linux', 'install.sh'): b'#!/bin/sh\n',
            ('packaging', 'linux', 'uninstall.sh'): b'#!/bin/sh\n',
            ('pages', 'index.html'): b'<html></html>',
            ('pages', '_next', 'app.js'): b'js',
            ('conf', 'settings.json'): b'{}',
        }
        for parts, content in files.items():
            path = os.path.join(repo, *parts)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as f:
                f.write(content)
        return repo

    def build(self, version, tag):
        """Everything build_release.build does except fetching Python and the packages."""
        repo = self.checkout()
        tree = self.path('dist', f'webdaq-{version}')
        python = engine.python_of(tree, tag.startswith('windows'))
        os.makedirs(os.path.dirname(python))
        with open(python, 'wb') as f:
            f.write(b'python')
        quiet(build_release.copy_sources, tree, os.path.join(repo, 'pages'), repo)
        build_release.copy_launchers(tree, tag, repo)
        build_release.stamp(tree, version, tag)
        return tree

    def names(self, tree):
        return sorted(os.path.relpath(os.path.join(folder, name), tree).replace(os.sep, '/')
                      for folder, _, files in os.walk(tree) for name in files)

    def test_nothing_of_a_laboratory_and_nothing_built_is_published(self):
        tree = self.build('v6.1.0', 'linux-x86_64')
        names = self.names(tree)
        self.assertEqual(names, sorted([
            'LICENSE', 'MANIFEST.json', 'NOTICE', 'VERSION', 'doc/installation.md', 'frontend/out/VERSION',
            'frontend/out/_next/app.js', 'frontend/out/index.html', 'install.sh', 'python/bin/python3',
            'scripts/standalone.py', 'scripts/webdaq_deploy.py', 'server/app/__init__.py', 'server/main.py',
            'uninstall.sh', 'webdaq']))
        content = b''.join(open(os.path.join(tree, n), 'rb').read() for n in names)
        for secret in (b'ACCOUNTS', b'SECRET', b'RUNS'):
            self.assertNotIn(secret, content)

    def test_the_version_is_stamped_in_one_place_that_everything_reads(self):
        tree = self.build('v6.1.0', 'linux-x86_64')
        import webdaq_version
        with mock.patch.dict(os.environ, {'WEBDAQ_VERSION': ''}):
            self.assertEqual(webdaq_version.version_and_source(tree), ('v6.1.0', 'file'))
        manifest = engine.read_manifest(tree)
        self.assertEqual((manifest['version'], manifest['platform'], manifest['python']),
                         ('v6.1.0', 'linux-x86_64', build_release.PYTHON_VERSION))
        with open(os.path.join(tree, 'frontend', 'out', 'VERSION'), 'rb') as f:
            self.assertEqual(f.read(), b'v6.1.0\n')
        with self.assertRaises(SystemExit):
            build_release.stamp(tree, '../v1', 'linux-x86_64')

    def test_what_is_packed_for_each_system_is_what_an_installation_accepts(self):
        for tag, windows in (('linux-x86_64', False), ('windows-x64', True)):
            tree = self.build('v6.1.0', tag)
            self.assertTrue(engine.usable(tree, windows))
            archive, _ = quiet(build_release.pack, tree, self.path('dist'), 'v6.1.0', tag)
            self.assertEqual(os.path.basename(archive), engine.artefact_name('v6.1.0', tag))
            root = self.path('root-' + tag)
            os.makedirs(os.path.join(root, 'versions'))
            manifest = engine.stage(archive, root, expected_version='v6.1.0', tag=tag, windows=windows)
            self.assertEqual(manifest['platform'], tag)
            self.assertEqual(self.names(os.path.join(root, 'versions', 'v6.1.0')), self.names(tree))
            shutil.rmtree(self.path('dist'))
            shutil.rmtree(self.path('repo'))

    def test_a_tree_is_given_another_version_without_building_again(self):
        tree = self.build('v6.1.0', 'linux-x86_64')
        arguments = ['restamp', '--tree', tree, '--version', 'v6.1.1', '--out', self.path('dist2')]
        code, said = quiet(build_release.main, arguments)
        self.assertEqual(code, 0)
        self.assertIn('webdaq-v6.1.1-linux-x86_64.tar.gz', said)
        self.assertEqual(engine.read_manifest(self.path('dist2', 'webdaq-v6.1.1'))['version'], 'v6.1.1')
        self.assertEqual(engine.read_manifest(tree)['version'], 'v6.1.0')           # the original is untouched

    def test_the_python_that_is_bundled_is_pinned_by_checksum(self):
        for tag, (name, checksum) in build_release.PYTHON_BUILDS.items():
            self.assertRegex(checksum, r'^[0-9a-f]{64}$')
            self.assertIn(build_release.PYTHON_VERSION, name)
        self.assertIn('windows-x64', build_release.PYTHON_BUILDS)
        self.assertIn('linux-x86_64', build_release.PYTHON_BUILDS)
        cache = self.path('cache')
        os.makedirs(cache)
        name = build_release.PYTHON_BUILDS['linux-x86_64'][0]
        with open(os.path.join(cache, name), 'wb') as f:
            f.write(b'not that file')
        # A cached file with another content is fetched again; what arrives is checked.
        answer = mock.MagicMock()
        answer.__enter__.return_value = io.BytesIO(b'still not that file')
        with mock.patch.object(build_release.urllib.request, 'urlopen', return_value=answer):
            with self.assertRaises(SystemExit) as refused, redirect_stdout(io.StringIO()):
                build_release.fetch_python('linux-x86_64', cache)
        self.assertIn('does not have the checksum pinned', str(refused.exception))


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(POSIX and shutil.which('sh'), 'shell scripts')
class LinuxScriptsTests(InATemporaryFolder):
    def release(self, version):
        """An unpacked release as the archive holds it: the fake version and the real scripts."""
        tree = fake.make_tree(self.path('unpacked', f'webdaq-{version}'), version, runnable=True)
        for name in ('standalone.py', 'webdaq_deploy.py', 'webdaq_installed.py'):
            shutil.copy2(os.path.join(fake.REPO, 'scripts', name), os.path.join(tree, 'scripts', name))
        for name in ('update_engine.py', 'webdaq_version.py', 'experiment_choice.py'):
            shutil.copy2(os.path.join(fake.SERVER, name), os.path.join(tree, 'server', name))
        build_release.copy_launchers(tree, 'linux-x86_64')
        return tree

    def run_script(self, *command, **kwargs):
        return subprocess.run(list(command), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              stdin=subprocess.DEVNULL, timeout=120, **kwargs)

    def install(self, tree, *options):
        return self.run_script(os.path.join(tree, 'install.sh'), '--no-service', '--prefix', self.path('opt'), *options)

    def test_the_scripts_are_valid_shell(self):
        for name in ('install.sh', 'uninstall.sh', 'get-webdaq.sh', 'webdaq.sh'):
            done = self.run_script('sh', '-n', os.path.join(PACKAGING, 'linux', name))
            self.assertEqual(done.returncode, 0, f'{name}: {done.stdout}')

    def test_install_upgrade_and_uninstall(self):
        first = self.install(self.release('v6.0.0'), '--data', self.path('var'), '--port', '8080', '--lan')
        self.assertEqual(first.returncode, 0, first.stdout)
        opt = self.path('opt')
        self.assertEqual(engine.current_name(opt), 'v6.0.0')
        settings = engine.layout_settings(opt)
        self.assertEqual((settings['port'], settings['host'], settings['home']), (8080, '0.0.0.0', self.path('var')))
        self.assertIn('http://localhost:8080', first.stdout)
        # The command of the installation runs the version in use.
        status = self.run_script(os.path.join(opt, 'bin', 'webdaq'), 'update', 'status')
        self.assertEqual(status.returncode, 0, status.stdout)
        self.assertIn('In use: v6.0.0', status.stdout)
        with open(self.path('var', 'accounts.db'), 'wb') as f:
            f.write(b'the accounts')

        # The same command with a newer release, and no options: the choices are kept.
        second = self.install(self.release('v6.1.0'))
        self.assertEqual(second.returncode, 0, second.stdout)
        self.assertEqual(engine.current_name(opt), 'v6.1.0')
        self.assertEqual(engine.describe(opt)['previous'], 'v6.0.0')
        settings = engine.layout_settings(opt)
        self.assertEqual((settings['port'], settings['host'], settings['home']), (8080, '0.0.0.0', self.path('var')))
        with open(self.path('var', 'accounts.db'), 'rb') as f:
            self.assertEqual(f.read(), b'the accounts')
        # Run again with the same release: nothing is copied over what runs.
        again = self.install(self.path('unpacked', 'webdaq-v6.1.0'), '--local')
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertIn('is the one in use', again.stdout)
        self.assertEqual(engine.layout_settings(opt)['host'], '127.0.0.1')

        # Uninstall: the program goes, the data stays.
        gone = self.run_script(os.path.join(opt, 'current', 'uninstall.sh'))
        self.assertEqual(gone.returncode, 0, gone.stdout)
        self.assertFalse(os.path.exists(opt))
        with open(self.path('var', 'accounts.db'), 'rb') as f:
            self.assertEqual(f.read(), b'the accounts')
        self.assertTrue(os.path.isdir(self.path('var', 'experiments')))

    def test_refusals(self):
        tree = self.release('v6.0.0')
        self.assertEqual(self.install(tree, '--port', 'eighty').returncode, 1)
        self.assertEqual(self.install(tree, '--nonsense').returncode, 2)
        if os.geteuid() != 0:
            refused = self.run_script(os.path.join(tree, 'install.sh'), '--prefix', self.path('opt'))
            self.assertEqual(refused.returncode, 1)
            self.assertIn('needs root', refused.stdout)
        self.assertFalse(os.path.exists(self.path('opt')))
        not_ours = self.path('not-ours')
        os.makedirs(not_ours)
        refused = self.run_script(os.path.join(tree, 'uninstall.sh'), '--prefix', not_ours)
        self.assertEqual(refused.returncode, 1)
        self.assertTrue(os.path.isdir(not_ours))

    @unittest.skipUnless(shutil.which('curl') and shutil.which('sha256sum') and shutil.which('tar'), 'curl, sha256sum, tar')
    def test_the_download_script_installs_only_what_matches_its_checksum(self):
        tree = self.release('v6.0.0')
        served = self.path('served', 'download', 'v6.0.0')
        os.makedirs(served)
        machine = os.uname().machine.replace('arm64', 'aarch64').replace('amd64', 'x86_64')
        archive = os.path.join(served, f'webdaq-v6.0.0-linux-{machine}.tar.gz')
        subprocess.run(['tar', '-czf', archive, '-C', self.path('unpacked'), 'webdaq-v6.0.0'], check=True)
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=self.path('served')))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            environment = dict(os.environ, WEBDAQ_RELEASE_URL=f'http://127.0.0.1:{server.server_address[1]}',
                               no_proxy='127.0.0.1', NO_PROXY='127.0.0.1')
            script = os.path.join(PACKAGING, 'linux', 'get-webdaq.sh')
            options = ['v6.0.0', '--no-service', '--prefix', self.path('opt'), '--data', self.path('var')]
            if os.geteuid() != 0:
                # Without root the script would call sudo: stand in for it.
                os.makedirs(self.path('bin'))
                with open(self.path('bin', 'sudo'), 'w', encoding='ascii') as f:
                    f.write('#!/bin/sh\nexec "$@"\n')
                os.chmod(self.path('bin', 'sudo'), 0o755)
                environment['PATH'] = self.path('bin') + os.pathsep + environment['PATH']

            with open(os.path.join(served, 'SHA256SUMS'), 'wb') as f:
                f.write(b'0' * 64 + b'  ' + os.path.basename(archive).encode() + b'\n')
            refused = self.run_script('sh', script, *options, env=environment)
            self.assertEqual(refused.returncode, 1, refused.stdout)
            self.assertIn('does not match', refused.stdout)
            self.assertFalse(os.path.exists(self.path('opt')))

            with open(os.path.join(served, 'SHA256SUMS'), 'wb') as f:
                f.write(b'1' * 64 + b'  some-other-file.zip\n')
            refused = self.run_script('sh', script, *options, env=environment)
            self.assertEqual(refused.returncode, 1, refused.stdout)
            self.assertIn('does not list', refused.stdout)

            with open(os.path.join(served, 'SHA256SUMS'), 'wb') as f:
                f.write(fake.sums_for(archive))
            done = self.run_script('sh', script, *options, env=environment)
            self.assertEqual(done.returncode, 0, done.stdout)
            self.assertIn('Checksum verified', done.stdout)
            self.assertEqual(engine.current_name(self.path('opt')), 'v6.0.0')
        finally:
            server.shutdown()
            server.server_close()


class InnoSetupScriptTests(unittest.TestCase):
    """The script cannot be compiled here; what it promises is read."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(PACKAGING, 'windows', 'webdaq.iss'), encoding='utf-8') as f:
            cls.script = f.read()

    def test_it_installs_for_the_whole_computer_one_folder_per_version(self):
        for line in ('PrivilegesRequired=admin', r'DefaultDirName={autopf}\WebDAQ',
                     r'DestDir: "{app}\versions\{#Version}"', 'CloseApplications=no',
                     'OutputBaseFilename=webdaq-{#Version}-windows-x64-setup'):
            self.assertIn(line, self.script)

    def test_everything_after_the_copying_is_the_tested_command(self):
        self.assertIn(r"'\scripts\standalone.py') + ' installed'", self.script)
        for option in ('--root', '--version {#Version} --kind windows-installer', '--home', '--experiments',
                       '--port', '--log', '--lan'):
            self.assertIn(option, self.script)
        self.assertIn("' uninstall --root '", self.script)
        self.assertIn('--purge', self.script)
        # The options the script passes are options the command has.
        parser_source = open(os.path.join(fake.REPO, 'scripts', 'standalone.py'), encoding='utf-8').read()
        for option in ('--root', '--version', '--kind', '--home', '--experiments', '--port', '--lan', '--log', '--purge'):
            self.assertIn(f"'{option}'", parser_source)

    def test_the_data_is_under_programdata_and_never_deleted_by_the_script(self):
        self.assertIn(r"{commonappdata}\WebDAQ", self.script)
        delete = self.script[self.script.index('[UninstallDelete]'):self.script.index('[Code]')]
        self.assertNotIn('commonappdata', delete)
        for line in delete.splitlines():
            if line.startswith('Type:'):
                self.assertIn('{app}', line)
        self.assertNotIn('DelTree', self.script)
        self.assertIn('MB_DEFBUTTON2', self.script)                  # "keep the data" is the default answer

    def test_it_asks_what_the_documentation_says_and_can_be_scripted(self):
        for name in ("Param('PORT'", "Param('EXPERIMENTS'", "Param('DATA'", "Param('LAN'", "UninstallParam('PURGE')"):
            self.assertIn(name, self.script)
        self.assertIn('Reachable from other computers', self.script)
        self.assertIn("GetPreviousData('Lan', '0')", self.script)   # off unless asked
        for entry in ('Open WebDAQ', 'Start WebDAQ service', 'Stop WebDAQ service', 'Documentation', 'Uninstall WebDAQ'):
            self.assertIn(f'Name: "{{group}}\\{entry}"', self.script)
        # The Start menu opens files that the tested command writes.
        for path in installed.stub_files('X', 5001, windows=True):
            name = os.path.basename(path.replace('\\', '/'))
            if name != 'webdaq.cmd':
                self.assertIn(f'{{app}}\\{name}', self.script)

    def test_the_portable_archive_starts_with_its_own_python(self):
        with open(os.path.join(fake.REPO, 'webdaq.bat'), encoding='utf-8') as f:
            bat = f.read()
        self.assertIn(r'if exist "%HERE%python\python.exe"', bat)
        self.assertLess(bat.index(r'%HERE%python\python.exe'), bat.index('py -3'))


if __name__ == '__main__':
    unittest.main()
