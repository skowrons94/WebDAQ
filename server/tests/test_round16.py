"""
Round 16: boards that did not stop, said in one way everywhere.

* S1 a run whose stop left a board acquiring says so in its notes, and every
  Problem about it names the run (Force reset too); a board let go of is let
  go of by the coincidences as well, so its driver object is freed;
* M1 a run problem's alarm stays until acknowledged; M2 the startup recovery
  moves the next number by the one rule; M4 boards still acquiring are not
  reopened; M5 a start that fails with a board still acquiring says so; M6
  one Problem for a stop that lets go of a board; M7 a shutdown that leaves
  boards acquiring says so; M8 a failed start's folder that stays makes the
  number move on; M9 a failed logbook write leaves the session usable; M10
  plain texts; M11 run problems under their own rule.
"""

import errno
import gc
import os
import unittest
import weakref
from datetime import datetime
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_round11_lifecycle import Restarted, Signed
from tests.test_round15 import _FakeDaq, _acquisition, _caen_driver
from tests import test_auto_restart as _ar

from app import db
from app.models.run_metadata import RunMetadata


def _stuck(acq, names=('V1730 0',)):
    """The auto-restart fakes' acquisition, with a board that does not stop."""
    acq.stop.return_value = False
    acq.is_running.return_value = True
    acq.last_stop_error = 'Board V1730 0 did not stop'
    acq.unstopped_boards.return_value = list(names)
    acq.stop_notes = []


# S1 ── the run says that a board went on writing into its files ──────────────
class RunWithABoardThatDidNotStop(Restarted):
    def test_the_run_has_a_note_and_the_problem_its_number(self):
        from app.runs import controller
        _stuck(self.caen)
        with self.app.app_context(), mock.patch.object(controller, 'report_problem') as problem:
            body, status = controller.stop('stop', by='ana')
        self.assertEqual(status, 200)
        self.assertIn('Board V1730 0 did not stop at the end of this run: its file may hold data recorded '
                      'after the stop time.', self.run_meta(_ar.OLD_RUN).notes)
        self.assertEqual(problem.call_count, 1)
        self.assertEqual(problem.call_args.kwargs['run_number'], _ar.OLD_RUN)
        self.assertIn('Board V1730 0 did not stop. Use Reset acquisition', problem.call_args.args[1])
        self.assertEqual(body['warnings'], ['Board V1730 0 did not stop. Use Reset acquisition before the next run'])

    def test_a_stop_that_lets_go_files_one_problem(self):          # M6
        from app.runs import controller
        _stuck(self.caen)
        self.caen.release.return_value = ['V1730 0']
        with self.app.app_context(), mock.patch.object(controller, 'report_problem') as problem:
            controller.stop('reset', by='ana', force=True)
        self.assertEqual(problem.call_count, 1)
        self.assertIn('It was let go of and may still be acquiring', problem.call_args.args[1])
        self.assertNotIn('Reset acquisition', problem.call_args.args[1])
        self.assertIn('may hold data recorded after the stop time', self.run_meta(_ar.OLD_RUN).notes)

    def test_the_auto_restart_files_one_problem(self):              # M6
        from app.runs import controller
        still = {'running': True}
        _stuck(self.caen)
        self.caen.is_running.side_effect = lambda: still['running']

        def release():
            still['running'] = False
            return ['V1730 0']
        self.caen.release.side_effect = release
        with mock.patch.object(controller, 'report_problem') as problem:
            controller.auto_restart('0', 'PLL lock loss')
        self.assertTrue(self.daq_mgr.is_running())
        self.assertEqual([c.args[0] for c in problem.call_args_list], [f'Run {_ar.OLD_RUN} did not stop cleanly'])


