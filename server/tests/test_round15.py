"""
Round 15: what the crash and shift tests and the code review found.

* S1-S3 boards that did not stop: a driver whose stop failed is kept (not
  dropped) and every reset really tries again; Force reset lets go of it,
  as a Problem; the auto-restart does that and starts the next run; the
  state is in the run status, the recovery panel and the alarms;
* S4 the next run number continues a series set back;
* M1 an exception with no message; M2 "metadata.json written again" only
  when it was; M3 a failed start whose folder cannot be set aside says
  where its files are; M4 a run problem's alarm keeps its rule's name;
  M5 file and database errors in plain words; M6 a failed saved start is
  in the logbook; M7 a damaged device settings file is set aside at start.
"""

import errno
import os
import sqlite3
import unittest
from datetime import datetime
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_round11_lifecycle import Restarted, Signed
from tests import test_auto_restart as _ar

from app import db
from app.models.run_metadata import RunMetadata


class _FakeDaq:
    """caendaq.DAQ that refuses to stop while `stuck`."""
    def __init__(self):
        self.stuck, self.stops = True, 0

    def stop(self):
        self.stops += 1
        return not self.stuck


def _caen_driver(daq):
    from app.boards.drivers.caen import CaenDriver
    driver = CaenDriver.__new__(CaenDriver)
    driver.daq, driver._running, driver._keep_daq = daq, True, True
    driver._boards, driver._dual = [{'id': '0', 'name': 'V1730'}], {}
    return driver


def _acquisition(driver, board=None):
    from app.boards.acquisition import Acquisition
    acq = Acquisition()
    acq._groups, acq._running = [(driver, [board or {'id': '0', 'name': 'V1730'}])], True
    return acq


# S3 ── a CAEN driver whose stop failed is not dropped ─────────────────────────
class CaenStopFailed(unittest.TestCase):
    def test_every_stop_tries_the_same_daq_again(self):
        from app.boards.acquisition import Acquisition
        daq = _FakeDaq()
        driver = _caen_driver(daq)
        acq = _acquisition(driver)
        with mock.patch.object(Acquisition, '_finish_coincidences'):
            for _ in range(3):
                self.assertFalse(acq.stop())
                self.assertTrue(acq.is_running())
                self.assertIs(driver.daq, daq)
            self.assertEqual(daq.stops, 3)
            daq.stuck = False
            self.assertTrue(acq.stop())
        self.assertFalse(acq.is_running())
        self.assertFalse(driver.is_running())

    def test_force_release_lets_go_of_it(self):
        from app.boards.acquisition import Acquisition
        daq = _FakeDaq()
        driver = _caen_driver(daq)
        acq = _acquisition(driver)
        with mock.patch.object(Acquisition, '_finish_coincidences'):
            self.assertFalse(acq.stop())
            self.assertEqual(acq.release(), ['V1730 0'])
        self.assertEqual(daq.stops, 2)              # tried once more first
        self.assertIsNone(driver.daq)
        self.assertFalse(acq.is_running())
        self.assertFalse(driver.is_running())
        self.assertEqual(acq.last_stop_error, 'Board V1730 0 did not stop')

    def test_a_driver_that_stops_at_the_retry_is_not_reported(self):
        from app.boards.acquisition import Acquisition
        daq = _FakeDaq()
        acq = _acquisition(_caen_driver(daq))
        with mock.patch.object(Acquisition, '_finish_coincidences'):
            self.assertFalse(acq.stop())
            daq.stuck = False
            self.assertEqual(acq.release(), [])
        self.assertEqual(acq.last_stop_error, '')

    def test_a_failed_start_keeps_a_driver_that_did_not_stop(self):
        from app.boards.acquisition import Acquisition
        stuck = mock.Mock(label='CAEN', start_order=1, notes=mock.Mock(return_value=[]))
        stuck.stop.side_effect = RuntimeError('link lost')
        late = mock.Mock(label='SIS3316', start_order=2)
        late.start.side_effect = RuntimeError('no sync')
        acq = Acquisition()
        acq._groups = [(stuck, [{'id': '0'}]), (late, [{'id': '1'}])]
        with mock.patch.object(acq, '_start_coincidences'), mock.patch.object(acq, '_finish_coincidences'), \
                mock.patch.object(acq, '_coincidence_file_open', return_value=True):
            self.assertFalse(acq.start())
        stuck.close.assert_not_called()
        late.close.assert_called_once()
        self.assertTrue(acq.is_running())


