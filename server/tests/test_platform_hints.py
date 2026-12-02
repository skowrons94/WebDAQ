"""
What a message tells the person at the screen to type, on each system.

The hints are data: each is read here for Linux, macOS and Windows, whichever
of them the tests run on.

* On Linux in the conda installation they say what they always said.
* No message sends a Windows user to ss, ps, a shell script or sudo, and none
  sends a standalone installation to install.sh.
* The refusals of the single-instance guard carry them.
"""

import os
import unittest
from unittest import mock

from app.utils import platform_hints as hints
from app.utils import single_instance
from app.utils.platform_hints import CONDA, LINUX, MACOS, STANDALONE, WINDOWS

# Things that only exist on a Unix system.
UNIX_ONLY = ("ss -", "ps -p", "kill-server.sh", "lsof", "sudo", "install.sh", "/dev/", "SIGKILL")


def every_hint(system, environment):
    return {
        'unidentified port': hints.unidentified_port_hint(5001, system),
        'port holder': hints.port_holder_command(5001, system),
        'process check': hints.process_check_command(4242, system),
        'forced stop': hints.forced_stop_name(system),
        'stop server': hints.stop_server_hint(4242, system),
        'leftover server': hints.leftover_server_hint(5001, system),
        'set-up': hints.setup_command(system, environment),
        'reinstall': hints.reinstall_hint(system, environment),
        'converter missing': hints.rureader_missing_hint('RUReader', system, environment),
        'converter old': hints.rureader_rebuild_hint(system, environment),
        'module': hints.native_module_hint(system, environment),
        'elog client': hints.elog_client_hint(system, environment),
        'serial example': hints.serial_port_example(system),
        'serial permission': hints.serial_permission_hint(system),
    }


class LinuxTests(unittest.TestCase):
    def test_the_conda_installation_reads_as_it_always_did(self):
        said = every_hint(LINUX, CONDA)
        self.assertEqual(said['unidentified port'],
                         "Check it with 'ss -tanlp | grep 5001', or use "
                         "server/scripts/kill-server.sh 5001 to clear it by port.")
        self.assertEqual(said['process check'], 'ps -p 4242')
        self.assertEqual(said['forced stop'], 'SIGKILL')
        self.assertEqual(said['stop server'], 'server/scripts/kill-server.sh')
        self.assertEqual(said['leftover server'], 'server/scripts/kill-server.sh 5001 will find it by port.')
        self.assertEqual(said['set-up'], './install.sh')
        self.assertEqual(said['reinstall'], 'install.sh')
        self.assertEqual(said['converter missing'],
                         "'RUReader' is not installed. Build it with ./install.sh, "
                         "or set RUREADER_BIN to its path.")
        self.assertEqual(said['converter old'],
                         'Rebuild it with ./install.sh to get the version pinned by this repository.')
        self.assertEqual(said['module'], 'see server/native/README.md')
        self.assertEqual(said['elog client'],
                         "Install it with 'conda install -c paulscherrerinstitute elog' "
                         "and restart the server.")
        self.assertEqual(said['serial example'], '/dev/ttyUSB0')
        self.assertIn('sudo usermod -aG dialout $USER', said['serial permission'])

    def test_a_standalone_installation_is_not_sent_to_install_sh_or_conda(self):
        said = every_hint(LINUX, STANDALONE)
        self.assertEqual(said['set-up'], 'python scripts/standalone.py setup')
        self.assertEqual(said['reinstall'], 'python scripts/standalone.py setup')
        self.assertIn('python scripts/standalone.py setup', said['module'])
        self.assertIn('needs ROOT', said['converter missing'])
        self.assertIn('RUREADER_BIN', said['converter missing'])
        for name in ('set-up', 'reinstall', 'converter missing', 'converter old', 'module', 'elog client'):
            self.assertNotIn('install.sh', said[name], name)
            self.assertNotIn('conda install', said[name], name)


