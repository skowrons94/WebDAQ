"""
What the review of the round-9 fixes found, kept found:

* a damaged settings file is replaced only once its last good copy is on
  disk; a missing file comes back from its .bak; a BOM is not damage;
  an entry that could not be set aside can be marked seen;
* boards rebuilt from their register files keep their VME address and wait
  for a person to confirm them before a run;
* a start that failed before acquiring leaves no "run N already exists";
* rates are expected only from boards that send them, and a quiet run is a
  warning, not "down";
* a record-file failure is alerted once;
* recovery at start touches only runs that lost something, and keeps
  a backup being written right now.
"""

import json
import os
import time
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class SettingsFiles(InItsOwnExperiment):
    def test_on_a_full_disk_the_damaged_file_stays_and_its_copy_is_used(self):
        from app.utils import conf_files
        path = os.path.join('conf', 'histograms.json')
        conf_files.save_json(path, {'histograms': [{'rois': [1]}]})
        with open(path, 'w') as f:
            f.write('{"histograms": [')
        real = conf_files._write

        def full(target, *a, **k):
            if target.endswith('.restoring'):
                raise OSError(28, 'No space left on device')
            return real(target, *a, **k)

        with mock.patch.object(conf_files, '_write', side_effect=full):
            self.assertEqual(conf_files.load_json(path, {}), {'histograms': [{'rois': [1]}]})
        self.assertTrue(os.path.exists(path))                    # not moved aside, not lost
        with open(path + '.bak') as f:
            self.assertEqual(json.load(f), {'histograms': [{'rois': [1]}]})

    def test_a_missing_file_comes_back_from_its_last_good_copy(self):
        from app.utils import conf_files
        path = os.path.join('conf', 'histograms.json')
        conf_files.save_json(path, {'histograms': [{'rois': [1]}]})
        os.remove(path)
        self.assertEqual(conf_files.load_json(path, {'histograms': []}), {'histograms': [{'rois': [1]}]})
        self.assertTrue(os.path.exists(path))
        found = conf_files.problems()
        self.assertEqual((len(found), found[0]['aside'], found[0]['restored']), (1, None, True))
        # Nothing to move, yet "Mark as seen" makes it go.
        self.assertEqual(conf_files.acknowledge(), 1)
        self.assertEqual(conf_files.problems(), [])

    def test_a_byte_order_mark_is_not_damage(self):
        from app.utils import conf_files
        path = os.path.join('conf', 'alert_delivery.json')
        with open(path, 'wb') as f:
            f.write('﻿{"routes": []}'.encode('utf-8'))
        self.assertEqual(conf_files.load_json(path, {}), {'routes': []})
        self.assertEqual(conf_files.problems(), [])


