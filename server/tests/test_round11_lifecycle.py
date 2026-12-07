"""
Round 11: the run lifecycle's inconsistencies, each found by mapping every
way a run starts, stops and is recovered (scratchpad LIFECYCLE_NOTES.md),
and each fixed where it was, without a redesign.
"""

import os
import time
import shutil
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class Signed(InItsOwnExperiment):
    """An admin signed in; no tests of its own."""
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')
        from app.services.daq_manager import get_daq_manager
        self.daq = get_daq_manager()

    def post(self, path, body=None):
        return self.client.post(path, json=body if body is not None else {}, headers=self.ana)


class Lifecycle(Signed):
    # 1 ── the charge module is not switched during a run or a start/stop ─────
    def test_the_current_module_is_not_switched_during_a_run(self):
        from app.routes import current
        with mock.patch.object(current.daq_mgr, 'is_running', return_value=True), \
                mock.patch.object(current, 'switch_module') as switch:
            refused = self.post('/current/module_type', {'module_type': 'none'})
        self.assertEqual(refused.status_code, 409, refused.get_json())
        switch.assert_not_called()

    def test_nor_while_a_start_or_stop_holds_the_run_lock(self):
        from app.routes import current
        self.assertTrue(self.daq.run_lock.acquire(blocking=False))
        try:
            with mock.patch.object(current, 'switch_module') as switch:
                refused = self.post('/current/module_type', {'module_type': 'none'})
        finally:
            self.daq.run_lock.release()
        self.assertEqual(refused.status_code, 409, refused.get_json())
        switch.assert_not_called()

    # 2 ── a start that fails while preparing gives the run directory back ────
    def test_a_failed_prepare_puts_the_overwritten_run_back(self):
        from app.routes import experiment
        from app.services.daq_manager import overwrite_marker
        number = 9104
        run_dir = os.path.join('data', f'run{number}')
        os.makedirs(run_dir)
        open(os.path.join(run_dir, f'run_{number}_0000.caendat'), 'wb').close()
        self.addCleanup(remove_run_dirs, number)
        board = [{'id': '0', 'name': 'V1730', 'link_type': 'USB', 'dpp': 'DPP-PHA'}]
        # The second register snapshot (after the old run was set aside) fails.
        with mock.patch.object(experiment.daq_mgr, 'is_running', return_value=False), \
                mock.patch.dict(experiment.daq_mgr.daq_state, {'run': number, 'save': True, 'boards': board}), \
                mock.patch.object(experiment.demo, 'run_refusal', return_value=None), \
                mock.patch.object(experiment.driver_runs, 'run_refusal', return_value=None), \
                mock.patch.object(experiment.caen_acq, 'coincidences_only_refusal', return_value=None), \
                mock.patch.object(experiment.daq_mgr, '_update_project'), \
                mock.patch.object(experiment.daq_mgr, '_snapshot_run_registers',
                                  side_effect=[None, OSError('disk')]):
            failed = self.post('/experiment/start_run', {'overwrite': True})
        self.assertEqual(failed.status_code, 500, failed.get_json())
        self.assertTrue(os.path.isfile(os.path.join(run_dir, f'run_{number}_0000.caendat')))
        self.assertFalse(os.path.exists(overwrite_marker(number)))
        self.assertIsNone(experiment.daq_mgr._claimed_run)


def remove_run_dirs(number):
    import glob
    for path in glob.glob(os.path.join('data', f'run{number}*')):
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.remove(path)


# 3, 12 ── the auto-restart: a failed new start gives its directory back, and
# the old run is closed like at Stop ───────────────────────────────────────────
from tests import test_auto_restart as _ar   # noqa: E402


class Restarted(_ar.AutoRestartTests):
    """The auto-restart's fakes, without its tests (they run in their module)."""


for _name in [n for n in dir(_ar.AutoRestartTests) if n.startswith('test_')]:
    setattr(Restarted, _name, None)


