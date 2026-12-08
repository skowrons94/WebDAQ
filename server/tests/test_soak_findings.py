"""
What the one-hour endurance run found, kept found:

* a gauge below or above its range reports its range limit: it is stored as
  that bound, and alert rules never take it for the pressure;
* an alarm that flaps around its threshold is one alarm with one logbook
  entry that counts its returns, not a new alarm every time.
"""

import os
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_slow_control import Clock

from app.readers.slow_control import pfeiffer_gauge, simulators, transport


class AGaugeOutOfItsRange(unittest.TestCase):
    def setUp(self):
        from app.readers.slow_control import service as slow_control
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
        transport.forget_all()
        self.points = []
        self.m = slow_control.Manager(path=os.path.join(self.dir.name, 'sc.json'), clock=self.clock,
                                      write_metrics=self.points.extend)

    def test_is_kept_as_a_bound_and_never_taken_for_the_pressure(self):
        from app.services import alarm_sources
        from app.readers.slow_control import service as slow_control
        gauges = self.m.add({'driver': 'pfeiffer_tpg36x', 'port': 'sim:pfeiffer_tpg36x:1', 'label': 'Chamber'})
        reading = {'p1': {'value': 5e-4, 'status': 'underrange'}, 'p2': {'value': 2e-2, 'status': 'ok'}}
        with mock.patch.object(pfeiffer_gauge.TPG36x, 'read', return_value=reading):
            self.m.poll(gauges['id'])
        stored = {p[0]: p[1] for p in self.points}
        # The bound is stored (stats.csv shows "at most 5e-4", not 0) ...
        self.assertEqual(stored['slowcontrol.chamber.gauge_1_pkr'], 5e-4)
        shown = {r['id']: r for r in self.m.list()[0]['readings']}
        self.assertEqual(shown['p1']['status'], 'underrange')
        # ... but a rule on the stored path does not take it for the pressure,
        # and "sends no data" does not fire for a gauge that answers.
        with mock.patch.object(slow_control, 'get_manager', return_value=self.m):
            above = alarm_sources.read({'source': 'metric', 'metric': 'slowcontrol.chamber.gauge_1_pkr',
                                        'condition': 'above', 'threshold': 1e-6}, self.clock(), None)
            quiet = alarm_sources.read({'source': 'slow_control', 'metric': 'slowcontrol.chamber.gauge_1_pkr',
                                        'condition': 'no_data'}, self.clock(), None)
        self.assertIsNone(above.value)
        self.assertIsNotNone(quiet.value)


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

    def test_a_new_run_or_severity_is_a_new_alarm(self):
        first = self.store.raise_alarm(self.rule, '', 'Beam trip', [], 'critical', 1000.0, run_number=41)
        self.store.clear('r1', '', 1010.0)
        other_run = self.store.raise_alarm(self.rule, '', 'Beam trip', [], 'critical', 1020.0, run_number=42)
        self.assertFalse(other_run.get('reopened'))
        self.assertNotEqual(other_run['id'], first['id'])
        self.store.clear('r1', '', 1030.0)
        other_severity = self.store.raise_alarm(self.rule, '', 'Beam trip', [], 'warning', 1040.0, run_number=42)
        self.assertFalse(other_severity.get('reopened'))

    def test_a_return_keeps_its_count_and_waits_for_its_reminder(self):
        self.raise_(1000.0)
        self.store.clear('r1', '', 1010.0)
        again = self.raise_(1500.0)
        self.assertEqual((again['notifications'], again['last_notified_at']), (2, 1500.0))

    def test_a_return_much_later_is_a_new_alarm(self):
        from app.services import alarms
        first = self.raise_(1000.0)
        self.store.clear('r1', '', 1010.0)
        later = self.raise_(1010.0 + alarms.FLAP_WINDOW_S + 1)
        self.assertFalse(later.get('reopened'))
        self.assertNotEqual(later['id'], first['id'])


if __name__ == '__main__':
    unittest.main()
