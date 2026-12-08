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
        from app.boards.manager import BoardManager
        manager = BoardManager.__new__(BoardManager)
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
        from app.runs import controller
        number = 4
        os.makedirs(os.path.join('data', f'run{number}'))
        open(os.path.join('data', f'run{number}', 'run_4_0000.caendat'), 'wb').close()
        board = [{'id': '0', 'name': 'V1730', 'link_type': 'USB', 'dpp': 'DPP-PHA'}]
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=False), \
                mock.patch.object(controller.daq_mgr, 'get_run_number', return_value=number), \
                mock.patch.object(controller.daq_mgr, 'get_save_data', return_value=True), \
                mock.patch.object(controller.daq_mgr, 'get_boards', return_value=board), \
                mock.patch.object(controller.demo, 'run_refusal', return_value=None), \
                mock.patch.object(controller.board_domain, 'run_refusal', return_value=None), \
                mock.patch.object(controller.acq, 'coincidences_only_refusal', return_value=None), \
                mock.patch.object(controller.directories, 'copy_settings', side_effect=OSError('disk')):
            refused = self.client.post('/experiment/start_run', headers=self.ana)
            confirmed = self.client.post('/experiment/start_run', json={'overwrite': True}, headers=self.ana)
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.get_json()['code'], 'run_exists')
        # Confirmed: past the refusal, the earlier run archived (here the
        # start stops at the prepare step).
        self.assertEqual(confirmed.status_code, 500)
        self.assertIn('run4.overwritten-', confirmed.get_json()['message'])


class DataThatStopsBeingWritten(unittest.TestCase):
    def test_the_acquisition_says_when(self):
        from app.boards.drivers.caen import CaenDriver
        acq = CaenDriver.__new__(CaenDriver)
        acq.daq = mock.Mock(writer_failed=lambda: True, writer_failed_at_ms=lambda: 1_700_000_000_000)
        self.assertEqual(acq.writer_failure(), 1_700_000_000.0)
        acq.daq = mock.Mock(writer_failed=lambda: False)
        self.assertIsNone(acq.writer_failure())
        acq.daq = object()                       # a caendaq before 1.4.3
        self.assertIsNone(acq.writer_failure())

    def test_the_monitor_reports_it_once(self):
        import logging
        from app.services import run_records
        from app.boards.manager import BoardManager
        manager = BoardManager.__new__(BoardManager)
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
        from app.runs import recovery as crash_recovery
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
        from app.logbook import elog_import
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
            old = __import__('time').time() - 7200      # left by a backup two hours ago
            os.utime(os.path.join(folder, name), (old, old))
        self.assertEqual(sorted(crash_recovery.remove_backup_leftovers()), ['.backup.abc.tmp', '.backup.abc.tmp.db'])
        self.assertEqual(os.listdir(folder), ['kept.zip'])


class SeveralRunsWithoutTheirCharge(AtStart):
    def test_each_gets_its_charge_and_only_then_its_note(self):
        import time
        from app.runs import recovery
        for n in (5, 6, 7):
            os.makedirs(os.path.join('data', f'run{n}'))
            self._row(n)
            with open(os.path.join('data', f'run{n}', 'current.txt'), 'w') as f:
                f.write(CURRENT)
        started = time.monotonic()
        with self.app.app_context():
            recovery.finish_interrupted_runs()
        self.assertLess(time.monotonic() - started, 5)            # no wait on a locked database
        for n in (5, 6, 7):
            charge, notes, _ = self._get(n)
            self.assertAlmostEqual(charge, 20.0, places=3)
            self.assertIn(recovery.NO_CHARGE_NOTE, notes)

    def test_a_folder_without_a_record_gets_its_charge_too(self):
        from app.runs import recovery
        os.makedirs(os.path.join('data', 'run8'))
        open(os.path.join('data', 'run8', 'run_8_0000.caendat'), 'wb').close()
        with open(os.path.join('data', 'run8', 'current.txt'), 'w') as f:
            f.write(CURRENT)
        with self.app.app_context():
            recovery.finish_interrupted_runs()
        self.assertIsNotNone(self._get(8)[0])

    def test_a_charge_not_stored_gets_no_note(self):
        from app.runs import recovery, records
        os.makedirs(os.path.join('data', 'run5'))
        self._row(5)
        with open(os.path.join('data', 'run5', 'current.txt'), 'w') as f:
            f.write(CURRENT)
        with self.app.app_context(), mock.patch.object(records, 'set_charge', return_value=False):
            recovery.finish_interrupted_runs()
        charge, notes, _ = self._get(5)
        self.assertIsNone(charge)
        self.assertNotIn(recovery.NO_CHARGE_NOTE, notes)