class AutoRestartLifecycle(Restarted):
    def _restart(self):
        from app.routes import experiment
        with mock.patch.object(self.daq_mgr, 'abandon_run_start',
                               wraps=self.daq_mgr.abandon_run_start) as abandon:
            experiment.perform_auto_restart('0', 'PLL lock loss')
        return abandon

    def test_a_restart_that_cannot_prepare_gives_its_directory_back(self):
        with mock.patch.object(self.daq_mgr, 'prepare_run_start', return_value=False):
            abandon = self._restart()
        abandon.assert_called_with(_ar.NEW_RUN)

    def test_a_restart_that_cannot_start_gives_its_directory_back(self):
        self.caen.start.return_value = False
        abandon = self._restart()
        abandon.assert_called_with(_ar.NEW_RUN)

    def test_the_old_run_says_when_its_data_stopped(self):
        self.caen.writer_failure.return_value = 1_700_000_000
        self._restart()
        self.assertIn('stopped being written', self.run_meta(_ar.OLD_RUN).notes)

    def test_the_old_runs_unwritten_files_are_reported(self):
        from app.routes import experiment
        from app.services import run_records
        run_records.failed(_ar.OLD_RUN, 'roi.json', 'disk full')
        with mock.patch.object(experiment, '_daq_problem') as problem:
            self._restart()
        subjects = [c.args[0] for c in problem.call_args_list]
        self.assertIn(f'Run {_ar.OLD_RUN}: files not written', subjects)
        self.assertEqual(run_records.pending(_ar.OLD_RUN), {})

    def _reset(self):
        from app.services import caen_acquisition as caen_module
        with mock.patch.object(caen_module, 'get_caen_acquisition', return_value=self.caen), \
                self.app.app_context():
            self.daq_mgr.reset_acquisition()

    def test_a_reset_closes_the_run_like_a_stop(self):
        from app.routes import experiment
        from app.services import run_records
        self.caen.writer_failure.return_value = 1_700_000_000
        run_records.failed(_ar.OLD_RUN, 'roi.json', 'disk full')
        with mock.patch.object(experiment, '_daq_problem') as problem:
            self._reset()
        notes = self.run_meta(_ar.OLD_RUN).notes
        self.assertIn('Ended by a reset of the acquisition', notes)
        self.assertIn('stopped being written', notes)
        self.assertIn(f'Run {_ar.OLD_RUN}: files not written', [c.args[0] for c in problem.call_args_list])


# 4 ── a driver that says it did not stop is a failed stop ─────────────────────
class DriverStop(unittest.TestCase):
    def test_a_driver_stop_that_says_false_fails_the_stop(self):
        from app.services.caen_acquisition import CaenAcquisition
        acq = CaenAcquisition.__new__(CaenAcquisition)
        acq.daq, acq.logger = None, mock.Mock()
        drivers = mock.Mock()
        drivers.stop.return_value = False
        with mock.patch.object(CaenAcquisition, '_sis_boards', new_callable=mock.PropertyMock, return_value=[]), \
                mock.patch.object(CaenAcquisition, '_driver_boards', new_callable=mock.PropertyMock,
                                  return_value=[{'id': '5'}]), \
                mock.patch.object(CaenAcquisition, '_drv', return_value=drivers), \
                mock.patch.object(CaenAcquisition, '_finish_coincidences'):
            self.assertFalse(acq.stop())
        self.assertIn('driver boards', acq.last_stop_error)


# 5 ── one charge reset per start, as the integration starts ───────────────────
class OneChargeReset(Restarted):
    def test_a_restart_resets_the_charge_once(self):
        from app.routes import experiment
        experiment.perform_auto_restart('0', 'PLL lock loss')
        self.assertEqual(self.controller.reset_accumulated_charge.call_count, 1)

    def test_a_restart_opens_the_new_runs_records_after_its_acquisition(self):
        from app.routes import experiment
        order = []
        self.caen.start.side_effect = lambda: order.append('acquisition') or True
        self.controller.set_save_data.side_effect = lambda on, path: on and order.append('current')
        experiment.perform_auto_restart('0', 'PLL lock loss')
        self.assertEqual(order, ['acquisition', 'current'])
        self.assertEqual(self.stats.started, [_ar.NEW_RUN])