class ForceResetNamesTheRun(Signed):
    def test_let_go_carries_the_last_run(self):
        from app.boards.acquisition import Acquisition
        from app.runs import controller
        acq = _acquisition(_caen_driver(_FakeDaq()))
        acq.run_files = {'run': 12, 'save': True}
        with mock.patch.object(controller, 'acq', acq), mock.patch.object(Acquisition, '_finish_coincidences'), \
                mock.patch.object(controller, 'report_problem') as problem:
            said = controller.let_go()
        self.assertEqual(problem.call_args.kwargs['run_number'], 12)
        self.assertEqual(said, 'Board V1730 0 did not stop. It was let go of and may still be acquiring: '
                               'check it or switch it off and on.')
        self.assertEqual(acq.let_go, ['0'])

    def test_the_answer_and_the_run_status(self):
        from app.boards.acquisition import Acquisition
        from app.runs import controller
        acq = _acquisition(_caen_driver(_FakeDaq()))
        self.daq.daq_state['running'] = False
        with mock.patch.object(controller, 'acq', acq), mock.patch.object(Acquisition, '_finish_coincidences'), \
                mock.patch.object(controller.daq_mgr, 'reacquire_digitizers', return_value={}), \
                mock.patch.object(controller, 'report_problem'):
            answer = self.post('/experiment/reset', {'force': True}).get_json()
            active = self.client.get('/experiment/run_active').get_json()
        # M10: no period for the page to add a second one to.
        self.assertFalse(answer['warnings'][0].endswith('.'), answer)
        self.assertEqual((active['acquiring'], active['let_go']), (False, ['0']))


class LetGoFreesTheDaq(unittest.TestCase):
    def test_the_coincidences_let_go_too(self):
        from app.boards.acquisition import Acquisition
        from app.services.coincidences import HitSource, get_coincidence_builder
        daq = _FakeDaq()
        daq.take_hits = lambda idx: []
        driver = _caen_driver(daq)
        driver._index = lambda bid: 0
        acq = _acquisition(driver)
        builder = get_coincidence_builder()
        saved = builder._sources, builder._acq
        self.addCleanup(lambda: (setattr(builder, '_sources', saved[0]), setattr(builder, '_acq', saved[1])))
        builder._acq = None
        builder._sources = {'0': HitSource('0', domain='board-0', **driver.hit_source('0'))}
        ref = weakref.ref(daq)
        del daq
        with mock.patch.object(Acquisition, '_finish_coincidences'):
            acq.stop()
            acq.release()
        gc.collect()
        self.assertIsNone(ref())
        self.assertEqual(builder._sources['0'].energy_bins, 32768)


# M1 ── a run problem's alarm stays until it is acknowledged ───────────────────
class RunProblemAlarmStays(unittest.TestCase):
    def _manager(self, state):
        from app.services.alerting import AlertManager, AlertSources
        manager = AlertManager.__new__(AlertManager)
        manager.sources = AlertSources(is_running=lambda: False, acquiring=lambda: False,
                                       board_diagnostics=lambda: {}, run_number=lambda: 5)
        manager._lock = mock.MagicMock()
        manager.rules = [{'id': 'r', 'enabled': True, 'type': 'run_problem', 'name': 'Run problem'}]
        manager.state = {'r:Boards let go of without stopping': {'latched': True}}
        manager.alarms = mock.Mock()
        manager.alarms.list_open.return_value = [{'rule_id': 'r', 'subject': 'Boards let go of without stopping',
                                                  'state': state}]
        manager._end_alarm = mock.Mock()
        return manager

    def test_not_ended_by_an_idle_acquisition(self):
        manager = self._manager('active')
        manager._reconcile(0.0, False)
        manager._end_alarm.assert_not_called()

    def test_ended_once_acknowledged_and_can_come_again(self):
        manager = self._manager('acknowledged')
        manager._reconcile(0.0, False)
        self.assertEqual(manager._end_alarm.call_args.args[3], 'acknowledged')
        self.assertEqual(manager.state, {})