for _name in [n for n in dir(AtStart) if n.startswith('test_')]:
    setattr(SeveralRunsWithoutTheirCharge, _name, None)


class Round10(InItsOwnExperiment):
    """The r10crash findings."""

    def _manager(self, state):
        import logging
        import threading
        from app.boards.manager import BoardManager
        manager = BoardManager.__new__(BoardManager)
        manager.logger = logging.getLogger('test')
        manager._state_file_lock = threading.Lock()
        manager.daq_state = dict(state)
        manager.cleanup = lambda: None
        return manager

    def _open_row(self, number, **fields):
        from app import db
        from app.models.run_metadata import RunMetadata
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=number, start_time=datetime(2026, 3, 14, 8), **fields))
            db.session.commit()

    def _row(self, number):
        from app.models.run_metadata import RunMetadata
        with self.app.app_context():
            row = RunMetadata.query.filter_by(run_number=number).first()
            return None if row is None else {c: getattr(row, c) for c in
                                             ('end_time', 'stopped_by', 'accumulated_charge', 'notes', 'identifier')}

    def test_a_run_left_open_is_closed_by_the_database_whatever_settings_json_says(self):
        os.makedirs(os.path.join('data', 'run12'))
        with open(os.path.join('data', 'run12', 'current.txt'), 'w') as f:
            f.write(CURRENT)
        self._open_row(12)
        # settings.json damaged, no good copy: it names run 3 and no run.
        manager = self._manager({'run': 3, 'save': False, 'running': False, 'boards': []})
        manager._run_left_open = None
        from app.runs import recovery
        with self.app.app_context():
            self.assertEqual(recovery.close_left_open(manager), 12)
        row = self._row(12)
        self.assertIsNotNone(row['end_time'])
        self.assertEqual(row['stopped_by'], 'server')
        self.assertAlmostEqual(row['accumulated_charge'], 20.0, places=3)
        self.assertEqual(manager.daq_state['run'], 13)
        self.assertTrue(os.path.isfile(os.path.join('data', 'run12', 'metadata.json')))

    def test_the_run_named_at_load_is_kept_before_the_floor_moves_on(self):
        os.makedirs(os.path.join('data', 'run8'))
        with open(os.path.join('conf', 'settings.json'), 'w') as f:
            json.dump({'run': 8, 'running': True, 'save': True, 'boards': []}, f)
        manager = self._manager({})
        manager._load_or_create_state()
        self.assertEqual(manager._running_run_at_load, 8)

    def test_the_other_settings_files_come_back_from_their_last_good_copy(self):
        from app.services import run_fields
        run_fields.save(run_types=[{'value': 'beam', 'label': 'Beam', 'beam': True}])
        with open(run_fields._FILE, 'w') as f:
            f.write('{"run_types": [')
        self.assertEqual([t['value'] for t in run_fields.load_run_types()], ['beam'])

    def test_the_alert_rules_come_back_from_their_last_good_copy(self):
        import logging
        from app.services import alerting
        from app.utils import conf_files
        rule = {'type': alerting.BOARD_FAILURE, 'enabled': True, 'transports': ['email']}
        conf_files.save_json(alerting._CONFIG_FILE, {'rules': [rule]}, indent=4)
        open(alerting._CONFIG_FILE, 'w').close()
        manager = alerting.AlertManager.__new__(alerting.AlertManager)
        manager.logger = logging.getLogger('test')
        manager.rules, manager.rejected_rules, manager.load_error = [], [], ''
        manager._load()
        self.assertEqual([r['transports'] for r in manager.rules], [['email'], ['email']])   # + Run problem
        self.assertIn('last good copy was restored', manager.load_error)

    def test_an_emptied_experiment_json_keeps_its_identifier(self):
        from app.services import experiment_info
        first = experiment_info.load()['identifier']
        self.assertTrue(first)
        open(experiment_info._FILE, 'w').close()            # zero bytes after a power cut
        self.assertEqual(experiment_info.load()['identifier'], first)
        os.remove(experiment_info._FILE)
        self.assertEqual(experiment_info.load()['identifier'], first)

    def test_an_overwrite_note_of_an_older_version_is_removed_and_nothing_else(self):
        from app.runs import recovery
        os.makedirs(os.path.join('data', 'run4.overwritten-1'))
        os.makedirs(os.path.join('data', 'run4'))
        open(os.path.join('data', 'run4', 'run_4_0000.caendat'), 'wb').close()
        with open(os.path.join('data', 'run4.overwriting.json'), 'w') as f:
            json.dump({'run': 4, 'aside': 'data/run4.overwritten-1'}, f)
        self.assertEqual(len(recovery._legacy_overwrite_notes()), 1)
        self.assertEqual(sorted(os.listdir('data')), ['run4', 'run4.overwritten-1'])
        self.assertEqual(os.listdir(os.path.join('data', 'run4')), ['run_4_0000.caendat'])

    def test_an_orphan_with_its_metadata_json_gets_its_record_back(self):
        from app.models.run_metadata import RunMetadata
        from app.runs import recovery
        from app.services.run_metadata_snapshot import build_run_metadata_snapshot
        os.makedirs(os.path.join('data', 'run11'))
        open(os.path.join('data', 'run11', 'run_11_0000.caendat'), 'wb').close()
        old = RunMetadata(run_number=11, start_time=datetime(2026, 3, 14, 8), end_time=datetime(2026, 3, 14, 9),
                          identifier='0b5d1f8e-7c2a-4f6e-9a1b-3c4d5e6f7a8b', notes='beam on target', flag='good',
                          target_name='Ta', accumulated_charge=4.5, stopped_by='ana', user_id=3, username='ana')
        old.parameters = json.dumps({'energy': {'value': 400, 'label': 'Energy', 'type': 'number', 'unit': 'keV'}})
        with self.app.app_context():
            snapshot = build_run_metadata_snapshot(old, os.path.join('data', 'run11'))
        with open(os.path.join('data', 'run11', 'metadata.json'), 'w') as f:
            json.dump(snapshot, f)
        with self.app.app_context():
            recovery.finish_interrupted_runs()
            row = RunMetadata.query.filter_by(run_number=11).first()
            self.assertEqual((row.identifier, row.flag, row.target_name, row.accumulated_charge, row.stopped_by,
                              row.username, row.start_time, row.end_time),
                             (old.identifier, 'good', 'Ta', 4.5, 'ana', 'ana', old.start_time, old.end_time))
            self.assertIn('beam on target', row.notes)
            self.assertIn(recovery.REBUILT_NOTE, row.notes)
            self.assertEqual(json.loads(row.parameters)['energy']['unit'], 'keV')

    def test_an_orphan_starts_with_its_data_not_its_copied_settings(self):
        from app.runs import recovery as crash_recovery
        os.makedirs(os.path.join('data', 'run3'))
        os.makedirs(os.path.join('data', 'run5'))
        copied = os.path.join('data', 'run3', 'V1730_0.json')
        data = os.path.join('data', 'run3', 'run_3_0000.caendat')
        open(copied, 'w').close()
        open(data, 'wb').close()
        os.utime(copied, (1_600_000_000, 1_600_000_000))     # copy2 keeps the old time
        os.utime(data, (1_700_000_000, 1_700_000_000))
        open(os.path.join('data', 'run5', 'V1730_0.json'), 'w').close()   # a start that failed
        with self.app.app_context():
            crash_recovery.finish_interrupted_runs()
            from app.models.run_metadata import RunMetadata
            row = RunMetadata.query.filter_by(run_number=3).first()
            self.assertEqual(row.start_time, datetime.fromtimestamp(1_700_000_000))
            self.assertIsNone(RunMetadata.query.filter_by(run_number=5).first())

    def test_a_metadata_json_cut_short_is_written_again(self):
        from app import db
        from app.models.run_metadata import RunMetadata
        from app.runs import recovery as crash_recovery
        os.makedirs(os.path.join('data', 'run6'))
        os.makedirs(os.path.join('data', 'run7'))                 # an archive run: none, left so
        with open(os.path.join('data', 'run6', 'metadata.json'), 'w') as f:
            f.write('{"Run Num')
        with self.app.app_context():
            for number in (6, 7):
                db.session.add(RunMetadata(run_number=number, start_time=datetime(2026, 3, 14, 8),
                                           end_time=datetime(2026, 3, 14, 9), accumulated_charge=1.0))
            db.session.commit()
            crash_recovery.finish_interrupted_runs()
        with open(os.path.join('data', 'run6', 'metadata.json')) as f:
            self.assertEqual(json.load(f)['Run Number'], 6)
        self.assertEqual(os.listdir(os.path.join('data', 'run7')), [])

    def test_leftover_settings_temporaries_go(self):
        from app.services import crash_recovery
        old, new = os.path.join('conf', '.gates.json.123.tmp'), os.path.join('conf', 'x.json.tmp')
        for path in (old, new, os.path.join('conf', 'settings.json.restoring')):
            open(path, 'w').close()
        for path in (old, os.path.join('conf', 'settings.json.restoring')):
            os.utime(path, (1_600_000_000, 1_600_000_000))
        self.assertEqual(sorted(crash_recovery.remove_conf_temporaries()),
                         ['.gates.json.123.tmp', 'settings.json.restoring'])
        self.assertTrue(os.path.exists(new))                  # being written right now

    def test_the_set_aside_texts(self):
        from app.services.diagnostics import set_aside_summary
        one = set_aside_summary([{'file': 'conf/a.json', 'restored': True}])
        self.assertEqual(one, 'Unreadable or missing at start: a.json. Restored from the last good copy.')
        mixed = set_aside_summary([{'file': 'conf/a.json', 'restored': True},
                                   {'file': 'conf/b.json', 'restored': False},
                                   {'file': 'conf/b.json', 'restored': False}])
        self.assertTrue(mixed.endswith('1 restored from the last good copy; the other started from the defaults.'))
        none = set_aside_summary([{'file': 'conf/b.json'}])
        self.assertTrue(none.endswith('Started from the defaults.'))
        self.assertNotIn('; ', none)

    def test_settings_lost_with_no_good_copy_hold_starts_until_save_is_set(self):
        with open(os.path.join('conf', 'settings.json'), 'w') as f:
            f.write('{"save": tr')
        manager = self._manager({})
        manager._update_project = lambda: None
        manager.daq_state = manager._load_or_create_state()
        self.assertTrue(manager.settings_unconfirmed())
        manager.set_save_data(True)
        self.assertFalse(manager.settings_unconfirmed())
        # With a good copy, nothing to confirm.
        from app.utils import conf_files
        conf_files.save_json(os.path.join('conf', 'settings.json'), {'run': 1, 'save': True, 'boards': []})
        with open(os.path.join('conf', 'settings.json'), 'w') as f:
            f.write('{')
        manager = self._manager({})
        manager._update_project = lambda: None
        manager.daq_state = manager._load_or_create_state()
        self.assertFalse(manager.settings_unconfirmed())
        self.assertTrue(manager.daq_state['save'])

    def test_a_start_is_refused_while_the_settings_are_unconfirmed(self):
        from app.runs import controller
        self.make('ana', 'admin')
        ana = self.login('ana')
        with mock.patch.object(controller.daq_mgr, 'settings_unconfirmed', return_value=True), \
                mock.patch.object(controller.daq_mgr, 'unconfirmed_boards', return_value=[]), \
                mock.patch.object(controller.demo, 'run_refusal', return_value=None), \
                mock.patch.object(controller.board_domain, 'run_refusal', return_value=None):
            answer = self.client.post('/experiment/start_run', headers=ana)
        self.assertEqual(answer.status_code, 409)
        self.assertEqual(answer.get_json()['code'], 'settings_unconfirmed')
        self.assertIn('Save', answer.get_json()['message'])

    def test_a_crash_loop_makes_one_backup_an_hour(self):
        import time
        from app.services import backup
        folder = backup.backups_dir(os.getcwd())
        os.makedirs(folder, exist_ok=True)
        self.assertEqual(backup._newest_automatic_age(os.getcwd()), float('inf'))
        open(os.path.join(folder, 'backup-20261207T100000Z-auto.zip'), 'w').close()
        self.assertLess(backup._newest_automatic_age(os.getcwd()), 3600)
        old = time.time() - 7200
        os.utime(os.path.join(folder, 'backup-20261207T100000Z-auto.zip'), (old, old))
        self.assertGreaterEqual(backup._newest_automatic_age(os.getcwd()), 3600)

    def test_an_interrupted_elog_import_says_what_was_saved(self):
        from app.logbook import elog_import
        with mock.patch.object(elog_import, '_state', {'state': 'idle'}):
            with open(elog_import.STATE_FILE, 'w') as f:
                json.dump({'state': 'running', 'done': 2300, 'saved': 2200, 'total': 20000, 'source': 'files'}, f)
            state = elog_import.status()
        self.assertIn('with 2200 of 20000 entries saved', state['message'])


if __name__ == '__main__':
    unittest.main()