# 7 ── the overwrite question asks exactly when Start would refuse ─────────────
class OneRunExistsRule(Signed):
    NUMBER = 9107

    def setUp(self):
        super().setUp()
        self.addCleanup(remove_run_dirs, self.NUMBER)
        patched = mock.patch.dict(self.daq.daq_state, {'run': self.NUMBER, 'save': True})
        patched.start()
        self.addCleanup(patched.stop)
        p = mock.patch.object(self.daq, '_update_project')
        p.start()
        self.addCleanup(p.stop)

    def asks(self):
        return self.client.get('/experiment/check_run_directory', headers=self.ana).get_json()

    def test_not_for_the_settings_a_failed_start_left(self):
        os.makedirs(f'data/run{self.NUMBER}')
        open(f'data/run{self.NUMBER}/V1730_0.json', 'w').close()
        self.assertFalse(self.asks())

    def test_but_for_a_finished_record_without_files(self):
        from datetime import datetime
        from app import db
        from app.models.run_metadata import RunMetadata
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=self.NUMBER, start_time=datetime(2026, 1, 1),
                                       end_time=datetime(2026, 1, 1, 1)))
            db.session.commit()
        self.assertTrue(self.asks())

    def test_and_for_run_files(self):
        os.makedirs(f'data/run{self.NUMBER}')
        open(f'data/run{self.NUMBER}/run_{self.NUMBER}_0000.caendat', 'wb').close()
        self.assertTrue(self.asks())


