"""
The System page (services/diagnostics.py, routes/diagnostics.py).

* Each line is green, amber, red or "unknown", with what was found and what to
  do; what cannot be checked says so instead of guessing.
* The disk: the forecast is made from the last runs, and needs enough of them;
  the warning threshold is a setting of the experiment.
* The run database: its version against the one the code expects, and an
  integrity check on demand.
* The log: warnings and errors, the same message counted once.
* The clocks: the server's against the browser's; nothing outside is asked.
* The acquisition's state is recovery.py's, with its actions — not a second
  opinion.
* Who sees what: everyone the state, operators the log lines and the actions,
  administrators the paths and the update check.
"""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app                                  # noqa: E402
from app.services import backup, diagnostics, recovery, updates   # noqa: E402
from app.utils.jwt_utils import generate_token              # noqa: E402

GB = 1024 ** 3
HEAD = 'f4a6d9c3b752'


class InADirectory(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.work = os.path.join(self._tmp.name, 'exp')
        os.makedirs(os.path.join(self.work, 'conf'))
        os.makedirs(os.path.join(self.work, 'data'))
        self._env = mock.patch.dict(os.environ, {
            'WEBDAQ_HOME': os.path.join(self._tmp.name, 'home'),
            'DATABASE_URL': 'sqlite:///' + os.path.join(self.work, 'app.db'),
            'WEBDAQ_LOG_FILE': os.path.join(self.work, 'server.log')})
        self._env.start()
        self._cwd = os.getcwd()
        os.chdir(self.work)
        diagnostics.forget()
        diagnostics._integrity.clear()
        diagnostics._size_cache.clear()

    def tearDown(self):
        os.chdir(self._cwd)
        self._env.stop()
        self._tmp.cleanup()
        diagnostics.forget()

    def database(self, revision=HEAD, runs=()):
        with sqlite3.connect(os.path.join(self.work, 'app.db')) as connection:
            connection.execute('CREATE TABLE IF NOT EXISTS alembic_version (version_num TEXT)')
            connection.execute('DELETE FROM alembic_version')
            if revision:
                connection.execute('INSERT INTO alembic_version VALUES (?)', (revision,))
            connection.execute('CREATE TABLE IF NOT EXISTS run_metadata (run_number INTEGER, start_time TEXT)')
            for number, started, size in runs:
                connection.execute('INSERT INTO run_metadata VALUES (?, ?)',
                                   (number, started.strftime('%Y-%m-%d %H:%M:%S.%f')))
                folder = os.path.join(self.work, 'data', f'run{number}')
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, 'data.bin'), 'wb') as f:
                    f.truncate(size)

    def usage(self, free_gb, total_gb=1000):
        Usage = type('Usage', (), {})
        usage = Usage()
        usage.free, usage.total, usage.used = int(free_gb * GB), total_gb * GB, int((total_gb - free_gb) * GB)
        return mock.patch('shutil.disk_usage', return_value=usage)


