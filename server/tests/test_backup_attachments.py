"""
The logbook's attachments and the automatic backups (services/backup.py).

An attachment never changes once it is there, and a logbook with photographs
is gigabytes: the seven daily archives must not each hold all of them.

* An automatic archive lists the attachments and keeps them once, next to
  itself (backups/attachments/<sha256>); only new ones are copied each day.
* It restores completely from there, every file checked against its SHA-256.
* Copied away without that folder it is refused with the reason, and restored
  without the attachments only when that is asked for.
* A file leaves the folder when no archive that is kept names it any more.
* A backup made by hand still holds everything in the one file.
"""

import json
import os
import shutil
import unittest
import zipfile
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_backup as base

from app.services import backup                              # noqa: E402
from app.services.backup import BackupError                  # noqa: E402

PHOTO = b'\x89PNG\r\n\x1a\n' + b'target after the run ' * 4000        # ~84 kB
NOTE = b'%PDF-1.4 shift summary\n' * 50
ENTRY_A = 'logbook/attachments/3f1c0d1e-0000-4000-8000-00000000000a'
ENTRY_B = 'logbook/attachments/3f1c0d1e-0000-4000-8000-00000000000b'


class WithAttachments(base.InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.put(f'{ENTRY_A}/target.png', PHOTO)
        self.put(f'{ENTRY_A}/summary.pdf', NOTE)
        self.store = os.path.join(self.work, 'backups', 'attachments')

    def automatic(self):
        return backup.create(self.work, database=self.database, kind='auto')

    def stored(self):
        """The names (SHA-256) of the files in the attachment folder."""
        found = []
        for folder, _folders, names in os.walk(self.store):
            found += [name for name in names if len(name) == 64]
        return sorted(found)

    def restored(self, made, **options):
        target = os.path.join(self._tmp.name, f'restored-{len(os.listdir(self._tmp.name))}')
        return target, backup.restore(self.archive(made), target, **options)

    def read_from(self, directory, path):
        with open(os.path.join(directory, *path.split('/')), 'rb') as f:
            return f.read()


class WhereTheyAreKept(WithAttachments):
    def test_an_automatic_archive_lists_them_and_keeps_them_next_to_itself(self):
        made = self.automatic()
        manifest = self.manifest(made)
        self.assertFalse(any(name.startswith('logbook/attachments/') for name in self.members(made)))
        self.assertEqual(set(manifest['attachments_outside']),
                         {f'{ENTRY_A}/target.png', f'{ENTRY_A}/summary.pdf'})
        self.assertEqual(manifest['attachments_outside'][f'{ENTRY_A}/target.png']['size'], len(PHOTO))
        self.assertEqual(manifest['format'], 3)                  # an earlier WebDAQ refuses, not half-restores
        self.assertEqual(manifest['included']['logbook'], 2)
        self.assertEqual(made['attachments_outside'], 2)
        self.assertEqual(len(self.stored()), 2)
        # Much smaller than the attachments it stands for.
        self.assertLess(os.path.getsize(self.archive(made)), len(PHOTO) // 2)

    def test_a_backup_made_by_hand_holds_everything_in_the_one_file(self):
        made = backup.create(self.work, database=self.database)
        self.assertIn(f'{ENTRY_A}/target.png', self.members(made))
        self.assertNotIn('attachments_outside', self.manifest(made))
        self.assertEqual(made['attachments_outside'], 0)
        self.assertFalse(os.path.exists(self.store))
        self.assertEqual(self.manifest(made)['format'], 1)       # as before: read by every version
        shutil.copy(self.archive(made), os.path.join(self._tmp.name, 'alone.zip'))
        target = os.path.join(self._tmp.name, 'from-the-one-file')
        backup.restore(os.path.join(self._tmp.name, 'alone.zip'), target)
        self.assertEqual(self.read_from(target, f'{ENTRY_A}/target.png'), PHOTO)

    def test_an_experiment_without_attachments_is_archived_as_before(self):
        shutil.rmtree(os.path.join(self.work, 'logbook'))
        made = self.automatic()
        self.assertNotIn('attachments_outside', self.manifest(made))
        self.assertEqual(self.manifest(made)['format'], 1)

    def test_each_attachment_is_copied_once_however_many_archives_there_are(self):
        copied = []
        real_open = open

        def counting(path, mode='r', *args, **kwargs):
            where = os.path.normpath(str(path))          # one kind of separator, on Windows too
            if 'rb' in mode and os.sep + os.path.join('logbook', 'attachments') + os.sep in where \
                    and os.sep + 'backups' + os.sep not in where:
                copied.append(os.path.basename(str(path)))
            return real_open(path, mode, *args, **kwargs)

        with mock.patch('builtins.open', counting):
            self.automatic()
            self.assertEqual(sorted(copied), ['summary.pdf', 'target.png'])
            del copied[:]
            # The next day: one new photograph. Only that one is read and copied.
            self.put(f'{ENTRY_B}/beamspot.jpg', b'\xff\xd8\xff' + b'spot' * 3000)
            second = self.automatic()
            self.assertEqual(copied, ['beamspot.jpg'])
            del copied[:]
            self.put('conf/settings.json', json.dumps({'running': False, 'run': 13, 'boards': []}))
            self.automatic()
            self.assertEqual(copied, [])
        self.assertEqual(len(self.stored()), 3)
        self.assertEqual(len(self.manifest(second)['attachments_outside']), 3)

    def test_the_same_file_attached_twice_is_stored_once(self):
        self.put(f'{ENTRY_B}/the-same-photo.png', PHOTO)
        made = self.automatic()
        self.assertEqual(len(self.manifest(made)['attachments_outside']), 3)
        self.assertEqual(len(self.stored()), 2)

    def test_a_new_attachment_alone_is_a_reason_for_a_new_archive(self):
        self.assertIsNotNone(backup.create(self.work, database=self.database, kind='auto', skip_unchanged=True))
        self.assertIsNone(backup.create(self.work, database=self.database, kind='auto', skip_unchanged=True))
        self.put(f'{ENTRY_B}/beamspot.jpg', b'\xff\xd8\xff' + b'spot' * 3000)
        self.assertIsNotNone(backup.create(self.work, database=self.database, kind='auto', skip_unchanged=True))

    def test_an_archive_from_before_this_stands_in_for_an_unchanged_experiment(self):
        # The last archive of the version before held the attachments itself:
        # nothing changed since, so no new one is written after the upgrade.
        backup.create(self.work, database=self.database, kind='manual')
        self.assertIsNone(backup.create(self.work, database=self.database, kind='auto', skip_unchanged=True))

    def test_a_lost_index_only_costs_reading_the_files_again(self):
        first = self.automatic()
        os.unlink(os.path.join(self.store, 'index.json'))
        self.put('conf/settings.json', json.dumps({'running': False, 'run': 13, 'boards': []}))
        second = self.automatic()
        self.assertEqual(self.manifest(first)['attachments_outside'], self.manifest(second)['attachments_outside'])
        self.assertEqual(len(self.stored()), 2)

    def test_an_attachment_replaced_under_the_same_name_is_copied_again(self):
        self.automatic()
        self.put(f'{ENTRY_A}/summary.pdf', NOTE + b'corrected\n')
        made = self.automatic()
        self.assertEqual(self.manifest(made)['attachments_outside'][f'{ENTRY_A}/summary.pdf']['size'],
                         len(NOTE) + len(b'corrected\n'))
        target, _ = self.restored(made)
        self.assertEqual(self.read_from(target, f'{ENTRY_A}/summary.pdf'), NOTE + b'corrected\n')


class RestoringThem(WithAttachments):
    def test_an_automatic_archive_restores_completely(self):
        made = self.automatic()
        self.assertEqual(backup.verify(self.archive(made))['kind'], 'auto')
        target, done = self.restored(made)
        self.assertEqual(self.read_from(target, f'{ENTRY_A}/target.png'), PHOTO)
        self.assertEqual(self.read_from(target, f'{ENTRY_A}/summary.pdf'), NOTE)
        self.assertEqual(done['attachments_missing'], [])
        self.assertEqual(done['files'], len(self.manifest(made)['files']) + 2)
        # And the rest of the experiment with them.
        self.assertEqual(self.read_from(target, 'calib/board0_ch0.json'), b'{"a": 1.5, "b": 0}')
        self.assertTrue(os.path.isfile(os.path.join(target, 'app.db')))

    def test_an_older_archive_still_restores_what_it_listed_after_newer_ones(self):
        first = self.automatic()
        os.unlink(os.path.join(self.work, *f'{ENTRY_A}/summary.pdf'.split('/')))      # removed from the entry since
        self.put(f'{ENTRY_B}/beamspot.jpg', b'\xff\xd8\xff' + b'spot' * 3000)
        second = self.automatic()
        self.assertNotIn(f'{ENTRY_A}/summary.pdf', self.manifest(second)['attachments_outside'])
        old, _ = self.restored(first)
        self.assertEqual(self.read_from(old, f'{ENTRY_A}/summary.pdf'), NOTE)
        self.assertFalse(os.path.exists(os.path.join(old, *f'{ENTRY_B}/beamspot.jpg'.split('/'))))
        new, _ = self.restored(second)
        self.assertFalse(os.path.exists(os.path.join(new, *f'{ENTRY_A}/summary.pdf'.split('/'))))

    def test_copied_away_without_the_folder_it_is_refused_and_says_why(self):
        made = self.automatic()
        elsewhere = os.path.join(self._tmp.name, 'usb-stick')
        os.makedirs(elsewhere)
        alone = shutil.copy(self.archive(made), elsewhere)
        for attempt in (lambda: backup.verify(alone),
                        lambda: backup.restore(alone, os.path.join(self._tmp.name, 'nowhere'))):
            with self.assertRaises(BackupError) as refused:
                attempt()
            self.assertIn('2 of the 2 logbook attachments', str(refused.exception))
            self.assertIn('--without-attachments', str(refused.exception))
            self.assertIn(os.path.join(elsewhere, 'attachments'), str(refused.exception))
        self.assertFalse(os.path.exists(os.path.join(self._tmp.name, 'nowhere')))     # nothing half-restored

        target = os.path.join(self._tmp.name, 'the-rest')
        done = backup.restore(alone, target, without_attachments=True)
        self.assertEqual(sorted(done['attachments_missing']), [f'{ENTRY_A}/summary.pdf', f'{ENTRY_A}/target.png'])
        self.assertTrue(os.path.isfile(os.path.join(target, 'app.db')))
        self.assertFalse(os.path.exists(os.path.join(target, 'logbook', 'attachments')))

    def test_with_the_folder_copied_too_it_restores_anywhere(self):
        made = self.automatic()
        elsewhere = os.path.join(self._tmp.name, 'file-server')
        shutil.copytree(os.path.join(self.work, 'backups'), elsewhere)
        target = os.path.join(self._tmp.name, 'moved')
        backup.restore(os.path.join(elsewhere, made['name']), target)
        self.assertEqual(self.read_from(target, f'{ENTRY_A}/target.png'), PHOTO)

    def test_a_damaged_stored_attachment_is_noticed(self):
        made = self.automatic()
        sha = self.manifest(made)['attachments_outside'][f'{ENTRY_A}/target.png']['sha256']
        with open(os.path.join(self.store, sha[:2], sha), 'r+b') as f:
            f.seek(100)
            f.write(b'XXXX')
        with self.assertRaises(BackupError) as refused:
            backup.verify(self.archive(made))
        self.assertIn('1 of the 2', str(refused.exception))
        done = self.restored(made, without_attachments=True)[1]
        self.assertEqual(done['attachments_missing'], [f'{ENTRY_A}/target.png'])

    def test_a_manifest_cannot_send_an_attachment_out_of_the_experiment(self):
        made = self.automatic()
        sha = self.manifest(made)['attachments_outside'][f'{ENTRY_A}/target.png']

        def rewrite(listing):
            manifest = self.manifest(made)
            manifest['attachments_outside'] = listing
            path = self.archive(made)
            with zipfile.ZipFile(path) as source:
                kept = {name: source.read(name) for name in source.namelist() if name != 'manifest.json'}
            with zipfile.ZipFile(path, 'w') as target:
                for name, content in kept.items():
                    target.writestr(name, content)
                target.writestr('manifest.json', json.dumps(manifest))

        for name in ('../../outside.png', 'logbook/attachments/../../../outside.png', '/etc/cron.d/x',
                     'conf/settings.json', 'logbook/attachments'):
            rewrite({name: sha})
            with self.assertRaises(BackupError, msg=name):
                backup.restore(self.archive(made), os.path.join(self._tmp.name, 'nowhere'))
        for entry in ({'sha256': '../../../etc/passwd', 'size': 1}, {'size': 1}, 'text'):
            rewrite({f'{ENTRY_A}/target.png': entry})
            with self.assertRaises(BackupError, msg=entry):
                backup.restore(self.archive(made), os.path.join(self._tmp.name, 'nowhere'))
        self.assertFalse(os.path.exists(os.path.join(self._tmp.name, 'nowhere')))


class KeepingTheFolderBounded(WithAttachments):
    def test_a_file_goes_when_no_archive_that_is_kept_names_it(self):
        first = self.automatic()
        self.assertEqual(len(self.stored()), 2)
        shutil.rmtree(os.path.join(self.work, *ENTRY_A.split('/')))            # the entry was deleted
        self.put(f'{ENTRY_B}/beamspot.jpg', b'\xff\xd8\xff' + b'spot' * 3000)
        self.automatic()
        # Still there: the first archive is kept, and restores with it.
        self.assertEqual(backup.prune_attachment_store(os.path.join(self.work, 'backups')), [])
        self.assertEqual(len(self.stored()), 3)
        os.unlink(self.archive(first))                                          # as the seven-deep pruning does
        removed = backup.prune_attachment_store(os.path.join(self.work, 'backups'))
        self.assertEqual(len(removed), 2)
        self.assertEqual(len(self.stored()), 1)

    def test_the_daily_backup_prunes_archives_and_attachments_together(self):
        with mock.patch.object(backup, 'KEEP_AUTOMATIC', 2):
            for day in range(4):
                # Each day one attachment more, and the one of the day before removed.
                self.put(f'{ENTRY_B}/day{day}.txt', f'photo of day {day}'.encode() * 100)
                if day:
                    os.unlink(os.path.join(self.work, *f'{ENTRY_B}/day{day - 1}.txt'.split('/')))
                done = backup.automatic(self.work, database=self.database)
                self.assertIsNotNone(done['backup'])
        kept = [b for b in backup.list_backups(self.work) if b['kind'] == 'auto']
        self.assertEqual(len(kept), 2)
        # The two of ENTRY_A, and day2 and day3: day0 and day1 went with their archives.
        self.assertEqual(len(self.stored()), 4)
        for archive in kept:
            backup.verify(os.path.join(self.work, 'backups', archive['name']))

    def test_nothing_is_removed_while_an_archive_cannot_be_read(self):
        first = self.automatic()
        shutil.rmtree(os.path.join(self.work, 'logbook'))
        self.put('conf/settings.json', json.dumps({'running': False, 'run': 13, 'boards': []}))
        self.automatic()
        os.unlink(self.archive(first))
        with open(os.path.join(self.work, 'backups', 'backup-20200101T000000Z-auto.zip'), 'wb') as f:
            f.write(b'not a zip')
        self.assertEqual(backup.prune_attachment_store(os.path.join(self.work, 'backups')), [])
        self.assertEqual(len(self.stored()), 2)


class FromTheTerminal(WithAttachments):
    def run_script(self, *arguments):
        import subprocess
        import sys
        return subprocess.run([sys.executable, os.path.join(base.SERVER_DIR, 'scripts', 'backup.py'), *arguments],
                              capture_output=True, text=True, timeout=120, cwd=self.work,
                              env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})

    def test_verify_and_restore_say_what_became_of_the_attachments(self):
        made = self.automatic()
        said = self.run_script('verify', self.archive(made))
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertIn('2 logbook attachments are kept next to it', said.stdout)

        alone = shutil.copy(self.archive(made), self._tmp.name)
        refused = self.run_script('restore', alone, os.path.join(self._tmp.name, 'r1'))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('--without-attachments', refused.stderr)
        done = self.run_script('restore', alone, os.path.join(self._tmp.name, 'r2'), '--without-attachments')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('NOT restored: 2 logbook attachments', done.stdout)


class TheInstallationsOwnSettings(base.InItsOwnExperiment):
    def test_the_settings_and_the_logo_are_copied_with_the_accounts(self):
        from app.services import site
        site.save({'name': 'Lab DAQ', 'organisation': 'Institute of Nuclear Physics'})
        site.save_logo(b'\x89PNG\r\n\x1a\n' + b'\x00' * 64)
        made = backup.backup_installation_settings()
        self.assertEqual(len(made), 2)
        folder = backup.accounts_backups_dir()
        names = sorted(os.listdir(folder))
        self.assertTrue(any(name.startswith('site-2') and name.endswith('.json') for name in names), names)
        self.assertTrue(any(name.startswith('site-logo-') and name.endswith('.png') for name in names), names)
        with open(next(path for path in made if path.endswith('.json')), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['organisation'], 'Institute of Nuclear Physics')
        # Unchanged: no second copy. Changed: one more.
        self.assertEqual(backup.backup_installation_settings(), [])
        site.save({'name': 'Lab DAQ 2'})
        self.assertEqual(len(backup.backup_installation_settings()), 1)
        self.assertIn('installation', backup.automatic(self.work, database=self.database))


if __name__ == '__main__':
    unittest.main()
