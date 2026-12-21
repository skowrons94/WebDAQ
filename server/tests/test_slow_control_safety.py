"""
Slow-control safety: each test is a way a command could pass, or a line be
written, when it must not (found by an independent review and a probe of
the code on simulated devices, December 2026). Simulated devices only.
"""

import copy
import os
import time
import unittest

import tests  # noqa: F401
from tests.test_slow_control_cdaq import VALVES, Clock, FakeNi, fresh
from app.readers.slow_control import daqmx, interlocks, ni_cdaq, service, simulators


def manager(clock=None):
    m = service.Manager(path=os.devnull + '.x', clock=clock or Clock(), write_metrics=lambda p: None)
    m._save = lambda: None
    return m


class Findings(unittest.TestCase):
    def setUp(self):
        fresh()
        self.clock = Clock()
        self.m = manager(self.clock)
        self.world = simulators.reset_world(clock=lambda: 0.0)
        self.addCleanup(simulators.reset_world)

    def chassis(self, config):
        d = self.m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:1', 'label': 'cDAQ', 'config': config}, probe=False)
        return d, daqmx.simulated('sim:ni_cdaq:1')

    def gauge(self, pressure):
        self.world.chamber = pressure
        g = self.m.add({'driver': 'pfeiffer_tpg256', 'port': 'sim:pfeiffer_tpg256:1', 'label': 'Gauge'}, probe=False)
        self.m.poll(g['id'])
        return g

    def refused(self, d, action, confirm=None):
        with self.assertRaises(service.SlowControlError):
            self.m.act(d['id'], action, {}, confirm=confirm)

    def test_a_power_cycle_obeys_the_on_rules_and_asks_as_on_does(self):
        config = copy.deepcopy(VALVES)
        config['outputs'][0].update(cycle_s=0.01, danger=['on'])
        config['requires'] = [{'action': 'bypass_on', 'when': [{'reading': 't1', 'above': 1000}]}]
        d, ch = self.chassis(config)
        self.m.poll(d['id'])
        spec = self.m._specs(self.m.get(d['id'])).action('bypass_cycle')
        self.assertTrue(spec.danger)
        self.refused(d, 'bypass_cycle', confirm='Bypass valve')
        self.assertEqual(ch.writes, [])
        cycle = {a['id']: a for a in interlocks.status(self.m, self.m.get(d['id']))['actions']}['bypass_cycle']
        self.assertFalse(cycle['allowed'])

    def test_true_and_false_only_never_words(self):
        for spoil in (lambda c: c.update(read_only='false'), lambda c: c['inputs'][0].update(invert='false'),
                      lambda c: c['outputs'][2].update(invert=1), lambda c: c['inputs'][1].update(show='no')):
            config = copy.deepcopy(VALVES)
            spoil(config)
            with self.subTest(config=str(spoil)), self.assertRaises(ValueError):
                ni_cdaq.NiCDaq.check_config(config)

    def test_a_supply_line_never_on_a_module_with_relays_nor_without_inputs(self):
        for supply in (['Mod2/port0/line4'], ['Mod4/port0/line0']):
            with self.subTest(supply), self.assertRaises(ValueError):
                ni_cdaq.NiCDaq.check_config(dict(copy.deepcopy(VALVES), supply=supply))

    def test_a_supply_line_taken_out_goes_low(self):
        d, ch = self.chassis(dict(copy.deepcopy(VALVES), supply=['Mod1/port0/line20', 'Mod1/port0/line21']))
        self.m.poll(d['id'])
        self.assertTrue(ch.lines['Mod1/port0/line20'])
        self.m.update(d['id'], {'config': dict(copy.deepcopy(VALVES), supply=['Mod1/port0/line21'])})
        self.m.poll(d['id'])
        self.assertFalse(ch.lines['Mod1/port0/line20'])
        self.assertTrue(ch.lines['Mod1/port0/line21'])
        self.m.update(d['id'], {'config': copy.deepcopy(VALVES)})            # none at all
        self.m.poll(d['id'])
        self.assertFalse(ch.lines['Mod1/port0/line21'])
        self.assertEqual(ch.writes, [])

    def test_the_real_link_sets_a_removed_supply_line_low_and_closes_its_task(self):
        ni = FakeNi()
        with ni.patch():
            link = daqmx.open_link('daqmx:192.168.100.44')
            link.supply(['Mod1/port0/line20', 'Mod1/port0/line21'])
            ni.calls.clear()
            link.supply(['Mod1/port0/line21'])
            self.assertIn(('write', False), ni.calls)
            self.assertEqual([k for k in link._tasks if k[0] == 'supply'], [('supply', 'cDAQ9185-1F00Mod1/port0/line21')])

    def test_numbers_match_as_numbers(self):
        self.assertTrue(interlocks._matches(1.0, 1))
        self.assertTrue(interlocks._matches('Closed', ' closed '))
        self.assertFalse(interlocks._matches(1.5, 1))

    def test_a_stopped_pump_can_be_asked_for(self):
        config = copy.deepcopy(VALVES)
        config['requires'] = [{'action': 'bypass_on', 'when': [{'device': 'Scroll', 'reading': 'state', 'is': 'stopped'}]}]
        p = self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll'}, probe=False)
        d, ch = self.chassis(config)
        self.m.poll(p['id'])
        self.m.poll(d['id'])
        self.assertTrue(self.m.act(d['id'], 'bypass_on', {})['ok'])

    def test_a_device_switched_on_again_is_not_judged_by_its_old_readings(self):
        config = copy.deepcopy(VALVES)
        config['requires'] = [{'action': 'bypass_on', 'when': [{'device': 'Gauge', 'reading': 'p1', 'below': 0.01}]}]
        g = self.gauge(1e-6)                    # first: a rule naming a device not here is refused
        d, ch = self.chassis(config)
        self.m.poll(d['id'])
        self.m.update(g['id'], {'enabled': False})
        self.world.chamber = 1000.0
        self.m.update(g['id'], {'enabled': True})
        self.refused(d, 'bypass_on')
        self.assertEqual(ch.writes, [])

    def test_a_clock_set_back_or_an_old_reading_is_not_trusted(self):
        config = copy.deepcopy(VALVES)
        config['requires'] = [{'action': 'bypass_on', 'when': [{'device': 'Gauge', 'reading': 'p1', 'below': 0.01}]}]
        g = self.gauge(1e-6)                    # first: a rule naming a device not here is refused
        d, ch = self.chassis(config)
        self.clock.t -= 3600
        self.assertNotEqual(self.m.state_of(self.m.get(g['id'])), 'ok')
        self.m.poll(d['id'])
        self.refused(d, 'bypass_on')
        # A slow gauge (read every 10 min) is never used: older than a minute.
        self.clock.t += 3600
        self.m.update(g['id'], {'poll_s': 600})
        self.m.poll(g['id'])
        self.clock.t += 120
        self.m.poll(d['id'])
        self.refused(d, 'bypass_on')
        self.assertEqual(ch.writes, [])

    def test_saving_settings_does_not_undo_release(self):
        d, ch = self.chassis(copy.deepcopy(VALVES))
        self.m.poll(d['id'])
        self.m.release(d['id'])
        self.m.update(d['id'], {'label': 'cDAQ', 'enabled': True, 'poll_s': 2})
        self.assertEqual(self.m.state_of(self.m.get(d['id'])), 'released')

    def test_a_failed_release_keeps_the_chassis_reserved(self):
        d, ch = self.chassis(copy.deepcopy(VALVES))
        self.m.poll(d['id'])
        ch.fail = 'network down'
        with self.assertRaises(service.SlowControlError):
            self.m.release(d['id'])
        self.assertTrue(ch.reserved)

    def test_a_condition_with_keys_it_does_not_read_is_refused(self):
        bad = [{'action': 'bypass_on', 'when': [{'run': 'stopped', 'reading': 'bypass', 'is': 'Closed'}]}]
        with self.assertRaises(ValueError):
            ni_cdaq.NiCDaq.check_config(dict(copy.deepcopy(VALVES), requires=bad))

    def test_rules_have_a_size(self):
        huge = [{'action': 'bypass_on', 'when': [{'reading': 't1', 'below': 100}] * 1000}]
        with self.assertRaises(ValueError):
            ni_cdaq.NiCDaq.check_config(dict(copy.deepcopy(VALVES), requires=huge))

    def test_two_outputs_of_one_name_are_refused(self):
        config = copy.deepcopy(VALVES)
        config['outputs'][1]['label'] = 'bypass VALVE'
        with self.assertRaises(ValueError):
            ni_cdaq.NiCDaq.check_config(config)

    def test_the_transmitter_fault_band_is_an_error(self):
        c = ni_cdaq.NiCDaq.check_config(VALVES)['currents'][0]
        self.assertEqual(ni_cdaq._current_value(c, 0.0036)['status'], 'error')
        self.assertEqual(ni_cdaq._current_value(c, 0.0039)['status'], 'underrange')

    def test_a_rule_names_its_device_exactly(self):
        for label in ('Gauß', 'Gauss'):
            self.m.add({'driver': 'pfeiffer_tpg256', 'port': f'sim:pfeiffer_tpg256:{1 if label == "Gauß" else 2}',
                        'label': label}, probe=False)
        with self.m.lock:
            self.assertEqual(interlocks._named(self.m, 'Gauss')['label'], 'Gauss')

    def test_a_read_on_the_old_setup_is_not_kept(self):
        d, ch = self.chassis(copy.deepcopy(VALVES))
        old = self.m.get(d['id'])
        self.m.update(d['id'], {'config': dict(copy.deepcopy(VALVES), read_only=True)})
        self.m._read(old, [False], None)
        self.assertEqual(self.m.runtime[d['id']].values, {})

    def test_a_channel_saved_without_rules_keeps_the_rules(self):
        config = copy.deepcopy(VALVES)
        d, ch = self.chassis(config)
        channels = {k: v for k, v in copy.deepcopy(VALVES).items() if k != 'requires'}
        channels['outputs'][2]['label'] = 'TetrAMM supply'
        self.m.update(d['id'], {'config': channels})
        self.assertEqual(self.m.get(d['id'])['config']['requires'][0]['action'], 'venting_on')

    def test_an_rtd_changed_in_the_setup_gets_a_new_task(self):
        ni = FakeNi(ours=True)
        with ni.patch():
            link = daqmx.open_link('daqmx:192.168.100.44')
            rtd = {'channel': 'Mod4/ai0', 'min_c': -220, 'max_c': 100, 'rtd_type': 'PT_3851', 'wires': 4,
                   'excitation_a': 0.001, 'r0': 100}
            link.read_rtds([rtd])
            link.read_rtds([dict(rtd, wires=3)])
            self.assertEqual([c[2] for c in ni.calls if c[0] == 'rtd'], [4, 3])
            self.assertEqual(len([k for k in link._tasks if k[0] == 'rtd']), 1)

    def test_lines_of_a_module_both_ways_are_not_read_back(self):
        ni = FakeNi()
        with ni.patch():
            link = daqmx.open_link('daqmx:192.168.100.44')
            link._products = {1: 'NI 9403', 2: 'NI 9485'}
            ni.calls.clear()
            self.assertEqual(link.read_outputs(['Mod1/port0/line20', 'Mod2/port0/line3'])[0], None)
            self.assertFalse([c for c in ni.calls if c[0] == 'do' and 'Mod1' in c[1]])

    def test_a_renamed_device_takes_its_rules_and_drawing_along(self):
        config = copy.deepcopy(VALVES)
        config['requires'] = [{'action': 'bypass_on', 'when': [{'device': 'Gauge', 'reading': 'p1', 'below': 0.01}]}]
        g = self.gauge(1e-6)                    # first: a rule naming a device not here is refused
        d, ch = self.chassis(config)
        self.m.scheme = {'size': [200, 200], 'items': [{'type': 'gauge', 'at': [10, 10], 'device': 'Gauge', 'reading': 'p1'}]}
        self.m.update(g['id'], {'label': 'Beamline gauges'})
        self.assertEqual(self.m.get(d['id'])['config']['requires'][0]['when'][0]['device'], 'Beamline gauges')
        self.assertEqual(self.m.scheme['items'][0]['device'], 'Beamline gauges')
        self.m.poll(g['id'])
        self.m.poll(d['id'])
        self.assertTrue(self.m.act(d['id'], 'bypass_on', {})['ok'])

    def test_implausible_cryopump_temperatures_are_errors(self):
        from app.readers.slow_control.leybold_cryo import _kelvin
        self.assertEqual(_kelvin(0.0)['status'], 'error')
        self.assertEqual(_kelvin(-3)['status'], 'error')
        self.assertEqual(_kelvin(None)['status'], 'error')
        self.assertEqual(_kelvin(12.5)['status'], 'ok')


if __name__ == '__main__':
    unittest.main()