# M11 ── run problems under their own rule ────────────────────────────────────
class RunProblemRule(unittest.TestCase):
    def _manager(self, rules):
        from app.services.alerting import AlertManager
        manager = AlertManager.__new__(AlertManager)
        manager.rules, manager.state, manager._lock = list(rules), {}, mock.MagicMock()
        manager.logger = mock.Mock()
        manager.sources = mock.Mock()
        manager.clock = lambda: 0.0
        return manager

    def test_rules_saved_before_get_one_sent_where_the_board_failures_go(self):
        manager = self._manager([])
        board = manager._normalise({'type': 'board_failure', 'transports': ['zulip', 'email'], 'enabled': True})
        manager.rules = [board]
        self.assertTrue(manager._add_run_problem_rule())
        added = manager.rules[1]
        self.assertEqual((added['type'], added['name'], added['transports']),
                         ('run_problem', 'Run problem', ['zulip', 'email']))
        self.assertFalse(manager._add_run_problem_rule())

    def test_it_cannot_be_deleted(self):
        from app.services.alerting import AlertConfigError
        manager = self._manager([])
        manager.rules = [manager._normalise({'type': 'run_problem'})]
        with self.assertRaises(AlertConfigError):
            manager.delete_rule(manager.rules[0]['id'])

    def test_the_alarm_is_titled_by_it_and_carries_the_run(self):
        manager = self._manager([{'id': 'p', 'enabled': True, 'type': 'run_problem', 'name': 'Run problem'},
                                 {'id': 'b', 'enabled': True, 'type': 'board_failure', 'name': 'Board failure'}])
        manager._state_for = lambda rule, subject: {'latched': False}
        with mock.patch.object(manager, '_fire', return_value=None) as fire:
            manager.run_problem('Run 15 did not stop cleanly', 'Board V1730 0 did not stop.', run_number=15)
        self.assertEqual(fire.call_count, 1)
        rule, subject, title, lines, _now, _value, run = fire.call_args.args
        self.assertEqual((rule['id'], title, subject, lines[0], run),
                         ('p', 'Run problem', 'Run 15 did not stop cleanly', 'Run 15 did not stop cleanly', 15))

    def test_report_problem_goes_through_it(self):
        from app.services import run_records
        manager = mock.Mock()
        with mock.patch('app.services.alerting.get_alert_manager', return_value=manager), \
                mock.patch('app.logbook.automatic_entry'):
            run_records.report_problem('Run 4: files not written', 'These files could not be written.', run_number=4)
        manager.run_problem.assert_called_once_with('Run 4: files not written', 'These files could not be written.',
                                                    run_number=4, extra_lines=None)


# M2 ── the startup recovery moves the next number by the one rule ─────────────
class RecoveryNextNumber(Signed):
    def test_a_taken_number_after_the_run_left_open_is_skipped(self):
        from app.runs import recovery
        saved = self.daq.daq_state.get('run')
        self.addCleanup(self.daq.daq_state.__setitem__, 'run', saved)
        with self.app.app_context():
            RunMetadata.query.filter(RunMetadata.run_number.in_([9310, 9311])).delete()
            db.session.add(RunMetadata(run_number=9310, start_time=datetime(2026, 3, 1, 8)))
            db.session.add(RunMetadata(run_number=9311, start_time=datetime(2026, 2, 1, 8),
                                       end_time=datetime(2026, 2, 1, 9)))
            db.session.commit()
            self.daq.daq_state['run'] = 9310
            self.daq._run_left_open = (9310, True)
            recovery.close_left_open(self.daq)
            RunMetadata.query.filter(RunMetadata.run_number.in_([9310, 9311])).delete()
            db.session.commit()
        self.assertEqual(self.daq.get_run_number(), 9312)


# M4 ── boards still acquiring are not reopened ───────────────────────────────
class NotReopenedWhileAcquiring(unittest.TestCase):
    def test_reacquire_and_refresh_skip_them(self):
        from app.boards.manager import get_manager
        manager = get_manager()
        driver = mock.Mock(label='CAEN')
        driver.is_running.return_value = True
        with mock.patch.object(manager, '_drivers', return_value=[driver]):
            self.assertEqual(manager.reacquire_digitizers(), {})
        driver.reacquire.assert_not_called()
        board = {'id': '77', 'name': 'V1730'}
        with mock.patch.dict(manager.daq_state, {'boards': [board]}), \
                mock.patch('app.boards.manager.registry.driver_for', return_value=driver), \
                mock.patch('app.boards.manager.demo.is_simulated', return_value=False):
            self.assertFalse(manager.refresh_board_connection('77'))
        driver.reconnect.assert_not_called()


