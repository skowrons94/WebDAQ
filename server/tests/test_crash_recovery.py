"""
What a crash, a kill or a power cut can leave, and what the server makes of
it (the r9crash findings, kept found):

* a settings file cut short is set aside, never overwritten; the last good
  copy is restored; it is reported until marked seen (utils/conf_files.py);
* a damaged settings.json never lets the next run number fall below a run
  that exists, and a saved start onto an existing run needs `overwrite`;
* a data file that cannot be written any more (a full disk) is reported
  once, as a problem; a record file that cannot be written is too;
* at start: a run's charge, roi.json note, record and metadata.json are
  finished; an interrupted ELOG import says so; a backup's leftovers go.
"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment

CURRENT = '### Start time: 2026-03-14 08:00:00.000000 ###\n# Time(s)\tCh0(uA)\n0.0\t2.0\n10.0\t2.0\n'


class SettingsFiles(InItsOwnExperiment):
    def test_a_file_cut_short_is_set_aside_and_the_last_good_copy_restored(self):
        from app.utils import conf_files
        path = os.path.join('conf', 'gates.json')
        conf_files.save_json(path, {'gates': [1, 2]})
        with open(path, 'w') as f:
            f.write('{"gates": [1,')                 # a power cut mid-write
        self.assertEqual(conf_files.load_json(path, {}), {'gates': [1, 2]})
        with open(path) as f:
            self.assertEqual(json.load(f), {'gates': [1, 2]})
        found = conf_files.problems()
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]['restored'])
        self.assertTrue(os.path.exists(found[0]['aside']))   # kept, not overwritten
        self.assertEqual(conf_files.acknowledge(), 1)
        self.assertEqual(conf_files.problems(), [])
        self.assertTrue(os.listdir(conf_files.SEEN_DIR))

    def test_an_empty_file_without_a_good_copy_gives_the_defaults(self):
        from app.utils import conf_files
        path = os.path.join('conf', 'current.json')
        open(path, 'w').close()                      # zero bytes after a power cut
        self.assertIsNone(conf_files.load_json(path, None))
        self.assertFalse(os.path.exists(path))
        self.assertFalse(conf_files.problems()[0]['restored'])

    def test_the_system_page_says_so_with_a_way_to_mark_it_seen(self):
        from app.services import diagnostics, recovery
        from app.utils import conf_files
        path = os.path.join('conf', 'slow_control.json')
        with open(path, 'w') as f:
            f.write('{"devices": [')
        conf_files.load_json(path, {'devices': []})
        line = diagnostics.check_conf_files()
        self.assertEqual(line['status'], diagnostics.BAD)
        self.assertIn('slow_control.json', line['summary'])
        self.assertEqual(line['action']['name'], 'set_aside')
        self.assertTrue(recovery.run_action('set_aside')['success'])
        self.assertEqual(diagnostics.check_conf_files()['status'], diagnostics.OK)


class TheDaqSettings(InItsOwnExperiment):
    def _manager(self):
        import threading
        import logging
        from app.services.daq_manager import DAQManager
        manager = DAQManager.__new__(DAQManager)
        manager.logger = logging.getLogger('test')
        manager._state_file_lock = threading.Lock()
        manager.daq_state = {}
        manager.cleanup = lambda: None          # nothing was opened
        return manager

    def test_a_damaged_settings_file_does_not_reset_the_run_number(self):
        for n in range(15):
            os.makedirs(os.path.join('data', f'run{n}'))
        with open(os.path.join('conf', 'settings.json'), 'w') as f:
            f.write('{"run": 15, "boards": [{"id"')
        manager = self._manager()
        state = manager._load_or_create_state()
        self.assertEqual(state['run'], 15)
        # The database too, once it is there.
        self.assertEqual(manager.raise_run_number_floor(20), 21)

    def test_the_boards_come_back_from_the_last_good_copy(self):
        from app.utils import conf_files
        board = {'id': '0', 'name': 'V1730', 'link_type': 'USB', 'link_num': 0, 'vme': '0', 'dpp': 'DPP-PHA'}
        conf_files.save_json(os.path.join('conf', 'settings.json'),
                             {'run': 3, 'boards': [board], 'running': False, 'save': True})
        open(os.path.join('conf', 'settings.json'), 'w').close()
        state = self._manager()._load_or_create_state()
        self.assertEqual(state['boards'], [board])
        self.assertEqual(state['run'], 3)

    def test_without_a_good_copy_the_boards_are_rebuilt_from_their_register_files(self):
        with open(os.path.join('conf', 'V1730_2.json'), 'w') as f:
            json.dump({'dgtzs': {'BoardName': 'V1730', 'ConnectionType': '1', 'LinkNb': '0',
                                 'NbChannels': '16', 'AMCFirmware': '139.12'}, 'registers': {}}, f)
        with open(os.path.join('conf', 'settings.json'), 'w') as f:
            f.write('{')
        state = self._manager()._load_or_create_state()
        self.assertEqual([(b['id'], b['name'], b['link_type'], b['rebuilt']) for b in state['boards']],
                         [('2', 'V1730', 'Optical', True)])


class StartingOntoAnExistingRun(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')

    def test_needs_overwrite(self):
        from app.routes import experiment
        number = 4
        os.makedirs(os.path.join('data', f'run{number}'))
        open(os.path.join('data', f'run{number}', 'run_4_0000.caendat'), 'wb').close()
        board = [{'id': '0', 'name': 'V1730', 'link_type': 'USB', 'dpp': 'DPP-PHA'}]
        with mock.patch.object(experiment.daq_mgr, 'is_running', return_value=False), \
                mock.patch.object(experiment.daq_mgr, 'get_run_number', return_value=number), \
                mock.patch.object(experiment.daq_mgr, 'get_save_data', return_value=True), \
                mock.patch.object(experiment.daq_mgr, 'get_boards', return_value=board), \
                mock.patch.object(experiment.demo, 'run_refusal', return_value=None), \
                mock.patch.object(experiment.driver_runs, 'run_refusal', return_value=None), \
                mock.patch.object(experiment.caen_acq, 'coincidences_only_refusal', return_value=None), \
                mock.patch.object(experiment.daq_mgr, 'prepare_run_start', return_value=False):
            refused = self.client.post('/experiment/start_run', headers=self.ana)
            confirmed = self.client.post('/experiment/start_run', json={'overwrite': True}, headers=self.ana)
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.get_json()['code'], 'run_exists')
        # Confirmed: past the refusal (here it stops at the prepare step).
        self.assertEqual(confirmed.status_code, 500)


class DataThatStopsBeingWritten(unittest.TestCase):
    def test_the_acquisition_says_when(self):
        from app.services.caen_acquisition import CaenAcquisition
        acq = CaenAcquisition.__new__(CaenAcquisition)
        acq.daq = mock.Mock(writer_failed=lambda: True, writer_failed_at_ms=lambda: 1_700_000_000_000)
        self.assertEqual(acq.writer_failure(), 1_700_000_000.0)
        acq.daq = mock.Mock(writer_failed=lambda: False)
        self.assertIsNone(acq.writer_failure())
        acq.daq = object()                       # a caendaq before 1.4.3
        self.assertIsNone(acq.writer_failure())

    def test_the_monitor_reports_it_once(self):
        import logging
        from app.services import run_records
        from app.services.daq_manager import DAQManager
        manager = DAQManager.__new__(DAQManager)
        manager.logger = logging.getLogger('test')
        manager.daq_state = {'run': 7, 'save': True}
        manager.cleanup = lambda: None
        acq = mock.Mock(writer_failure=lambda: 1_700_000_000.0)
        with mock.patch.object(run_records, 'report_problem') as report:
            manager._check_data_written(acq)
            manager._check_data_written(acq)
        self.assertEqual(report.call_count, 1)
        self.assertIn('could not be written', report.call_args[0][1])
        self.assertEqual(manager.data_stopped_at, 1_700_000_000.0)

    def test_a_record_that_cannot_be_written_is_said_once(self):
        from app.services import run_records
        run_records.take(8)
        run_records.failed(8, 'roi.json', 'Permission denied')
        run_records.failed(8, 'roi.json', 'Permission denied again')
        self.assertEqual(run_records.pending(8), {'roi.json': 'Permission denied'})
        self.assertEqual(run_records.pending(8), {})
        self.assertEqual(run_records.take(8), {'roi.json': 'Permission denied'})


@unittest.skipIf(sys.platform.startswith('win') or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                 'a read-only directory is a POSIX thing for a non-root account')
class ARunDirectoryThatCannotBeWritten(InItsOwnExperiment):
    def test_roi_json_is_noted(self):
        from app.services import roi_analysis, run_records
        os.makedirs(os.path.join('data', 'run9'))
        os.chmod(os.path.join('data', 'run9'), 0o555)
        self.addCleanup(os.chmod, os.path.join('data', 'run9'), 0o755)
        run_records.take(9)
        with mock.patch.object(roi_analysis, 'build_snapshot',
                               return_value={'histograms': [{'rois': [{'name': 'a'}]}]}):
            self.assertIsNone(roi_analysis.write_run_snapshot(9))
        self.assertIn('roi.json', run_records.take(9))


class AtStart(InItsOwnExperiment):
    def _row(self, number, **fields):
        from app import db
        from app.models.run_metadata import RunMetadata
        with self.app.app_context():
            row = RunMetadata(run_number=number, start_time=datetime(2026, 3, 14, 8),
                              end_time=datetime(2026, 3, 14, 9), **fields)
            db.session.add(row)
            db.session.commit()

    def _get(self, number):
        from app.models.run_metadata import RunMetadata
        with self.app.app_context():
            row = RunMetadata.query.filter_by(run_number=number).first()
            return None if row is None else (row.accumulated_charge, row.notes or '', row.stopped_by)

    def test_what_a_stop_or_a_start_cut_short_left_is_finished(self):
        from app.services import crash_recovery
        for n in (5, 6, 7, 9):
            os.makedirs(os.path.join('data', f'run{n}'))
        # 5: the end time stored, not the charge.
        self._row(5)
        with open(os.path.join('data', 'run5', 'current.txt'), 'w') as f:
            f.write(CURRENT)
        # 6: no roi.json, its history there.
        self._row(6, accumulated_charge=1.0)
        with open(os.path.join('data', 'run6', 'roi_history.csv'), 'w') as f:
            f.write('# x\nTime [s],Charge [uC],a\n0,0,1\n')
        # 7: metadata.json cut short.
        self._row(7, accumulated_charge=1.0)
        with open(os.path.join('data', 'run7', 'metadata.json'), 'w') as f:
            f.write('{"Run Number": 7, ')
        # 9: files, no record.
        open(os.path.join('data', 'run9', 'run_9_0000.caendat'), 'wb').close()
        with self.app.app_context():
            done = crash_recovery.finish_interrupted_runs()
        self.assertAlmostEqual(self._get(5)[0], 20.0, places=3)
        self.assertIn(crash_recovery.NO_CHARGE_NOTE, self._get(5)[1])
        self.assertIn(crash_recovery.NO_ROI_NOTE, self._get(6)[1])
        with open(os.path.join('data', 'run7', 'metadata.json')) as f:
            self.assertEqual(json.load(f)['Run Number'], 7)
        self.assertEqual(self._get(9)[2], 'server')
        self.assertIn(crash_recovery.ORPHAN_NOTE, self._get(9)[1])
        self.assertEqual(len(done), 4, done)
        # Twice is once.
        with self.app.app_context():
            self.assertEqual(crash_recovery.finish_interrupted_runs(), [])

    def test_an_interrupted_elog_import_says_so(self):
        from app.services import elog_import
        with mock.patch.object(elog_import, '_state', {'state': 'idle'}):
            with open(elog_import.STATE_FILE, 'w') as f:
                json.dump({'state': 'running', 'done': 2300, 'total': 20000, 'source': 'files'}, f)
            state = elog_import.status()
        self.assertEqual(state['state'], 'failed')
        self.assertIn('interrupted at 2300 of 20000', state['message'])

    def test_a_backup_left_half_written_is_cleaned_up(self):
        from app.services import backup, crash_recovery
        folder = backup.backups_dir(os.getcwd())
        os.makedirs(folder, exist_ok=True)
        for name in ('.backup.abc.tmp', '.backup.abc.tmp.db', 'kept.zip'):
            open(os.path.join(folder, name), 'w').close()
        self.assertEqual(sorted(crash_recovery.remove_backup_leftovers()), ['.backup.abc.tmp', '.backup.abc.tmp.db'])
        self.assertEqual(os.listdir(folder), ['kept.zip'])


if __name__ == '__main__':
    unittest.main()
