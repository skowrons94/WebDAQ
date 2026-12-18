"""
Asking about other processes without harming them, on any platform.

`os.kill(pid, 0)` asks on POSIX and kills on Windows, so the question goes
through app/utils/processes.py and nowhere else.
"""

import ast
import os
import pathlib
import socket
import subprocess
import sys
import unittest
from unittest import mock

from app.utils import processes

SERVER_DIR = pathlib.Path(__file__).resolve().parent.parent


class ProcessTests(unittest.TestCase):
    @unittest.skipIf(os.name == 'nt', 'SIGINT cleanup is POSIX-only')
    def test_interrupt_allows_the_process_to_run_its_cleanup_handler(self):
        code = ("import signal, time\n"
                "def stop(*args):\n print('cleaned', flush=True)\n raise SystemExit(0)\n"
                "signal.signal(signal.SIGINT, stop)\n"
                "print('ready', flush=True)\n"
                "while True: time.sleep(1)\n")
        child = subprocess.Popen([sys.executable, '-u', '-c', code], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'ready')
            self.assertTrue(processes.interrupt(child.pid))
            output, error = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, error)
            self.assertEqual(output.strip(), 'cleaned')
        finally:
            if child.poll() is None:
                processes.terminate(child.pid)
                child.communicate(timeout=10)

    def test_interrupt_never_terminates_a_windows_process(self):
        with mock.patch.object(processes, 'IS_WINDOWS', True), mock.patch.object(processes.os, 'kill') as kill:
            self.assertFalse(processes.interrupt(os.getpid()))
            kill.assert_not_called()

    def test_this_process_is_alive_and_a_finished_one_is_not(self):
        self.assertTrue(processes.process_alive(os.getpid()))
        child = subprocess.Popen([sys.executable, '-c', 'pass'])
        child.wait()
        self.assertFalse(processes.process_alive(child.pid))
        self.assertFalse(processes.process_alive(0))
        self.assertFalse(processes.process_alive(-1))

    def test_asking_does_not_end_the_process_asked_about(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        try:
            for _ in range(3):
                self.assertTrue(processes.process_alive(child.pid))
            self.assertIsNone(child.poll())
            self.assertIn('time.sleep', processes.command_line(child.pid))
        finally:
            self.assertTrue(processes.terminate(child.pid))
            child.wait(timeout=10)
        self.assertFalse(processes.process_alive(child.pid))
        self.assertTrue(processes.terminate(child.pid))       # already gone: nothing to ask

    def test_a_process_that_is_gone_has_no_command_line(self):
        child = subprocess.Popen([sys.executable, '-c', 'pass'])
        child.wait()
        self.assertEqual(processes.command_line(child.pid), '')

    def test_who_listens_on_a_port(self):
        listener = socket.socket()
        try:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            found = processes.listening_pids(port)
            if found is None:
                self.skipTest('this system does not let an ordinary user list listeners')
            self.assertEqual(found, [os.getpid()])
        finally:
            listener.close()

    def test_nothing_else_in_the_server_probes_a_pid_with_a_signal(self):
        # os.kill(pid, 0) outside processes.py would end that process on Windows.
        offenders = []
        for path in list((SERVER_DIR / 'app').rglob('*.py')) + [SERVER_DIR / 'main.py']:
            if path.name == 'processes.py':
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == 'kill' and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == 'os'):
                    offenders.append(f'{path.relative_to(SERVER_DIR)}:{node.lineno}')
        self.assertEqual(offenders, [])


if __name__ == '__main__':
    unittest.main()


class ConsoleTests(unittest.TestCase):
    """A terminal that is not UTF-8 (the Windows default) must not stop a script."""

    def run_script(self, *args, stdin=None, env=None):
        environment = dict(os.environ, PYTHONIOENCODING='cp1252', **(env or {}))
        environment.pop('PYTHONUTF8', None)
        return subprocess.run([sys.executable, *args], env=environment, input=stdin,
                              capture_output=True, timeout=120)

    def test_the_account_tool_prints_its_refusals(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            result = self.run_script(str(SERVER_DIR / 'scripts' / 'users.py'), 'passwd', 'nobody',
                                     stdin=b'whatever it is\n', env={'WEBDAQ_HOME': home})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b'There is no account called nobody', result.stderr)
        self.assertNotIn(b'UnicodeEncodeError', result.stderr)

    def test_the_database_check_prints_its_result(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_script(str(SERVER_DIR / 'scripts' / 'ensure_db.py'), str(SERVER_DIR / 'migrations'),
                                     env={'DATABASE_URL': 'sqlite:///' + os.path.join(tmp, 'app.db'),
                                          'TEST_FLAG': 'True'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b'Database up to date', result.stdout)


class EntryPointTests(unittest.TestCase):
    def test_the_files_that_are_run_rather_than_imported_compile(self):
        # main.py is run, never imported by a test: a syntax error in the part
        # under `if __name__ == '__main__'` once reached the repository unseen.
        repo = SERVER_DIR.parent
        for path in (SERVER_DIR / 'main.py', SERVER_DIR / 'server.py',
                     *sorted((SERVER_DIR / 'scripts').glob('*.py')),
                     *sorted((repo / 'scripts').glob('*.py'))):
            with self.subTest(path=str(path)):
                compile(path.read_text(encoding='utf-8'), str(path), 'exec')    # raises SyntaxError
