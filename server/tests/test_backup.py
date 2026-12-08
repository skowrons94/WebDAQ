"""
Backups of an experiment (app/services/backup.py), and getting one back.

* An archive holds the run database, conf/, calib/ and the small record files
  of each run — never raw data — and says so in a manifest with a checksum of
  every file.
* The database in it is a consistent one, whatever was being written.
* The settings that hold passwords can be left out.
* The newest seven automatic archives are kept; ones made by hand stay.
* A restore goes only into a new or empty directory, never follows a name out
  of it, refuses an archive that was changed, and is not "running".
* The routes are for administrators, and answer nonsense with a 4xx.
"""

import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app                                   # noqa: E402
from app.services import backup                              # noqa: E402
from app.services.backup import BackupError                  # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class InItsOwnExperiment(unittest.TestCase):
    """A scratch installation directory and a small experiment per test."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self._tmp.name, 'home')
        self.work = os.path.join(self._tmp.name, 'Li7-campaign')
        os.makedirs(self.work)
        os.chdir(self.work)
        self._env = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.home, 'WEBDAQ_VERSION': '9.9-test'})
        self._env.start()
        os.environ.pop('WEBDAQ_ACCOUNTS_DATABASE_URL', None)

        self.put('conf/settings.json', json.dumps({'running': True, 'run': 12, 'boards': []}))
        self.put('conf/elog_settings.json', json.dumps({'password': 'logbook secret'}))
        self.put('conf/telegram_settings.json', json.dumps({'token': 'bot secret'}))
        self.put('conf/boards/board0.json', '{"reg": 1}')
        self.put('calib/board0_ch0.json', '{"a": 1.5, "b": 0}')
        self.put('data/run11/metadata.json', '{"run": 11}')
        self.put('data/run11/roi.json', '{}')
        self.put('data/run11/current.txt', '0 1.0\n1 1.1\n')
        self.put('data/run11/stats.csv', 't,rate\n0,5\n')
        self.put('data/run11/run11.caendat', b'\x00' * 2048)
        self.put('data/run11/run11.h5', b'\x01' * 2048)
        self.put('data/run11/run11.root', b'\x02' * 2048)
        self.put('data/run12/metadata.json', '{"run": 12}')
        self.put('data/notes-of-someone.txt', 'not a run')
        self.database = os.path.join(self.work, 'app.db')
        with sqlite3.connect(self.database) as db:
            db.execute('CREATE TABLE run_metadata (run_number INTEGER, notes TEXT)')
            db.executemany('INSERT INTO run_metadata VALUES (?, ?)', [(11, 'first'), (12, 'second')])
        db.close()

    def tearDown(self):
        # Closed before the directory goes: clean-ups otherwise run after
        # tearDown, and Windows does not remove a file that is open.
        self.doCleanups()
        from app.services import metric_store
        metric_store.close_store()
        self._env.stop()
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def put(self, path, content):
        path = os.path.join(self.work, *path.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if isinstance(content, bytes):
            with open(path, 'wb') as f:
                f.write(content)
        else:
            # newline='\n': the same bytes on Windows, where text mode would write \r\n.
            with open(path, 'w', encoding='utf-8', newline='\n') as f:
                f.write(content)

    def archive(self, made):
        return os.path.join(self.work, 'backups', made['name'])

    def members(self, made):
        with zipfile.ZipFile(self.archive(made)) as z:
            return set(z.namelist())

    def manifest(self, made):
        with zipfile.ZipFile(self.archive(made)) as z:
            return json.loads(z.read('manifest.json'))

    def rewritten(self, made, change):
        """A copy of an archive with its members changed by `change(name, bytes)`
        (None drops one), and whatever `change` adds under the key None."""
        path = os.path.join(self._tmp.name, 'changed.zip')
        with zipfile.ZipFile(self.archive(made)) as old, zipfile.ZipFile(path, 'w') as new:
            for name in old.namelist():
                content = change(name, old.read(name))
                if content is not None:
                    new.writestr(name, content)
            for name, content in (change(None, b'') or {}).items():
                new.writestr(name, content)
        return path


class WhatIsInAnArchive(InItsOwnExperiment):
    def test_it_holds_the_database_the_settings_the_calibrations_and_the_run_records(self):
        made = backup.create(self.work)
        self.assertEqual(self.members(made), {
            'manifest.json', 'app.db',
            'conf/settings.json', 'conf/elog_settings.json', 'conf/telegram_settings.json',
            'conf/boards/board0.json', 'calib/board0_ch0.json',
            'data/run11/metadata.json', 'data/run11/roi.json', 'data/run11/current.txt',
            'data/run11/stats.csv', 'data/run12/metadata.json'})

    def test_the_saved_analyses_are_in_it_and_come_back(self):
        name = 'analysis/reports/' + 'a' * 32 + '.json'
        self.put(name, '{"id": "x"}')
        made = backup.create(self.work)
        self.assertIn(name, self.members(made))
        backup._checked_member(name)          # restorable: inside the experiment

    def test_raw_data_are_never_in_it(self):
        self.put('data/run12/sub/run12_0.caendat', b'\x00' * 10)
        names = self.members(backup.create(self.work))
        self.assertFalse([n for n in names if n.endswith(('.caendat', '.h5', '.root'))])

    def test_a_record_file_over_the_size_limit_is_left_out_and_said(self):
        self.put('data/run12/dump.txt', 'x' * 200)
        with mock.patch.object(backup, 'RECORD_MAX_BYTES', 100):
            made = backup.create(self.work)
        self.assertNotIn('data/run12/dump.txt', self.members(made))
        self.assertIn('data/run12/metadata.json', self.members(made))
        self.assertEqual(self.manifest(made)['records_too_large'], ['data/run12/dump.txt'])

    def test_the_manifest_says_what_the_archive_is(self):
        made = backup.create(self.work)
        manifest = self.manifest(made)
        # Without the trends: the format an earlier WebDAQ restores too.
        self.assertEqual(manifest['format'], backup.FORMAT_WITHOUT_TRENDS)
        self.assertEqual(manifest['experiment'], 'Li7-campaign')
        self.assertEqual(manifest['webdaq_version'], '9.9-test')
        self.assertEqual(manifest['kind'], 'manual')
        self.assertIs(manifest['includes_credentials'], True)
        self.assertIs(manifest['raw_data'], False)
        self.assertEqual(manifest['included'],
                         {'database': True, 'conf': 4, 'calib': 1, 'logbook': 0, 'analysis_reports': 0, 'runs': 2, 'run_files': 5})
        self.assertTrue(manifest['created'].endswith('+00:00'))

    def test_every_file_has_its_sha256_in_the_manifest(self):
        import hashlib
        made = backup.create(self.work)
        manifest = self.manifest(made)
        with zipfile.ZipFile(self.archive(made)) as z:
            self.assertEqual(set(manifest['files']), set(z.namelist()) - {'manifest.json'})
            for name, entry in manifest['files'].items():
                self.assertEqual(entry['sha256'], hashlib.sha256(z.read(name)).hexdigest(), name)
                self.assertEqual(entry['size'], len(z.read(name)), name)

    def test_an_experiment_without_a_database_yet_is_backed_up_and_says_so(self):
        os.unlink(self.database)
        made = backup.create(self.work)
        self.assertNotIn('app.db', self.members(made))
        self.assertIs(self.manifest(made)['included']['database'], False)
        self.assertFalse(os.path.exists(self.database))

    def test_two_made_in_the_same_second_are_two_archives(self):
        first, second = backup.create(self.work), backup.create(self.work)
        self.assertNotEqual(first['name'], second['name'])
        self.assertEqual(len(backup.list_backups(self.work)), 2)

    def test_nothing_is_left_behind_next_to_the_archive(self):
        made = backup.create(self.work)
        self.assertEqual(os.listdir(os.path.join(self.work, 'backups')), [made['name']])

    @unittest.skipUnless(os.name == 'posix', 'permission bits are POSIX')
    def test_the_archive_is_readable_by_its_owner_only(self):
        made = backup.create(self.work)
        self.assertEqual(os.stat(self.archive(made)).st_mode & 0o777, 0o600)

    def test_what_is_not_a_database_is_refused_with_words(self):
        with open(self.database, 'wb') as f:
            f.write(b'this is not sqlite' * 100)
        with self.assertRaises(BackupError):
            backup.create(self.work)
        self.assertEqual(os.listdir(os.path.join(self.work, 'backups')), [])


class TheDatabaseCopy(InItsOwnExperiment):
    def test_it_is_a_consistent_database_while_rows_are_being_written(self):
        # Rows are written in pairs, each pair in one transaction: a copy that
        # is a snapshot holds an even number of them and passes SQLite's own
        # check, however the copying and the writing interleave.
        stop = threading.Event()
        failures = []

        def writer():
            try:
                db = sqlite3.connect(self.database, timeout=30)
                n = 100
                while not stop.is_set():
                    with db:
                        db.execute('INSERT INTO run_metadata VALUES (?, ?)', (n, 'x' * 2000))
                        db.execute('INSERT INTO run_metadata VALUES (?, ?)', (n + 1, 'y' * 2000))
                    n += 2
                    # A server writes often, not without pause: a writer that
                    # never lets go only makes the copy wait its turn.
                    stop.wait(0.002)
                db.close()
            except Exception as e:           # reported by the assertion below
                failures.append(e)

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            archives = [backup.create(self.work) for _ in range(5)]
        finally:
            stop.set()
            thread.join()
        self.assertEqual(failures, [])
        counts = []
        for i, made in enumerate(archives):
            copy = os.path.join(self._tmp.name, f'copy{i}.db')
            with zipfile.ZipFile(self.archive(made)) as z, open(copy, 'wb') as f:
                f.write(z.read('app.db'))
            db = sqlite3.connect(copy)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            count = db.execute('SELECT COUNT(*) FROM run_metadata').fetchone()[0]
            db.close()
            self.assertEqual(count % 2, 0, 'half a transaction was copied')
            counts.append(count)
        self.assertEqual(counts, sorted(counts))
        self.assertGreater(counts[-1], 2, 'nothing was written during the copies')

    def test_the_copy_holds_the_rows(self):
        made = backup.create(self.work)
        copy = os.path.join(self._tmp.name, 'copy.db')
        with zipfile.ZipFile(self.archive(made)) as z, open(copy, 'wb') as f:
            f.write(z.read('app.db'))
        db = sqlite3.connect(copy)
        self.assertEqual(db.execute('SELECT notes FROM run_metadata ORDER BY run_number').fetchall(),
                         [('first',), ('second',)])
        db.close()


class Credentials(InItsOwnExperiment):
    def test_the_files_that_hold_passwords_can_be_left_out(self):
        # Their last good copies and set-aside copies hold the same secrets.
        copies = [f'{name}.bak' for name in backup.CREDENTIAL_FILES] + \
                 ['telegram_settings.json.unreadable-20260101-000000',
                  'set-aside/email_settings.json.unreadable-20260101-000000']
        for name in list(backup.CREDENTIAL_FILES) + copies:
            self.put(f'conf/{name}', '{"password": "secret"}')
        made = backup.create(self.work, with_credentials=False)
        names = self.members(made)
        for name in list(backup.CREDENTIAL_FILES) + copies:
            self.assertNotIn(f'conf/{name}', names)
        self.assertIn('conf/settings.json', names)
        manifest = self.manifest(made)
        self.assertIs(manifest['includes_credentials'], False)
        self.assertEqual(sorted(manifest['credentials_left_out']), sorted(list(backup.CREDENTIAL_FILES) + copies))
        with open(self.archive(made), 'rb') as f:
            self.assertNotIn(b'secret', f.read())

    def test_the_list_says_which_archives_are_without_them(self):
        backup.create(self.work, with_credentials=False)
        backup.create(self.work)
        self.assertEqual([b['includes_credentials'] for b in backup.list_backups(self.work)], [True, False])

    def test_true_or_false_and_nothing_else(self):
        for bad in ('no', 0, None, []):
            with self.assertRaises(BackupError, msg=bad):
                backup.create(self.work, with_credentials=bad)


class Retention(InItsOwnExperiment):
    def automatic_with_a_change(self, i):
        self.put('conf/note.json', json.dumps({'i': i}))
        return backup.automatic(self.work)

    def test_the_newest_seven_automatic_ones_are_kept(self):
        made = [self.automatic_with_a_change(i)['backup'] for i in range(10)]
        self.assertTrue(all(made))
        kept = [b['name'] for b in backup.list_backups(self.work)]
        self.assertEqual(kept, list(reversed(made[-7:])))

    def test_the_ones_made_by_hand_are_kept_until_removed(self):
        manual = [backup.create(self.work)['name'] for _ in range(3)]
        for i in range(9):
            self.automatic_with_a_change(i)
        names = [b['name'] for b in backup.list_backups(self.work)]
        for name in manual:
            self.assertIn(name, names)
        self.assertEqual(sum(1 for b in backup.list_backups(self.work) if b['kind'] == 'auto'), 7)

    def test_an_automatic_backup_of_what_did_not_change_is_not_made(self):
        first = backup.automatic(self.work)
        again = backup.automatic(self.work)
        self.assertTrue(first['backup'])
        self.assertIsNone(again['backup'])
        self.assertEqual(len(backup.list_backups(self.work)), 1)

    def test_a_new_row_in_the_database_is_a_change(self):
        backup.automatic(self.work)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO run_metadata VALUES (13, 'third')")
        db.close()
        self.assertTrue(backup.automatic(self.work)['backup'])

    def test_an_archive_without_passwords_does_not_stand_in_for_a_full_one(self):
        backup.create(self.work, with_credentials=False)
        self.assertTrue(backup.automatic(self.work)['backup'])

    def test_a_backup_that_cannot_be_made_does_not_raise(self):
        with mock.patch.object(backup, 'create', side_effect=RuntimeError('disk on fire')), \
                self.assertLogs('app.services.backup', level='ERROR'):
            self.assertIsNone(backup.automatic(self.work)['backup'])

    def test_an_automatic_one_is_not_removed_by_hand(self):
        name = backup.automatic(self.work)['backup']
        with self.assertRaises(BackupError):
            backup.delete(name, self.work)
        self.assertEqual(len(backup.list_backups(self.work)), 1)

    def test_one_made_by_hand_is(self):
        name = backup.create(self.work)['name']
        backup.delete(name, self.work)
        self.assertEqual(backup.list_backups(self.work), [])

    def test_only_a_backup_can_be_named(self):
        self.put('backups/secret.txt', 'x')
        for bad in ('../conf/settings.json', 'secret.txt', '', None, 5, 'backup-x-manual.zip',
                    '..', 'backup-20260101T000000Z-manual.zip/..'):
            with self.assertRaises(BackupError, msg=bad):
                backup.path_of(bad, self.work)
            with self.assertRaises(BackupError, msg=bad):
                backup.delete(bad, self.work)
        self.assertTrue(os.path.exists(os.path.join(self.work, 'backups', 'secret.txt')))

    def test_the_daily_thread_backs_up_at_once_and_again_after_the_interval(self):
        calls = []
        seen = threading.Event()

        def record(directory, database):
            calls.append((directory, database))
            if len(calls) >= 3:
                seen.set()

        with mock.patch.object(backup, 'automatic', side_effect=record):
            thread = backup.start_automatic(self.work, database='x.db', interval_s=0.01)
            try:
                self.assertTrue(thread.daemon)
                self.assertTrue(seen.wait(10))
            finally:
                backup.stop_automatic()
                thread.join(10)
        self.assertEqual(calls[0], (self.work, 'x.db'))


class TheAccounts(InItsOwnExperiment):
    def accounts(self, rows):
        os.makedirs(self.home, exist_ok=True)
        with sqlite3.connect(os.path.join(self.home, 'accounts.db')) as db:
            db.execute('CREATE TABLE IF NOT EXISTS user (name TEXT)')
            db.executemany('INSERT INTO user VALUES (?)', [(r,) for r in rows])
        db.close()

    def copies(self):
        folder = os.path.join(self.home, 'backups')
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def test_they_are_copied_into_the_installation_directory(self):
        self.accounts(['ana'])
        done = backup.automatic(self.work)
        self.assertEqual(os.path.dirname(done['accounts']), os.path.join(self.home, 'backups'))
        db = sqlite3.connect(done['accounts'])
        self.assertEqual(db.execute('SELECT name FROM user').fetchall(), [('ana',)])
        db.close()

    def test_the_newest_seven_copies_are_kept_and_an_unchanged_one_is_not_made(self):
        for i in range(10):
            self.accounts([f'user{i}'])
            self.assertTrue(backup.backup_accounts())
        self.assertIsNone(backup.backup_accounts())
        self.assertEqual(len(self.copies()), 7)
        newest = sqlite3.connect(os.path.join(self.home, 'backups', self.copies()[-1]))
        self.assertEqual(newest.execute('SELECT COUNT(*) FROM user').fetchone()[0], 10)
        newest.close()

    def test_an_installation_without_accounts_yet_has_nothing_copied(self):
        self.assertIsNone(backup.backup_accounts())
        self.assertFalse(os.path.exists(os.path.join(self.home, 'accounts.db')))

    @unittest.skipUnless(os.name == 'posix', 'permission bits are POSIX')
    def test_the_copies_are_private(self):
        self.accounts(['ana'])
        path = backup.backup_accounts()
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)

    def test_the_accounts_are_not_in_the_experiment_archive(self):
        self.accounts(['ana'])
        self.assertFalse([n for n in self.members(backup.create(self.work)) if 'accounts' in n])


class Verifying(InItsOwnExperiment):
    def test_an_archive_as_written_is_intact(self):
        made = backup.create(self.work)
        self.assertEqual(backup.verify(self.archive(made))['experiment'], 'Li7-campaign')

    def test_a_changed_file_is_noticed(self):
        made = backup.create(self.work)
        changed = self.rewritten(made, lambda name, content:
                                 b'{"run": 99}' if name == 'data/run11/metadata.json' else content)
        with self.assertRaisesRegex(BackupError, 'data/run11/metadata.json'):
            backup.verify(changed)

    def test_a_missing_file_is_noticed(self):
        made = backup.create(self.work)
        changed = self.rewritten(made, lambda name, content: None if name == 'app.db' else content)
        with self.assertRaisesRegex(BackupError, 'missing'):
            backup.verify(changed)

    def test_a_file_the_manifest_does_not_list_is_noticed(self):
        made = backup.create(self.work)
        changed = self.rewritten(made, lambda name, content:
                                 {'conf/extra.json': '{}'} if name is None else content)
        with self.assertRaisesRegex(BackupError, 'does not list'):
            backup.verify(changed)

    def test_what_is_not_a_backup_is_refused_with_words(self):
        not_zip = os.path.join(self._tmp.name, 'x.zip')
        with open(not_zip, 'w') as f:
            f.write('hello')
        no_manifest = os.path.join(self._tmp.name, 'y.zip')
        with zipfile.ZipFile(no_manifest, 'w') as z:
            z.writestr('conf/settings.json', '{}')
        made = backup.create(self.work)
        cases = [not_zip, no_manifest, os.path.join(self._tmp.name, 'nowhere.zip')]
        for manifest in ('[]', '{"files": []}', 'not json', '{"format": 1}',
                         '{"format": "1", "files": {}}', '{"format": 99, "files": {}}',
                         '{"format": 1, "files": {"conf/a.json": "abc"}}',
                         '{"format": 1, "files": {"conf/a.json": {"sha256": 5}}}'):
            path = os.path.join(self._tmp.name, f'm{len(cases)}.zip')
            with zipfile.ZipFile(path, 'w') as z:
                z.writestr('manifest.json', manifest)
                z.writestr('conf/a.json', '{}')
            cases.append(path)
        truncated = os.path.join(self._tmp.name, 'short.zip')
        with open(self.archive(made), 'rb') as f, open(truncated, 'wb') as out:
            out.write(f.read()[:200])
        for path in cases + [truncated]:
            with self.assertRaises(BackupError, msg=path):
                backup.verify(path)


class Restoring(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.made = backup.create(self.work)
        self.target = os.path.join(self._tmp.name, 'restored')

    def read(self, *parts):
        with open(os.path.join(self.target, *parts), 'rb') as f:
            return f.read()

    def test_it_brings_back_the_database_the_settings_the_calibrations_and_the_records(self):
        done = backup.restore(self.archive(self.made), self.target)
        self.assertEqual(done['directory'], self.target)
        self.assertEqual(json.loads(self.read('calib', 'board0_ch0.json')), {'a': 1.5, 'b': 0})
        self.assertEqual(json.loads(self.read('conf', 'elog_settings.json')), {'password': 'logbook secret'})
        self.assertEqual(json.loads(self.read('conf', 'boards', 'board0.json')), {'reg': 1})
        self.assertEqual(self.read('data', 'run11', 'current.txt'), b'0 1.0\n1 1.1\n')
        self.assertEqual(json.loads(self.read('data', 'run12', 'metadata.json')), {'run': 12})
        db = sqlite3.connect(os.path.join(self.target, 'app.db'))
        self.assertEqual(db.execute('SELECT COUNT(*) FROM run_metadata').fetchone()[0], 2)
        db.close()
        self.assertFalse(os.path.exists(os.path.join(self.target, 'manifest.json')))

    def test_the_restored_experiment_is_not_running(self):
        backup.restore(self.archive(self.made), self.target)
        settings = json.loads(self.read('conf', 'settings.json'))
        self.assertIs(settings['running'], False)
        self.assertEqual(settings['run'], 12)

    def test_an_empty_directory_will_do(self):
        os.makedirs(self.target)
        backup.restore(self.archive(self.made), self.target)
        self.assertTrue(os.path.exists(os.path.join(self.target, 'app.db')))

    def test_a_directory_with_anything_in_it_is_refused_and_left_as_it_was(self):
        os.makedirs(self.target)
        with open(os.path.join(self.target, 'keep.txt'), 'w') as f:
            f.write('mine')
        with self.assertRaisesRegex(BackupError, 'not empty'):
            backup.restore(self.archive(self.made), self.target)
        self.assertEqual(os.listdir(self.target), ['keep.txt'])

    def test_the_experiment_itself_and_a_file_are_refused(self):
        with self.assertRaises(BackupError):
            backup.restore(self.archive(self.made), self.work)
        with self.assertRaises(BackupError):
            backup.restore(self.archive(self.made), self.database)
        for bad in ('', '   ', None):
            with self.assertRaises(BackupError, msg=bad):
                backup.restore(self.archive(self.made), bad)
        self.assertEqual(json.loads(open(os.path.join(self.work, 'conf', 'settings.json')).read())['running'], True)

    def test_a_tampered_archive_is_refused_and_nothing_is_written(self):
        changed = self.rewritten(self.made, lambda name, content:
                                 b'{"running": false, "run": 1}' if name == 'conf/settings.json' else content)
        with self.assertRaises(BackupError):
            backup.restore(changed, self.target)
        self.assertFalse(os.path.exists(self.target))

    def slipping(self, member):
        """An archive whose manifest honestly lists a member with this name."""
        import hashlib
        content = b'owned'
        path = os.path.join(self._tmp.name, 'slip.zip')
        with zipfile.ZipFile(path, 'w') as z:
            z.writestr(member, content)
            z.writestr('manifest.json', json.dumps({
                'format': 1, 'files': {member: {'sha256': hashlib.sha256(content).hexdigest(), 'size': 5}}}))
        return path

    def test_a_name_that_leads_out_of_the_directory_is_refused(self):
        outside = os.path.join(self._tmp.name, 'escaped.txt')
        for member in ('../escaped.txt', 'conf/../../escaped.txt', 'data/run1/../../../escaped.txt',
                       '/tmp/escaped.txt', outside.replace(os.sep, '/'), 'conf\\..\\..\\escaped.txt',
                       'C:/escaped.txt', 'conf/C:escaped.txt', 'conf//escaped.txt', 'conf/./x.json',
                       'escaped.txt', 'backups/x.zip', 'server/main.py', 'data/escaped.txt', 'conf'):
            with self.assertRaises(BackupError, msg=member):
                backup.restore(self.slipping(member), self.target)
            self.assertFalse(os.path.exists(self.target), member)
            self.assertFalse(os.path.exists(outside), member)

    def test_an_archive_without_credentials_restores_without_them(self):
        made = backup.create(self.work, with_credentials=False)
        backup.restore(self.archive(made), self.target)
        self.assertFalse(os.path.exists(os.path.join(self.target, 'conf', 'elog_settings.json')))
        self.assertTrue(os.path.exists(os.path.join(self.target, 'conf', 'settings.json')))

    def test_a_restore_that_fails_half_way_leaves_nothing(self):
        with mock.patch.object(backup, '_mark_not_running', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(BackupError, 'disk full'):
                backup.restore(self.archive(self.made), self.target)
        self.assertFalse(os.path.exists(self.target))


class FromTheTerminal(InItsOwnExperiment):
    def run_script(self, *args, cwd=None):
        environment = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
        environment.pop('DATABASE_URL', None)      # the test run's own scratch database
        return subprocess.run([sys.executable, os.path.join(SERVER_DIR, 'scripts', 'backup.py'), *args],
                              cwd=cwd or self.work, env=environment, capture_output=True,
                              text=True, encoding='utf-8', timeout=120)

    def test_create_list_verify_and_restore(self):
        created = self.run_script('create', '--without-credentials')
        self.assertEqual(created.returncode, 0, created.stderr)
        (found,) = backup.list_backups(self.work)
        self.assertIs(found['includes_credentials'], False)
        self.assertIn('app.db', self.members(found))

        listed = self.run_script('list')
        self.assertIn(found['name'], listed.stdout)

        verified = self.run_script('verify', self.archive(found))
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertIn('intact', verified.stdout)

        target = os.path.join(self._tmp.name, 'restored')
        restored = self.run_script('restore', self.archive(found), target)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertTrue(os.path.exists(os.path.join(target, 'conf', 'settings.json')))

        again = self.run_script('restore', self.archive(found), target)
        self.assertEqual(again.returncode, 1)
        self.assertIn('not empty', again.stderr)
        self.assertNotIn('Traceback', again.stderr)

    def test_a_directory_that_is_not_an_experiment_is_not_backed_up(self):
        elsewhere = os.path.join(self._tmp.name, 'elsewhere')
        os.makedirs(elsewhere)
        result = self.run_script('create', cwd=elsewhere)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(os.listdir(elsewhere), [])


class RouteTests(InItsOwnExperiment):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.admin = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.operator = {'Authorization': f"Bearer {generate_token(test_account('operator'))}"}
            cls.viewer = {'Authorization': f"Bearer {generate_token(test_account('viewer'))}"}
        cls.client = cls.app.test_client()

    def make(self, **kwargs):
        response = self.client.post('/backups', headers=self.admin, **kwargs)
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        return response.get_json()['backup']

    def test_an_administrator_makes_lists_downloads_and_removes_one(self):
        made = self.make()
        self.assertEqual(made['kind'], 'manual')
        listed = self.client.get('/backups', headers=self.admin).get_json()
        self.assertEqual([b['name'] for b in listed['backups']], [made['name']])
        self.assertEqual(listed['keep_automatic'], 7)

        download = self.client.get(f"/backups/{made['name']}", headers=self.admin)
        self.assertEqual(download.status_code, 200)
        self.assertIn('attachment', download.headers['Content-Disposition'])
        with zipfile.ZipFile(io.BytesIO(download.data)) as z:
            self.assertIn('conf/settings.json', z.namelist())
            # The database the server is using: the test run's scratch one.
            self.assertIn('app.db', z.namelist())
        download.close()

        removed = self.client.delete(f"/backups/{made['name']}", headers=self.admin)
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.get_json()['backups'], [])

    def test_one_without_the_passwords_can_be_asked_for(self):
        made = self.make(json={'with_credentials': False})
        self.assertIs(made['includes_credentials'], False)
        self.assertNotIn('conf/elog_settings.json', self.members(made))

    def test_operators_viewers_and_strangers_get_nothing(self):
        name = self.make()['name']
        for who in (self.operator, self.viewer):
            self.assertEqual(self.client.get('/backups', headers=who).status_code, 403)
            self.assertEqual(self.client.get(f'/backups/{name}', headers=who).status_code, 403)
            self.assertEqual(self.client.post('/backups', headers=who).status_code, 403)
            self.assertEqual(self.client.delete(f'/backups/{name}', headers=who).status_code, 403)
        self.assertEqual(self.client.get('/backups').status_code, 401)
        self.assertEqual(self.client.get(f'/backups/{name}').status_code, 401)
        self.assertEqual(self.client.post('/backups').status_code, 401)
        self.assertEqual(self.client.delete(f'/backups/{name}').status_code, 401)
        self.assertEqual(len(backup.list_backups(self.work)), 1)

    def test_an_automatic_one_is_not_removed_from_the_page(self):
        name = backup.automatic(self.work)['backup']
        response = self.client.delete(f'/backups/{name}', headers=self.admin)
        self.assertEqual(response.status_code, 400)
        self.assertIn('message', response.get_json())

    def test_malformed_requests_are_answered_not_crashed_on(self):
        for body in ([1, 2], 'text', 5, {'with_credentials': 'no'}, {'with_credentials': None}):
            response = self.client.post('/backups', headers=self.admin, json=body)
            self.assertEqual(response.status_code, 400, body)
            self.assertIn('message', response.get_json())
        response = self.client.post('/backups', headers=self.admin, data='{not json',
                                    content_type='application/json')
        self.assertIn(response.status_code, (201, 400))
        self.assertEqual(self.client.get('/backups/backup-20260101T000000Z-manual.zip',
                                         headers=self.admin).status_code, 404)
        self.assertEqual(self.client.delete('/backups/backup-20260101T000000Z-manual.zip',
                                            headers=self.admin).status_code, 404)
        self.put('backups/notes.txt', 'x')
        for name in ('notes.txt', '..%2Fconf%2Fsettings.json', 'x.zip', '%00'):
            # (An encoded slash is a different address altogether: 404.)
            self.assertIn(self.client.get(f'/backups/{name}', headers=self.admin).status_code, (400, 404), name)
            self.assertIn(self.client.delete(f'/backups/{name}', headers=self.admin).status_code, (400, 404, 405), name)
        self.assertTrue(os.path.exists(os.path.join(self.work, 'backups', 'notes.txt')))
        self.assertTrue(os.path.exists(os.path.join(self.work, 'conf', 'settings.json')))

    def test_there_is_no_restore_over_http(self):
        name = self.make()['name']
        for method in (self.client.post, self.client.put, self.client.patch):
            self.assertIn(method(f'/backups/{name}', headers=self.admin, json={'directory': 'x'}).status_code,
                          (404, 405))
        self.assertIn(self.client.post('/backups/restore', headers=self.admin).status_code, (404, 405))


class TheTrends(InItsOwnExperiment):
    """metrics.db, the built-in store of rates and trends: left out unless a
    backup made by hand asks for it, because it is large and changes every
    second; what a run needs of it is in the run's own stats.csv."""

    def setUp(self):
        super().setUp()
        from app.services.metric_store import MetricStore
        self.now = 1_764_500_000
        self.store = MetricStore(os.path.join(self.work, 'metrics.db'), clock=lambda: self.now)
        self.store.add_many([('ancillary.rates.bo_0.ch_0.totalRate', 100.0 + i, self.now - 600 + i)
                             for i in range(600)])
        self.assertTrue(self.store.flush())

    def tearDown(self):
        # Before the directory goes (clean-ups run after tearDown, which is
        # too late on Windows: an open file cannot be removed there).
        self.store.close()
        super().tearDown()

    def test_they_are_not_in_a_backup_unless_asked_for(self):
        made = backup.create(self.work)
        self.assertNotIn('metrics.db', self.members(made))
        self.assertIs(made['includes_trends'], False)
        manifest = self.manifest(made)
        self.assertIs(manifest['includes_trends'], False)
        # Still an archive an earlier WebDAQ restores.
        self.assertEqual(manifest['format'], 1)

    def test_the_daily_backup_never_holds_them_and_is_still_skipped_when_nothing_changed(self):
        first = backup.automatic(self.work)
        self.assertTrue(first['backup'])
        self.store.add('ancillary.rates.bo_0.ch_0.totalRate', 5.0, self.now)
        self.store.flush()
        again = backup.automatic(self.work)
        self.assertIsNone(again['backup'])              # the trends changing is not a change
        (only,) = backup.list_backups(self.work)
        self.assertNotIn('metrics.db', self.members(only))

    def test_asked_for_they_are_a_database_and_restore_as_one(self):
        made = backup.create(self.work, with_trends=True)
        self.assertIn('metrics.db', self.members(made))
        self.assertIs(made['includes_trends'], True)
        manifest = backup.verify(self.archive(made))
        self.assertEqual((manifest['format'], manifest['includes_trends']), (2, True))
        self.assertIn('metrics.db', manifest['files'])

        target = os.path.join(self._tmp.name, 'restored')
        backup.restore(self.archive(made), target)
        from app.services.metric_store import MetricStore
        restored = MetricStore(os.path.join(target, 'metrics.db'), clock=lambda: self.now)
        try:
            self.assertEqual(restored.names(), ['ancillary.rates.bo_0.ch_0.totalRate'])
            _s, _e, _step, values = restored.fetch('ancillary.rates.bo_0.ch_0.totalRate',
                                                   self.now - 601, self.now - 1)
            self.assertEqual(values, [100.0 + i for i in range(600)])
            with sqlite3.connect(os.path.join(target, 'metrics.db')) as db:
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            db.close()
        finally:
            restored.close()

    def test_the_copy_is_consistent_while_rates_are_being_written(self):
        stop = threading.Event()

        def write():
            i = 0
            while not stop.is_set():
                self.store.add_many([(f'lab.m{j}', float(i), self.now - (i % 3000)) for j in range(50)])
                i += 1
                time.sleep(0.001)
        writer = threading.Thread(target=write)
        writer.start()
        try:
            for _ in range(3):
                made = backup.create(self.work, with_trends=True)
                backup.verify(self.archive(made))
                with zipfile.ZipFile(self.archive(made)) as z:
                    copy = os.path.join(self._tmp.name, 'copy.db')
                    with open(copy, 'wb') as f:
                        f.write(z.read('metrics.db'))
                with sqlite3.connect(copy) as db:
                    self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                db.close()
        finally:
            stop.set()
            writer.join()

    def test_an_experiment_without_a_store_has_nothing_to_include(self):
        self.store.close()
        os.remove(os.path.join(self.work, 'metrics.db'))
        for leftover in ('metrics.db-wal', 'metrics.db-shm'):
            if os.path.exists(os.path.join(self.work, leftover)):
                os.remove(os.path.join(self.work, leftover))
        made = backup.create(self.work, with_trends=True)
        self.assertIs(made['includes_trends'], False)
        self.assertNotIn('metrics.db', self.members(made))

    def test_the_setting_is_true_or_false(self):
        with self.assertRaises(backup.BackupError):
            backup.create(self.work, with_trends='yes')

    def test_nothing_else_may_be_called_metrics_db_in_an_archive(self):
        made = backup.create(self.work, with_trends=True)
        for name in ('conf/../metrics.db', 'metrics.db/x', 'other.db'):
            with self.assertRaises(backup.BackupError, msg=name):
                backup._checked_member(name)
        self.assertEqual(backup._checked_member('metrics.db'), ['metrics.db'])
        self.assertTrue(made['size'] > 0)


