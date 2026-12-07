"""
The launcher script's settings under their WEBDAQ_ names.

scripts/lunadaq and install.sh are shell scripts, so this is checked by asking
bash what they would use — skipped where there is no bash (Windows, where
neither script is used).
"""

import os
import shutil
import subprocess
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LUNADAQ = os.path.join(REPO, 'scripts', 'lunadaq')
INSTALL = os.path.join(REPO, 'install.sh')


def settings_lines(path, names):
    """The lines of a script that assign these variables, to evaluate alone."""
    wanted = tuple(f'{name}=' for name in names)
    with open(path, encoding='utf-8') as f:
        return [line for line in f if line.startswith(wanted)]


@unittest.skipUnless(shutil.which('bash') and os.name != 'nt', 'needs bash')
class ShellSettingsTests(unittest.TestCase):
    def evaluate(self, path, names, env):
        lines = settings_lines(path, names)
        self.assertEqual(len(lines), len(names), f'{path} no longer assigns {names} on one line each')
        script = ''.join(lines) + ''.join(f'echo "{name}=${name}"\n' for name in names)
        clean = {'HOME': '/home/someone', 'PATH': os.environ.get('PATH', ''), 'REPO_ROOT': '/opt/WebDAQ', **env}
        out = subprocess.run(['bash', '-c', script], env=clean, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return dict(line.split('=', 1) for line in out.stdout.splitlines())

    def lunadaq(self, **env):
        return self.evaluate(LUNADAQ, ['FRONTEND_PORT', 'BACKEND_PORT', 'KILL_TIMEOUT', 'LOG_DIR',
                                       'START_TIMEOUT', 'CONDA_ENV_NAME'], env)

    def test_with_nothing_set_an_existing_installation_is_unchanged(self):
        self.assertEqual(self.lunadaq(), {
            'FRONTEND_PORT': '3000', 'BACKEND_PORT': '5001', 'KILL_TIMEOUT': '120',
            'LOG_DIR': '/home/someone/.local/state/lunadaq', 'START_TIMEOUT': '60',
            'CONDA_ENV_NAME': 'webdaq'})

    def test_an_older_installation_keeps_its_luna_environment(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, 'miniforge3', 'envs', 'luna'))
            self.assertEqual(self.lunadaq(HOME=home)['CONDA_ENV_NAME'], 'luna')
            self.assertEqual(self.evaluate(INSTALL, ['ENV_NAME'], {'HOME': home})['ENV_NAME'], 'luna')
            # Once a 'webdaq' environment exists, it is the one used.
            os.makedirs(os.path.join(home, 'miniforge3', 'envs', 'webdaq'))
            self.assertEqual(self.lunadaq(HOME=home)['CONDA_ENV_NAME'], 'webdaq')

    def test_the_webdaq_names_are_read(self):
        got = self.lunadaq(WEBDAQ_FRONTEND_PORT='3100', WEBDAQ_BACKEND_PORT='5100', WEBDAQ_KILL_TIMEOUT='3',
                           WEBDAQ_LOG_DIR='/var/log/daq', WEBDAQ_START_TIMEOUT='90', WEBDAQ_CONDA_ENV='daq')
        self.assertEqual(got, {'FRONTEND_PORT': '3100', 'BACKEND_PORT': '5100', 'KILL_TIMEOUT': '3',
                               'LOG_DIR': '/var/log/daq', 'START_TIMEOUT': '90', 'CONDA_ENV_NAME': 'daq'})

    def test_the_older_names_keep_working(self):
        got = self.lunadaq(LUNADAQ_FRONTEND_PORT='3200', LUNADAQ_BACKEND_PORT='5200', LUNADAQ_KILL_TIMEOUT='4',
                           LUNADAQ_LOG_DIR='/tmp/old', LUNADAQ_START_TIMEOUT='30', LUNA_CONDA_ENV='old')
        self.assertEqual(got, {'FRONTEND_PORT': '3200', 'BACKEND_PORT': '5200', 'KILL_TIMEOUT': '4',
                               'LOG_DIR': '/tmp/old', 'START_TIMEOUT': '30', 'CONDA_ENV_NAME': 'old'})

    def test_where_both_are_set_the_webdaq_name_wins(self):
        got = self.lunadaq(WEBDAQ_FRONTEND_PORT='3100', LUNADAQ_FRONTEND_PORT='3200',
                           WEBDAQ_CONDA_ENV='daq', LUNA_CONDA_ENV='old')
        self.assertEqual((got['FRONTEND_PORT'], got['CONDA_ENV_NAME']), ('3100', 'daq'))

    def test_the_installer_builds_into_the_environment_that_is_named(self):
        names = ['SRC_DIR', 'ENV_NAME']
        self.assertEqual(self.evaluate(INSTALL, names, {}), {'SRC_DIR': '/opt', 'ENV_NAME': 'webdaq'})
        self.assertEqual(self.evaluate(INSTALL, names, {'WEBDAQ_CONDA_ENV': 'daq', 'WEBDAQ_SRC_DIR': '/src'}),
                         {'SRC_DIR': '/src', 'ENV_NAME': 'daq'})
        self.assertEqual(self.evaluate(INSTALL, names, {'LUNA_CONDA_ENV': 'old', 'LUNA_SRC_DIR': '/old'}),
                         {'SRC_DIR': '/old', 'ENV_NAME': 'old'})
        self.assertEqual(self.evaluate(INSTALL, names, {'WEBDAQ_CONDA_ENV': 'daq', 'LUNA_CONDA_ENV': 'old'})['ENV_NAME'],
                         'daq')

    def test_the_installer_names_the_environment_nowhere_else(self):
        with open(INSTALL, encoding='utf-8') as f:
            code = [line for line in f if not line.lstrip().startswith('#')]
        literal = [line.strip() for line in code
                   if any(text in line for text in ("'luna'", 'activate luna', '-n luna', 'envs/luna'))]
        self.assertEqual(literal, [])


if __name__ == '__main__':
    unittest.main()