class MacTests(unittest.TestCase):
    def test_the_port_is_looked_up_with_lsof_because_there_is_no_ss(self):
        said = every_hint(MACOS, CONDA)
        self.assertEqual(said['port holder'], 'lsof -nP -iTCP:5001 -sTCP:LISTEN')
        self.assertIn('lsof -nP -iTCP:5001', said['unidentified port'])
        self.assertNotIn('ss -', said['unidentified port'])

    def test_the_rest_is_as_on_linux(self):
        mac, linux = every_hint(MACOS, CONDA), every_hint(LINUX, CONDA)
        for name in ('process check', 'forced stop', 'stop server', 'leftover server', 'set-up',
                     'converter missing', 'module', 'elog client'):
            self.assertEqual(mac[name], linux[name], name)
        self.assertTrue(mac['serial example'].startswith('/dev/tty.'))
        self.assertNotIn('dialout', mac['serial permission'])


class WindowsTests(unittest.TestCase):
    def test_nothing_names_a_tool_windows_does_not_have(self):
        # A conda Python on Windows is still without install.sh.
        for environment in (CONDA, STANDALONE):
            for name, text in every_hint(WINDOWS, environment).items():
                if name == 'elog client' and environment == CONDA:
                    continue    # conda itself is the same command everywhere
                for tool in UNIX_ONLY:
                    self.assertNotIn(tool, text, f'{name}: {text}')

    def test_it_names_the_tools_windows_has(self):
        said = every_hint(WINDOWS, STANDALONE)
        self.assertEqual(said['port holder'], 'netstat -ano | findstr :5001')
        self.assertIn("'netstat -ano | findstr :5001'", said['unidentified port'])
        self.assertIn('Task Manager', said['unidentified port'])
        self.assertIn('taskkill /PID <id> /F', said['unidentified port'])
        self.assertEqual(said['process check'], 'tasklist /FI "PID eq 4242"')
        self.assertIn('taskkill /PID 4242 /F', said['stop server'])
        self.assertIn('Ctrl+C', said['stop server'])
        self.assertIn('netstat -ano | findstr :5001', said['leftover server'])
        self.assertEqual(said['set-up'], 'webdaq setup')
        self.assertIn('webdaq setup', said['module'])
        self.assertEqual(said['serial example'], 'COM3')
        self.assertIn('Device Manager', said['serial permission'])

    def test_without_a_pid_the_stop_hint_still_reads_as_a_command(self):
        self.assertIn('taskkill /PID <id> /F', hints.stop_server_hint(None, WINDOWS))


