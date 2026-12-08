"""
Overwriting a run: the earlier run is archived (its metadata.json written into
its folder, the folder renamed runN.overwritten-<time>, its record deleted and
the logbook told where it went), each step safe to repeat after a crash; and
the run number cannot be changed while a run is going or starting.
"""

import glob
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

from app import create_app, db                          # noqa: E402
from app.models.log_entry import LogEntry               # noqa: E402
from app.models.run_metadata import RunMetadata         # noqa: E402
from app.runs import directories, state                 # noqa: E402
from app.utils.jwt_utils import generate_token          # noqa: E402
from tests import test_account  # noqa: E402

N = 7


class ArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()

    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp(prefix='webdaq-overwrite-')
        os.chdir(self.tmp)
        self.context = self.app.app_context()
        self.context.push()
        RunMetadata.query.filter_by(run_number=N).delete()
        LogEntry.query.delete()
        db.session.add(RunMetadata(run_number=N, start_time=datetime(2026, 1, 1, 8),
                                   end_time=datetime(2026, 1, 1, 9), notes='beam tuning', identifier='x'))
        db.session.commit()
        os.makedirs(f'data/run{N}')
        open(f'data/run{N}/run_{N}_0000.caendat', 'w').close()

    def tearDown(self):
        RunMetadata.query.filter_by(run_number=N).delete()
        LogEntry.query.delete()
        db.session.commit()
        self.context.pop()
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def archives(self):
        return glob.glob(f'data/run{N}.overwritten-*')

    def assertArchived(self):
        archived = self.archives()
        self.assertEqual(len(archived), 1)
        self.assertIn(f'run_{N}_0000.caendat', os.listdir(archived[0]))
        with open(os.path.join(archived[0], 'metadata.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['Notes'], 'beam tuning')
        self.assertFalse(os.path.exists(f'data/run{N}'))
        self.assertIsNone(RunMetadata.query.filter_by(run_number=N).first())
        texts = [e.text for e in LogEntry.query.all()]
        self.assertEqual(len(texts), 1)
        self.assertIn(os.path.basename(archived[0]), texts[0])

    def test_its_logbook_entries_do_not_go_to_the_next_run_of_that_number(self):
        db.session.add(LogEntry(identifier='old-note', subject='note', text='note on the old run', run_number=N, author='olek'))
        db.session.commit()
        directories.archive(N)
        self.assertEqual(LogEntry.query.filter_by(run_number=N).count(), 0)
        self.assertTrue(LogEntry.query.filter_by(text='note on the old run').first())

    def test_the_earlier_run_is_archived(self):
        where = directories.archive(N)
        self.assertArchived()
        self.assertEqual(where, self.archives()[0])

    def test_killed_before_the_rename_a_repeat_finishes_it(self):
        with mock.patch.object(directories.os, 'rename', side_effect=OSError('killed')):
            with self.assertRaises(OSError):
                directories.archive(N)
        directories.archive(N)
        self.assertArchived()

    def test_killed_before_the_record_is_deleted_a_repeat_finishes_it(self):
        with mock.patch.object(db.session, 'delete', side_effect=RuntimeError('killed')):
            with self.assertRaises(RuntimeError):
                directories.archive(N)
        db.session.rollback()
        self.assertEqual(len(self.archives()), 1)
        directories.archive(N)
        self.assertArchived()

    def test_a_record_without_files_names_no_older_archive(self):
        os.rename(f'data/run{N}', f'data/run{N}.overwritten-20250101-000000')   # an earlier overwrite
        self.assertIsNone(directories.archive(N))
        self.assertIn('It had no files', LogEntry.query.first().text)

    def test_an_archive_whose_metadata_json_cannot_be_written_changes_nothing(self):
        from app.services import run_records
        def cannot(row):
            run_records.failed(row.run_number, 'metadata.json', 'No space left on device')
            return False
        with mock.patch('app.services.run_metadata_snapshot.sync_run_metadata_file', side_effect=cannot):
            with self.assertRaises(OSError) as refused:
                directories.archive(N)
        self.assertIn('No space left', str(refused.exception))
        self.assertTrue(os.path.isfile(f'data/run{N}/run_{N}_0000.caendat'))
        self.assertEqual(self.archives(), [])
        self.assertIsNotNone(RunMetadata.query.filter_by(run_number=N).first())
        self.assertEqual(run_records.pending(N), {})         # not the next run's failure

    def test_a_repeat_after_the_last_step_does_nothing(self):
        directories.archive(N)
        self.assertIsNone(directories.archive(N))
        self.assertArchived()

    def test_a_start_that_failed_leaves_no_directory_of_copied_settings(self):
        os.makedirs('data/run8')
        open('data/run8/V1730_0.json', 'w').close()
        directories.abandon(8)
        self.assertFalse(os.path.exists('data/run8'))
        directories.abandon(N)                                   # run files: set aside
        self.assertFalse(os.path.exists(f'data/run{N}'))
        kept = glob.glob(f'data/run{N}.failed-start-*')
        self.addCleanup(lambda: [shutil.rmtree(p, ignore_errors=True) for p in kept])
        self.assertTrue(os.path.isfile(f'{kept[0]}/run_{N}_0000.caendat'))


class FinishedRunsAreNotWrittenInto(unittest.TestCase):
    """Between runs, the current log and stats.csv of a run that exists are
    not started again (opened for writing, they would be emptied)."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            token = generate_token(test_account())
        cls.client = cls.app.test_client()
        cls.auth = {'Authorization': f'Bearer {token}'}

    def test_both_are_refused(self):
        os.makedirs('data/run9301', exist_ok=True)
        self.addCleanup(shutil.rmtree, 'data/run9301', ignore_errors=True)
        with open('data/run9301/current.txt', 'w') as f:
            f.write('kept')
        mgr = state.daq()
        with mock.patch.dict(mgr.daq_state, {'running': False, 'save': True}), \
                mock.patch.object(mgr, '_update_project'):
            for path in ('/current/start/9301', '/stats/run/9301/start'):
                refused = self.client.post(path, headers=self.auth)
                self.assertEqual((refused.status_code, refused.get_json().get('code')), (409, 'run_exists'), path)
        with open('data/run9301/current.txt') as f:
            self.assertEqual(f.read(), 'kept')


class RunNumberGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            token = generate_token(test_account())
        cls.client = cls.app.test_client()
        cls.auth = {'Authorization': f'Bearer {token}'}

    def setUp(self):
        self.mgr = state.daq()
        self.saved = (self.mgr.daq_state.get('run'), self.mgr.daq_state.get('running'))

    def tearDown(self):
        self.mgr.daq_state['run'], self.mgr.daq_state['running'] = self.saved

    def post(self, value):
        return self.client.post('/experiment/set_run_number', json={'value': value}, headers=self.auth)

    def test_not_while_a_run_is_going(self):
        self.mgr.daq_state.update({'run': 40, 'running': True})
        refused = self.post(2)
        self.assertEqual((refused.status_code, refused.get_json()['code']), (409, 'run_going'))
        self.assertEqual(self.mgr.daq_state['run'], 40)

    def test_nor_while_a_run_starts_or_stops(self):
        self.mgr.daq_state.update({'run': 40, 'running': False})
        with self.mgr.run_lock:
            refused = self.post(2)
        self.assertEqual((refused.status_code, refused.get_json()['code']), (409, 'busy'))
        self.assertEqual(self.mgr.daq_state['run'], 40)

    def test_a_whole_number_only(self):
        self.mgr.daq_state.update({'run': 40, 'running': False})
        self.assertEqual(self.post('x').status_code, 400)
        self.assertEqual(self.post(-1).status_code, 400)
        self.assertEqual(self.post('41').status_code, 200)
        self.assertEqual(self.mgr.daq_state['run'], 41)
        self.assertIsInstance(self.mgr.daq_state['run'], int)


if __name__ == '__main__':
    unittest.main()
