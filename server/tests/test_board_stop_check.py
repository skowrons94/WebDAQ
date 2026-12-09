"""
A board that did not stop: read from the board, said once, fixed by a reset.

* a stop whose driver fails ends the run all the same: a warning in the
  answer and a note on the run, no alarm (the operator is at the page);
* CAEN: bit 2 (Run) of the Acquisition Status register 0x8104, through the
  probe connection; "no answer" when it cannot be read;
* Reset board: refused during a run; the connection closed and reopened, and
  CAEN_DGTZ_Reset;
* the "Run problem" rule of an earlier build is dropped at load, quietly.
"""

import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_round11_lifecycle import Restarted, Signed
from tests import test_auto_restart as _ar


class _Dgtz:
    """utils/dgtz.Digitizer on the probe connection."""
    def __init__(self, value=0):
        self.value, self.resets = value, 0

    def get_connected(self):
        return True

    def read_register(self, address):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value if address == 0x8104 else 0

    def reset(self):
        self.resets += 1


def _caen(dgtz):
    from app.boards.drivers.caen import CaenDriver
    from app.boards.drivers.caen_probe import DigitizerContainer
    driver = CaenDriver.__new__(CaenDriver)
    driver._probes = DigitizerContainer(test_flag=False)
    driver._probes.digitizers['0'] = dgtz
    driver._probes.connection_locks['0'] = threading.Lock()
    return driver


BOARD = {'id': '0', 'name': 'V1730', 'link_type': 'USB', 'link_num': '0', 'vme': '0'}


class StopWithABoardThatDidNotStop(Restarted):
    def _stop(self, still=()):
        from app.runs import controller
        self.caen.stop.return_value = False
        self.caen.last_stop_error = 'V1730 0 did not stop (caendaq did not stop)'
        self.caen.stop_notes = []
        with self.app.app_context(), mock.patch.object(controller, 'report_problem') as problem, \
                mock.patch.object(controller.daq_mgr, 'still_acquiring', return_value=list(still)):
            body, status = controller.stop('stop', by='ana')
        return body, status, problem

    def test_the_run_is_closed_and_said_once(self):
        body, status, problem = self._stop(['V1730 0 still acquiring'])
        self.assertEqual(status, 200)
        self.assertFalse(self.daq_mgr.is_running())
        self.assertIsNotNone(self.run_meta(_ar.OLD_RUN).end_time)
        self.assertEqual(body['warnings'][0], 'V1730 0 did not stop (caendaq did not stop); '
                                              'V1730 0 still acquiring: use Reset board')
        self.assertEqual(self.run_meta(_ar.OLD_RUN).notes.count('V1730 0 still acquiring'), 1)
        problem.assert_not_called()                    # no alarm: whoever stopped it is at the page

    def test_a_board_read_as_still_acquiring_alone_is_said(self):
        from app.runs import controller
        with self.app.app_context(), \
                mock.patch.object(controller.daq_mgr, 'still_acquiring', return_value=['V1730 0 still acquiring']):
            body, _ = controller.stop('stop', by='ana')
        self.assertEqual(body['message'], 'Run stopped, but not every board stopped.')
        self.assertEqual(body['warnings'], ['V1730 0 still acquiring: use Reset board'])

    def test_the_auto_restart_goes_on(self):
        from app.runs import controller
        self.caen.stop.return_value = False
        self.caen.last_stop_error = 'V1730 0 did not stop (link lost)'
        self.caen.stop_notes = []
        with mock.patch.object(controller, 'report_problem') as problem:
            controller.auto_restart('0', 'PLL lock loss')
        self.assertTrue(self.daq_mgr.is_running())
        self.assertEqual(self.daq_mgr.get_run_number(), _ar.NEW_RUN)
        self.assertIn('V1730 0 did not stop (link lost)', self.run_meta(_ar.OLD_RUN).notes)
        problem.assert_not_called()