class WhereItRunsTests(unittest.TestCase):
    def test_the_system_is_one_of_the_three(self):
        self.assertIn(hints.current_system(), (LINUX, MACOS, WINDOWS))
        with mock.patch.object(hints.os, 'name', 'nt'):
            self.assertEqual(hints.current_system(), WINDOWS)
        with mock.patch.object(hints.os, 'name', 'posix'), mock.patch.object(hints.sys, 'platform', 'darwin'):
            self.assertEqual(hints.current_system(), MACOS)
        with mock.patch.object(hints.os, 'name', 'posix'), mock.patch.object(hints.sys, 'platform', 'freebsd14'):
            self.assertEqual(hints.current_system(), LINUX)

    def test_a_conda_environment_is_known_by_its_conda_meta_directory(self):
        with mock.patch.object(hints.os.path, 'isdir', return_value=True):
            self.assertEqual(hints.current_environment(LINUX), CONDA)
            self.assertEqual(hints.current_environment(WINDOWS), STANDALONE)
        with mock.patch.object(hints.os.path, 'isdir', return_value=False):
            self.assertEqual(hints.current_environment(LINUX), STANDALONE)

    def test_the_environment_name_is_one_variable_and_the_old_one_still_works(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(hints.sys, 'prefix', '/usr'):
            self.assertEqual(hints.conda_environment_name(), 'webdaq')
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(hints.sys, 'prefix', '/home/someone/miniforge3/envs/luna'):
            self.assertEqual(hints.conda_environment_name(), 'luna')
        with mock.patch.dict(os.environ, {'CONDA_DEFAULT_ENV': 'base'}, clear=True):
            self.assertEqual(hints.conda_environment_name(), 'base')
        with mock.patch.dict(os.environ, {'LUNA_CONDA_ENV': 'old', 'CONDA_DEFAULT_ENV': 'base'}, clear=True):
            self.assertEqual(hints.conda_environment_name(), 'old')
        with mock.patch.dict(os.environ, {'WEBDAQ_CONDA_ENV': 'daq', 'LUNA_CONDA_ENV': 'old'}, clear=True):
            self.assertEqual(hints.conda_environment_name(), 'daq')


class RefusalTests(unittest.TestCase):
    """The single-instance guard's messages, as each system would read them."""

    def refusal_for_an_unidentified_port(self, system):
        with mock.patch.object(hints, 'current_system', return_value=system), \
                mock.patch.object(single_instance, 'pids_listening_on', return_value=[]), \
                mock.patch.object(single_instance, 'running_server_pid', return_value=None), \
                mock.patch.object(single_instance, 'port_in_use', return_value=True), \
                mock.patch.object(single_instance, '_wait_for_free_port', return_value=False):
            return single_instance.ensure_sole_instance(port=5001, pid_file=None)

    def test_a_port_nobody_can_be_named_for(self):
        self.assertIn("'ss -tanlp | grep 5001'", self.refusal_for_an_unidentified_port(LINUX))
        self.assertIn('kill-server.sh', self.refusal_for_an_unidentified_port(LINUX))
        windows = self.refusal_for_an_unidentified_port(WINDOWS)
        self.assertIn("'netstat -ano | findstr :5001'", windows)
        self.assertNotIn('kill-server.sh', windows)
        self.assertNotIn('ss -tanlp', windows)

    def test_a_backend_that_would_not_stop(self):
        def refusal(system):
            with mock.patch.object(hints, 'current_system', return_value=system), \
                    mock.patch.object(single_instance, 'pids_listening_on', return_value=[4242]), \
                    mock.patch.object(single_instance, '_is_webdaq_process', return_value=True), \
                    mock.patch.object(single_instance, '_taking_data', return_value=False), \
                    mock.patch.object(single_instance, '_describe', return_value='pid 4242'), \
                    mock.patch.object(single_instance, 'stop_process', return_value=False):
                return single_instance.ensure_sole_instance(port=5001, pid_file=None)

        self.assertIn("even after SIGKILL", refusal(LINUX))
        self.assertIn("'ps -p 4242'", refusal(LINUX))
        self.assertIn('tasklist /FI "PID eq 4242"', refusal(WINDOWS))
        self.assertNotIn('SIGKILL', refusal(WINDOWS))

    def test_a_server_that_is_already_running(self):
        def refusal(system):
            with mock.patch.object(hints, 'current_system', return_value=system), \
                    mock.patch.object(single_instance, 'running_server_pid', return_value=4242):
                return single_instance.refuse_if_already_running(port=5001)

        self.assertTrue(refusal(LINUX).endswith('stop it first with server/scripts/kill-server.sh'))
        self.assertIn('taskkill /PID 4242 /F', refusal(WINDOWS))

    def test_a_port_in_use_with_no_pid_file(self):
        def refusal(system):
            with mock.patch.object(hints, 'current_system', return_value=system), \
                    mock.patch.object(single_instance, 'running_server_pid', return_value=None), \
                    mock.patch.object(single_instance, 'port_in_use', return_value=True):
                return single_instance.refuse_if_already_running(port=5001)

        self.assertTrue(refusal(LINUX).endswith('server/scripts/kill-server.sh 5001 will find it by port.'))
        self.assertIn('netstat -ano | findstr :5001', refusal(WINDOWS))


if __name__ == '__main__':
    unittest.main()
