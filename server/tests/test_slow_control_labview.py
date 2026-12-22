"""
The 12C12C setup keeps LabVIEW's interlocks (Main.vi and update.vi, both
versions, decoded): the cryo valve and the venting valve move only with the
bypass closed, the venting valve also only with IBF OK, and "bypass closed"
is the bypass relay read back: LabVIEW reads no bypass end switch, and on the
setup they read neither.
"""

import copy
import itertools
import json
import unittest
from unittest import mock

import tests  # noqa: F401
from tests import test_slow_control_trips as trips
from app.readers.slow_control import daqmx, interlocks, service

BYPASS, IBF = 'Mod2/port0/line2', 'Mod1/port0/line15'


class AsLabView(unittest.TestCase):
    """The setup as shipped, 10 s travels on the test clock."""

    vacuum, poll, act, value, check = (getattr(trips.Trips, n) for n in ('vacuum', 'poll', 'act', 'value', 'check'))

    def setUp(self):
        import time
        self.now = [0.0]
        patch = mock.patch.object(time, 'monotonic', lambda: 1e6 + self.now[0])
        patch.start()
        self.addCleanup(patch.stop)
        trips.Trips.setUp(self)
        with open(trips.SETUP_12C12C) as f:
            config = json.load(f)['devices'][0]['config']
        config['read_only'] = False
        self.m.update(self.cdaq['id'], {'config': config})
        # As on the setup: nothing ever moves the two bypass switch inputs.
        self.assertNotIn(BYPASS, self.chassis.follows)
        self.chassis.lines.update({'Mod1/port0/line4': False, 'Mod1/port0/line5': False, IBF: True})
        self.run_s(11)

    def run_s(self, n):
        for _ in range(n):
            self.check(1)

    def allowed(self, action):
        """The interlocks and the trips let the command through (nothing sent)."""
        device = self.m.get(self.cdaq['id'])
        return interlocks.refusal(self.m, device, self.m._specs(device).requirements(action)) is None and \
            self.m.guard.blocks(device['id'], action) is None

    def test_labviews_truth_table(self):
        for relay, ibf in itertools.product((False, True), repeat=2):
            self.chassis.lines.update({BYPASS: relay, IBF: ibf})
            self.run_s(1)
            self.assertEqual(self.value('bypass_valve'), 'Open' if relay else 'Closed')
            # Vacuum good, cryopump cold: only LabVIEW's own conditions decide.
            self.assertEqual(self.allowed('cryo_valve_on'), not relay, (relay, ibf))
            self.assertEqual(self.allowed('venting_valve_on'), not relay and ibf, (relay, ibf))
            # LabVIEW asks nothing of these, and closing is never refused here.
            for free in ('bypass_valve_on', 'inlet_valve_on', 'inlet_valve_off', 'outlet_valve_on', 'outlet_valve_off',
                         'cryo_valve_off', 'venting_valve_off', 'bypass_valve_off'):
                self.assertTrue(self.allowed(free), (free, relay, ibf))

    def test_the_bypass_opened_and_closed_from_webdaq(self):
        self.assertTrue(self.act('bypass_valve_on', 'Bypass valve')['ok'])
        self.run_s(12)
        self.assertEqual(self.value('bypass_valve'), 'Open')
        self.assertFalse(self.allowed('cryo_valve_on'))
        self.assertTrue(self.act('bypass_valve_off', 'Bypass valve')['ok'])
        self.run_s(1)
        # LabVIEW took the relay at once; here the valve has its travel time first.
        self.assertEqual(self.m.runtime[self.cdaq['id']].values['bypass_valve']['status'], 'moving')
        self.assertFalse(self.allowed('cryo_valve_on'))
        self.assertFalse(self.allowed('venting_valve_on'))
        self.run_s(11)
        self.assertTrue(self.allowed('cryo_valve_on'))
        self.assertTrue(self.act('cryo_valve_on', 'Cryo valve')['ok'])

    def test_a_relay_that_cannot_be_read_back_refuses(self):
        self.chassis.readback = False
        self.run_s(1)
        self.assertFalse(self.allowed('cryo_valve_on'))
        self.assertFalse(self.allowed('venting_valve_on'))

    def test_venting_closes_the_bypass_and_it_is_confirmed(self):
        self.assertTrue(self.act('bypass_valve_on', 'Bypass valve')['ok'])
        self.run_s(12)
        self.chassis.lines['Mod2/port0/line1'] = True               # vented by hand
        self.run_s(15)
        self.assertFalse(self.chassis.lines[BYPASS])
        trip = next(t for t in self.m.guard.describe(self.m.get(self.cdaq['id'])) if t['action'] == 'bypass_valve_off')
        self.assertTrue(trip['tripped'] and trip['released'], trip)
        self.assertFalse([t for t in self.told if 'did not reach' in t], self.told)

    def test_the_pressure_limit_is_the_settings_to_say(self):
        def limits(when):
            config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
            for rule in config['requires'] + config['protect']:
                for c in rule['when']:
                    if c.get('reading') == 'p1':
                        c['below' if 'below' in c else 'above'] = when
            self.m.update(self.cdaq['id'], {'config': config})
            self.run_s(2)
        p1 = self.m.runtime[next(d['id'] for d in self.m.devices if d['label'] == 'Maxi Gauge')].values['p1']['value']
        limits(p1 / 2)
        self.assertFalse(self.allowed('cryo_valve_on'))
        why = interlocks.refusal(self.m, self.m.get(self.cdaq['id']),
                                 self.m._specs(self.m.get(self.cdaq['id'])).requirements('cryo_valve_on'))
        self.assertNotIn('1e-2', why)
        for i, t in enumerate(self.m.guard.describe(self.m.get(self.cdaq['id']))):
            if t['tripped']:
                limits(p1 * 2)
                self.m.guard.acknowledge(self.cdaq['id'], i)
        limits(p1 * 2)
        self.assertTrue(self.allowed('cryo_valve_on'))

    def test_only_an_output_said_so_is_told_by_its_relay(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['requires'].append({'action': 'cryo_valve_on', 'when': [{'reading': 'inlet_valve', 'is': 'Open'}]})
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': config})
        config['requires'].pop()
        bypass = next(o for o in config['outputs'] if o['id'] == 'bypass_valve')
        bypass['feedback'] = {'on': 'bypass_open', 'off': 'bypass_closed'}
        with self.assertRaises(service.SlowControlError) as e:      # one or the other, never both
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('end switches', str(e.exception))
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        next(o for o in config['outputs'] if o['id'] == 'bypass_valve')['by_relay'] = False
        with self.assertRaises(service.SlowControlError):           # rules name it: not taken away unsaid
            self.m.update(self.cdaq['id'], {'config': config})


if __name__ == '__main__':
    unittest.main()
