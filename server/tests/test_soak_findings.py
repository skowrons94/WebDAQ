"""
What the one-hour endurance run found, kept found:

* a gauge below or above its range reports its range limit: that is not a
  pressure, and it is not stored as one (stats.csv, trends, history);
* an alarm that flaps around its threshold is one alarm with one logbook
  entry that counts its returns, not a new alarm every time.
"""

import os
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_slow_control import Clock

from app.hardware.slow_control import pfeiffer_gauge, simulators, transport


class AGaugeOutOfItsRange(unittest.TestCase):
    def setUp(self):
        from app.services import slow_control
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
        transport.forget_all()
        self.points = []
        self.m = slow_control.Manager(path=os.path.join(self.dir.name, 'sc.json'), clock=self.clock,
                                      write_metrics=self.points.extend)

    def test_is_not_stored_as_a_pressure(self):
        gauges = self.m.add({'driver': 'pfeiffer_tpg36x', 'port': 'sim:pfeiffer_tpg36x:1', 'label': 'Chamber'})
        reading = {'p1': {'value': 5e-4, 'status': 'underrange'}, 'p2': {'value': 2e-2, 'status': 'ok'}}
        with mock.patch.object(pfeiffer_gauge.TPG36x, 'read', return_value=reading):
            self.m.poll(gauges['id'])
        stored = {p[0]: p[1] for p in self.points}
        self.assertEqual(stored, {'slowcontrol.chamber.gauge_2_tpr': 2e-2})
        shown = {r['id']: r for r in self.m.list()[0]['readings']}
        # The page still says what the gauge said.
        self.assertEqual(shown['p1']['status'], 'underrange')


class AFlappingAlarm(unittest.TestCase):
    def setUp(self):
        from app.services import alarms
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = alarms.AlarmStore(path=os.path.join(self.dir.name, 'alarms.json'))
        self.rule = {'id': 'r1', 'type': 'metric', 'name': 'Beam trip'}

    def raise_(self, now):
        return self.store.raise_alarm(self.rule, '', 'Beam trip', ['Beam changed'], 'warning', now)

    def test_comes_back_as_the_same_alarm(self):
        from app.services import alarms
        first = self.raise_(1000.0)
        self.store.clear('r1', '', 1010.0)
        again = self.raise_(1060.0)
        self.assertTrue(again.get('reopened'))
        self.assertEqual(again['id'], first['id'])
        self.assertEqual(again['flaps'], 1)
        self.assertEqual(len(self.store.list_open()), 1)
        self.assertIn('came back 1 time', alarms.story(again))

    def test_a_return_much_later_is_a_new_alarm(self):
        from app.services import alarms
        first = self.raise_(1000.0)
        self.store.clear('r1', '', 1010.0)
        later = self.raise_(1010.0 + alarms.FLAP_WINDOW_S + 1)
        self.assertFalse(later.get('reopened'))
        self.assertNotEqual(later['id'], first['id'])


if __name__ == '__main__':
    unittest.main()