# R2, R3, R6 ── overwrite markers and the crash recovery ───────────────────────
class Recovery(Signed):
    N = 4

    def _row(self, **fields):
        from datetime import datetime
        from app import db
        from app.models.run_metadata import RunMetadata
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=self.N, start_time=datetime(2026, 3, 14, 8),
                                       end_time=datetime(2026, 3, 14, 9), **fields))
            db.session.commit()

    def _read(self):
        from app.models.run_metadata import RunMetadata
        with self.app.app_context():
            row = RunMetadata.query.filter_by(run_number=self.N).first()
            return {c: getattr(row, c) for c in ('notes', 'terminal_voltage', 'user_id', 'username',
                                                  'board_info', 'software_versions', 'sync_mode',
                                                  'target_name', 'accumulated_charge')}

    def _marker(self, at, with_data=True):
        import json
        from app.services.daq_manager import overwrite_marker
        aside = os.path.join('data', f'run{self.N}.overwritten-1')
        os.makedirs(aside)
        open(os.path.join(aside, f'run_{self.N}_0000.caendat'), 'wb').close()
        os.makedirs(os.path.join('data', f'run{self.N}'))
        if with_data:
            open(os.path.join('data', f'run{self.N}', f'run_{self.N}_0000.caendat'), 'wb').close()
        with open(overwrite_marker(self.N), 'w') as f:
            json.dump({'run': self.N, 'aside': aside, 'at': at}, f)
        return aside

    def test_r2_a_recovered_overwrite_resets_the_record_like_a_start(self):
        from app.services import crash_recovery
        self._row(terminal_voltage=400.0, user_id=7, username='old', board_info='[{"id": 0}]',
                  software_versions='{"x": 1}', sync_mode='daisy-chain', target_name='Ta')
        self._marker('2026-03-15T08:00:00')
        with self.app.app_context():
            crash_recovery.finish_overwrites()
        row = self._read()
        for field in ('terminal_voltage', 'user_id', 'username', 'board_info', 'software_versions',
                      'sync_mode', 'target_name'):
            self.assertIsNone(row[field], field)

    def test_r3_a_marker_older_than_the_record_leaves_the_record(self):
        from app.services import crash_recovery
        from app.services.daq_manager import overwrite_marker
        self._row(notes='good run', accumulated_charge=3.0)
        self._marker('2026-03-14T07:00:00')                    # before the record's start
        with self.app.app_context():
            crash_recovery.finish_overwrites()
        row = self._read()
        self.assertEqual((row['notes'], row['accumulated_charge']), ('good run', 3.0))
        self.assertFalse(os.path.exists(overwrite_marker(self.N)))

    def test_r3_a_stop_keeps_the_marker_of_a_record_never_made(self):
        # r12 review: removing it at stop left the earlier run's identifier,
        # DOI and labels on the new data for good.
        from app.services.daq_manager import overwrite_marker
        self._marker('2026-03-15T08:00:00')
        with mock.patch.object(self.daq, '_update_project'), \
                mock.patch.object(self.daq, '_notify_run_state'), \
                mock.patch.dict(self.daq.daq_state, {'running': True}):
            self.daq._claimed_run = self.N
            self.daq.set_running_state(False)
        self.assertTrue(os.path.exists(overwrite_marker(self.N)))

    def test_r13_its_stop_makes_the_record_the_new_runs(self):
        # r13 review: keeping the marker until a later startup erased what
        # was written for the new run meanwhile. The stop does it at once.
        from datetime import datetime
        from app import db
        from app.models.run_metadata import RunMetadata
        from app.services.daq_manager import overwrite_marker
        self._row(notes='beam tuning notes', accumulated_charge=3.0, target_name='old target', flag='good')
        with self.app.app_context():
            old_identifier = RunMetadata.query.filter_by(run_number=self.N).first().identifier
        self._marker('2026-03-15T08:00:00')
        state = {'run': self.N, 'save': True, 'running': True, 'start_time': '2026-03-15T08:00:01+00:00'}
        with self.app.app_context(), mock.patch.dict(self.daq.daq_state, state), \
                mock.patch.object(self.daq, 'increment_run_number'), \
                mock.patch.object(self.daq, 'set_running_state'), \
                self.assertLogs(self.daq.logger, 'WARNING') as said:
            self.daq.end_interrupted_run('a test')
            row = RunMetadata.query.filter_by(run_number=self.N).first()
            self.assertNotEqual(row.identifier, old_identifier)
            self.assertIsNone(row.target_name)
            self.assertEqual(row.flag, 'unknown')
            self.assertIsNone(row.accumulated_charge)          # the earlier run's charge is not this run's
            self.assertNotIn('beam tuning notes', row.notes)
            self.assertIn('[Ended by a test.]', row.notes)
            self.assertIsNotNone(row.end_time)
            self.assertGreater(row.start_time, datetime(2026, 3, 15))
        self.assertIn('beam tuning notes', '\n'.join(said.output))   # kept in the log
        self.assertFalse(os.path.exists(overwrite_marker(self.N)))

    def test_r12_a_marker_whose_earlier_run_is_already_back_leaves_the_record(self):
        # r12crash: a power cut after the earlier run was renamed back but
        # before the marker was removed; or before it was moved aside at all.
        import shutil
        from app.services import crash_recovery
        from app.services.daq_manager import overwrite_marker
        self._row(notes='shifter note', flag='good', accumulated_charge=3.0)
        aside = self._marker('2026-03-15T08:00:00')
        shutil.rmtree(os.path.join('data', f'run{self.N}'))
        os.rename(aside, os.path.join('data', f'run{self.N}'))          # the earlier run is back
        with self.app.app_context():
            crash_recovery.finish_overwrites()
        row = self._read()
        self.assertEqual((row['notes'], row['accumulated_charge']), ('shifter note', 3.0))
        self.assertFalse(os.path.exists(overwrite_marker(self.N)))

    def test_r3_a_start_that_wrote_files_and_failed_puts_the_earlier_run_back(self):
        import glob
        from app.services.daq_manager import overwrite_marker
        aside = self._marker('2026-03-15T08:00:00')
        self.daq.abandon_run_start(self.N)
        self.assertFalse(os.path.exists(overwrite_marker(self.N)))
        self.assertFalse(os.path.exists(aside))
        self.assertTrue(os.path.isfile(os.path.join('data', f'run{self.N}', f'run_{self.N}_0000.caendat')))
        self.assertEqual(len(glob.glob(os.path.join('data', f'run{self.N}.failed-start-*'))), 1)

    @unittest.skipIf(os.name == 'nt', 'Windows ignores the read-only bit on folders')
    def test_r6_a_read_only_archive_run_is_not_written(self):
        from app.services import crash_recovery
        directory = os.path.join('data', f'run{self.N}')
        os.makedirs(directory)
        with open(os.path.join(directory, 'current.txt'), 'w') as f:
            f.write('')
        self._row()
        os.chmod(directory, 0o555)
        self.addCleanup(os.chmod, directory, 0o755)
        with self.app.app_context(), \
                mock.patch('app.services.run_data.charge_from_current_file', return_value=2.0):
            crash_recovery.finish_interrupted_runs()          # no exception
        self.assertEqual(self._read()['accumulated_charge'], 2.0)
        self.assertNotIn('metadata.json', os.listdir(directory))
        from app.services import run_records
        self.assertEqual(run_records.pending(self.N), {})          # not reported as a failure