class Disk(InADirectory):
    def test_the_forecast_is_free_space_over_the_rate_of_the_last_runs(self):
        now = 1_000_000.0
        runs = [{'run': 2, 'started': now - 86400, 'bytes': 30 * GB},
                {'run': 1, 'started': now - 2 * 86400, 'bytes': 30 * GB}]
        # 60 GB in two days is 30 GB a day: 300 GB free last ten days.
        self.assertAlmostEqual(diagnostics.forecast_days(300 * GB, runs, now), 10.0)

    def test_no_forecast_without_enough_to_go_on(self):
        now = 1_000_000.0
        one = [{'run': 1, 'started': now - 86400, 'bytes': GB}]
        self.assertIsNone(diagnostics.forecast_days(GB, [], now))
        self.assertIsNone(diagnostics.forecast_days(GB, one, now))
        self.assertIsNone(diagnostics.forecast_days(None, one * 2, now))
        # Runs that wrote nothing, runs of last year, runs of the last minutes.
        self.assertIsNone(diagnostics.forecast_days(GB, [dict(one[0], bytes=0)] * 3, now))
        self.assertIsNone(diagnostics.forecast_days(GB, [dict(one[0], started=now - 90 * 86400)] * 3, now))
        self.assertIsNone(diagnostics.forecast_days(GB, [dict(one[0], started=now - 60)] * 3, now))

    def test_plenty_of_room_is_green_and_says_there_is_no_forecast(self):
        with self.usage(500):
            found = diagnostics.check_disk('.')
        self.assertEqual(found['status'], diagnostics.OK)
        self.assertIn('500.0 GB free', found['summary'])
        self.assertIn('No forecast', found['summary'])
        self.assertEqual(found['advice'], '')
        self.assertIsNone(found['forecast_days'])

    def test_below_the_threshold_is_amber_and_far_below_is_red(self):
        with self.usage(15):
            self.assertEqual(diagnostics.check_disk('.')['status'], diagnostics.WARN)
        with self.usage(4):
            found = diagnostics.check_disk('.')
        self.assertEqual(found['status'], diagnostics.BAD)
        self.assertIn('free space', found['advice'])

    def test_the_threshold_is_a_setting(self):
        self.assertEqual(diagnostics.load_settings()['disk_warning_gb'], diagnostics.DEFAULT_DISK_WARNING_GB)
        diagnostics.save_settings({'disk_warning_gb': 200})
        with open(os.path.join('conf', 'diagnostics.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f), {'disk_warning_gb': 200.0})
        with self.usage(150):
            self.assertEqual(diagnostics.check_disk('.')['status'], diagnostics.WARN)
        diagnostics.save_settings({'disk_warning_gb': 1})
        with self.usage(150):
            self.assertEqual(diagnostics.check_disk('.')['status'], diagnostics.OK)

    def test_a_setting_that_is_not_one_is_refused_and_a_damaged_file_is_the_default(self):
        for bad in (None, [], {}, {'disk_warning_gb': 'much'}, {'disk_warning_gb': True}, {'disk_warning_gb': 0},
                    {'disk_warning_gb': -5}, {'disk_warning_gb': 1e9}, {'disk_warning_gb': float('nan')}):
            with self.assertRaises(diagnostics.DiagnosticsError, msg=bad):
                diagnostics.save_settings(bad)
        for content in ('{', '[]', '{"disk_warning_gb": "x"}', '{"disk_warning_gb": true}', '{"disk_warning_gb": -1}'):
            with open(os.path.join('conf', 'diagnostics.json'), 'w', encoding='utf-8') as f:
                f.write(content)
            self.assertEqual(diagnostics.load_settings()['disk_warning_gb'], diagnostics.DEFAULT_DISK_WARNING_GB)

    def test_a_disk_that_fills_within_days_is_said_with_the_number(self):
        now = datetime.utcnow()
        self.database(runs=[(1, now - timedelta(days=2), 2 * 1024 * 1024), (2, now - timedelta(days=1), 2 * 1024 * 1024)])
        runs = diagnostics.recent_runs('.')
        self.assertEqual([r['run'] for r in runs], [2, 1])
        self.assertEqual([r['bytes'] for r in runs], [2 * 1024 * 1024] * 2)
        # 4 MB in two days; with 6 MB free that is three days.
        with self.usage(6 / 1024):
            diagnostics.save_settings({'disk_warning_gb': 0.1})
            found = diagnostics.check_disk('.')
        self.assertAlmostEqual(found['forecast_days'], 3.0, places=1)
        self.assertIn('full in about 3 days', found['summary'])
        self.assertEqual(found['status'], diagnostics.BAD)      # far below 0.1 GB as well

    def test_a_disk_that_cannot_be_read_is_unknown(self):
        with mock.patch('shutil.disk_usage', side_effect=OSError('not mounted')):
            found = diagnostics.check_disk('.')
        self.assertEqual(found['status'], diagnostics.UNKNOWN)
        self.assertIn('not mounted', found['summary'])


class Database(InADirectory):
    def test_the_expected_version_is_the_newest_migration(self):
        self.assertEqual(diagnostics.expected_revision(), HEAD)
        self.assertIsNone(diagnostics.expected_revision(os.path.join(self.work, 'nowhere')))

    def test_a_database_at_the_expected_version_is_green(self):
        self.database()
        found = diagnostics.check_database('.')
        self.assertEqual(found['status'], diagnostics.OK)
        self.assertEqual(found['details']['Version'], HEAD)

    def test_one_behind_is_red_and_says_to_restart(self):
        self.database(revision='e2f8c5b17a40')
        found = diagnostics.check_database('.')
        self.assertEqual(found['status'], diagnostics.BAD)
        self.assertIn('e2f8c5b17a40', found['summary'])
        self.assertIn('Restart the server', found['advice'])

    def test_no_database_yet_is_unknown_and_a_file_that_is_not_one_is_red(self):
        self.assertEqual(diagnostics.check_database('.')['status'], diagnostics.UNKNOWN)
        with open('app.db', 'w', encoding='utf-8') as f:
            f.write('this is not a database, and it is long enough to be read as one page ' * 20)
        found = diagnostics.check_database('.')
        self.assertEqual(found['status'], diagnostics.BAD)
        self.assertIn('backup', found['advice'])

    def test_the_integrity_check_is_run_on_demand_and_remembered(self):
        self.database()
        self.assertIn('Not run', diagnostics.check_database('.')['details']['Integrity check'])
        result = diagnostics.integrity_check(diagnostics.database_file('.'))
        self.assertEqual((result['ok'], result['message']), (True, 'No damage found.'))
        self.assertIn('No damage found', diagnostics.check_database('.')['details']['Integrity check'])
        missing = diagnostics.integrity_check(os.path.join(self.work, 'none.db'))
        self.assertIsNone(missing['ok'])
        with open('broken.db', 'w', encoding='utf-8') as f:
            f.write('not a database ' * 200)
        self.assertFalse(diagnostics.integrity_check('broken.db')['ok'])

    def test_damage_found_by_the_check_turns_the_line_red(self):
        self.database()
        path = os.path.abspath(diagnostics.database_file('.'))
        diagnostics._integrity[path] = {'ok': False, 'message': 'row 3 missing from index', 'checked_at': 'now'}
        found = diagnostics.check_database('.')
        self.assertEqual(found['status'], diagnostics.BAD)
        self.assertIn('row 3 missing', found['summary'])


class Log(InADirectory):
    LINES = [
        '2026-11-30 14:00:00,000 INFO:app:Serving',
        '2026-11-30 14:00:01,000 WARNING:app.graphite:Graphite did not answer in 2.0 s',
        '2026-11-30 14:00:02,000 WARNING:app.graphite:Graphite did not answer in 2.5 s',
        '2026-11-30 14:00:03,000 ERROR:app.daq:Board 1 raised FAIL',
        'Traceback (most recent call last):',
        '  File "x.py", line 1',
        '2026-11-30 14:00:04,000 WARNING:app.graphite:Graphite did not answer in 9 s',
        'ERROR:app.launcher:a line as a console prints it',
    ]

    def test_repeated_messages_are_counted_once_newest_first(self):
        groups = diagnostics.group_log('\n'.join(self.LINES))
        self.assertEqual([(g['level'], g['source'], g['count']) for g in groups],
                         [('ERROR', 'app.launcher', 1), ('WARNING', 'app.graphite', 3), ('ERROR', 'app.daq', 1)])
        graphite = groups[1]
        self.assertEqual((graphite['first'], graphite['last']), ('2026-11-30 14:00:01', '2026-11-30 14:00:04'))
        self.assertEqual(graphite['message'], 'Graphite did not answer in 9 s')
        self.assertIsNone(groups[0]['last'])           # no time on that line: none is invented

    def test_only_the_last_few_are_kept(self):
        text = '\n'.join(f'2026-11-30 14:00:00,000 ERROR:app.m{i}:message' for i in range(100))
        groups = diagnostics.group_log(text, limit=5)
        self.assertEqual([g['source'] for g in groups], ['app.m99', 'app.m98', 'app.m97', 'app.m96', 'app.m95'])

    def test_no_log_file_is_unknown(self):
        found = diagnostics.check_log()
        self.assertEqual(found['status'], diagnostics.UNKNOWN)
        self.assertEqual(found['entries'], [])

    def test_errors_of_the_last_hour_are_amber_older_ones_are_not(self):
        with open('server.log', 'w', encoding='utf-8') as f:
            f.write('\n'.join(self.LINES) + '\n')
        old = diagnostics.check_log()
        self.assertEqual(old['status'], diagnostics.OK)
        self.assertIn('earlier in the log', old['summary'])
        with open('server.log', 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S') + ',000 ERROR:app.daq:Board 2 raised FAIL\n')
        new = diagnostics.check_log()
        self.assertEqual(new['status'], diagnostics.WARN)
        # Board 1 and board 2 are one message; the count says how often.
        self.assertEqual(new['entries'][0]['count'], 2)
        self.assertEqual(diagnostics.check_log(with_lines=False)['entries'], [])

    def test_what_is_shown_of_the_log_is_scrubbed(self):
        with open('server.log', 'w', encoding='utf-8') as f:
            f.write('2026-11-30 14:00:03,000 ERROR:app.auth:refused Bearer wdq_0123456789abcdef_' + 'a' * 48 + '\n')
        entry = diagnostics.check_log()['entries'][0]
        self.assertNotIn('0123456789abcdef', entry['message'])
        self.assertIn('[removed]', entry['message'])


class Clock(unittest.TestCase):
    def test_two_clocks_that_agree_are_green(self):
        now = time.time()
        found = diagnostics.check_clock(now * 1000 - 2000, now)
        self.assertEqual(found['status'], diagnostics.OK)
        self.assertAlmostEqual(found['difference_s'], 2.0, places=3)

    def test_a_minute_apart_is_amber_and_an_hour_is_red(self):
        now = time.time()
        amber = diagnostics.check_clock((now - 90) * 1000, now)
        self.assertEqual(amber['status'], diagnostics.WARN)
        self.assertIn('ahead of', amber['summary'])
        red = diagnostics.check_clock((now + 3600) * 1000, now)
        self.assertEqual(red['status'], diagnostics.BAD)
        self.assertIn('behind', red['summary'])
        self.assertIn('DAQ computer first', red['advice'])

    def test_without_a_second_clock_it_is_unknown_not_fine(self):
        found = diagnostics.check_clock(None)
        self.assertEqual(found['status'], diagnostics.UNKNOWN)
        self.assertIsNone(found['difference_s'])

    def test_a_clock_that_was_never_set_is_red_by_itself(self):
        self.assertEqual(diagnostics.check_clock(None, now=86400 * 365)['status'], diagnostics.BAD)


class Backups(InADirectory):
    def test_none_yet_with_the_daily_backup_on_is_amber(self):
        found = diagnostics.check_backup('.')
        self.assertEqual(found['status'], diagnostics.WARN)
        self.assertIn('no backup', found['summary'])

    def test_a_fresh_backup_is_green_and_a_failed_one_is_red(self):
        self.database()
        made = backup.create('.', database=os.path.join(self.work, 'app.db'), kind='auto')
        self.assertTrue(made)
        found = diagnostics.check_backup('.')
        self.assertEqual(found['status'], diagnostics.OK, found)
        self.assertIn(made['name'], found['details']['Newest archive'])
        with mock.patch.object(backup, '_last_automatic', {'at': 'now', 'result': 'failed', 'error': 'disk full'}):
            failed = diagnostics.check_backup('.')
        self.assertEqual(failed['status'], diagnostics.BAD)
        self.assertIn('disk full', failed['summary'])

    def test_the_automatic_backup_notes_how_it_went(self):
        self.database()
        with mock.patch.object(backup, '_last_automatic', None):
            backup.automatic('.', os.path.join(self.work, 'app.db'))
            self.assertEqual(backup.last_automatic()['result'], 'written')
            backup.automatic('.', os.path.join(self.work, 'app.db'))
            self.assertEqual(backup.last_automatic()['result'], 'unchanged')
            backup.set_automatic(False, '.')
            backup.automatic('.', os.path.join(self.work, 'app.db'))
            self.assertEqual(backup.last_automatic()['result'], 'off')
            self.assertEqual(diagnostics.check_backup('.')['status'], diagnostics.WARN)

    def test_an_archive_that_cannot_be_read_is_red(self):
        os.makedirs('backups')
        with open(os.path.join('backups', 'backup-20261130T120000Z-auto.zip'), 'w', encoding='utf-8') as f:
            f.write('not a zip')
        found = diagnostics.check_backup('.')
        self.assertEqual(found['status'], diagnostics.BAD)
        self.assertIn('cannot be read', found['summary'])


class Updates(unittest.TestCase):
    def state(self, **fields):
        base = {'enabled': True, 'repository': 'o/r', 'running': 'v6.0', 'checked_at': 't', 'ok': True,
                'message': None, 'latest': 'v6.0', 'url': None, 'comparison': 'current'}
        return mock.patch.object(updates, 'status', return_value={**base, **fields})

    def test_each_answer_of_the_update_check(self):
        for fields, status, said in (
                ({}, diagnostics.OK, 'Up to date'),
                ({'latest': 'v6.1', 'comparison': 'newer'}, diagnostics.WARN, 'A newer version is released: v6.1'),
                ({'enabled': False}, diagnostics.OK, 'switched off'),
                ({'ok': None, 'latest': None}, diagnostics.UNKNOWN, 'Not checked yet'),
                ({'ok': False, 'message': 'Could not check: no answer.'}, diagnostics.UNKNOWN, 'Could not check'),
                ({'comparison': 'unknown'}, diagnostics.UNKNOWN, 'cannot be compared')):
            with self.state(**fields):
                found = diagnostics.check_updates()
            self.assertEqual(found['status'], status, fields)
            self.assertIn(said, found['summary'])


class HowItWasStarted(unittest.TestCase):
    """The server is meant to run as a service: anything else is amber, with
    the command that installs one."""

    def start(self, reason, **environment):
        from app.services import experiments
        clean = {k: v for k, v in os.environ.items()
                 if k not in ('INVOCATION_ID', 'WEBDAQ_SUPERVISED', 'WEBDAQ_LAUNCHER_PID', 'LUNA_LAUNCHER_PID',
                              'container', 'WEBDAQ_PORT')}
        with mock.patch.dict(os.environ, {**clean, **environment}, clear=True), \
                mock.patch('os.path.exists', side_effect=lambda p: False if p == '/.dockerenv' else True), \
                mock.patch.object(experiments, 'switching',
                                  return_value={'possible': False, 'reason': reason, 'message': ''}):
            return diagnostics.check_start()

    def test_a_service_and_a_container_are_green(self):
        from app.utils import supervision
        for reason, environment, kind in (('pinned', {'WEBDAQ_SUPERVISED': 'service'}, 'service'),
                                          # A unit written by hand that runs main.py itself.
                                          ('pinned', {'INVOCATION_ID': 'abc'}, 'service'),
                                          (None, {'WEBDAQ_SUPERVISED': 'container'}, 'container'),
                                          ('pinned', {'container': 'podman'}, 'container')):
            with mock.patch.object(supervision, '_parent_is_systemd', return_value=True):
                found = self.start(reason, **environment)
            self.assertEqual(found['start']['kind'], kind)
            if os.name != 'nt':
                self.assertEqual(found['status'], diagnostics.OK, kind)
                self.assertEqual(found['advice'], '')
            self.assertNotIn('Install the service', found['admin'])

    def test_a_terminal_is_not_a_service_whatever_it_inherited(self):
        from app.utils import supervision
        # A desktop's terminal can hand INVOCATION_ID down: systemd did not start this.
        with mock.patch.object(supervision, '_parent_is_systemd', return_value=False):
            found = self.start('pinned', INVOCATION_ID='abc')
        self.assertEqual(found['start']['kind'], 'hand')

    def test_serve_in_a_window_and_lunadaq_are_restarted_but_amber(self):
        for marker, kind, said in (('terminal', 'terminal', 'window closes'),
                                   ('1', 'terminal', 'window closes'),      # a supervisor of an earlier version
                                   ('background', 'background', 'restart of the computer')):
            found = self.start(None, WEBDAQ_SUPERVISED=marker)
            self.assertEqual((found['start']['kind'], found['status']), (kind, diagnostics.WARN))
            self.assertIn(said, found['advice'])
            self.assertIn('service install', found['advice'])
            self.assertTrue(found['start']['can_restart'])

    def test_only_a_supervised_server_can_be_restarted_from_the_page(self):
        self.assertFalse(self.start('pinned')['start']['can_restart'])
        self.assertTrue(self.start('pinned', WEBDAQ_SUPERVISED='service')['start']['can_restart'])
        # A container without the supervisor: only its runtime knows.
        self.assertFalse(self.start('pinned', container='podman')['start']['can_restart'])

    def test_started_by_hand_is_amber_with_the_command_for_this_experiment(self):
        found = self.start('pinned', WEBDAQ_PORT='5010', TEST_FLAG='True')
        self.assertEqual((found['start']['kind'], found['status']), ('hand', diagnostics.WARN))
        command = found['admin']['Install the service']        # administrators: as it is typed
        self.assertIn('service install', command)
        self.assertIn(os.getcwd(), command)
        self.assertTrue(command.endswith('--test --port 5010'), command)
        # Everyone: the same command without the path of the DAQ computer.
        self.assertIn('service install <working directory> --test --port 5010', found['advice'])
        self.assertNotIn(os.getcwd(), found['advice'] + json.dumps(found['details']))
        self.assertIn('by hand', found['summary'])

    def test_the_command_follows_the_hardware_mode(self):
        found = self.start('no_directory', TEST_FLAG='')
        self.assertEqual((found['start']['kind'], found['status']), ('hand', diagnostics.WARN))
        self.assertNotIn('--test', found['admin']['Install the service'])

    def test_a_command_or_a_test_is_not_a_server_to_complain_about(self):
        found = self.start('not_serving')
        self.assertEqual(found['start']['kind'], 'none')
        if os.name != 'nt':
            self.assertEqual(found['status'], diagnostics.OK)

    def test_the_command_is_the_one_of_the_system(self):
        from app.utils import platform_hints as hints
        self.assertEqual(hints.service_install_command('/data/exp', system=hints.LINUX),
                         'python scripts/standalone.py service install /data/exp')
        self.assertEqual(hints.service_install_command('C:\\exp one', test=True, port=8080, system=hints.WINDOWS),
                         'webdaq service install "C:\\exp one" --test --port 8080')
        self.assertEqual(hints.service_install_command('/x', port=5001, system=hints.MACOS),
                         'python scripts/standalone.py service install /x')


class Whole(InADirectory):
    def test_a_check_that_breaks_says_so_and_the_others_answer(self):
        with mock.patch.object(diagnostics, 'check_disk', side_effect=RuntimeError('boom')):
            report = diagnostics.build('.', live=False)
        disk = next(i for i in report['items'] if i['id'] == 'disk')
        self.assertEqual(disk['status'], diagnostics.UNKNOWN)
        self.assertIn('boom', disk['summary'])
        self.assertGreater(len(report['items']), 8)

    def test_without_the_server_the_live_checks_are_unknown_and_say_why(self):
        report = diagnostics.build('.', live=False)
        by_id = {i['id']: i for i in report['items']}
        for ident in ('boards', 'current', 'metrics', 'start'):
            self.assertEqual(by_id[ident]['status'], diagnostics.UNKNOWN, ident)
        self.assertIn('not running', by_id['boards']['summary'])
        text = diagnostics.as_text(report)
        self.assertIn('[UNKNOWN] Boards', text)
        self.assertIn('What to do:', text)

    def test_red_beats_amber_beats_green_and_unknown_colours_nothing(self):
        self.assertEqual(diagnostics.worst(['ok', 'unknown']), 'ok')
        self.assertEqual(diagnostics.worst(['ok', 'warn', 'unknown']), 'warn')
        self.assertEqual(diagnostics.worst(['warn', 'bad', 'ok']), 'bad')
        self.assertEqual(diagnostics.worst([]), 'ok')

    def test_every_line_has_a_status_a_summary_and_advice_when_not_green(self):
        report = diagnostics.build('.', live=False)
        for entry in report['items']:
            self.assertIn(entry['status'], ('ok', 'warn', 'bad', 'unknown'), entry['id'])
            self.assertTrue(entry['summary'].strip(), entry['id'])
            self.assertIn(entry['group'], [g['id'] for g in report['groups']])
            if entry['status'] in ('warn', 'bad'):
                self.assertTrue(entry['advice'].strip(), f"{entry['id']} is {entry['status']} and says nothing to do")


class Live(InADirectory):
    """Inside the application, with simulated boards (TEST_FLAG)."""

    def setUp(self):
        super().setUp()
        self.app = create_app()
        with self.app.app_context():
            self.admin = {'Authorization': f'Bearer {generate_token(test_account())}'}
            self.operator = {'Authorization': f"Bearer {generate_token(test_account('operator'))}"}
            self.viewer = {'Authorization': f"Bearer {generate_token(test_account('viewer'))}"}
        self.client = self.app.test_client()
        with open('server.log', 'w', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S') + ',000 ERROR:app.daq:something failed\n')

    def actions(self, **changes):
        base = {name: {'name': name, 'label': spec['label'], 'description': spec['description'], 'ok': True,
                       'detail': 'fine', 'enabled': True, 'blocked_reason': ''}
                for name, spec in recovery._ACTIONS.items()}
        for name, change in changes.items():
            base[name].update(change)
        return mock.patch.object(recovery, 'actions', return_value=list(base.values()))

    def test_it_needs_a_session(self):
        for path in ('/diagnostics', '/diagnostics/summary'):
            self.assertEqual(self.client.get(path).status_code, 401)

    def test_what_recovery_reports_is_what_is_shown_with_its_action(self):
        with self.actions(current={'ok': False, 'detail': 'The beam-current monitor is not connected.'},
                          stats={'ok': False, 'detail': 'This run is saving data but no stats.csv is being written.'}):
            report = self.client.get('/diagnostics?fresh=1', headers=self.operator).get_json()
        by_id = {i['id']: i for i in report['items']}
        self.assertEqual(by_id['current']['status'], 'warn')
        self.assertEqual(by_id['current']['summary'], 'The beam-current monitor is not connected.')
        self.assertEqual(by_id['current']['action']['name'], 'current')
        self.assertEqual(by_id['current']['action']['label'], 'Reconnect the current monitor')
        self.assertEqual(by_id['stats']['status'], 'bad')
        self.assertEqual(by_id['stats']['action']['name'], 'stats')
        self.assertEqual(report['overall'], 'bad')

    def test_a_monitor_that_is_not_set_up_is_not_a_problem(self):
        with self.actions(current={'ok': False, 'detail': 'No beam-current monitor is configured.'}):
            report = self.client.get('/diagnostics?fresh=1', headers=self.operator).get_json()
        current = next(i for i in report['items'] if i['id'] == 'current')
        self.assertEqual(current['status'], 'unknown')
        self.assertIsNone(current['action'])

    def test_each_board_has_a_line_and_a_closed_link_is_red_with_the_way_to_reopen_it(self):
        daq = recovery._daq()
        boards = [{'id': '0', 'name': 'V1730', 'link_type': 'Optical'}, {'id': '1', 'name': 'V1725'}]
        links = {'0': {'connected': True, 'ready': True, 'failed': False},
                 '1': {'connected': False, 'ready': False, 'failed': False}}
        with mock.patch.object(daq, 'get_boards', return_value=boards), \
                mock.patch.object(daq, 'check_board_connectivity', return_value=links), \
                self.actions(boards={'ok': False, 'detail': 'Board(s) 1 are disconnected.'}):
            report = self.client.get('/diagnostics?fresh=1', headers=self.operator).get_json()
            summary = self.client.get('/diagnostics/summary', headers=self.viewer).get_json()
        by_id = {i['id']: i for i in report['items']}
        self.assertEqual(by_id['board-0']['status'], 'ok')
        self.assertEqual(by_id['board-1']['status'], 'bad')
        self.assertEqual(by_id['board-1']['title'], 'Board 1 (V1725)')
        self.assertEqual(by_id['board-1']['action']['name'], 'boards')
        self.assertIn('Reopen the boards', by_id['board-1']['advice'])
        self.assertEqual(by_id['board-1']['details']['Last failure'], 'none in the alert history')
        self.assertEqual((summary['overall'], summary['bad']), ('bad', 1))
        self.assertEqual(summary['problems'][0]['id'], 'board-1')

    def test_who_sees_what(self):
        full = self.client.get('/diagnostics?fresh=1', headers=self.admin).get_json()
        operator = self.client.get('/diagnostics', headers=self.operator).get_json()
        viewer = self.client.get('/diagnostics', headers=self.viewer).get_json()
        self.assertEqual((full['detail'], operator['detail'], viewer['detail']), ('full', 'operator', 'viewer'))
        ids = lambda report: {i['id'] for i in report['items']}
        self.assertIn('updates', ids(full))
        self.assertNotIn('updates', ids(operator))
        log = lambda report: next(i for i in report['items'] if i['id'] == 'log')
        self.assertTrue(log(full)['entries'] and log(operator)['entries'])
        self.assertEqual(log(viewer)['entries'], [])
        self.assertEqual(log(viewer)['status'], 'warn')                 # the state itself is not hidden
        self.assertTrue(any(i['admin'] for i in full['items']))
        self.assertFalse(any(i['admin'] for i in operator['items']))
        self.assertFalse(any(i['admin'] for i in viewer['items']))
        self.assertNotIn(self.work, json.dumps(operator))               # no path of the DAQ computer

    def test_a_token_reads_the_state_but_not_the_log_or_the_bundle(self):
        made = self.client.post('/me/tokens', json={'name': 'monitor', 'role': 'operator'}, headers=self.operator)
        self.assertEqual(made.status_code, 201, made.get_json())
        token = {'Authorization': f"Bearer {made.get_json()['token']}"}
        report = self.client.get('/diagnostics', headers=token)
        self.assertEqual(report.status_code, 200)
        self.assertEqual(next(i for i in report.get_json()['items'] if i['id'] == 'log')['entries'], [])
        self.assertEqual(self.client.get('/diagnostics/summary', headers=token).status_code, 200)
        self.assertEqual(self.client.post('/diagnostics/bundle', headers=token, json={}).status_code, 403)
        self.assertEqual(self.client.put('/diagnostics/settings', headers=token,
                                         json={'disk_warning_gb': 5}).status_code, 403)

    def test_the_clock_is_compared_with_the_one_that_asks(self):
        ahead = int((time.time() + 600) * 1000)
        report = self.client.get(f'/diagnostics?now={ahead}', headers=self.viewer).get_json()
        clock = next(i for i in report['items'] if i['id'] == 'clock')
        self.assertEqual(clock['status'], 'bad')
        self.assertAlmostEqual(clock['difference_s'], -600, delta=5)
        for nonsense in ('', 'abc', 'nan', '-5', '1e99', 'inf'):
            answer = self.client.get(f'/diagnostics?now={nonsense}', headers=self.viewer)
            self.assertEqual(answer.status_code, 200, nonsense)
            self.assertEqual(next(i for i in answer.get_json()['items'] if i['id'] == 'clock')['status'], 'unknown')
        # The header does not carry one reader's clock to all the others.
        self.assertNotIn('clock', [p['id'] for p in
                                   self.client.get('/diagnostics/summary', headers=self.viewer).get_json()['problems']])

    def test_the_threshold_is_changed_by_an_administrator_only(self):
        self.assertEqual(self.client.put('/diagnostics/settings', json={'disk_warning_gb': 5},
                                         headers=self.operator).status_code, 403)
        self.assertEqual(self.client.put('/diagnostics/settings', json={'disk_warning_gb': 5},
                                         headers=self.viewer).status_code, 403)
        saved = self.client.put('/diagnostics/settings', json={'disk_warning_gb': 5}, headers=self.admin)
        self.assertEqual((saved.status_code, saved.get_json()), (200, {'disk_warning_gb': 5.0}))
        disk = next(i for i in self.client.get('/diagnostics', headers=self.viewer).get_json()['items']
                    if i['id'] == 'disk')
        self.assertEqual(disk['settings'], {'disk_warning_gb': 5.0})
        for bad in ({'disk_warning_gb': 'x'}, {}, {'disk_warning_gb': None}, {'disk_warning_gb': -1}):
            answer = self.client.put('/diagnostics/settings', json=bad, headers=self.admin)
            self.assertEqual(answer.status_code, 400, bad)
            self.assertIn('message', answer.get_json())
        self.assertEqual(self.client.put('/diagnostics/settings', data='[1]', content_type='application/json',
                                         headers=self.admin).status_code, 400)

    def test_the_integrity_check_is_for_administrators_and_names_each_database(self):
        self.database()
        self.assertEqual(self.client.post('/diagnostics/database-check', headers=self.operator).status_code, 403)
        answer = self.client.post('/diagnostics/database-check', headers=self.admin)
        self.assertEqual(answer.status_code, 200)
        checked = {d['name']: d for d in answer.get_json()['databases']}
        self.assertEqual(checked['Run database']['ok'], True)
        self.assertIn('Accounts', checked)
        self.assertNotIn('path', checked['Run database'])

    def test_the_report_is_remembered_for_a_moment_so_that_headers_cost_nothing(self):
        with mock.patch.object(diagnostics, 'build', wraps=diagnostics.build) as built:
            for _ in range(5):
                self.client.get('/diagnostics/summary', headers=self.viewer)
            self.assertEqual(built.call_count, 1)
            self.client.get('/diagnostics?fresh=1', headers=self.viewer)
            self.assertEqual(built.call_count, 2)


if __name__ == '__main__':
    unittest.main()
