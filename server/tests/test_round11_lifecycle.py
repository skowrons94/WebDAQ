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
        from app.boards.manager import get_manager
        self.daq = get_manager()

    def post(self, path, body=None):
        return self.client.post(path, json=body if body is not None else {}, headers=self.ana)


class Lifecycle(Signed):
    # 1 ── the charge module is not switched during a run or a start/stop ─────
    def test_the_current_module_is_not_switched_during_a_run(self):
        from app.readers.current import service as current
        with mock.patch.object(current.daq_mgr, 'is_running', return_value=True), \
                mock.patch.object(current, 'switch_module') as switch:
            refused = self.post('/current/module_type', {'module_type': 'none'})
        self.assertEqual(refused.status_code, 409, refused.get_json())
        switch.assert_not_called()

    def test_nor_while_a_start_or_stop_holds_the_run_lock(self):
        from app.readers.current import service as current
        self.assertTrue(self.daq.run_lock.acquire(blocking=False))
        try:
            with mock.patch.object(current, 'switch_module') as switch:
                refused = self.post('/current/module_type', {'module_type': 'none'})
        finally:
            self.daq.run_lock.release()
        self.assertEqual(refused.status_code, 409, refused.get_json())
        switch.assert_not_called()

    # 2 ── a start that fails after the archive keeps the earlier run archived ─
    def test_a_failed_start_after_the_archive_keeps_the_earlier_run_archived(self):
        import glob
        from app.runs import controller
        number = 9104
        run_dir = os.path.join('data', f'run{number}')
        os.makedirs(run_dir)
        open(os.path.join(run_dir, f'run_{number}_0000.caendat'), 'wb').close()
        self.addCleanup(remove_run_dirs, number)
        board = [{'id': '0', 'name': 'V1730', 'link_type': 'USB', 'dpp': 'DPP-PHA'}]
        # The second register snapshot (after the old run was set aside) fails.
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=False), \
                mock.patch.dict(controller.daq_mgr.daq_state, {'run': number, 'save': True, 'boards': board}), \
                mock.patch.object(controller.demo, 'run_refusal', return_value=None), \
                mock.patch.object(controller.board_domain, 'run_refusal', return_value=None), \
                mock.patch.object(controller.acq, 'coincidences_only_refusal', return_value=None), \
                mock.patch.object(controller.daq_mgr, '_update_project'), \
                mock.patch.object(controller.daq_mgr, 'snapshot_run_registers',
                                  side_effect=[None, OSError('disk')]):
            failed = self.post('/experiment/start_run', {'overwrite': True})
        self.assertEqual(failed.status_code, 500, failed.get_json())
        archived = glob.glob(os.path.join('data', f'run{number}.overwritten-*'))
        self.assertEqual(len(archived), 1)
        self.assertTrue(os.path.isfile(os.path.join(archived[0], f'run_{number}_0000.caendat')))
        self.assertIn(os.path.basename(archived[0]), failed.get_json()['message'])
        self.assertFalse(os.path.exists(run_dir))          # its copied settings went with the failed start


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
        from app.runs import controller, directories
        with mock.patch.object(directories, 'abandon', wraps=directories.abandon) as abandon:
            controller.auto_restart('0', 'PLL lock loss')
        return abandon

    def test_a_restart_that_cannot_prepare_gives_its_directory_back(self):
        from app.runs import directories
        with mock.patch.object(directories, 'copy_settings', side_effect=OSError('disk')):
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
        from app.runs import controller
        from app.services import run_records
        run_records.failed(_ar.OLD_RUN, 'roi.json', 'disk full')
        with mock.patch.object(controller, 'report_problem') as problem:
            self._restart()
        subjects = [c.args[0] for c in problem.call_args_list]
        self.assertIn(f'Run {_ar.OLD_RUN}: files not written', subjects)
        self.assertEqual(run_records.pending(_ar.OLD_RUN), {})

    def _reset(self):
        from app.runs import controller
        with self.app.app_context():
            controller.reset()

    def test_a_reset_closes_the_run_like_a_stop(self):
        from app.runs import controller
        from app.services import run_records
        self.caen.writer_failure.return_value = 1_700_000_000
        run_records.failed(_ar.OLD_RUN, 'roi.json', 'disk full')
        with mock.patch.object(controller, 'report_problem') as problem:
            self._reset()
        notes = self.run_meta(_ar.OLD_RUN).notes
        self.assertIn('Ended by a reset of the acquisition', notes)
        self.assertIn('stopped being written', notes)
        self.assertIn(f'Run {_ar.OLD_RUN}: files not written', [c.args[0] for c in problem.call_args_list])