class AcquisitionStatusRegister(unittest.TestCase):
    def _read(self, value):
        with mock.patch('app.boards.drivers.caen._test_flag', return_value=False):
            return _caen(_Dgtz(value)).still_acquiring(BOARD)

    def test_bit_2_is_the_run(self):
        self.assertIs(self._read(0x4), True)
        self.assertIs(self._read(0x8 | 0x10), False)
        self.assertIsNone(self._read(RuntimeError('CAENDigitizer returned error code -2')))

    def test_the_manager_says_it_in_words(self):
        from app.boards.manager import get_manager
        manager = get_manager()
        driver = mock.Mock()
        answers = {'0': True, '1': None, '2': False}
        driver.still_acquiring.side_effect = lambda board: answers[board['id']]
        boards = [{'id': n, 'name': 'V1730'} for n in answers]
        with mock.patch.dict(manager.daq_state, {'boards': boards}), \
                mock.patch('app.boards.manager.registry.driver_for', return_value=driver), \
                mock.patch('app.boards.manager.registry.get', return_value=None), \
                mock.patch('app.boards.manager.guarded', side_effect=lambda call, *_: call()), \
                mock.patch('app.boards.manager.demo.is_simulated', return_value=False):
            self.assertEqual(manager.still_acquiring(), ['V1730 0 still acquiring'])


class ResetBoard(Signed):
    def test_refused_during_a_run(self):
        saved = self.daq.daq_state.get('running')
        self.addCleanup(self.daq.daq_state.__setitem__, 'running', saved)
        self.daq.daq_state['running'] = True
        with mock.patch.object(self.daq, 'reset_board') as reset:
            answer = self.post('/experiment/reset_board', {'id': '0'})
        self.assertEqual(answer.status_code, 409)
        reset.assert_not_called()

    def test_a_board_that_is_not_there_is_not_a_server_error(self):
        for body in ({}, {'board_id': '0'}, {'id': 'no-such-board'}):
            answer = self.post('/experiment/reset_board', body)
            self.assertEqual(answer.status_code, 404, body)

    def test_reopens_and_resets_a_caen_board(self):
        dgtz = _Dgtz()
        driver = _caen(dgtz)
        with mock.patch('app.boards.drivers.caen._test_flag', return_value=False), \
                mock.patch.object(driver._probes, 'refresh_board_connection', return_value=True) as refresh:
            self.assertTrue(driver.reset_board(BOARD))
        refresh.assert_called_once_with('0', BOARD)
        self.assertEqual(dgtz.resets, 1)

    def test_not_reset_when_it_does_not_reopen(self):
        dgtz = _Dgtz()
        driver = _caen(dgtz)
        with mock.patch('app.boards.drivers.caen._test_flag', return_value=False), \
                mock.patch.object(driver._probes, 'refresh_board_connection', return_value=False):
            self.assertFalse(driver.reset_board(BOARD))
        self.assertEqual(dgtz.resets, 0)

    def test_the_software_reset_is_caen_dgtz_reset(self):
        from app.utils import dgtz
        library = mock.Mock()
        library.CAEN_DGTZ_Reset.return_value = 0
        board = dgtz.Digitizer(0, 0, 0, 0)
        with mock.patch.object(dgtz, 'TEST_FLAG', False), mock.patch.object(dgtz, '_library', return_value=library):
            board.reset()
            library.CAEN_DGTZ_Reset.assert_called_once_with(board.get_handle())
            library.CAEN_DGTZ_Reset.return_value = -1
            with self.assertRaises(RuntimeError):
                board.reset()


class RunProblemRuleDropped(unittest.TestCase):
    def test_quietly(self):
        from app.services.alerting import AlertManager
        here = os.getcwd()
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.addCleanup(os.chdir, here)
        os.chdir(folder)
        os.makedirs('conf')
        with open('conf/alerts.json', 'w', encoding='utf-8') as f:
            json.dump({'rules': [{'id': 'b', 'type': 'board_failure', 'transports': ['telegram']},
                                 {'id': 'run_problem', 'type': 'run_problem', 'transports': ['telegram']}]}, f)
        manager = AlertManager(sources=mock.Mock(), transports={})
        self.assertEqual([r['type'] for r in manager.get_rules()], ['board_failure'])
        self.assertEqual((manager.get_status()['rejected_rules'], manager.load_error), ([], ''))


if __name__ == '__main__':
    unittest.main()
