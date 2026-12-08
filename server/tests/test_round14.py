"""
Round 14: what the crash and shift tests and the code review found.

* S1 a board that did not stop keeps the acquisition running with no run:
  Start and the next run's settings are refused, the plain reset stops it;
* S2 a metadata.json that could not be written at the stop is said, and the
  startup writes again one that is older than its record;
* S3 a run's charge from its current.txt counts the time with no reading;
* M1 a start that fails after its acquisition started leaves no run folder
  without a record, and says why in plain words;
* M2 after a run the next number is the next free one;
* M5 the run recovery failing does not skip the temporary-file clean-up;
* M6 the old plug-in import paths;
* M8 a plug-in file that failed to import is not "loaded";
* M9 a run-files problem is not called a board failure;
* M12 the metric port taken by another program is said so.
"""

import glob
import json
import os
import socket
import sqlite3
import subprocess
import sys
import unittest
from datetime import datetime
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment
from tests.test_round11_lifecycle import Restarted
from tests.test_current_plugins import InAScratchInstallation

from app import db
from app.models.run_metadata import RunMetadata

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOARD = [{'id': '0', 'name': 'V1730', 'link_type': 'USB', 'dpp': 'DPP-PHA'}]


class Signed(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')

    def post(self, path, body=None):
        return self.client.post(path, json=body if body is not None else {}, headers=self.ana)

    def row(self, number, start=None, end=None, **fields):
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=number, start_time=start or datetime(2026, 3, 14, 8),
                                       end_time=end, **fields))
            db.session.commit()

    def read(self, number):
        with self.app.app_context():
            row = RunMetadata.query.filter_by(run_number=number).first()
            return None if row is None else {c: getattr(row, c) for c in ('notes', 'accumulated_charge')}


# S1 ── the acquisition that a Stop did not stop ───────────────────────────────
class AcquisitionLeftRunning(unittest.TestCase):
    def test_a_driver_that_did_not_stop_keeps_the_acquisition_running(self):
        from app.boards.acquisition import Acquisition
        acq = Acquisition()
        driver = mock.Mock(label='CAEN', start_order=0, notes=mock.Mock(return_value=[]))
        driver.stop.side_effect = RuntimeError('link lost')
        acq._groups, acq._running = [(driver, [{'id': '0'}])], True
        with mock.patch.object(Acquisition, '_finish_coincidences'):
            self.assertFalse(acq.stop())
            self.assertTrue(acq.is_running())
            driver.stop.side_effect = None
            self.assertTrue(acq.stop())
        self.assertFalse(acq.is_running())


class AcquiringWithoutARun(Signed):
    def acquiring(self):
        from app.runs import controller
        return mock.patch.object(controller.acq, 'is_running', return_value=True)

    def test_start_and_the_next_runs_settings_are_refused(self):
        with self.acquiring():
            for path, body in (('/experiment/start_run', {}), ('/experiment/set_run_number', {'value': 3}),
                               ('/experiment/set_save_data', {'value': True})):
                answer = self.post(path, body)
                self.assertEqual((answer.status_code, answer.get_json().get('code')), (409, 'acquiring'), path)
                self.assertIn('Reset acquisition', answer.get_json()['message'])

    def test_the_plain_reset_stops_it(self):
        from app.runs import controller
        with self.acquiring(), mock.patch.object(controller, 'reset', return_value=True) as reset:
            answer = self.post('/experiment/reset')
        self.assertEqual(answer.status_code, 200, answer.get_json())
        reset.assert_called_once()

    def test_a_reset_that_fails_says_why(self):
        from app.runs import controller
        with self.acquiring(), mock.patch.object(controller, 'reset', return_value=False), \
                mock.patch.object(controller.acq, 'last_stop_error', 'CAEN boards (link lost)', create=True):
            answer = self.post('/experiment/reset')
        self.assertNotEqual(answer.status_code, 200)
        self.assertIn('CAEN boards (link lost)', answer.get_json()['message'])


# S2 ── metadata.json judged by whether it was written ─────────────────────────
class MetadataAtTheStop(Signed):
    N = 9141

    def test_a_stale_metadata_json_does_not_hide_the_failure(self):
        from app.runs import controller
        from app.services import run_records
        directory = os.path.join('data', f'run{self.N}')
        os.makedirs(directory)
        with open(os.path.join(directory, 'metadata.json'), 'w') as f:
            json.dump({'Run Number': self.N, 'Stop Time': None}, f)
        self.row(self.N, end=datetime(2026, 3, 14, 9))
        run_records.failed(self.N, 'metadata.json', 'Permission denied')
        with self.app.app_context(), \
                mock.patch('app.services.run_metadata_snapshot.sync_run_metadata_file', return_value=False), \
                mock.patch.object(controller, 'report_problem') as problem:
            said = controller._report_run_records(self.N)
        self.assertIn('metadata.json', said)
        self.assertIn('metadata.json', problem.call_args.args[1])
        self.assertEqual(run_records.take(self.N), {})

    def test_the_startup_writes_again_a_metadata_json_older_than_its_record(self):
        from app.runs import recovery
        directory = os.path.join('data', f'run{self.N}')
        os.makedirs(directory)
        with open(os.path.join(directory, 'metadata.json'), 'w') as f:
            json.dump({'Run Number': self.N, 'Start Time': '2026-03-14T08:00:00', 'Stop Time': None}, f)
        self.row(self.N, end=datetime(2026, 3, 14, 9))
        with self.app.app_context():
            recovery.finish_interrupted_runs()
        with open(os.path.join(directory, 'metadata.json')) as f:
            self.assertIsNotNone(json.load(f)['Stop Time'])