# 4 ── a driver that says it did not stop is a failed stop ─────────────────────
class DriverStop(unittest.TestCase):
    def test_a_driver_stop_that_says_false_fails_the_stop(self):
        from app.boards.acquisition import Acquisition
        from app.boards.drivers.base import DriverError
        acq = Acquisition()
        driver = mock.Mock(label='Example', start_order=0, notes=mock.Mock(return_value=[]))
        driver.stop.side_effect = DriverError('did not stop')
        acq._groups = [(driver, [{'id': '5'}])]
        with mock.patch.object(Acquisition, '_finish_coincidences'):
            self.assertFalse(acq.stop())
        self.assertEqual(acq.last_stop_error, 'board 5 did not stop (did not stop)')


# 5 ── one charge reset per start, as the integration starts ───────────────────
class OneChargeReset(Restarted):
    def test_a_restart_resets_the_charge_once(self):
        from app.runs import controller
        controller.auto_restart('0', 'PLL lock loss')
        self.assertEqual(self.controller.reset_accumulated_charge.call_count, 1)

    def test_a_restart_opens_the_new_runs_records_after_its_acquisition(self):
        from app.runs import controller
        order = []
        self.caen.start.side_effect = lambda: order.append('acquisition') or True
        self.controller.set_save_data.side_effect = lambda on, path: on and order.append('current')
        controller.auto_restart('0', 'PLL lock loss')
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


# R6 ── the startup recovery ───────────────────────────────────────────────────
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
            return {c: getattr(row, c) for c in ('notes', 'accumulated_charge')}

    @unittest.skipIf(os.name == 'nt', 'Windows ignores the read-only bit on folders')
    def test_r6_a_read_only_archive_run_is_not_written(self):
        from app.runs import recovery
        directory = os.path.join('data', f'run{self.N}')
        os.makedirs(directory)
        with open(os.path.join(directory, 'current.txt'), 'w') as f:
            f.write('')
        self._row()
        os.chmod(directory, 0o555)
        self.addCleanup(os.chmod, directory, 0o755)
        with self.app.app_context(), \
                mock.patch('app.runs.files.charge_from_current_file', return_value=(2.0, 0.0)):
            recovery.finish_interrupted_runs()          # no exception
        self.assertEqual(self._read()['accumulated_charge'], 2.0)
        self.assertNotIn('metadata.json', os.listdir(directory))
        from app.services import run_records
        self.assertEqual(run_records.pending(self.N), {})          # not reported as a failure


# R5 ── an older current.json without the keys does not block range changes ───
class ChargeSettingsMidRun(Signed):
    def test_unchanged_defaults_are_accepted_during_a_run(self):
        from app.readers.current import service as current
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
        from app.readers.current import service as current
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
        from app.readers.current import service as current
        controller = mock.MagicMock()
        controller.is_connected.return_value = False
        with mock.patch.object(current, 'controller', controller), \
                mock.patch.object(current.daq_mgr, 'is_running', return_value=False):
            self.assertEqual(self.post('/current/stop').status_code, 200)
            self.assertEqual(self.post('/current/reset').status_code, 200)



class DriverClose(unittest.TestCase):
    def test_a_close_that_fails_after_a_stop_is_no_failed_stop(self):
        from app.boards.acquisition import Acquisition
        runs = Acquisition()
        runs._running = True
        driver = mock.Mock(start_order=0, notes=mock.Mock(return_value=[]))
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
        from app.readers.current.rbd9103 import RBD9103Controller
        from app.readers.current.tetramm import TetrAMMController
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
                    mock.patch.object(self.daq, 'refresh_board_connection') as touched, \
                    mock.patch.object(self.daq, 'reset_board') as reset:
                answers = {path: self.post(path, body).status_code for path, body in (
                    ('/experiment/refresh_board_connections', {}),
                    ('/experiment/reset_board', {'id': '0'}),
                    ('/experiment/confirm_boards', {}),
                    ('/sis3316/probe', {'host': '10.0.0.9'}),
                    ('/experiment/demo', None),
                )}
                answers['/experiment/demo'] = self.client.put(
                    '/experiment/demo', json={'enabled': True}, headers=self.ana).status_code
                boards = recovery._reset_boards()
            touched.assert_not_called()
            reset.assert_not_called()
        finally:
            self.daq.run_lock.release()
        self.assertEqual(set(answers.values()), {409}, answers)
        self.assertFalse(boards['success'])


# 9 ── a shutdown stops the board monitor before the acquisition ─────────────
class _EndOfDaqPart(BaseException):
    """Ends the shutdown after its DAQ part (the rest stops this process's threads)."""


class Shutdown(Signed):
    def test_in_the_order_of_a_stop(self):
        flask_app = self.daq.flask_app
        self.addCleanup(setattr, self.daq, 'flask_app', flask_app)
        import main                                   # makes its own app: put back above
        from app.runs import controller
        order = []
        acq = mock.Mock()
        acq.stop.side_effect = lambda: order.append('acquisition') or True
        try:
            with mock.patch.object(self.daq, 'stop_board_monitoring', side_effect=lambda: order.append('monitor')), \
                    mock.patch.object(self.daq, 'is_running', return_value=False), \
                    mock.patch.object(self.daq, 'cleanup', side_effect=_EndOfDaqPart), \
                    mock.patch.object(controller, 'acq', acq):
                main.cleanup_on_shutdown()
        except _EndOfDaqPart:
            pass
        finally:
            if self.daq.run_lock.locked():
                self.daq.run_lock.release()
        self.assertEqual(order, ['monitor', 'acquisition'])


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


