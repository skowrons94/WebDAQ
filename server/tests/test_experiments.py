"""
The experiments of an installation, and opening another one from the page.

* the list is a file in the installation directory, tolerant of what a person
  or a crash may have done to it; the experiment the server runs in is on it;
* a new experiment is a new directory with the laboratory's template, never an
  existing one; archiving hides and removes nothing; there is no deleting;
* opening another is refused while a run is going, where the server was
  started for one experiment only, and to everyone but an administrator of
  the installation;
* the server starts where the options and the remembered choice say, and what
  restarts it (itself, the supervisor, `standalone.py serve`) agrees on how.

The switch itself — a server leaving one experiment and coming back in
another — is in tests/smoke_standalone.py, which starts real servers.
"""

import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)

import experiment_choice as choice                         # noqa: E402
from app.services import audit, backup, experiments, site  # noqa: E402
from app.utils import instance                             # noqa: E402
from tests import test_accounts as base                    # noqa: E402
from tests import test_experiment_access as access_base    # noqa: E402

SCRIPTS = os.path.join(os.path.dirname(base.SERVER_DIR), 'scripts')
sys.path.insert(0, SCRIPTS)
import webdaq_deploy as deploy                              # noqa: E402


class InAScratchInstallation(unittest.TestCase):
    """An installation directory, and a place for experiments, per test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, 'home')
        patcher = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.home})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop('WEBDAQ_EXPERIMENTS_DIR', None)
        self.a = self.directory('a')
        self.b = self.directory('b')
        experiments._sizes.clear()

    def directory(self, name):
        path = os.path.join(self.tmp.name, name)
        os.makedirs(os.path.join(path, 'conf'))
        os.makedirs(os.path.join(path, 'data'))
        return path


# ── The file ─────────────────────────────────────────────────────────────────

class TheListTests(InAScratchInstallation):
    def test_it_lives_in_the_installation_directory_the_application_uses(self):
        self.assertEqual(choice.instance_dir(), instance.instance_dir())
        self.assertEqual(choice.path(), os.path.join(self.home, 'experiments.json'))
        with mock.patch.dict(os.environ):
            del os.environ['WEBDAQ_HOME']
            self.assertEqual(choice._SERVER_DIR, instance._SERVER_DIR)

    def test_it_needs_nothing_but_the_standard_library(self):
        """main.py reads it before the application may be imported."""
        import subprocess
        code = ("import sys, experiment_choice\n"
                "sys.exit(1 if any(m == 'app' or m.startswith(('app.', 'flask', 'sqlalchemy', 'config'))"
                " for m in sys.modules) else 0)")
        self.assertEqual(subprocess.run([sys.executable, '-c', code], cwd=base.SERVER_DIR).returncode, 0)

    def test_no_file_is_an_empty_list(self):
        self.assertEqual(choice.read(), {'base': None, 'open': None, 'experiments': []})
        self.assertIsNone(choice.chosen())

    def test_remembering_adds_once_and_notes_when_it_was_opened(self):
        first = choice.remember(self.a)
        self.assertEqual((first['name'], first['archived']), ('a', False))
        self.assertIsNotNone(first['last_opened'])
        choice.remember(self.a + os.sep)
        choice.remember(self.b, name='Carbon burning', opened=False)
        entries = choice.read()['experiments']
        self.assertEqual([(e['name'], e['last_opened'] is None) for e in entries],
                         [('a', False), ('Carbon burning', True)])

    def test_opening_an_archived_experiment_takes_it_out_of_the_archive(self):
        choice.remember(self.a)
        choice.change(lambda state: state['experiments'][0].update(archived=True))
        self.assertTrue(choice.read()['experiments'][0]['archived'])
        choice.remember(self.a)
        self.assertFalse(choice.read()['experiments'][0]['archived'])

    def test_a_damaged_or_edited_file_is_cleaned_not_believed(self):
        for content in ('', 'not json', '[]', '"text"', '{"experiments": "many"}', '\x00\x01'):
            with open(choice.path(), 'w', encoding='utf-8') as f:
                f.write(content)
            self.assertEqual(choice.read()['experiments'], [], repr(content))
        with open(choice.path(), 'w', encoding='utf-8-sig') as f:      # saved by Notepad
            json.dump({'base': 'relative/place', 'open': 7, 'experiments': [
                {'directory': self.a, 'name': '  ', 'archived': 'yes'}, {'directory': self.a},
                {'directory': 'relative'}, {'name': 'no directory'}, 'text', None,
                {'directory': self.b, 'name': 'B', 'archived': True, 'last_opened': 5}]}, f)
        state = choice.read()
        self.assertEqual((state['base'], state['open']), (None, None))
        self.assertEqual([(e['directory'], e['name'], e['archived'], e['last_opened']) for e in state['experiments']],
                         [(self.a, 'a', False, None), (self.b, 'B', True, None)])

    def test_the_file_is_replaced_whole(self):
        choice.remember(self.a)
        with mock.patch('json.dump', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                choice.remember(self.b)
        self.assertEqual([e['directory'] for e in choice.read()['experiments']], [self.a])
        self.assertEqual([n for n in os.listdir(self.home) if n.endswith('.tmp')], [])


class WhereTheServerStartsTests(InAScratchInstallation):
    def test_dir_is_that_directory_and_nothing_is_remembered(self):
        choice.choose(self.b)
        start = choice.starting_directory(pinned=self.a)
        self.assertEqual((start['directory'], start['how']), (self.a, 'dir'))
        self.assertEqual(choice.chosen(), self.b)

    def test_open_is_that_directory_and_it_is_remembered(self):
        choice.choose(self.b)
        start = choice.starting_directory(opened=self.a)
        self.assertEqual((start['directory'], start['how']), (self.a, 'open'))
        self.assertEqual(choice.chosen(), self.a)

    def test_default_is_the_remembered_choice_and_the_named_directory_where_there_is_none(self):
        self.assertEqual(choice.starting_directory(default=self.a),
                         {'directory': self.a, 'how': 'default', 'fell_back': None})
        choice.choose(self.b)
        self.assertEqual(choice.starting_directory(default=self.a)['directory'], self.b)

    def test_a_choice_whose_directory_is_gone_falls_back_and_says_so_without_forgetting_it(self):
        gone = os.path.join(self.tmp.name, 'unmounted')
        choice.choose(gone)
        start = choice.starting_directory(default=self.a)
        self.assertEqual((start['directory'], start['fell_back']), (self.a, gone))
        self.assertEqual(choice.read()['open'], gone, 'the disk may be back at the next start')

    def test_no_option_is_the_directory_it_stands_in(self):
        self.assertIsNone(choice.starting_directory())

    def test_the_server_that_follows_a_switch_does_not_go_back(self):
        self.assertEqual(choice.restart_arguments(['python', '-X', 'utf8', 'main.py', '--open', '/a', '--test']),
                         ['python', '-X', 'utf8', 'main.py', '--default-dir', '/a', '--test'])
        self.assertEqual(choice.restart_arguments(['python', 'main.py', '--open=/a']),
                         ['python', 'main.py', '--default-dir=/a'])
        same = ['python', 'main.py', '--default-dir', '/a', '--port', '5001']
        self.assertEqual(choice.restart_arguments(same), same)

    def test_main_py_takes_one_of_the_three_and_explains_them(self):
        import subprocess
        main = os.path.join(base.SERVER_DIR, 'main.py')
        said = subprocess.run([sys.executable, main, '--help'], capture_output=True, text=True, timeout=120)
        self.assertEqual(said.returncode, 0, said.stderr)
        for option in ('--dir', '--open', '--default-dir'):
            self.assertIn(option, said.stdout)
        both = subprocess.run([sys.executable, main, '--dir', self.a, '--open', self.b],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(both.returncode, 2)
        self.assertIn('not allowed with', both.stderr)


class WhatRestartsTheServerTests(InAScratchInstallation):
    def test_the_supervisor_and_the_server_agree_on_the_exit_code(self):
        self.assertEqual(deploy.RESTART_EXIT_CODE, choice.RESTART_EXIT_CODE)
        self.assertEqual(deploy.SUPERVISED_ENV, choice.SUPERVISED_ENV)
        self.assertNotIn(choice.RESTART_EXIT_CODE, (0, 1))

    def children(self, codes, **kwargs):
        counter = os.path.join(self.tmp.name, 'starts')
        child = ("import os, sys\n"
                 f"p = {counter!r}\n"
                 "try:\n    n = int(open(p).read().split()[0])\nexcept OSError:\n    n = 0\n"
                 f"open(p, 'w').write(str(n + 1) + ' ' + os.environ.get({choice.SUPERVISED_ENV!r}, 'no')"
                 " + ' ' + sys.argv[-1])\n"
                 f"sys.exit({list(codes)!r}[n])\n")
        waits = []
        result = deploy.supervise(sys.executable, ['-c', child, 'first'], sleep=waits.append, **kwargs)
        with open(counter) as f:
            return result, f.read().split(), waits

    def test_a_server_that_asks_to_be_started_again_is_at_once(self):
        result, (starts, supervised, _), waits = self.children([75, 75, 0])
        self.assertEqual((result, starts, waits), (0, '3', []))
        self.assertEqual(supervised, '1', 'the server is told that something will start it again')

    def test_a_crash_after_a_switch_is_still_a_crash(self):
        result, (starts, _, _), waits = self.children([75, 1, 0])
        self.assertEqual((result, starts, len(waits)), (0, '3', 1))

    def test_standalone_serve_starts_it_again_with_the_arguments_for_that(self):
        import standalone
        started = []

        class Server:
            def __init__(self, code):
                self.code = code

            def wait(self, timeout=None):
                return self.code

        def popen(command, env=None):
            started.append((command, env.get(choice.SUPERVISED_ENV)))
            return Server(75 if len(started) < 3 else 0)

        self.assertEqual(standalone._serve_until_stopped(['first'], ['again'], popen=popen), 0)
        # 'terminal': the System page tells a window from the service by it.
        self.assertEqual(started, [(['first'], 'terminal'), (['again'], 'terminal'), (['again'], 'terminal')])

    def test_standalone_serve_starts_a_crashed_server_again_but_not_one_that_was_stopped(self):
        import standalone

        class Server:
            def __init__(self, code):
                self.code = code

            def wait(self, timeout=None):
                if self.code == 'ctrl-c':
                    self.code = 1                 # what the interrupted server then exits with
                    raise KeyboardInterrupt
                return self.code

        def run(codes):
            started, waits = [], []

            def popen(command, env=None):
                started.append(command)
                return Server(codes[len(started) - 1])
            result = standalone._serve_until_stopped(['first'], ['again'], popen=popen, sleep=waits.append)
            return result, started, waits

        # Killed twice (the pause grows), then stopped on purpose.
        self.assertEqual(run([-9, 1, 0]), (0, [['first'], ['again'], ['again']], [5.0, 10.0]))
        # Ctrl+C in the window is the end, whatever the server exits with.
        self.assertEqual(run(['ctrl-c']), (1, [['first']], []))

    def test_what_a_service_a_launcher_and_a_pinned_server_are_started_with(self):
        main = os.path.join(deploy.SERVER, 'main.py')
        self.assertEqual(deploy.server_arguments('/d')[2:], [main, '--default-dir', '/d'])
        self.assertEqual(deploy.server_arguments('/d', how='open')[2:], [main, '--open', '/d'])
        self.assertEqual(deploy.server_arguments('/d', test=True, how='pin')[2:], [main, '--dir', '/d', '--test'])

    def test_installing_a_service_makes_its_directory_the_one_to_open(self):
        choice.choose(self.b)
        self.assertTrue(deploy.remember_experiment(self.a))
        self.assertEqual(choice.chosen(), self.a)

    def test_the_unit_shipped_and_the_container_start_switchable(self):
        with open(os.path.join(SCRIPTS, 'webdaq.service'), encoding='utf-8') as f:
            self.assertRegex(f.read(), r'(?m)^ExecStart=.*main\.py --default-dir ')
        with open(os.path.join(os.path.dirname(SCRIPTS), 'Dockerfile'), encoding='utf-8') as f:
            self.assertIn('"--default-dir", "/experiment"', f.read())
        with open(os.path.join(SCRIPTS, 'lunadaq'), encoding='utf-8') as f:
            text = f.read()
        self.assertIn('where="--open"', text)
        self.assertNotIn('main.py" --dir', text)


# ── What the pages see and do ────────────────────────────────────────────────

class InAnExperiment(InAScratchInstallation):
    """The service, with `a` as the experiment the server runs in."""

    def setUp(self):
        super().setUp()
        cwd = os.getcwd()
        os.chdir(self.a)
        self.addCleanup(os.chdir, cwd)
        self.addCleanup(experiments.configure, None, None)
        experiments.configure(None, None)


class DescribingTests(InAnExperiment):
    def runs(self, directory, *starts):
        con = sqlite3.connect(os.path.join(directory, 'app.db'))
        con.execute('CREATE TABLE run_metadata (run_number INTEGER, start_time DATETIME)')
        con.executemany('INSERT INTO run_metadata VALUES (?, ?)', list(enumerate(starts, 1)))
        con.commit()
        con.close()

    def test_the_current_one_is_put_on_the_list_and_comes_first(self):
        choice.remember(self.b)
        listed = experiments.listing()
        self.assertEqual([(e['name'], e['current']) for e in listed['experiments']], [('a', True), ('b', False)])
        self.assertEqual(listed['current']['directory'], self.a)
        self.assertEqual(listed['base'], self.tmp.name)
        self.assertTrue(listed['base_is_default'])

    def test_title_dates_runs_and_size(self):
        with open(os.path.join(self.b, 'conf', 'experiment.json'), 'w', encoding='utf-8') as f:
            json.dump({'title': '12C(p,g)13N  at LUNA'}, f)
        self.runs(self.b, '2026-03-01 10:00:00', '2026-03-09 22:30:00', '2026-03-04 08:00:00')
        os.makedirs(os.path.join(self.b, 'data', 'run1'))
        with open(os.path.join(self.b, 'data', 'run1', 'x.caendat'), 'wb') as f:
            f.write(b'\0' * 5000)
        told = experiments.describe(choice.remember(self.b, opened=False))
        self.assertEqual(told['title'], '12C(p,g)13N at LUNA')
        self.assertEqual((told['runs'], told['first_run'], told['last_run']),
                         (3, '2026-03-01 10:00:00', '2026-03-09 22:30:00'))
        self.assertGreaterEqual(told['size_bytes'], 5000)
        self.assertTrue(told['size_complete'])
        self.assertFalse(told['missing'])

    def test_one_never_started_or_damaged_or_gone_is_still_listed(self):
        with open(os.path.join(self.b, 'app.db'), 'w') as f:
            f.write('not a database')
        with open(os.path.join(self.b, 'conf', 'experiment.json'), 'w') as f:
            f.write('{broken')
        told = experiments.describe(choice.remember(self.b, opened=False))
        self.assertEqual((told['runs'], told['title'], told['missing']), (0, '', False))
        gone = experiments.describe({'directory': os.path.join(self.tmp.name, 'gone'), 'name': 'gone'})
        self.assertEqual((gone['missing'], gone['runs'], gone['size_bytes']), (True, 0, 0))

    def test_a_size_that_takes_too_long_is_at_least_this_much(self):
        for n in range(3):
            os.makedirs(os.path.join(self.b, 'data', f'run{n}'))
            with open(os.path.join(self.b, 'data', f'run{n}', 'x'), 'wb') as f:
                f.write(b'\0' * 100)
        ticks = iter(range(0, 1000, 1))
        told = experiments._size(self.b, clock=lambda: next(ticks))
        self.assertFalse(told['size_complete'])

    def test_reading_another_experiments_database_does_not_change_it(self):
        self.runs(self.b, '2026-03-01 10:00:00')
        before = os.stat(os.path.join(self.b, 'app.db')).st_mtime_ns
        experiments.describe(choice.remember(self.b, opened=False))
        self.assertEqual(os.stat(os.path.join(self.b, 'app.db')).st_mtime_ns, before)
        self.assertEqual(sorted(n for n in os.listdir(self.b) if n.startswith('app.db')), ['app.db'])


class CreatingTests(InAnExperiment):
    def test_a_new_experiment_is_a_directory_with_the_template_and_its_name_as_title(self):
        with open(os.path.join(self.a, 'conf', 'stats.json'), 'w', encoding='utf-8') as f:
            json.dump({'graphite_host': 'monitor.lab'}, f)
        with open(os.path.join(self.a, 'conf', 'settings.json'), 'w', encoding='utf-8') as f:
            json.dump({'run_number': 412}, f)
        site.save_template(os.path.join(self.a, 'conf'))
        made = experiments.create('  Carbon  burning 2027 ')
        directory = os.path.join(self.tmp.name, 'Carbon-burning-2027')
        self.assertEqual((made['directory'], made['name'], made['title']), (directory, 'Carbon burning 2027', 'Carbon burning 2027'))
        self.assertEqual(made['template'], ['stats.json'])
        for sub in ('conf', 'calib', 'data'):
            self.assertTrue(os.path.isdir(os.path.join(directory, sub)), sub)
        with open(os.path.join(directory, 'conf', 'stats.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f), {'graphite_host': 'monitor.lab'})
        self.assertFalse(os.path.exists(os.path.join(directory, 'conf', 'settings.json')),
                         'the boards and the run number are not the next experiment\'s')
        self.assertEqual((made['current'], made['last_opened'], made['runs']), (False, None, 0))
        self.assertEqual(choice.chosen(), None, 'making one does not open it')

    def test_the_title_is_one_the_experiment_description_reads(self):
        from app.services import experiment_info
        made = experiments.create('Carbon burning')
        os.chdir(made['directory'])
        self.assertEqual(experiment_info.load(create=False)['title'], 'Carbon burning')

    def test_never_into_a_directory_that_is_there(self):
        os.makedirs(os.path.join(self.tmp.name, 'old-data'))
        with open(os.path.join(self.tmp.name, 'old-data', 'precious'), 'w') as f:
            f.write('x')
        with self.assertRaises(experiments.ExperimentError) as refused:
            experiments.create('old data')
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, 'old-data')), ['precious'])
        experiments.create('twice')
        with self.assertRaises(experiments.ExperimentError):
            experiments.create('Twice')

    def test_a_name_cannot_leave_the_base_folder(self):
        for name, folder in (('../../etc/cron.d', 'etc-cron.d'), ('/abs/olute', 'abs-olute'),
                             ('..\\..\\windows', 'windows'), ('a/b', 'a-b'), ('Über Größe', 'Uber-Groe'),
                             ('x' * 80, 'x' * 60), ('.hidden', 'hidden'), ('trailing. ', 'trailing')):
            got = experiments.folder_name(experiments.check_name(name))
            self.assertRegex(got, r'^[A-Za-z0-9_][A-Za-z0-9._-]*$', name)
            if folder != 'Uber-Groe':
                self.assertEqual(got, folder, name)
        for name in ('', '   ', None, 5, ['a'], 'x' * 81, 'bell\x07', '...', '圧力', 'CON', 'nul', '///'):
            with self.assertRaises(experiments.ExperimentError, msg=repr(name)):
                experiments.folder_name(experiments.check_name(name))
        made = experiments.create('../../escape')
        self.assertEqual(os.path.dirname(made['directory']), self.tmp.name)

    def test_the_base_folder_can_be_set_and_is_made(self):
        base_folder = os.path.join(self.tmp.name, 'all', 'experiments')
        self.assertEqual(experiments.set_base(base_folder), base_folder)
        self.assertEqual(os.path.dirname(experiments.create('one')['directory']), base_folder)
        self.assertFalse(experiments.listing()['base_is_default'])
        for bad in ('', None, 5, 'relative/path', '   '):
            with self.assertRaises(experiments.ExperimentError, msg=repr(bad)):
                experiments.set_base(bad)
        blocked = os.path.join(self.tmp.name, 'a-file')
        with open(blocked, 'w') as f:
            f.write('x')
        with self.assertRaises(experiments.ExperimentError):
            experiments.set_base(os.path.join(blocked, 'under'))
        with mock.patch.dict(os.environ, {'WEBDAQ_EXPERIMENTS_DIR': self.b}):
            self.assertEqual(experiments.default_base(), self.b)

    def test_an_existing_folder_is_put_on_the_list_if_it_is_an_experiment(self):
        added = experiments.add_existing(self.b, 'Last year')
        self.assertEqual((added['name'], added['directory']), ('Last year', self.b))
        with self.assertRaises(experiments.ExperimentError) as again:
            experiments.add_existing(self.b + os.sep)
        self.assertEqual(again.exception.status, 409)
        empty = os.path.join(self.tmp.name, 'empty')
        os.makedirs(empty)
        for bad in (empty, os.path.join(self.tmp.name, 'nowhere'), 'relative', '', None, 7):
            with self.assertRaises(experiments.ExperimentError, msg=repr(bad)):
                experiments.add_existing(bad)


class ArchivingTests(InAnExperiment):
    def setUp(self):
        super().setUp()
        choice.remember(self.a)
        choice.remember(self.b, opened=False)
        self.b_id = experiments.ident(self.b)

    def test_archiving_hides_and_removes_nothing(self):
        with open(os.path.join(self.b, 'data', 'precious'), 'w') as f:
            f.write('x')
        self.assertTrue(experiments.set_archived(self.b_id, True)['archived'])
        self.assertTrue(os.path.isfile(os.path.join(self.b, 'data', 'precious')))
        listed = {e['name']: e['archived'] for e in experiments.listing()['experiments']}
        self.assertEqual(listed, {'a': False, 'b': True})
        self.assertFalse(experiments.set_archived(self.b_id, False)['archived'])

    def test_the_open_experiment_is_not_archived(self):
        with self.assertRaises(experiments.ExperimentError) as refused:
            experiments.set_archived(experiments.ident(self.a), True)
        self.assertEqual(refused.exception.status, 409)

    def test_nothing_here_deletes(self):
        self.assertEqual([n for n in dir(experiments) if 'delete' in n.lower() or 'remove' in n.lower()], [])
        with open(os.path.join(base.SERVER_DIR, 'app', 'routes', 'experiments.py'), encoding='utf-8') as f:
            self.assertNotIn("'DELETE'", f.read())

    def test_what_is_not_on_the_list_is_no_such_experiment(self):
        for ident in ('0' * 16, '', '../a', self.b, None, 5):
            with self.assertRaises(experiments.ExperimentError, msg=repr(ident)) as refused:
                experiments.set_archived(ident, True)
            self.assertEqual(refused.exception.status, 404)
        with self.assertRaises(experiments.ExperimentError):
            experiments.set_archived(self.b_id, 'yes')


class OpeningTests(InAnExperiment):
    def setUp(self):
        super().setUp()
        choice.remember(self.a)
        choice.remember(self.b, opened=False)
        self.b_id = experiments.ident(self.b)
        self.restarted = threading.Event()
        experiments.configure(self.restarted.set, None)

    def refused(self, ident=None, run_going=False):
        with self.assertRaises(experiments.ExperimentError) as refused:
            experiments.prepare_open(ident or self.b_id, run_going=run_going)
        self.assertEqual(refused.exception.status, 409)
        return str(refused.exception)

    def test_refused_while_a_run_is_going(self):
        self.assertIn('A run is going', self.refused(run_going=True))
        self.assertIsNone(choice.chosen())

    def test_refused_where_the_server_was_started_for_one_experiment(self):
        for reason in experiments.PINNED:
            experiments.configure(None, reason)
            self.assertEqual(experiments.switching(), {'possible': False, 'reason': reason,
                                                       'message': experiments.PINNED[reason]})
            self.assertEqual(self.refused(), experiments.PINNED[reason])
        self.assertIn('--dir', experiments.PINNED['pinned'])
        # What main.py can say is what the page can explain.
        with open(os.path.join(base.SERVER_DIR, 'main.py'), encoding='utf-8') as f:
            source = f.read()
        import re
        said = set(re.findall(r"return None, '([a-z_]+)'", source))
        self.assertEqual(said | {'not_serving'}, set(experiments.PINNED))
        # The pages never started the server, and no text may say they did.
        self.assertNotIn('launcher', experiments.PINNED)

    def test_refused_for_the_open_one_an_archived_one_and_one_that_is_gone(self):
        self.assertIn('already open', self.refused(experiments.ident(self.a)))
        experiments.set_archived(self.b_id, True)
        self.assertIn('archived', self.refused())
        experiments.set_archived(self.b_id, False)
        os.rename(self.b, self.b + '-moved')
        self.assertIn('not there', self.refused())

    def test_opening_writes_the_choice_then_restarts(self):
        entry = experiments.prepare_open(self.b_id, run_going=False)
        experiments.open_experiment(entry, delay=0)
        self.assertTrue(self.restarted.wait(10))
        self.assertEqual(choice.chosen(), self.b)

    def test_a_restart_that_cannot_begin_leaves_the_server_where_it_is(self):
        def broken():
            raise RuntimeError('no')
        experiments.configure(broken, None)
        failed = threading.Event()
        choice.choose(self.a)
        experiments.open_experiment(experiments.prepare_open(self.b_id, run_going=False), delay=0,
                                    on_failure=failed.set)
        self.assertTrue(failed.wait(10))
        self.assertEqual(choice.chosen(), self.a)


# ── The routes ───────────────────────────────────────────────────────────────

class RouteTests(access_base.InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.addCleanup(experiments.configure, None, None)
        experiments.configure(None, None)
        experiments._sizes.clear()
        # The list is the installation's, and the tests share one: start clean.
        try:
            os.remove(choice.path())
        except OSError:
            pass
        self.make('ana', 'admin')
        self.make('olga', 'operator')
        self.ana, self.olga = self.login('ana'), self.login('olga')
        self.other = tempfile.TemporaryDirectory()
        self.addCleanup(self.other.cleanup)
        self.client.put('/experiments/base', headers=self.ana, json={'directory': self.other.name})
        audit.refused_limit.clear()

    def create(self, name='Second'):
        response = self.client.post('/experiments', headers=self.ana, json={'name': name})
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()['experiment']

    def test_only_an_administrator_of_the_installation_manages_experiments(self):
        second = self.create()
        self.restrict(olga='admin')          # of this experiment: not enough
        for method, url, body in (('GET', '/experiments', None), ('POST', '/experiments', {'name': 'x'}),
                                  ('POST', '/experiments/existing', {'directory': self.other.name}),
                                  ('PUT', '/experiments/base', {'directory': self.other.name}),
                                  ('PATCH', f"/experiments/{second['id']}", {'archived': True}),
                                  ('POST', f"/experiments/{second['id']}/open", None)):
            response = self.client.open(url, method=method, headers=self.olga, json=body)
            self.assertEqual(response.status_code, 403, f'{method} {url}')
            self.assertEqual(self.client.open(url, method=method, json=body).status_code, 401)
        self.assertEqual(self.client.get('/experiments/current', headers=self.olga).status_code, 200)

    def test_the_name_of_the_open_experiment_is_for_everyone_who_may_open_it(self):
        self.client.put('/experiment/info', headers=self.olga, json={'title': 'Carbon burning'})
        told = self.client.get('/experiments/current', headers=self.olga).get_json()
        self.assertEqual(told['title'], 'Carbon burning')
        self.assertTrue(os.path.samefile(told['directory'], os.getcwd()))
        self.assertEqual(self.client.get('/me', headers=self.olga).get_json()['experiment']['title'], 'Carbon burning')

    def test_the_list_the_new_experiment_and_the_archive(self):
        second = self.create('Second one')
        listed = self.client.get('/experiments', headers=self.ana).get_json()
        self.assertEqual([(e['name'], e['current']) for e in listed['experiments']][1], ('Second one', False))
        self.assertTrue(listed['experiments'][0]['current'])
        self.assertEqual(listed['switching']['possible'], False)
        response = self.client.patch(f"/experiments/{second['id']}", headers=self.ana, json={'archived': True})
        self.assertTrue(response.get_json()['experiment']['archived'])
        response = self.client.patch(f"/experiments/{second['id']}", headers=self.ana, json={'name': 'Renamed'})
        self.assertEqual(response.get_json()['experiment']['name'], 'Renamed')
        self.assertTrue(os.path.isdir(second['directory']))
        self.assertEqual(self.client.delete(f"/experiments/{second['id']}", headers=self.ana).status_code, 405)

    def test_malformed_requests_are_refused_not_server_errors(self):
        second = self.create()
        for method, url, body in (
                ('POST', '/experiments', {}), ('POST', '/experiments', {'name': 7}),
                ('POST', '/experiments', {'name': ['a']}), ('POST', '/experiments', {'name': '///'}),
                ('POST', '/experiments/existing', {}), ('POST', '/experiments/existing', {'directory': 5}),
                ('POST', '/experiments/existing', {'directory': self.other.name, 'name': 9}),
                ('PUT', '/experiments/base', {}), ('PUT', '/experiments/base', {'directory': ['x']}),
                ('PUT', '/experiments/base', {'directory': 'relative'}),
                ('PATCH', f"/experiments/{second['id']}", {}),
                ('PATCH', f"/experiments/{second['id']}", {'archived': 'yes'}),
                ('PATCH', f"/experiments/{second['id']}", {'name': None})):
            response = self.client.open(url, method=method, headers=self.ana, json=body)
            self.assertEqual(response.status_code, 400, f'{method} {url} {body}: {response.get_json()}')
            self.assertIn('message', response.get_json())
        for ident in ('nothing', '0' * 16, '%2e%2e', 'a' * 5000):
            self.assertEqual(self.client.patch(f'/experiments/{ident}', headers=self.ana,
                                               json={'archived': True}).status_code, 404)
            self.assertEqual(self.client.post(f'/experiments/{ident}/open', headers=self.ana).status_code, 404)

    def test_opening_is_refused_by_a_pinned_server_and_while_a_run_is_going(self):
        from app.routes import experiment as run_routes
        second = self.create()
        url = f"/experiments/{second['id']}/open"
        experiments.configure(None, 'pinned')
        response = self.client.post(url, headers=self.ana)
        self.assertEqual(response.status_code, 409)
        self.assertIn('--dir', response.get_json()['message'])

        restarted = threading.Event()
        experiments.configure(restarted.set, None)
        with mock.patch.object(run_routes.daq_mgr, 'is_running', return_value=True):
            response = self.client.post(url, headers=self.ana)
        self.assertEqual(response.status_code, 409)
        self.assertIn('A run is going', response.get_json()['message'])
        self.assertFalse(restarted.is_set())
        self.assertIsNone(choice.chosen())
        self.assertFalse(run_routes._run_lock.locked(), 'a refusal leaves runs startable')

        # While a start or a stop holds the run, it waits its turn.
        with run_routes._run_lock:
            self.assertEqual(self.client.post(url, headers=self.ana).status_code, 409)

    def test_opening_restarts_the_server_and_no_run_can_start_meanwhile(self):
        from app.routes import experiment as run_routes
        second = self.create()
        restarted = threading.Event()
        experiments.configure(restarted.set, None)
        self.addCleanup(lambda: run_routes._run_lock.locked() and run_routes._run_lock.release())
        response = self.client.post(f"/experiments/{second['id']}/open", headers=self.ana)
        self.assertEqual(response.status_code, 202, response.get_json())
        self.assertTrue(response.get_json()['restarting'])
        self.assertTrue(restarted.wait(10))
        self.assertTrue(os.path.samefile(choice.chosen(), second['directory']))
        self.assertTrue(run_routes._run_lock.locked())
        self.assertEqual(self.client.post('/experiment/start_run', headers=self.ana).status_code, 409)

    def test_the_audit_trail_names_the_experiment(self):
        second = self.create('Second one')
        self.client.patch(f"/experiments/{second['id']}", headers=self.ana, json={'archived': True})
        self.client.post(f"/experiments/{second['id']}/open", headers=self.ana)
        summaries = [e['summary'] for e in audit.search('installation', audit.parse_filters({}))[0][:6]]
        self.assertIn('Made the new experiment Second one', summaries)
        self.assertIn('Archived the experiment Second one', summaries)
        self.assertIn('Opened the experiment Second one', summaries)        # refused: nothing restarts

    def test_the_list_is_backed_up_with_the_accounts(self):
        self.create()
        copy = backup.backup_experiment_list()
        self.assertEqual(os.path.dirname(copy), backup.accounts_backups_dir())
        with open(copy, encoding='utf-8') as f:
            self.assertEqual(len(json.load(f)['experiments']), 1)
        self.assertIsNone(backup.backup_experiment_list(), 'unchanged: no second copy')
        self.create('Third')
        self.assertIsNotNone(backup.backup_experiment_list())


if __name__ == '__main__':
    unittest.main()


class DiscoveringTests(InAnExperiment):
    """Settings → Experiments offers the experiments in the base folder that
    are not on the list; it adds none of them by itself."""

    runs = DescribingTests.runs

    def test_offers_the_ones_not_on_the_list_newest_first(self):
        self.runs(self.b, '2026-01-02 10:00:00', '2026-03-04 10:00:00')
        c = self.directory('c')
        self.runs(c, '2025-05-05 10:00:00')
        os.makedirs(os.path.join(self.tmp.name, 'photos'))           # not an experiment
        os.makedirs(os.path.join(self.tmp.name, '.hidden', 'data'))  # hidden: skipped
        with open(os.path.join(self.tmp.name, 'notes.txt'), 'w') as f:
            f.write('x')
        out = experiments.discover()
        self.assertTrue(out['readable'])
        self.assertFalse(out['partial'])
        # 'a' is the open one (and 'home' holds the installation, not an experiment).
        self.assertEqual([f['name'] for f in out['found']], ['b', 'c'])
        self.assertEqual(out['found'][0]['runs'], 2)
        self.assertEqual(experiments.listing()['experiments'][0]['name'], 'a')
        self.assertEqual(len(experiments.listing()['experiments']), 1, 'nothing was added')

    def test_one_on_the_list_is_not_offered_again(self):
        experiments.add_existing(self.b)
        self.assertEqual([f['name'] for f in experiments.discover()['found']], [])

    def test_a_slow_disk_gives_a_partial_answer(self):
        ticks = iter(range(0, 100, 3))
        out = experiments.discover(clock=lambda: next(ticks))
        self.assertTrue(out['partial'])

    def test_an_unreadable_base_is_said(self):
        choice.change(lambda state: state.update(base=os.path.join(self.tmp.name, 'nope')))
        self.assertEqual(experiments.discover()['readable'], False)