# S3 ── the time with no reading, also in the startup's charge ─────────────────
CURRENT = '### Start time: 2026-03-14 08:00:00.000000 ###\n# Time(s)\tCh0(uA)\n0.0\t2.0\n10.0\t2.0\n'


class ChargeFromTheCurrentLog(Signed):
    N = 9142

    def test_the_gap_to_the_runs_end_is_noted(self):
        from app.runs import recovery
        directory = os.path.join('data', f'run{self.N}')
        os.makedirs(directory)
        with open(os.path.join(directory, 'current.txt'), 'w') as f:
            f.write(CURRENT)
        with open(os.path.join(directory, 'metadata.json'), 'w') as f:
            json.dump({'Run Number': self.N, 'Start Time': '2026-03-14T08:00:00',
                       'Stop Time': '2026-03-14T08:02:00'}, f)
        self.row(self.N, end=datetime(2026, 3, 14, 8, 2))
        with self.app.app_context():
            recovery.finish_interrupted_runs()
        read = self.read(self.N)
        self.assertAlmostEqual(read['accumulated_charge'], 20.0, places=3)
        self.assertIn('no reading for 110 s', read['notes'])


# M1 ── a start that fails after its acquisition started ───────────────────────
class FailedStart(Signed):
    N = 9143

    def test_it_leaves_no_run_folder_without_a_record(self):
        from sqlalchemy.exc import OperationalError
        from app.runs import controller, records

        def configure(boards, number, directory, **kw):
            os.makedirs(directory, exist_ok=True)
            open(os.path.join(directory, f'run_{number}_0000.caendat'), 'wb').close()
            return True

        full = OperationalError('INSERT INTO run_metadata (run_number) VALUES (?)', (self.N,),
                                sqlite3.OperationalError('database or disk is full'))
        acq = controller.acq
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=False), \
                mock.patch.dict(controller.daq_mgr.daq_state, {'run': self.N, 'save': True, 'boards': BOARD}), \
                mock.patch.object(controller.demo, 'run_refusal', return_value=None), \
                mock.patch.object(controller.board_domain, 'run_refusal', return_value=None), \
                mock.patch.object(controller.daq_mgr, '_update_project'), \
                mock.patch.object(controller.daq_mgr, 'snapshot_run_registers'), \
                mock.patch.object(controller.daq_mgr, 'release_digitizers'), \
                mock.patch.object(controller.daq_mgr, 'reacquire_digitizers', return_value={}), \
                mock.patch.object(controller.daq_mgr, 'start_board_monitoring'), \
                mock.patch.object(controller.daq_mgr, 'stop_board_monitoring'), \
                mock.patch.object(controller.daq_mgr, 'set_running_state'), \
                mock.patch.object(acq, 'is_running', return_value=False), \
                mock.patch.object(acq, 'coincidences_only_refusal', return_value=None), \
                mock.patch.object(acq, 'configure', side_effect=configure), \
                mock.patch.object(acq, 'start', return_value=True), \
                mock.patch.object(acq, 'stop', return_value=True), \
                mock.patch.object(acq, 'board_info_all', return_value=[]), \
                mock.patch.object(acq, 'software_versions', return_value={}), \
                mock.patch.object(records, 'create_record', side_effect=full):
            failed = self.post('/experiment/start_run')
        self.assertEqual(failed.status_code, 500, failed.get_json())
        message = failed.get_json()['message']
        self.assertIn('disk is full', message)
        self.assertNotIn('INSERT', message)
        self.assertNotIn('SQL', message)
        self.assertFalse(os.path.exists(os.path.join('data', f'run{self.N}')))
        kept = glob.glob(os.path.join('data', f'run{self.N}.failed-start-*'))
        self.assertEqual(len(kept), 1)
        self.assertTrue(os.path.isfile(os.path.join(kept[0], f'run_{self.N}_0000.caendat')))
        self.assertIn(os.path.basename(kept[0]), message)
        with self.app.app_context():
            self.assertFalse(records.run_exists(self.N))