class TheTrendsFromThePageAndTheTerminal(InItsOwnExperiment):
    setUpClass = classmethod(RouteTests.setUpClass.__func__)
    make = RouteTests.make

    def setUp(self):
        super().setUp()
        from app.services.metric_store import MetricStore
        store = MetricStore(os.path.join(self.work, 'metrics.db'))
        store.add('lab.pressure', 1.0)
        self.assertTrue(store.flush())
        store.close()

    def test_the_page_can_ask_for_them_and_is_told_how_large_they_are(self):
        listed = self.client.get('/backups', headers=self.admin).get_json()
        self.assertGreater(listed['trends_bytes'], 0)
        self.assertIs(self.make()['includes_trends'], False)
        made = self.make(json={'with_trends': True})
        self.assertIs(made['includes_trends'], True)
        self.assertIn('metrics.db', self.members(made))
        response = self.client.post('/backups', headers=self.admin, json={'with_trends': 'yes'})
        self.assertEqual(response.status_code, 400)

    def test_the_terminal_command_has_the_same_choice(self):
        environment = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
        environment.pop('DATABASE_URL', None)
        script = [sys.executable, os.path.join(SERVER_DIR, 'scripts', 'backup.py')]
        plain = subprocess.run([*script, 'create'], cwd=self.work, env=environment, capture_output=True,
                               text=True, encoding='utf-8', timeout=120)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertNotIn('trends', plain.stdout)
        with_trends = subprocess.run([*script, 'create', '--with-trends'], cwd=self.work, env=environment,
                                     capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(with_trends.returncode, 0, with_trends.stderr)
        self.assertIn('with the trends (metrics.db)', with_trends.stdout)
        listed = subprocess.run([*script, 'list'], cwd=self.work, env=environment, capture_output=True,
                                text=True, encoding='utf-8', timeout=120)
        self.assertEqual(listed.stdout.count('(with trends)'), 1)


if __name__ == '__main__':
    unittest.main()
