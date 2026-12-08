"""
Round 16: what the code review found.

* M1 a problem's alarm stays until acknowledged; M2 the startup recovery
  moves the next number by the one rule; M5 a failed start keeps its
  driver's error; M8 a failed start's folder that stays makes the number
  move on; M9 a failed logbook write leaves the session usable; M10 plain
  texts.
"""

import errno
import os
import unittest
from datetime import datetime
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_round11_lifecycle import Restarted, Signed
from tests.test_round15 import _FakeDaq, _acquisition, _caen_driver
from tests import test_auto_restart as _ar

from app import db
from app.models.run_metadata import RunMetadata


# M1 ── a problem's alarm stays until it is acknowledged ───────────────────────
class ProblemAlarmStays(unittest.TestCase):
    def _manager(self, state):
        from app.services.alerting import AlertManager, AlertSources
        manager = AlertManager.__new__(AlertManager)
        manager.sources = AlertSources(is_running=lambda: False, board_diagnostics=lambda: {},
                                       run_number=lambda: 5)
        manager._lock = mock.MagicMock()
        manager.rules = [{'id': 'r', 'enabled': True, 'type': 'board_failure', 'name': 'Board failure'}]
        manager.state = {'r:Run 5: files not written': {'latched': True}}
        manager.alarms = mock.Mock()
        manager.alarms.list_open.return_value = [{'rule_id': 'r', 'subject': 'Run 5: files not written',
                                                  'lines': ['Run 5: files not written', 'roi.json'],
                                                  'state': state}]
        manager._end_alarm = mock.Mock()
        return manager

    def test_not_ended_by_the_end_of_the_run(self):
        manager = self._manager('active')
        manager._reconcile(0.0, False)
        manager._end_alarm.assert_not_called()

    def test_ended_once_acknowledged_and_can_come_again(self):
        manager = self._manager('acknowledged')
        manager._reconcile(0.0, False)
        self.assertEqual(manager._end_alarm.call_args.args[3], 'acknowledged')
        self.assertEqual(manager.state, {})


# report_problem goes through the board-failure rules ─────────────────────────
class ReportProblem(unittest.TestCase):
    def test_goes_through_the_board_failure_rules(self):
        from app.services import run_records
        manager = mock.Mock()
        with mock.patch('app.services.alerting.get_alert_manager', return_value=manager), \
                mock.patch('app.logbook.automatic_entry'):
            run_records.report_problem('Run 4: files not written', 'These files could not be written.', run_number=4)
        manager.problem.assert_called_once_with('Run 4: files not written', 'These files could not be written.',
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


# M5 ── a failed start keeps the driver's error ───────────────────────────────
class FailedStartStopError(unittest.TestCase):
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
        self.assertEqual(acq.last_stop_error, 'V1730 0 did not stop (link lost)')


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
        self.assertEqual(acq.last_stop_error, 'V1730 0 did not stop (caendaq did not stop)')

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