# M2 ── the next number after a run ────────────────────────────────────────────
class NextNumberAfterARun(Restarted):
    def test_is_the_next_free_one(self):
        from app.runs import controller
        from tests.test_auto_restart import OLD_RUN
        with self.app.app_context():
            for n in (OLD_RUN + 1, OLD_RUN + 2, OLD_RUN + 3):
                db.session.add(RunMetadata(run_number=n, start_time=datetime(2026, 3, 14, 8),
                                           end_time=datetime(2026, 3, 14, 9)))
            db.session.commit()
            controller.stop('stop', by='ana')
        self.assertEqual(self.daq_mgr.get_run_number(), OLD_RUN + 4)


# M5 ── the two startup repairs on their own ───────────────────────────────────
class StartupRepairs(Signed):
    def test_a_failed_run_recovery_does_not_skip_the_clean_up(self):
        from app import boards
        daq = boards.get_manager()
        flask_app = daq.flask_app
        self.addCleanup(setattr, daq, 'flask_app', flask_app)
        import main
        from app.runs import recovery
        from app.services import crash_recovery
        with mock.patch.object(recovery, 'recover', side_effect=RuntimeError('database locked')), \
                mock.patch.object(crash_recovery, 'repair_after_start') as clean:
            main.repair_after_crash()
        clean.assert_called_once()


# M6 ── the plug-in import paths from before the restructuring ─────────────────
class OldImportPaths(unittest.TestCase):
    def python(self, *args):
        return subprocess.run([sys.executable, *args], cwd=SERVER_DIR, capture_output=True, text=True,
                              timeout=120, env={**os.environ, 'TEST_FLAG': 'True'})

    def test_they_import(self):
        done = self.python('-c', '; '.join((
            'from app.hardware.daq.testing import conformance_case',
            'from app.hardware.daq.base import DaqDriver',
            'import app.hardware.daq.listmode as lm',
            'from app.hardware.daq.listmode import read_list_mode',
            'from app.hardware.current.registry import get',
            'from app.boards.drivers import listmode, base',
            'assert lm is listmode',
            'from app.hardware.daq.base import DaqDriver as D',
            'assert D is base.DaqDriver')))
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_kit_runs_from_its_old_path(self):
        done = self.python('-m', 'app.hardware.daq.testing', '--help')
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn('conformance kit', done.stdout)
        self.assertNotIn('Warning', done.stderr)


# M8 ── a plug-in file that failed to import ───────────────────────────────────
class BrokenPlugin(InAScratchInstallation):
    def test_is_not_loaded(self):
        from app.readers.current import registry
        from app.routes import site
        self.plugin('broken.py', 'import no_such_module_anywhere\n')
        registry.load_plugins()
        files = {f['name']: f for f in site._plugin_listing()['kinds']['current']['files']}
        self.assertFalse(files['broken.py']['loaded'])
        self.assertTrue(files['broken.py']['errors'])


# M9 ── a run-files problem is said as one ─────────────────────────────────────
class RunFilesProblem(unittest.TestCase):
    def test_is_not_called_a_board_failure(self):
        from app.services import run_records
        manager = mock.Mock()
        with mock.patch('app.services.alerting.get_alert_manager', return_value=manager), \
                mock.patch('app.logbook.automatic_entry'):
            run_records.report_problem('Run 4: files not written', 'These files of run 4 could not be written.',
                                       run_number=4)
        kwargs = manager.board_failure.call_args.kwargs
        self.assertEqual(kwargs.get('title'), 'Run 4: files not written')

    def test_the_alarm_says_it_in_its_message_and_names_no_board(self):
        from app.services.alerting import AlertManager
        manager = AlertManager.__new__(AlertManager)
        manager.rules = [{'id': 'r', 'enabled': True, 'type': 'board_failure', 'name': 'Board failure'}]
        manager._lock = mock.MagicMock()
        manager.clock = lambda: 0.0
        manager.sources = mock.Mock()
        manager._state_for = mock.Mock(return_value={'latched': False})
        manager._fire = mock.Mock(return_value={})
        manager.board_failure('DAQ', 'These files of run 4 could not be written.', run_number=4,
                              title='Run 4: files not written')
        _rule, subject, title, lines, *_ = manager._fire.call_args.args
        # Round 15 (M4): under the rule's own name, the problem in the message.
        self.assertEqual((title, lines[0]), ('Board failure', 'Run 4: files not written'))
        self.assertFalse(any(line.startswith('Board ') for line in lines), lines)


# M12 ── the metric port held by another program ───────────────────────────────
class PortInUse(unittest.TestCase):
    def test_is_said_so(self):
        from app.services.carbon_listener import CarbonListener
        holder = socket.socket()
        holder.bind(('127.0.0.1', 0))
        holder.listen(1)
        self.addCleanup(holder.close)
        listener = CarbonListener(mock.Mock(), host='127.0.0.1', port=holder.getsockname()[1], retry_bind_s=60)
        self.addCleanup(listener.stop)
        self.assertFalse(listener.start())
        self.assertTrue(listener.status()['in_use'])


if __name__ == '__main__':
    unittest.main()
