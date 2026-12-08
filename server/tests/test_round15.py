"""
Round 15: what the crash and shift tests and the code review found.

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


# M4 ── a run problem's alarm: the rule's name, the problem in the message ────
class RunProblemAlarm(unittest.TestCase):
    def test_title_and_message(self):
        from app.services.alerting import AlertManager, AlertSources
        manager = AlertManager.__new__(AlertManager)
        manager.sources = AlertSources(is_running=lambda: False, run_number=lambda: 15)
        manager._lock = mock.MagicMock()
        manager.clock = lambda: 100.0
        manager.rules = [{'id': 'r', 'enabled': True, 'type': 'board_failure', 'name': 'DAQ trouble'}]
        manager._state_for = lambda rule, subject: {'latched': False}
        with mock.patch.object(manager, '_fire', return_value=None) as fire:
            manager.problem('Run 15: files not written', 'These files could not be written: roi.json',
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
        self.assertIn(f'Its files stay in data/run{_ar.NEW_RUN}', body['message'].replace('\\', '/'))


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