# S2 ── a driver whose stop always fails: Force reset is the way out ──────────
class ForceResetWithoutARun(Signed):
    def setUp(self):
        super().setUp()
        from app.boards.acquisition import Acquisition
        from app.runs import controller
        self.driver = mock.Mock(label='plugin', start_order=0, notes=mock.Mock(return_value=[]))
        self.driver.stop.side_effect = RuntimeError('device gone')
        self.acq = _acquisition(self.driver, {'id': '7', 'name': 'Box'})
        for patch in (mock.patch.object(controller, 'acq', self.acq),
                      mock.patch('app.boards.acquisition._acquisition', self.acq),
                      mock.patch.object(Acquisition, '_finish_coincidences'),
                      mock.patch.object(controller.daq_mgr, 'reacquire_digitizers', return_value={})):
            patch.start()
            self.addCleanup(patch.stop)
        self.daq.daq_state['running'] = False

    def test_the_plain_reset_says_what_to_do(self):
        answer = self.post('/experiment/reset')
        self.assertEqual(answer.get_json()['code'], 'reset_failed')
        self.assertIn('device gone', answer.get_json()['message'])
        self.assertIn('Force reset', answer.get_json()['message'])
        self.assertTrue(self.acq.is_running())
        self.assertTrue(self.client.get('/experiment/run_active').get_json()['acquiring'])
        # As the pages poll it, through /live.
        polled = self.post('/live', {'items': [{'path': '/experiment/run_active'}]}).get_json()['items'][0]
        self.assertEqual((polled['status'], polled['data']['acquiring']), (200, True))

    def test_force_reset_lets_go_and_reports_it(self):
        from app.runs import controller
        with mock.patch.object(controller, 'report_problem') as problem:
            answer = self.post('/experiment/reset', {'force': True})
        self.assertEqual(answer.status_code, 200, answer.get_json())
        self.assertIn('may still be acquiring', answer.get_json()['warnings'][0])
        self.assertFalse(self.acq.is_running())
        self.driver.close.assert_called_once()
        self.assertIn('Board Box 7 did not stop (device gone). It was let go of and may still be acquiring',
                      problem.call_args.args[1])
        self.assertIn('switch it off and on', problem.call_args.args[1])
        self.assertFalse(self.client.get('/experiment/run_active').get_json()['acquiring'])
        # And the operator can go on: Start is no longer refused as "acquiring".
        self.assertNotEqual(self.post('/experiment/start_run').get_json().get('code'), 'acquiring')

    def test_the_recovery_panel_says_boards_still_acquiring(self):
        from app.services import recovery
        row = next(a for a in recovery.actions() if a['name'] == 'acquisition')
        self.assertEqual((row['ok'], row['detail']), (False, 'Boards still acquiring.'))


# S1 ── the auto-restart lets go of a board that did not stop ─────────────────
class RestartAfterABoardThatDidNotStop(Restarted):
    def test_the_next_run_starts(self):
        from app.runs import controller
        still = {'running': True}
        self.caen.stop.side_effect = lambda: not still['running']
        self.caen.last_stop_error = 'CAEN boards (link lost)'
        self.caen.is_running.side_effect = lambda: still['running']

        def release():
            still['running'] = False
            return ['V1730 0']
        self.caen.release.side_effect = release
        with mock.patch.object(controller, 'report_problem') as problem:
            controller.auto_restart('0', 'PLL lock loss')
        self.assertTrue(self.daq_mgr.is_running())
        self.assertEqual(self.daq_mgr.get_run_number(), _ar.NEW_RUN)
        # Round 16 (M6): one Problem, from the stop that let go of the board.
        said = [c.args[1] for c in problem.call_args_list]
        self.assertEqual(len(said), 1)
        self.assertIn('let go of and may still be acquiring', said[0])
        self.assertIn('Board V1730 0 did not stop at the end of this run', self.run_meta(_ar.OLD_RUN).notes)
        self.assertNotIn('Automatic restart failed', [c.args[0] for c in problem.call_args_list])