# 11 ── the next free number: no record and no run files ─────────────────────
class NextFreeRun(Signed):
    def test_a_number_set_back_continues_its_series(self):
        from datetime import datetime
        from app import db
        from app.models.run_metadata import RunMetadata
        # Round 15 (S4): an archive or a higher run does not move it above them.
        os.makedirs(os.path.join('data', 'run20.overwritten-20261207-120000'))
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=15, start_time=datetime(2026, 1, 1)))
            db.session.add(RunMetadata(run_number=10, start_time=datetime(2026, 1, 1)))
            db.session.commit()
        with mock.patch.dict(self.daq.daq_state, {'run': 10}):
            answer = self.client.get('/experiment/next_free_run', headers=self.ana).get_json()
        self.assertEqual(answer['run'], 11)


# The caendaq.DAQ of a run that did not take data is let go (closing the
# boards it opened) before the probe connections reopen them, and the one of
# a run that did is let go at the next configure of any run.
class _FakeCaenModule:
    dropped = 0

    class DAQ:
        def __init__(self, out_dir, **kwargs):
            self.added, self.fail_at, self.starts = 0, kwargs.get('run', 0), True

        def add_board(self, **spec):
            self.added += 1
            return -1 if self.added == self.fail_at else self.added - 1

        def start(self):
            return self.starts

        def stop(self):
            return None

        def __del__(self):
            _FakeCaenModule.dropped += 1


class CaenDaqDropped(unittest.TestCase):
    BOARDS = [{'id': i, 'name': 'V1730', 'chan': 16, 'dpp': 'DPP-PHA', 'link_type': 'USB'} for i in (0, 1)]

    def setUp(self):
        from app.boards.drivers.caen import CaenDriver
        self.driver = CaenDriver.__new__(CaenDriver)
        self.driver.__dict__.update(daq=None, _boards=[], _dual={}, _running=False, _keep_daq=False,
                                    _caendaq=_FakeCaenModule, _import_error='')
        _FakeCaenModule.dropped = 0

    def open(self, fail_at=0):
        import gc
        from app.boards.drivers.base import RunContext
        self.driver.open([dict(b) for b in self.BOARDS],
                         RunContext(run=fail_at, out_dir='data', write=False, test_mode=True))
        gc.collect()

    def dropped(self):
        import gc
        gc.collect()
        return _FakeCaenModule.dropped

    def test_a_board_that_cannot_be_added_lets_the_others_go(self):
        from app.boards.drivers.base import DriverError
        with self.assertRaises(DriverError):
            self.open(fail_at=2)
        self.assertIsNone(self.driver.daq)
        self.assertEqual(self.dropped(), 1)

    def test_a_failed_start_lets_the_boards_go_at_its_close(self):
        from app.boards.acquisition import Acquisition
        self.open()
        self.driver.daq.starts = False
        acq = Acquisition()
        acq._groups = [(self.driver, self.BOARDS)]
        with mock.patch.object(acq, '_start_coincidences'), mock.patch.object(acq, '_finish_coincidences'), \
                mock.patch.object(acq, '_coincidence_file_open', return_value=True):
            self.assertFalse(acq.start())
        self.assertIsNone(self.driver.daq)
        self.assertEqual(self.dropped(), 1)

    def test_a_run_keeps_its_spectra_until_the_next_configure_of_any_run(self):
        from app.boards.acquisition import Acquisition
        self.open()
        acq = Acquisition()
        acq._groups = [(self.driver, self.BOARDS)]
        with mock.patch.object(acq, '_start_coincidences'), mock.patch.object(acq, '_finish_coincidences'), \
                mock.patch.object(acq, '_coincidence_file_open', return_value=True), \
                mock.patch.object(acq, '_start_rate_history'):
            self.assertTrue(acq.start())
            self.assertTrue(acq.stop())
        self.assertIsNotNone(self.driver.daq)            # its spectra are still there
        self.assertEqual(self.dropped(), 0)
        acq._release()                                    # a next run, with or without CAEN boards
        self.assertIsNone(self.driver.daq)
        self.assertEqual(self.dropped(), 1)


class PreparingSettings(unittest.TestCase):
    def test_a_driver_that_cannot_write_its_settings_does_not_stop_the_start(self):
        from app.boards.manager import BoardManager
        driver = mock.Mock()
        driver.ensure_settings.side_effect = OSError('read-only file system')
        with mock.patch('app.boards.manager.registry.driver_for', return_value=driver), \
                self.assertLogs('app.boards.manager', level='ERROR'):
            BoardManager.prepare_settings([{'id': 3}, {'id': 4}])
        self.assertEqual(driver.ensure_settings.call_count, 2)