# R5 ── an older current.json without the keys does not block range changes ───
class ChargeSettingsMidRun(Signed):
    def test_unchanged_defaults_are_accepted_during_a_run(self):
        from app.routes import current
        with mock.patch.object(current, 'settings', {'module_type': 'tetramm'}), \
                mock.patch.object(current, 'controller', mock.MagicMock()), \
                mock.patch.object(current, 'module_error', None), \
                mock.patch.object(current, '_save_settings'), \
                mock.patch.object(current.daq_mgr, 'is_running', return_value=True):
            answer = self.post('/current/module_settings', {'port': 10001, 'charge_channel': 0,
                                                             'device_settings': {'RNG': '1'}})
            changed = self.post('/current/module_settings', {'charge_channel': 2})
        self.assertNotEqual(answer.status_code, 409, answer.get_json())
        self.assertEqual(changed.status_code, 409)



class CurrentRecordingMidRun(Signed):
    """r11use: the API stopped, reset or restarted the run's charge recording."""
    def test_the_recording_is_not_stopped_reset_or_restarted_during_a_run(self):
        from app.routes import current
        controller = mock.MagicMock()
        with mock.patch.object(current, 'controller', controller), \
                mock.patch.object(current, 'running', False), \
                mock.patch.object(current.daq_mgr, 'is_running', return_value=True), \
                mock.patch.object(current.daq_mgr, 'get_run_number', return_value=7):
            answers = {path: self.post(path).status_code
                       for path in ('/current/stop', '/current/reset', '/current/start/7')}
        self.assertEqual(answers, {p: 409 for p in answers})
        controller.set_save_data.assert_not_called()
        controller.reset.assert_not_called()

    def test_after_the_run_they_work(self):
        from app.routes import current
        controller = mock.MagicMock()
        controller.is_connected.return_value = False
        with mock.patch.object(current, 'controller', controller), \
                mock.patch.object(current.daq_mgr, 'is_running', return_value=False):
            self.assertEqual(self.post('/current/stop').status_code, 200)
            self.assertEqual(self.post('/current/reset').status_code, 200)



class DriverClose(unittest.TestCase):
    def test_a_close_that_fails_after_a_stop_is_no_failed_stop(self):
        from app.services.driver_runs import DriverRuns
        runs = DriverRuns.__new__(DriverRuns)
        import threading
        runs._lock, runs._running = threading.Lock(), True
        driver = mock.Mock()
        driver.close.side_effect = RuntimeError('handle already gone')
        runs._groups = [(driver, [])]
        self.assertTrue(runs.stop())
        driver.stop.side_effect = RuntimeError('board busy')
        self.assertFalse(runs.stop())