# N2 ── an alarm is not ended by "the run ended" while boards still acquire ───
class AlarmWhileStillAcquiring(unittest.TestCase):
    def _manager(self, acquiring):
        from app.services.alerting import AlertManager, AlertSources
        sources = AlertSources(is_running=lambda: False, acquiring=lambda: acquiring,
                               board_diagnostics=lambda: {}, run_number=lambda: 5)
        manager = AlertManager.__new__(AlertManager)
        manager.sources = sources
        manager._lock = mock.MagicMock()
        manager.rules = [{'id': 'r', 'enabled': True, 'type': 'board_failure', 'name': 'Board failure'}]
        manager.state = {'r:Run 5 did not stop cleanly': {'latched': True}}
        manager.alarms = mock.Mock()
        manager.alarms.list_open.return_value = [{'rule_id': 'r', 'subject': 'Run 5 did not stop cleanly'}]
        manager._end_alarm = mock.Mock()
        manager._forget = mock.Mock()
        return manager

    def test_kept_while_acquiring(self):
        manager = self._manager(True)
        manager._reconcile(0.0, False)
        manager._end_alarm.assert_not_called()

    def test_ended_once_idle(self):
        manager = self._manager(False)
        manager._reconcile(0.0, False)
        self.assertEqual(manager._end_alarm.call_args.args[3], 'the run ended')


# M4 ── a run problem's alarm: the rule's name, the problem in the message ────
class RunProblemAlarm(unittest.TestCase):
    def test_title_and_message(self):
        from app.services.alerting import AlertManager, AlertSources
        manager = AlertManager.__new__(AlertManager)
        manager.sources = AlertSources(is_running=lambda: False, run_number=lambda: 15)
        manager._lock = mock.MagicMock()
        manager.clock = lambda: 100.0
        manager.rules = [{'id': 'r', 'enabled': True, 'type': 'run_problem', 'name': 'DAQ trouble'}]
        manager._state_for = lambda rule, subject: {'latched': False}
        with mock.patch.object(manager, '_fire', return_value=None) as fire:
            manager.run_problem('Run 15: files not written', 'These files could not be written: roi.json',
                                run_number=15)
        subject, title, lines = fire.call_args.args[1:4]
        self.assertEqual(title, 'DAQ trouble')
        self.assertEqual(lines[0], 'Run 15: files not written')
        self.assertEqual(subject, 'Run 15: files not written')


# S4 ── the next number continues a series set back ───────────────────────────
class NextNumberAfterASetBack(Restarted):
    def test_a_stop_moves_on_by_one_below_a_higher_run(self):
        from app.runs import controller
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=5000, start_time=datetime(2026, 3, 1, 8),
                                       end_time=datetime(2026, 3, 1, 9)))
            db.session.commit()
            controller.stop('stop', by='ana')
        self.assertEqual(self.daq_mgr.get_run_number(), _ar.OLD_RUN + 1)

    def test_a_taken_number_is_skipped(self):
        from app.runs import controller
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=_ar.OLD_RUN + 1, start_time=datetime(2026, 3, 1, 8)))
            db.session.commit()
        os.makedirs(os.path.join('data', f'run{_ar.OLD_RUN + 2}'), exist_ok=True)
        with open(os.path.join('data', f'run{_ar.OLD_RUN + 2}', 'run.caendat'), 'w') as f:
            f.write('x')
        self.addCleanup(lambda: __import__('shutil').rmtree(os.path.join('data', f'run{_ar.OLD_RUN + 2}')))
        with self.app.app_context():
            controller.stop('stop', by='ana')
        self.assertEqual(self.daq_mgr.get_run_number(), _ar.OLD_RUN + 3)

    def test_save_off_keeps_the_number(self):
        from app.runs import controller
        self.daq_mgr.daq_state['save'] = False
        with self.app.app_context():
            controller.stop('stop', by='ana')
        self.assertEqual(self.daq_mgr.get_run_number(), _ar.OLD_RUN)