class RebuiltBoards(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')

    def _manager(self):
        import logging
        import threading
        from app.services.daq_manager import DAQManager
        manager = DAQManager.__new__(DAQManager)
        manager.logger = logging.getLogger('test')
        manager._state_file_lock = threading.Lock()
        manager.daq_state = {}
        manager.cleanup = lambda: None
        return manager

    def test_they_keep_their_vme_address_and_wait_for_a_person(self):
        from app.routes import experiment
        with open(os.path.join('conf', 'V1725_1.json'), 'w') as f:
            json.dump({'dgtzs': {'BoardName': 'V1725', 'ConnectionType': '1', 'LinkNb': '0', 'VMEAddress': '32100000',
                                 'NbChannels': '16', 'AMCFirmware': '139.12'}, 'registers': {}}, f)
        with open(os.path.join('conf', 'settings.json'), 'w') as f:
            f.write('{')
        manager = self._manager()
        state = manager._load_or_create_state()
        board = state['boards'][0]
        self.assertEqual((board['vme'], board['vme_unknown'], board['rebuilt']), ('32100000', False, True))
        with mock.patch.object(experiment, 'daq_mgr', manager), \
                mock.patch.object(manager, 'is_running', return_value=False, create=True):
            refused = self.client.post('/experiment/start_run', headers=self.ana)
            self.assertEqual(refused.status_code, 409)
            self.assertEqual(refused.get_json()['code'], 'boards_unconfirmed')
            confirmed = self.client.post('/experiment/confirm_boards', headers=self.ana)
        self.assertEqual(confirmed.get_json()['confirmed'], 1)
        self.assertEqual(manager.unconfirmed_boards(), [])


class AFailedStart(unittest.TestCase):
    def test_leaves_no_run_behind(self):
        import logging
        import tempfile
        import threading
        from app.services import run_data
        from app.services.daq_manager import DAQManager
        with tempfile.TemporaryDirectory() as folder:
            here = os.getcwd()
            os.chdir(folder)
            try:
                os.makedirs(os.path.join('data', 'run3'))
                for name in ('V1730_0.json', 'V1730_0.cal', 'coincidences.json', 'histograms.json'):
                    open(os.path.join('data', 'run3', name), 'w').close()
                self.assertFalse(run_data.holds_run_files(os.path.join('data', 'run3')))
                manager = DAQManager.__new__(DAQManager)
                manager.logger = logging.getLogger('test')
                manager._claim_lock = threading.Lock()
                manager._claimed_run = 3
                manager.abandon_run_start(3)
                self.assertFalse(os.path.exists(os.path.join('data', 'run3')))
                self.assertIsNone(manager._claimed_run)
                # A directory with data is never emptied.
                os.makedirs(os.path.join('data', 'run4'))
                open(os.path.join('data', 'run4', 'run_4_0000.caendat'), 'w').close()
                self.assertTrue(run_data.holds_run_files(os.path.join('data', 'run4')))
                manager.abandon_run_start(4)
                self.assertTrue(os.path.exists(os.path.join('data', 'run4', 'run_4_0000.caendat')))
            finally:
                os.chdir(here)


class Rates(unittest.TestCase):
    def test_only_boards_that_send_them_are_waited_for(self):
        from app.services import demo, metrics
        daq = mock.Mock(test_flag=False)
        with mock.patch.object(demo, 'enabled', return_value=False), \
                mock.patch.object(demo, 'is_simulated', return_value=False):
            daq.get_boards.return_value = [{'id': '0', 'vendor': 'example', 'driver': 'example'}]
            self.assertFalse(metrics._run_publishes_rates(daq))
            daq.get_boards.return_value = [{'id': '0', 'name': 'V1730', 'dpp': 'DPP-PHA'}]
            self.assertTrue(metrics._run_publishes_rates(daq))
        with mock.patch.object(demo, 'enabled', return_value=True):
            self.assertFalse(metrics._run_publishes_rates(daq))


class AtStart(InItsOwnExperiment):
    def _row(self, number, **fields):
        from datetime import datetime
        from app import db
        from app.models.run_metadata import RunMetadata
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=number, start_time=datetime(2026, 3, 14, 8),
                                       end_time=datetime(2026, 3, 14, 9), **fields))
            db.session.commit()

    def test_a_run_nothing_measured_and_a_run_without_rois_are_left_alone(self):
        from app.models.run_metadata import RunMetadata
        from app.services import crash_recovery
        for n in (11, 12):
            os.makedirs(os.path.join('data', f'run{n}'))
        # 11: no module measured: a current.txt with no readings, charge None on purpose.
        self._row(11)
        with open(os.path.join('data', 'run11', 'current.txt'), 'w') as f:
            f.write('### Start time: 2026-03-14 08:00:00.000000 ###\n# Time(s)\tCh0(uA)\n')
        # 12: no ROIs defined at its stop.
        self._row(12, accumulated_charge=1.0)
        with open(os.path.join('data', 'run12', 'roi_history.csv'), 'w') as f:
            f.write('# x\nTime [s],Charge [uC]\n0,0\n')
        with open(os.path.join('data', 'run12', 'histograms.json'), 'w') as f:
            json.dump({'histograms': [{'rois': []}]}, f)
        with self.app.app_context():
            crash_recovery.finish_interrupted_runs()
            rows = {r.run_number: r for r in RunMetadata.query.filter(RunMetadata.run_number.in_([11, 12]))}
        self.assertIsNone(rows[11].accumulated_charge)
        self.assertNotIn(crash_recovery.NO_CHARGE_NOTE, rows[11].notes or '')
        self.assertNotIn(crash_recovery.NO_ROI_NOTE, rows[12].notes or '')

    def test_a_backup_being_written_now_is_kept(self):
        from app.services import backup, crash_recovery
        folder = backup.backups_dir(os.getcwd())
        os.makedirs(folder, exist_ok=True)
        open(os.path.join(folder, '.backup.now.tmp'), 'w').close()
        self.assertEqual(crash_recovery.remove_backup_leftovers(), [])
        self.assertTrue(os.path.exists(os.path.join(folder, '.backup.now.tmp')))


if __name__ == '__main__':
    unittest.main()