# M5 ── a failed start with a board still acquiring ───────────────────────────
class FailedStartStillAcquiring(Restarted):
    def test_at_the_record_it_is_not_called_stopped(self):
        from app.runs import controller
        self.daq_mgr.daq_state['running'] = False
        _stuck(self.caen)
        self.caen.is_running.return_value = False
        self.caen.stop.side_effect = lambda: self.caen.is_running.configure_mock(return_value=True) or False
        with self.app.app_context(), \
                mock.patch.object(controller.records, 'create_record', side_effect=RuntimeError('db gone')), \
                mock.patch.object(controller, 'report_problem') as problem:
            body, status = controller.start(_ar.NEW_RUN, save=True)
        self.assertEqual(status, 500)
        self.assertNotIn('stopped at once', body['message'])
        self.assertIn('Board V1730 0 did not stop: use Reset acquisition', body['message'])
        self.assertEqual(problem.call_args.args[0], f'Run {_ar.NEW_RUN} did not start')

    def test_the_driver_error_is_kept(self):
        from app.boards.acquisition import Acquisition
        stuck = mock.Mock(label='CAEN', start_order=1, notes=mock.Mock(return_value=[]))
        stuck.stop.side_effect = RuntimeError('link lost')
        late = mock.Mock(label='SIS3316', start_order=2)
        late.start.side_effect = RuntimeError('no sync')
        acq = Acquisition()
        acq._groups = [(stuck, [{'id': '0', 'name': 'V1730'}]), (late, [{'id': '1', 'name': 'SIS3316'}])]
        with mock.patch.object(acq, '_start_coincidences'), mock.patch.object(acq, '_finish_coincidences'), \
                mock.patch.object(acq, '_coincidence_file_open', return_value=True):
            self.assertFalse(acq.start())
        self.assertEqual(acq.last_stop_error, 'Board V1730 0 did not stop (link lost)')


# M7 ── a shutdown that leaves boards acquiring says so ───────────────────────
class ShutdownWithBoardsAcquiring(Signed):
    def test_a_problem_and_the_answer(self):
        from app.boards.acquisition import Acquisition
        from app.runs import controller
        acq = _acquisition(_caen_driver(_FakeDaq()))
        acq.run_files, acq._boards = {'run': 31, 'save': True}, [{'id': '0', 'name': 'V1730'}]
        self.daq.daq_state['running'] = False
        with self.app.app_context(), mock.patch.object(controller, 'acq', acq), \
                mock.patch.object(Acquisition, '_finish_coincidences'), \
                mock.patch.object(controller, 'report_problem') as problem:
            self.assertEqual(controller.shutdown(), 'V1730 0')
        self.assertEqual(problem.call_args.kwargs['run_number'], 31)


# M8 ── a failed start's folder that cannot be set aside is not written again ──
class FolderThatStays(Restarted):
    def test_the_number_moves_on(self):
        from app.runs import controller, directories

        def writes_then_fails():
            with open(os.path.join('data', f'run{_ar.NEW_RUN}', 'run.caendat'), 'w') as f:
                f.write('x')
            return False
        self.caen.start.side_effect = writes_then_fails
        self.daq_mgr.daq_state['running'] = False
        with self.app.app_context(), \
                mock.patch.object(directories.os, 'rename', side_effect=PermissionError(13, 'in use', 'data/x')):
            body, status = controller.start(_ar.NEW_RUN, save=True)
        self.assertEqual(status, 500)
        self.assertEqual(self.daq_mgr.get_run_number(), _ar.NEW_RUN + 1)


# M9 ── a logbook write that fails does not break the session ──────────────────
class AutomaticEntryRollsBack(Signed):
    def test_rolled_back(self):
        from app import logbook
        with self.app.app_context():
            with mock.patch.object(db.session, 'commit', side_effect=RuntimeError('disk I/O error')), \
                    mock.patch.object(db.session, 'rollback', wraps=db.session.rollback) as rollback:
                with self.assertRaises(RuntimeError):
                    logbook.automatic_entry(None, 'problem', 'Problem', 'x', 'y')
            rollback.assert_called()
            self.assertIsNotNone(RunMetadata.query.first() or True)       # the session answers


# M10 ── plain texts ──────────────────────────────────────────────────────────
class PlainTexts(unittest.TestCase):
    def test_file_too_large(self):
        from app.utils.files import plain_error
        self.assertEqual(plain_error(OSError(errno.EFBIG, 'File too large', 'data/run3/x')),
                         'the file is larger than the disk allows')

    def test_a_stop_names_the_board(self):
        from app.boards.acquisition import Acquisition
        acq = _acquisition(_caen_driver(_FakeDaq()))
        with mock.patch.object(Acquisition, '_finish_coincidences'):
            acq.stop()
        self.assertEqual(acq.last_stop_error, 'Board V1730 0 did not stop')

    def test_the_settings_log_names_no_run(self):
        from app.boards import settings
        with mock.patch.object(settings.RunSettings, '_load_or_create_state',
                               return_value={'running': True, 'run': 5}), \
                mock.patch.object(settings.logger, 'warning') as warning:
            try:
                settings.RunSettings()
            except Exception:
                pass
        self.assertNotIn('Run 5', ' '.join(str(c.args[0]) for c in warning.call_args_list))


if __name__ == '__main__':
    unittest.main()