# M1, M5 ── errors in plain words ─────────────────────────────────────────────
class PlainErrors(unittest.TestCase):
    def test_each(self):
        from sqlalchemy.exc import OperationalError
        from app.utils.files import plain_error
        self.assertEqual(plain_error(RuntimeError()), 'RuntimeError')
        self.assertEqual(plain_error(OSError(errno.ENOSPC, 'No space left on device', 'data/run3/x')),
                         'the disk is full')
        self.assertEqual(plain_error(PermissionError(errno.EACCES, 'cannot be written', 'data/run14')),
                         'data/run14 cannot be written')
        wrapped = OperationalError('UPDATE run_metadata SET x=1', {}, sqlite3.OperationalError('disk I/O error'))
        self.assertNotIn('UPDATE', plain_error(wrapped))
        self.assertIn('disk', plain_error(wrapped))


class FailedStarts(Restarted):
    @staticmethod
    def _writes_then_fails():
        with open(os.path.join('data', f'run{_ar.NEW_RUN}', 'run.caendat'), 'w') as f:
            f.write('x')
        return False

    def test_an_empty_error_does_not_break_the_start(self):
        from app.runs import controller
        self.caen.board_info_all.side_effect = RuntimeError()
        with self.app.app_context(), mock.patch.object(controller.records, 'create_record',
                                                       side_effect=RuntimeError()):
            self.daq_mgr.daq_state['running'] = False
            body, status = controller.start(_ar.NEW_RUN, save=True)
        self.assertEqual(status, 500)
        self.assertIn('RuntimeError', body['message'])

    def test_a_failed_saved_start_is_in_the_logbook_with_its_folder(self):
        from app.runs import controller
        from app import logbook
        self.caen.start.side_effect = self._writes_then_fails
        self.daq_mgr.daq_state['running'] = False
        with self.app.app_context(), mock.patch.object(logbook, 'automatic_entry') as entry:
            body, status = controller.start(_ar.NEW_RUN, save=True)
        self.assertEqual(status, 500)
        self.assertIn(f'run{_ar.NEW_RUN}.failed-start-', body['message'])
        args = entry.call_args.args
        self.assertEqual((args[1], args[3]), ('problem', f'Run {_ar.NEW_RUN} did not start'))
        self.assertIn(f'run{_ar.NEW_RUN}.failed-start-', args[4])

    def test_files_that_cannot_be_set_aside_are_named(self):
        from app.runs import controller, directories
        self.caen.start.side_effect = self._writes_then_fails
        self.daq_mgr.daq_state['running'] = False
        with self.app.app_context(), \
                mock.patch.object(directories.os, 'rename', side_effect=PermissionError(13, 'in use', 'data/x')):
            body, status = controller.start(_ar.NEW_RUN, save=True)
        self.assertEqual(status, 500)
        self.assertIn(f'Its files stay in data/run{_ar.NEW_RUN}', body['message'])


# M2 ── "metadata.json written again" only when it was ───────────────────────
class MetadataRewriteSaid(Signed):
    N = 9151

    def test_not_said_for_a_read_only_folder(self):
        import json
        from app.runs import recovery
        directory = os.path.join('data', f'run{self.N}')
        os.makedirs(directory)
        with open(os.path.join(directory, 'metadata.json'), 'w') as f:
            json.dump({'Run Number': self.N, 'Stop Time': None}, f)
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=self.N, start_time=datetime(2026, 3, 14, 8),
                                       end_time=datetime(2026, 3, 14, 9)))
            db.session.commit()
            with mock.patch.object(recovery.os, 'access', return_value=False):
                said = recovery.finish_interrupted_runs()
            self.assertNotIn(f'run {self.N}: metadata.json written again', said)
            said = recovery.finish_interrupted_runs()
        self.assertIn(f'run {self.N}: metadata.json written again', said)


# M7 ── a damaged device settings file is set aside at start, in test mode too ─
class DamagedDeviceFileAtStart(Signed):
    def test_set_aside_and_restored(self):
        import glob
        from app.readers.current import service
        from app.utils import conf_files
        conf_files.save_json('conf/tetram.json', {'RNG': '200nA'})
        with open('conf/tetram.json', 'w') as f:
            f.write('{"RNG": "2')
        service._build('tetramm')
        self.assertEqual(len(glob.glob('conf/tetram.json.unreadable-*')), 1)
        self.assertEqual(conf_files.load_json('conf/tetram.json', {}), {'RNG': '200nA'})


if __name__ == '__main__':
    unittest.main()
