"""
A board that stops answering during a run (2026-12-24, 12C+12C: the VME bridge
hung, three boards gave read errors for eleven minutes and nothing was said).

The FAIL flag travels in the data, so a board that sends none never raised the
alert. The CAEN driver now says so from its read errors, the monitor raises one
problem for all the boards that went together, and does not restart the run on
a dead link. Boards that do not reopen after the stop are said too.
"""

import unittest
from unittest import mock

from app.boards.drivers import caen
from app.boards.manager import BoardManager
from app.runs import controller


class FakeDaq:
    def __init__(self, boards=1):
        self.buffers = [100] * boards
        self.errors = [0] * boards

    def board_failures(self, i):
        return 0

    def buffers_read(self, i):
        return self.buffers[i]

    def comm_errors(self, i):
        return self.errors[i]


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.driver = caen.CaenDriver.__new__(caen.CaenDriver)
        self.driver.daq = FakeDaq()
        self.driver._running = True
        self.driver._boards = [{'id': 7}]
        self.driver._silence = {}
        self.now = 1000.0
        patcher = mock.patch.object(caen.time, 'monotonic', lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _pass(self, seconds, errors=0, buffers=0):
        """`seconds` go by, looked at every second; the last answer."""
        for _ in range(seconds):
            self.now += 1
            self.driver.daq.errors[0] += errors
            self.driver.daq.buffers[0] += buffers
            answer = self.driver.health()['7']['not_answering']
        return answer

    def test_only_read_errors_for_five_seconds(self):
        self.assertFalse(self._pass(3))
        self.assertFalse(self._pass(4, errors=2))
        self.assertTrue(self._pass(3, errors=2))
        self.assertTrue(self.driver.counters()['7']['not_answering'])
        self.assertFalse(self.driver.health()['7']['failed'])   # no FAIL flag
        self.assertFalse(self.driver.connected_in_run('7'))
        self.assertTrue(self.driver.connected_in_run('8'))

    def test_answers_again(self):
        self._pass(10, errors=2)
        self.assertFalse(self._pass(1, buffers=5))

    def test_one_error_then_a_quiet_board(self):
        """A source far away: no data for minutes is not a lost board."""
        self._pass(1, errors=1)
        self.assertFalse(self._pass(120))

    def test_errors_between_data(self):
        self.assertFalse(self._pass(60, errors=1, buffers=1))

    def test_two_readers_see_the_same(self):
        """The pages and the monitor both ask."""
        for _ in range(8):
            self.now += 1
            self.driver.daq.errors[0] += 2
            first, second = self.driver.health(), self.driver.health()
            self.assertEqual(first, second)
        self.assertTrue(second['7']['not_answering'])


class FakeAcquisition:
    def __init__(self):
        self.health = {}

    def is_running(self):
        return True

    def board_health(self):
        return {bid: dict(h) for bid, h in self.health.items()}

    def writer_failure(self):
        return None


OK = {'failed': False, 'failures': 0, 'not_answering': False}
LOST = {'failed': False, 'failures': 0, 'not_answering': True}
LINK = {'link_type': 'Optical', 'link_num': '2'}


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.mgr = BoardManager.__new__(BoardManager)
        self.mgr.monitor_thread = None
        self.mgr.board_status = {}
        self.mgr.daq_state = {'run': 3254, 'save': False, 'boards': [
            {'id': 0, 'name': 'V1724G', **LINK}, {'id': 1, 'name': 'V1724G', **LINK},
            {'id': 2, 'name': 'V1730', 'link_type': 'USB', 'link_num': '0'}]}
        self.mgr.auto_restart_enabled = True
        self.mgr.auto_restart_delay = 0
        self.mgr.restart_pending = False
        self.mgr._handle_auto_restart = mock.MagicMock()
        self.mgr.send_board_failure_notification = mock.MagicMock(return_value=True)
        self.acq = FakeAcquisition()
        self.acq.health = {'0': OK, '1': OK, '2': OK}
        for target in (mock.patch('app.boards.acquisition.get_acquisition', return_value=self.acq),
                       mock.patch('app.services.run_records.report_problem')):
            self.report = target.start()
            self.addCleanup(target.stop)

    def _passes(self, steps):
        """One pass of the monitor per step (a change of the boards' health)."""
        steps = list(steps)
        stop = mock.MagicMock()
        stop.is_set.return_value = False
        self.acq.health.update(steps[0])

        def wait(_seconds):
            steps.pop(0)
            if not steps:
                return True
            self.acq.health.update(steps[0])
            return False
        stop.wait.side_effect = wait
        self.mgr._monitor_boards_thread(stop)

    def test_boards_of_one_link_are_one_problem(self):
        self._passes([{}, {'0': LOST}, {'1': LOST}] + [{}] * 10)
        self.report.assert_called_once()
        subject, text = self.report.call_args[0][:2]
        self.assertEqual(subject, 'Boards 0 and 1 stopped answering')
        self.assertIn('Optical link 2', text)
        self.assertIn('crate', text)
        self.assertEqual(self.report.call_args[1]['run_number'], 3254)

    def test_one_board_of_a_link_that_works(self):
        self._passes([{'1': LOST}] + [{}] * 10)
        subject, text = self.report.call_args[0][:2]
        self.assertEqual(subject, 'Board 1 stopped answering')
        self.assertIn('other boards', text)

    def test_no_restart_on_a_dead_link(self):
        self._passes([{'0': LOST}] + [{}] * 10)
        self.mgr._handle_auto_restart.assert_not_called()

    def test_a_later_fail_flag_still_alerts_and_restarts(self):
        self._passes([{'0': LOST}] + [{}] * 6 + [{'0': {'failed': True, 'failures': 2, 'not_answering': False}}])
        self.mgr.send_board_failure_notification.assert_called_once()
        self.mgr._handle_auto_restart.assert_called_once()

    def test_a_blip_seen_by_nobody_else_is_not_said(self):
        self._passes([{'0': LOST}, {'0': OK}] + [{}] * 10)
        self.report.assert_not_called()

    def test_the_pages_show_it(self):
        self.acq.health['0'] = LOST
        self.assertTrue(self.mgr.get_board_status()['0']['failed'])
        self.assertTrue(self.mgr.get_board_status()['0']['not_answering'])


class StopTests(unittest.TestCase):
    def test_boards_that_do_not_reopen_are_said(self):
        with mock.patch.object(controller, 'report_problem') as report:
            text = controller.not_reopened(['0', '1'], 3254, already_said=False)
        self.assertEqual(text, 'boards 0 and 1 did not reopen: use Reset the boards')
        report.assert_called_once()
        self.assertEqual(report.call_args[0][0], 'Boards 0 and 1 did not reopen after the run')

    def test_not_twice_for_one_dead_link(self):
        with mock.patch.object(controller, 'report_problem') as report:
            self.assertTrue(controller.not_reopened(['0'], 3254, already_said=True))
        report.assert_not_called()


if __name__ == '__main__':
    unittest.main()