class DamagedBoardFile(Signed):
    """r12crash: a damaged register file was replaced by defaults, no copy kept."""
    BOARD = {'id': '0', 'name': 'V1730', 'link_type': 'USB', 'dpp': 'DPP-PSD', 'chan': 16}

    def _repair(self, damaged: bytes, good=None):
        import glob, json
        from app.utils import conf_files
        path = os.path.join('conf', 'V1730_0.json')
        for leftover in glob.glob(path + '*'):
            os.remove(leftover)
        self.addCleanup(lambda: [os.remove(p) for p in glob.glob(path + '*')])
        if good is not None:
            with open(path + '.bak', 'w') as f:
                json.dump(good, f)
        with open(path, 'wb') as f:
            f.write(damaged)
        before = len(conf_files.problems())
        with mock.patch.dict(self.daq.daq_state, {'boards': [dict(self.BOARD)]}), \
                mock.patch.object(self.daq, 'test_flag', True):
            self.daq._repair_board_configs()
        with open(path) as f:
            now = json.load(f)
        return now, glob.glob(path + '.unreadable-*'), len(conf_files.problems()) - before

    def test_its_last_good_copy_comes_back_and_the_damaged_one_is_kept(self):
        good = {'registers': {'reg_1020': {'value': '0x3E8'}}}
        now, kept, listed = self._repair('{"registers": {"reg_1020": "\xb5s'.encode('latin-1'), good)
        self.assertEqual(now, good)
        self.assertEqual((len(kept), listed), (1, 1))

    def test_without_one_the_defaults_and_the_damaged_one_is_kept(self):
        now, kept, listed = self._repair(b'{"registers": {"reg_10')
        self.assertTrue(now['registers'])
        self.assertEqual((len(kept), listed), (1, 1))

    def test_a_save_keeps_a_last_good_copy(self):
        from app.utils.board_files import write_json_atomic
        import json
        path = os.path.join('conf', 'V1730_9.json')
        self.addCleanup(lambda: [os.remove(p) for p in (path, path + '.bak') if os.path.exists(p)])
        write_json_atomic(path, {'registers': {'a': 1}}, backup=True)
        with open(path + '.bak') as f:
            self.assertEqual(json.load(f), {'registers': {'a': 1}})



class DamagedDeviceSettings(Signed):
    """r12crash: a Latin-1 rbd9103.json was never set aside (an error at every start)."""
    def test_each_comes_back_from_its_last_good_copy(self):
        import glob, logging
        from app.utils.rbd9103 import RBD9103Controller
        from app.utils.tetramm import TetrAMMController
        for cls, name, key, value in ((RBD9103Controller, 'rbd9103.json', 'range', 'R3'),
                                      (TetrAMMController, 'tetram.json', 'RNG', '200nA')):
            path = os.path.join('conf', name)
            self.addCleanup(lambda path=path: [os.remove(p) for p in glob.glob(path + '*')])
            device = cls.__new__(cls)
            device.logger = logging.getLogger('test')
            device.load_settings()                                   # the defaults, written
            device.settings[key] = value
            device.write_settings()
            with open(path, 'wb') as f:
                f.write(b'{"' + key.encode() + b'": "\xb5')
            device.settings = {}
            device.load_settings()
            self.assertEqual(device.settings[key], value, name)
            self.assertEqual(len(glob.glob(path + '.unreadable-*')), 1, name)


