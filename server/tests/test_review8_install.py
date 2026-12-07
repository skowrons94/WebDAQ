"""
What the eighth review found in starting and installing WebDAQ, kept found:

* the single-instance guard stops only a process it knows is a WebDAQ
  server: another program's "main.py", or a process whose command line
  cannot be read, is left alone and the start refused;
* a simulated server (no pid file) that stops a leftover does not crash;
* the pid file is kept in the installation directory, not next to the code;
* --demo switches demo mode on once, not again at every restart;
* a new installation directory is closed to other users;
* the shell scripts parse.
"""

import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)

from app.utils import single_instance

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(SERVER)


class WhichProcessIsOurs(unittest.TestCase):
    def test_a_main_py_of_webdaq_by_its_path_or_its_options(self):
        ours = single_instance._looks_like_webdaq
        self.assertTrue(ours(f'python -X utf8 {SERVER}/main.py --default-dir /data/exp'))
        self.assertTrue(ours('python main.py --dir /data/exp --port 5001'))
        self.assertTrue(ours('python main.py', cwd=SERVER))

    def test_another_programs_main_py_is_not(self):
        ours = single_instance._looks_like_webdaq
        self.assertFalse(ours('python main.py'))
        self.assertFalse(ours('python /home/someone/bot/main.py --verbose'))
        self.assertFalse(ours('python myapp.py --port 5001'))

    def test_a_process_that_cannot_be_inspected_is_refused_not_killed(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(single_instance, 'pids_listening_on', return_value=[424242]), \
                mock.patch.object(single_instance.processes, 'command_line', return_value=None), \
                mock.patch.object(single_instance, 'stop_process') as stop:
            message = single_instance.ensure_sole_instance(port=5999, pid_file=os.path.join(tmp, 'pid'))
        stop.assert_not_called()
        self.assertIn('cannot inspect', message)
        self.assertIn('424242', message)

    def test_a_foreign_main_py_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(single_instance, 'pids_listening_on', return_value=[424243]), \
                mock.patch.object(single_instance.processes, 'command_line', return_value='python main.py'), \
                mock.patch.object(single_instance.processes, 'working_directory', return_value='/elsewhere'), \
                mock.patch.object(single_instance, 'stop_process') as stop:
            message = single_instance.ensure_sole_instance(port=5999, pid_file=os.path.join(tmp, 'pid'))
        stop.assert_not_called()
        self.assertIn('not a WebDAQ backend', message)


class ASimulatedServer(unittest.TestCase):
    def test_stopping_a_leftover_without_a_pid_file_does_not_crash(self):
        with mock.patch.object(single_instance, 'pids_listening_on', return_value=[424244]), \
                mock.patch.object(single_instance, '_identify', return_value='ours'), \
                mock.patch.object(single_instance, '_taking_data', return_value=False), \
                mock.patch.object(single_instance, 'stop_process', return_value=True), \
                mock.patch.object(single_instance, '_wait_for_free_port', return_value=True):
            self.assertIsNone(single_instance.ensure_sole_instance(port=5999, pid_file=None))
        single_instance._clear_pid_file(None, [1])        # and on its own


class ThePidFile(unittest.TestCase):
    def test_is_in_the_installation_directory(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {'WEBDAQ_HOME': home}):
            self.assertEqual(single_instance.default_pid_file(), os.path.join(home, 'daq-server.pid'))
            single_instance.write_pid_file()
            self.assertTrue(os.path.isfile(os.path.join(home, 'daq-server.pid')))
            single_instance.remove_pid_file()
            self.assertFalse(os.path.exists(os.path.join(home, 'daq-server.pid')))


class DemoModeOnce(unittest.TestCase):
    def test_not_in_the_arguments_of_a_restart(self):
        sys.path.insert(0, SERVER)
        import experiment_choice
        self.assertEqual(experiment_choice.restart_arguments(
            ['main.py', '--open', '/data/a', '--demo', '--port', '5001']),
            ['main.py', '--default-dir', '/data/a', '--port', '5001'])

    def test_nor_when_standalone_serve_starts_it_again(self):
        sys.path.insert(0, os.path.join(REPO, 'scripts'))
        import standalone
        seen = {}
        with mock.patch.object(standalone, '_need_environment', return_value=True), \
                mock.patch.object(standalone, 'pages_built', return_value=True), \
                mock.patch.object(standalone, 'pages_current', return_value=True), \
                mock.patch.object(standalone, 'venv_python', return_value='python'), \
                mock.patch.object(standalone, '_serve_until_stopped',
                                  side_effect=lambda first, again, **kw: seen.update(first=first, again=again) or 0):
            standalone.serve(types.SimpleNamespace(directory='/data/a', options=['--demo']))
        self.assertIn('--demo', seen['first'])
        self.assertNotIn('--demo', seen['again'])


class TheInstallationDirectory(unittest.TestCase):
    @unittest.skipIf(os.name != 'posix', 'file modes are POSIX')
    def test_a_new_one_is_for_its_owner_only(self):
        from app.utils import instance
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, 'home')
            with mock.patch.dict(os.environ, {'WEBDAQ_HOME': home}):
                instance.instance_dir()
            self.assertEqual(os.stat(home).st_mode & 0o777, 0o700)

    def test_on_windows_the_inherited_permissions_are_replaced(self):
        from app.utils import instance
        with mock.patch.object(instance.os, 'name', 'nt'), \
                mock.patch('subprocess.run') as run, \
                mock.patch.dict(os.environ, {'USERDOMAIN': 'LAB'}), \
                mock.patch('getpass.getuser', return_value='anna'):
            run.return_value = types.SimpleNamespace(returncode=0)
            self.assertTrue(instance.restrict_to_owner(r'C:\webdaq\server\instance'))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ['icacls', r'C:\webdaq\server\instance', '/inheritance:r'])
        self.assertIn('LAB\\anna:(OI)(CI)F', command)


class TheShellScripts(unittest.TestCase):
    @unittest.skipIf(os.name != 'posix', 'bash')
    def test_parse(self):
        for name in ('scripts/lunadaq', 'install.sh', 'packaging/linux/install.sh',
                     'packaging/linux/uninstall.sh', 'packaging/linux/webdaq.sh'):
            path = os.path.join(REPO, name)
            if os.path.isfile(path):
                result = subprocess.run(['bash', '-n', path], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, f'{name}: {result.stderr}')


if __name__ == '__main__':
    unittest.main()