# 8 ── what touches the boards waits for a start or stop under way ─────────────
class HardwareDuringAStart(Signed):
    def test_each_is_refused_while_the_run_lock_is_held(self):
        from app.services import recovery
        self.assertTrue(self.daq.run_lock.acquire(blocking=False))
        try:
            with mock.patch.object(self.daq, 'is_running', return_value=False), \
                    mock.patch.object(self.daq, 'refresh_board_connection') as touched:
                answers = {path: self.post(path, body).status_code for path, body in (
                    ('/experiment/refresh_board_connections', {}),
                    ('/experiment/confirm_boards', {}),
                    ('/sis3316/probe', {'host': '10.0.0.9'}),
                    ('/experiment/demo', None),
                )}
                answers['/experiment/demo'] = self.client.put(
                    '/experiment/demo', json={'enabled': True}, headers=self.ana).status_code
                boards = recovery._reopen_boards()
            touched.assert_not_called()
        finally:
            self.daq.run_lock.release()
        self.assertEqual(set(answers.values()), {409}, answers)
        self.assertFalse(boards['success'])


# 9 ── a shutdown stops the board monitor and the spy before the acquisition ──
class _EndOfDaqPart(BaseException):
    """Ends the shutdown after its DAQ part (the rest stops this process's threads)."""


class Shutdown(Signed):
    def test_in_the_order_of_a_stop(self):
        flask_app = self.daq.flask_app
        self.addCleanup(setattr, self.daq, 'flask_app', flask_app)
        import main                                   # makes its own app: put back above
        from app.services import caen_acquisition, spy_manager
        order = []
        acq, spy = mock.Mock(), mock.Mock()
        acq.stop.side_effect = lambda: order.append('acquisition') or True
        spy.stop_spy.side_effect = lambda: order.append('spy')
        try:
            with mock.patch.object(self.daq, 'stop_board_monitoring', side_effect=lambda: order.append('monitor')), \
                    mock.patch.object(self.daq, 'is_running', return_value=False), \
                    mock.patch.object(self.daq, 'cleanup', side_effect=_EndOfDaqPart), \
                    mock.patch.object(caen_acquisition, 'get_caen_acquisition', return_value=acq), \
                    mock.patch.object(spy_manager, 'get_spy_manager', return_value=spy):
                main.cleanup_on_shutdown()
        except _EndOfDaqPart:
            pass
        finally:
            if self.daq.run_lock.locked():
                self.daq.run_lock.release()
        self.assertEqual(order, ['monitor', 'spy', 'acquisition'])


    def test_a_restart_from_the_page_does_not_wait_for_its_own_lock(self):
        flask_app = self.daq.flask_app
        self.addCleanup(setattr, self.daq, 'flask_app', flask_app)
        import main
        self.addCleanup(setattr, main, '_caller_holds_run_lock', False)
        self.addCleanup(setattr, main, '_restart_after_cleanup', main._restart_after_cleanup)
        self.assertTrue(self.daq.run_lock.acquire(blocking=False))   # as the restart routes hold it
        self.addCleanup(lambda: self.daq.run_lock.locked() and self.daq.run_lock.release())
        started = time.monotonic()
        try:
            with mock.patch.object(self.daq, 'stop_board_monitoring'), \
                    mock.patch.object(self.daq, 'is_running', return_value=False), \
                    mock.patch.object(self.daq, 'cleanup', side_effect=_EndOfDaqPart):
                main.restart_for_update()        # stops before its exit: cleanup raises
        except _EndOfDaqPart:
            pass
        self.assertLess(time.monotonic() - started, 5)


# 11 ── the next free number agrees with the startup's count ───────────────────
class NextFreeRun(Signed):
    def test_a_run_set_aside_counts(self):
        from datetime import datetime
        from app import db
        from app.models.run_metadata import RunMetadata
        os.makedirs(os.path.join('data', 'run20.overwritten-20261207-120000'))
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=15, start_time=datetime(2026, 1, 1)))
            db.session.commit()
        with mock.patch.dict(self.daq.daq_state, {'run': 10}):
            answer = self.client.get('/experiment/next_free_run', headers=self.ana).get_json()
            self.assertEqual(answer['run'], self.daq._highest_run_on_disk() + 1)
        self.assertEqual(answer['run'], 21)
