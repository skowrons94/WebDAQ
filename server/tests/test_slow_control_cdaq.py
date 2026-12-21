"""
Slow control: an NI cDAQ chassis named in a setup, setup files, interlocks.

The driver runs against the simulated chassis; the real link runs against
a stand-in for the nidaqmx package that records every call, so that what
would reach the chassis is checked: a reservation never overrides another
computer's, opening and reading never write, a write is one line.
"""

import copy
import json
import time
import os
import sys
import types
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment

from app.readers.slow_control import daqmx, ni_cdaq, registry, service, setups, simulators, transport  # noqa: F401

HERE = os.path.dirname(os.path.abspath(__file__))
SETUP_12C12C = os.path.join(HERE, '..', '..', 'doc', 'examples', 'slow_control', '12C12C.json')

VALVES = {
    'outputs': [
        {'id': 'bypass', 'label': 'Bypass valve', 'line': 'Mod2/port0/line2', 'on': 'Open', 'off': 'Close',
         'feedback': {'on': 'bypass_open', 'off': 'bypass_closed'}, 'travel_s': 0},
        {'id': 'venting', 'label': 'Venting valve', 'line': 'Mod2/port0/line1', 'on': 'Open', 'off': 'Close',
         'feedback': {'on': 'venting_open', 'off': 'venting_closed'}, 'travel_s': 0, 'danger': ['on']},
        {'id': 'tetramm', 'label': 'TetrAMM power', 'line': 'Mod2/port0/line3', 'cycle_s': 0.01},
    ],
    'inputs': [
        {'id': 'bypass_open', 'label': 'Bypass open', 'line': 'Mod1/port0/line4', 'show': False},
        {'id': 'bypass_closed', 'label': 'Bypass closed', 'line': 'Mod1/port0/line5', 'show': False},
        {'id': 'venting_open', 'label': 'Venting open', 'line': 'Mod1/port0/line2', 'show': False},
        {'id': 'venting_closed', 'label': 'Venting closed', 'line': 'Mod1/port0/line3', 'show': False},
    ],
    'currents': [{'id': 'p', 'label': 'Pressure', 'channel': 'Mod3/ai0', 'unit': 'mbar', 'kind': 'pressure',
                  'scale': [0.004, -3, 0.02, 3], 'log': True}],
    'rtds': [{'id': 't1', 'label': 'Cold head', 'channel': 'Mod4/ai0', 'min_c': -220, 'sim': -200}],
    'requires': [{'action': 'venting_on', 'when': [{'reading': 'bypass', 'is': 'Closed'}],
                  'message': 'Close the bypass first.'}],
}


def fresh():
    daqmx.forget_simulated()
    ni_cdaq.forget_written()
    simulators.forget_ports()
    transport.forget_all()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class TheSetupIsChecked(unittest.TestCase):
    def test_a_good_setup_is_kept(self):
        cleaned = ni_cdaq.NiCDaq.check_config(VALVES)
        self.assertEqual([o['id'] for o in cleaned['outputs']], ['bypass', 'venting', 'tetramm'])
        self.assertEqual(cleaned['outputs'][1]['danger'], ['on'])

    def test_mistakes_are_named(self):
        cases = {
            'a line used twice': lambda c: c['outputs'][1].update(line='Mod2/port0/line2'),
            'an id used twice': lambda c: c['inputs'][0].update(id='bypass'),
            'a line that is not one': lambda c: c['outputs'][0].update(line='Dev1/line0'),
            'an analog channel as a line': lambda c: c['outputs'][0].update(line='Mod3/ai0'),
            'feedback from no input': lambda c: c['outputs'][0].update(feedback={'on': 'nothing'}),
            'an interlock on no action': lambda c: c['requires'][0].update(action='venting_up'),
            'an interlock on no reading': lambda c: c['requires'][0]['when'][0].update(reading='nothing'),
            'a condition with two tests': lambda c: c['requires'][0]['when'][0].update(below=3),
            'a power cycle too long': lambda c: c['outputs'][2].update(cycle_s=600),
            'an unknown part': lambda c: c.update(relays=[]),
            'an RTD type NI does not have': lambda c: c['rtds'][0].update(rtd_type='PT_1000'),
            'one line under two spellings': lambda c: c['outputs'][1].update(line='Mod02/port0/line02'),
            'a range upside down': lambda c: c['rtds'][0].update(min_c=200, max_c=100),
            'feedback as a list': lambda c: c['outputs'][0].update(feedback={'on': ['bypass_open']}),
            'danger as words in a dict': lambda c: c['outputs'][0].update(danger=[{'on': 1}]),
            'an interlock on a hidden input': lambda c: c['requires'][0]['when'][0].update(reading='bypass_open'),
            'below on a state': lambda c: c['requires'][0]['when'].__setitem__(0, {'reading': 'bypass', 'below': 3}),
            'a run condition that is not one': lambda c: c['requires'][0]['when'].__setitem__(0, {'run': 'going'}),
            'an interlock on an output without feedback': lambda c: c['requires'][0]['when'][0].update(reading='tetramm'),
            'a slot in other digits': lambda c: c['outputs'][1].update(line='Mod\uff12/port0/line1'),
            'a log scale beyond floats': lambda c: c['currents'][0].update(scale=[0.004, 0, 0.02, 400]),
        }
        for name, spoil in cases.items():
            config = copy.deepcopy(VALVES)
            spoil(config)
            with self.subTest(name), self.assertRaises(ValueError):
                ni_cdaq.NiCDaq.check_config(config)

    def test_a_cdaq_needs_a_setup_and_a_chassis(self):
        m = service.Manager(path=os.devnull + '.x', write_metrics=lambda p: None)
        m._save = lambda: None
        with self.assertRaises(service.SlowControlError) as e:
            m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:1'}, probe=False)
        self.assertIn('needs a setup', str(e.exception))
        with self.assertRaises(service.SlowControlError):
            m.add({'driver': 'ni_cdaq', 'port': '/dev/ttyUSB0', 'config': VALVES}, probe=False)
        with self.assertRaises(service.SlowControlError):
            m.add({'driver': 'edwards_nxds', 'port': 'daqmx:192.168.100.44'}, probe=False)


class TheChassis(unittest.TestCase):
    def setUp(self):
        fresh()
        self.clock = Clock()
        self.m = service.Manager(path=os.devnull + '.x', clock=self.clock, write_metrics=lambda p: None)
        self.m._save = lambda: None
        self.d = self.m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:1', 'label': 'cDAQ', 'config': VALVES},
                            probe=False)
        self.chassis = daqmx.simulated('sim:ni_cdaq:1')

    def values(self):
        self.m.poll(self.d['id'])
        return {k: v.get('value') if v.get('value') is not None else v.get('text')
                for k, v in self.m.runtime[self.d['id']].values.items()}

    def act(self, action, confirm=None):
        return self.m.act(self.d['id'], action, {}, confirm=confirm)

    def test_reading_never_writes(self):
        v = self.values()
        self.assertEqual(v['bypass'], 'Closed')
        self.assertEqual(v['tetramm'], 'Off')          # the relay, read back
        self.assertAlmostEqual(v['t1'], -200, delta=2)
        self.assertGreater(v['p'], 0)
        self.assertEqual(self.chassis.writes, [])

    def test_a_relay_is_read_back_as_it_is_inverted_or_not(self):
        self.chassis.lines['Mod2/port0/line3'] = True
        self.assertEqual(self.values()['tetramm'], 'On')
        config = copy.deepcopy(VALVES)
        config['outputs'][2]['invert'] = True        # the relay cuts the power when on
        self.m.update(self.d['id'], {'config': config})
        v = self.m.runtime[self.d['id']].values
        self.values()
        self.assertEqual((v['tetramm']['value'], v['tetramm']['status']), ('Off', 'ok'))
        self.assertEqual(self.chassis.writes, [])

    def test_close_is_shown_as_closed(self):
        config = copy.deepcopy(VALVES)
        config['outputs'][2].update(on='Open', off='Close')
        self.m.update(self.d['id'], {'config': config})
        self.assertEqual(self.values()['tetramm'], 'Closed')

    def test_the_switches_supply_is_held_high_read_only_too(self):
        config = dict(copy.deepcopy(VALVES), read_only=True,
                      supply=['Mod1/port0/line18', 'Mod01/port0/line19'])
        self.m.update(self.d['id'], {'config': config})
        self.values()
        self.values()
        self.assertEqual(self.chassis.supplied, ['Mod1/port0/line18', 'Mod1/port0/line19'])
        self.assertEqual(self.chassis.writes, [])
        for spoil in (['Mod1/port0/line2'], ['Mod3/ai0'], 'Mod1/port0/line18'):
            with self.subTest(spoil), self.assertRaises(ValueError):
                ni_cdaq.NiCDaq.check_config(dict(copy.deepcopy(VALVES), supply=spoil))

    def test_a_command_writes_its_one_line(self):
        self.values()
        self.assertTrue(self.act('bypass_on')['ok'])
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line2', True)])
        self.assertEqual(self.values()['bypass'], 'Open')

    def test_the_interlock_refuses_and_sends_nothing(self):
        self.values()
        self.act('bypass_on')
        self.values()
        with self.assertRaises(service.SlowControlError) as e:
            self.act('venting_on', confirm='Venting valve')
        self.assertEqual(e.exception.code, 'interlock')
        self.assertIn('Close the bypass first.', str(e.exception))
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line2', True)])
        self.act('bypass_off')
        self.values()
        self.assertTrue(self.act('venting_on', confirm='Venting valve')['ok'])

    def test_an_interlock_on_a_reading_not_known_refuses(self):
        # Never read: nothing is known, nothing is sent.
        with self.assertRaises(service.SlowControlError):
            self.act('bypass_on')
        self.assertEqual(self.chassis.writes, [])

    def test_an_interlock_on_another_device(self):
        config = copy.deepcopy(VALVES)
        config['requires'] = [{'action': 'venting_on', 'when': [{'device': 'Gauge', 'reading': 'p1', 'above': 900}]}]
        with self.assertRaises(service.SlowControlError):      # saved now: a device not here is refused
            self.m.update(self.d['id'], {'config': config})
        # One stored so (an older version): refused when used.
        d = self.m.get(self.d['id'])
        self.m.devices = [dict(d, config=dict(d['config'], requires=[dict(config['requires'][0], message='')]))]
        self.values()
        with self.assertRaises(service.SlowControlError) as e:
            self.act('venting_on', confirm='Venting valve')
        self.assertIn('Gauge is not a slow-control device here', str(e.exception))
        self.assertEqual(self.chassis.writes, [])

    def test_an_interlock_on_a_gauge_that_stops_answering(self):
        # A pump or gauge failing: the interlock that needs its reading refuses.
        gauge = self.m.add({'driver': 'pfeiffer_tpg256', 'port': 'sim:pfeiffer_tpg256:1', 'label': 'Gauge'},
                           probe=False)
        config = copy.deepcopy(VALVES)
        config['requires'] = [{'action': 'venting_on', 'when': [{'device': 'Gauge', 'reading': 'p1', 'above': 1}]}]
        self.m.update(self.d['id'], {'config': config})
        self.values()
        self.m.poll(gauge['id'])
        self.assertTrue(self.act('venting_on', confirm='Venting valve')['ok'])   # 1000 mbar: allowed
        self.act('venting_off')
        self.values()
        # Silent for longer than three reads: refused, and nothing written.
        writes = list(self.chassis.writes)
        self.clock.t += 60
        self.m.poll(self.d['id'])
        with self.assertRaises(service.SlowControlError) as e:
            self.act('venting_on', confirm='Venting valve')
        self.assertIn('not known now', str(e.exception))
        # Switched off: refused too.
        self.m.update(gauge['id'], {'enabled': False})
        with self.assertRaises(service.SlowControlError):
            self.act('venting_on', confirm='Venting valve')
        self.assertEqual(self.chassis.writes, writes)

    def test_the_power_cycle(self):
        self.values()
        self.assertTrue(self.act('tetramm_cycle')['ok'])
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line3', False), ('Mod2/port0/line3', True)])
        self.assertEqual(self.values()['tetramm'], 'On')

    def test_a_valve_that_does_not_arrive_is_an_error(self):
        self.values()
        self.act('bypass_on')
        # The valve sticks: the end switches still say closed.
        self.chassis.follow = lambda mapping: None
        self.chassis.follows.clear()
        self.chassis.lines['Mod1/port0/line4'], self.chassis.lines['Mod1/port0/line5'] = False, True
        v = self.m.runtime[self.d['id']].values
        self.values()
        self.assertEqual(v['bypass']['status'], 'error')
        self.assertIn('asked open', v['bypass']['text'])
        self.chassis.lines['Mod1/port0/line4'] = True
        self.values()
        self.assertEqual(v['bypass']['text'], 'Both switches on')

    def test_a_valve_is_moving_until_its_switches_say_otherwise(self):
        # A real valve: the closed switch is still made right after the command.
        config = copy.deepcopy(VALVES)
        config['outputs'][0]['travel_s'] = 10
        self.m.update(self.d['id'], {'config': config})
        self.chassis.follow = lambda mapping: None
        self.chassis.lines.update({'Mod1/port0/line4': False, 'Mod1/port0/line5': True})
        self.values()
        self.act('bypass_on')
        v = self.m.runtime[self.d['id']].values['bypass']
        self.assertEqual((v['status'], v.get('text')), ('moving', 'Moving'))
        with self.assertRaises(service.SlowControlError) as e:
            self.act('venting_on', confirm='Venting valve')
        self.assertEqual(e.exception.code, 'interlock')
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line2', True)])

    def test_is_not_refuses_what_is_not_known(self):
        config = copy.deepcopy(VALVES)
        config['outputs'][1]['travel_s'] = 10
        config['requires'] = [{'action': 'bypass_on', 'when': [{'reading': 'venting', 'is_not': 'Open'}]}]
        self.m.update(self.d['id'], {'config': config})
        self.chassis.follow = lambda mapping: None
        self.chassis.lines.update({'Mod1/port0/line2': False, 'Mod1/port0/line3': True})
        self.values()
        self.act('venting_on', confirm='Venting valve')            # now Moving: neither Open nor known
        with self.assertRaises(service.SlowControlError):
            self.act('bypass_on')

    def test_an_output_without_feedback_is_shown_as_set_not_measured(self):
        self.chassis.readback = False               # a module that cannot tell
        self.values()
        self.act('tetramm_off')
        v = self.m.runtime[self.d['id']].values['tetramm']
        self.assertEqual((v['value'], v['status'], v['text']), ('Off', 'set', 'Off (set here)'))
        # Opened afresh (an error, a switch-off): no longer taken as there.
        self.chassis.fail = 'gone'
        self.m.poll(self.d['id'])
        self.chassis.fail = None
        daqmx.forget(self.chassis.name)
        self.values()
        self.assertEqual(self.m.runtime[self.d['id']].values['tetramm']['status'], 'unknown')

    def test_a_power_cycle_obeys_the_off_rules_and_their_danger(self):
        config = copy.deepcopy(VALVES)
        # Inverted, as the real TetrAMM: its "off" energises the relay (a rule on a release is dropped).
        config['outputs'][2].update(danger=['off'], invert=True)
        config['requires'] = [{'action': 'tetramm_off', 'when': [{'reading': 'bypass', 'is': 'Open'}]}]
        self.m.update(self.d['id'], {'config': config})
        self.values()
        spec = self.m._specs(self.m.get(self.d['id'])).action('tetramm_cycle')
        self.assertTrue(spec.danger)
        with self.assertRaises(service.SlowControlError) as e:
            self.act('tetramm_cycle', confirm='TetrAMM power')
        self.assertEqual(e.exception.code, 'interlock')
        self.assertEqual(self.chassis.writes, [])

    def test_a_new_setup_forgets_what_the_old_one_read(self):
        self.values()
        config = copy.deepcopy(VALVES)
        config['outputs'][0]['line'] = 'Mod2/port0/line5'
        self.m.update(self.d['id'], {'config': config})
        self.assertEqual(self.m.runtime[self.d['id']].values, {})
        with self.assertRaises(service.SlowControlError):
            self.act('bypass_on')                  # nothing read on the new setup yet
        self.assertEqual(self.chassis.writes, [])

    def test_readings_are_kept_while_the_port_is_held(self):
        # A command takes the port: a read stored after it lets go could
        # overwrite what the command's own read found.
        held = []
        keep = self.m._keep

        def spy(device, *rest):
            held.append(transport.port_lock(device['port'])._is_owned())
            return keep(device, *rest)
        with mock.patch.object(self.m, '_keep', spy):
            self.values()
        self.assertEqual(held, [True])

    def test_a_device_switched_off_takes_no_command(self):
        self.values()
        self.m.update(self.d['id'], {'enabled': False})
        with self.assertRaises(service.SlowControlError):
            self.act('bypass_on')
        self.assertEqual(self.chassis.writes, [])

    def test_one_switch_does_not_tell_the_other_side(self):
        config = copy.deepcopy(VALVES)
        config['outputs'][0]['feedback'] = {'on': 'bypass_open'}
        # A rule on "Closed" cannot be told any more (only the open switch): refused.
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.d['id'], {'config': config})
        config['requires'] = [r for r in config['requires']
                              if not any(c.get('reading') == 'bypass' and 'Closed' in (c.get('is'), c.get('is_not'))
                                         for c in r['when'])]
        self.m.update(self.d['id'], {'config': config})
        self.chassis.follow = lambda mapping: None
        self.chassis.lines['Mod1/port0/line4'] = False
        v = self.values()
        self.assertEqual(v['bypass'], 'Not open')
        self.assertEqual(self.m.runtime[self.d['id']].values['bypass']['status'], 'unknown')

    def test_a_valve_driven_away_from_its_side_is_both(self):
        from app.readers.slow_control import interlocks
        self.values()
        d = self.m.get(self.d['id'])
        rt = self.m.runtime[self.d['id']]
        rt.values['venting'] = {'value': 'Closed', 'status': 'error', 'text': 'Closed (asked open)', 'asked': 'Open',
                                'at': self.m.clock()}
        self.assertTrue(interlocks.holds(self.m, d, {'reading': 'venting', 'is_not': 'Closed'}))
        self.assertTrue(interlocks.holds(self.m, d, {'reading': 'venting', 'is': 'Open'}))
        rt.values['venting'] = {'value': None, 'status': 'moving', 'text': 'Moving', 'at': self.m.clock()}
        self.assertIsNone(interlocks.holds(self.m, d, {'reading': 'venting', 'is': 'Open'}))
        self.assertTrue(interlocks.holds(self.m, d, {'reading': 'venting', 'is_not': 'Closed'}))

    def test_a_dangerous_command_names_its_valve(self):
        self.values()
        with self.assertRaises(service.SlowControlError) as e:
            self.act('venting_on', confirm='cDAQ')
        self.assertEqual(e.exception.code, 'confirm')
        self.assertIn('Venting valve', str(e.exception))

    def test_read_only_sends_nothing(self):
        config = dict(copy.deepcopy(VALVES), read_only=True)
        self.m.update(self.d['id'], {'config': config})
        self.values()
        with self.assertRaises(service.SlowControlError):
            self.act('bypass_on')
        self.assertEqual(self.chassis.writes, [])

    def test_the_tetramm_waits_for_the_run_to_end(self):
        config = copy.deepcopy(VALVES)
        config['requires'] = [{'action': 'tetramm_cycle', 'when': [{'run': 'stopped'}], 'message': 'It gives the charge.'}]
        self.m.update(self.d['id'], {'config': config})
        self.values()
        from app.runs import state
        with mock.patch.object(state, 'is_running', return_value=True), \
                self.assertRaises(service.SlowControlError) as e:
            self.act('tetramm_cycle')
        self.assertIn('Not during a run', str(e.exception))
        with mock.patch.object(state, 'is_running', side_effect=RuntimeError('no board manager')), \
                self.assertRaises(service.SlowControlError) as e:
            self.act('tetramm_cycle')
        self.assertIn('not known', str(e.exception))
        self.assertEqual(self.chassis.writes, [])
        with mock.patch.object(state, 'is_running', return_value=False), \
                mock.patch.object(state, 'run_lock', return_value=mock.Mock(locked=lambda: False)):
            self.assertTrue(self.act('tetramm_cycle')['ok'])

    def test_a_chassis_held_elsewhere_is_left_alone_until_connect(self):
        self.values()
        self.chassis.held_elsewhere = True               # LabVIEW took it
        self.m.poll(self.d['id'])
        self.assertEqual(self.m.state_of(self.m.get(self.d['id'])), 'busy')
        self.assertIn('another computer', self.m.runtime[self.d['id']].error)
        with self.assertRaises(service.SlowControlError):
            self.act('bypass_on')
        # No retries: the reading loop leaves it alone.
        transport.forget_all()
        opens = self.chassis.opens
        self.m.running = True
        self.m._start_device(self.m.get(self.d['id']))
        time.sleep(0.3)
        self.m.stop()
        self.assertEqual(self.chassis.opens, opens)
        # Connect: one try, still held.
        self.m.running = False
        self.assertEqual(self.m.connect(self.d['id'])['state'], 'busy')
        self.assertEqual(self.chassis.opens, opens + 1)
        # Freed there: Connect takes it.
        self.chassis.held_elsewhere = False
        self.assertEqual(self.m.connect(self.d['id'])['state'], 'ok')
        self.assertEqual(self.chassis.writes, [])

    def test_take_over_frees_a_chassis_held_elsewhere_once_and_writes_nothing(self):
        self.values()
        self.chassis.held_elsewhere = True
        self.m.poll(self.d['id'])
        self.assertEqual(self.m.state_of(self.m.get(self.d['id'])), 'busy')
        self.assertEqual(self.m.connect(self.d['id'], take_over=True)['state'], 'ok')
        self.assertEqual(self.chassis.writes, [])
        # Only that once: taken back there, it is busy again until asked.
        self.chassis.held_elsewhere = True
        transport.forget_all()
        self.m.poll(self.d['id'])
        self.assertEqual(self.m.connect(self.d['id'])['state'], 'busy')

    def test_release_gives_the_chassis_back_until_connect_or_take_over(self):
        self.values()
        self.assertTrue(self.chassis.reserved)
        self.m.running = True
        self.m._start_device(self.m.get(self.d['id']))
        time.sleep(0.2)
        self.assertEqual(self.m.release(self.d['id'])['state'], 'released')
        self.assertFalse(self.chassis.reserved)
        self.assertEqual(transport.references(self.d['port']), 0)
        self.assertIn('Released', self.m.runtime[self.d['id']].error)
        # Not read, nor reserved again, by itself.
        opens = self.chassis.opens
        time.sleep(0.3)
        self.assertEqual(self.chassis.opens, opens)
        with self.assertRaises(service.SlowControlError):
            self.act('bypass_on')
        self.m.stop()
        # Taken there (LabVIEW): Connect leaves it; Take over takes it back.
        self.chassis.held_elsewhere = True
        self.m.running = False
        self.assertEqual(self.m.connect(self.d['id'])['state'], 'busy')
        self.assertEqual(self.m.connect(self.d['id'], take_over=True)['state'], 'ok')
        self.assertTrue(self.chassis.reserved)
        self.assertEqual(self.chassis.writes, [])

    def test_only_a_chassis_is_released(self):
        self.m.update(self.d['id'], {'enabled': False})
        with self.assertRaises(service.SlowControlError):
            self.m.release('nope')
        gauge = self.m.add({'label': 'Gauge', 'driver': 'pfeiffer_tpg256', 'port': 'sim:pfeiffer_tpg256:1'}, probe=False)
        with self.assertRaises(service.SlowControlError) as e:
            self.m.release(gauge['id'])
        self.assertIn('not a chassis', str(e.exception))

    def test_a_chassis_that_stops_answering(self):
        self.values()
        self.chassis.fail = 'device not found'
        self.m.poll(self.d['id'])
        self.assertEqual(self.m.state_of(self.d), 'error')
        with self.assertRaises(service.SlowControlError):
            self.act('bypass_on')

    def test_a_current_out_of_its_range(self):
        c = ni_cdaq.NiCDaq.check_config(VALVES)['currents'][0]
        self.assertEqual(ni_cdaq._current_value(c, 0.001)['text'], 'Wire broken')
        self.assertEqual(ni_cdaq._current_value(c, 0.030)['status'], 'error')
        self.assertAlmostEqual(ni_cdaq._current_value(c, 0.012)['value'], 1.0)
        self.assertAlmostEqual(ni_cdaq._current_value(c, 0.020)['value'], 1000.0)
        # Out of the scale: its end, under or over by value, whichever way the scale runs.
        over = ni_cdaq._current_value(c, 0.0205)
        self.assertEqual((over['value'], over['status']), (1000.0, 'overrange'))
        falling = dict(c, scale=[0.004, 10.0, 0.020, 0.0], log=False)
        below = ni_cdaq._current_value(falling, 0.0038)
        self.assertEqual((below['value'], below['status']), (10.0, 'overrange'))
        self.assertEqual(ni_cdaq._current_value(falling, 0.0205)['status'], 'underrange')
        # NAMUR NE43: 21 mA and more is the transmitter's fault, never the end of the scale.
        self.assertEqual(ni_cdaq._current_value(c, 0.0215)['text'], 'Signal fault')
        self.assertEqual(ni_cdaq._current_value(falling, 0.0215)['text'], 'Signal fault')
        self.assertEqual(ni_cdaq._current_value(c, float('nan'))['status'], 'error')


class FakeNi:
    """Just enough of nidaqmx to record what reaches the chassis."""

    def __init__(self, reserved_elsewhere=False, ours=False):
        self.calls = []
        self.reserved_elsewhere = reserved_elsewhere
        # Reserved for this computer: kept by the chassis when a program ends.
        self.ours = ours
        fake = self

        class NotOurs(Exception):
            error_code = -201388

        def run(call):
            if not fake.ours:
                raise NotOurs('Network device is not reserved for this host.')
            fake.calls.append(call)

        class LineGrouping:
            CHAN_PER_LINE = 'per line'

        class Res:
            TWO_WIRE, THREE_WIRE, FOUR_WIRE = 2, 3, 4

        constants = types.SimpleNamespace(
            LineGrouping=LineGrouping, ResistanceConfiguration=Res,
            TemperatureUnits=types.SimpleNamespace(DEG_C='C'),
            RTDType=types.SimpleNamespace(PT_3851='3851', PT_3750='3750'),
            ExcitationSource=types.SimpleNamespace(INTERNAL='internal'))

        class Module:
            def __init__(self, slot):
                self.compact_daq_slot_num = slot
                self.name = f'cDAQ9185-1F00Mod{slot}'

        class Device:
            def __init__(self, name='cDAQ9185-1F00'):
                self.name = name
                self.tcpip_ethernet_ip = '192.168.100.44'
                self.product_type = 'cDAQ-9185'
                self.dev_serial_num = 0x1F00
                self.chassis_module_devices = [Module(s) for s in (1, 2, 3, 4)]

            def reserve_network_device(self, override_reservation=None):
                fake.calls.append(('reserve', override_reservation))
                if fake.reserved_elsewhere and not override_reservation:
                    raise RuntimeError('The device is reserved by another host. Device: cDAQ9185-1F00')
                fake.ours, fake.reserved_elsewhere = True, False

            def unreserve_network_device(self):
                fake.ours = False
                fake.calls.append(('unreserve',))

            @staticmethod
            def add_network_device(ip, device_name='', attempt_reservation=False, timeout=10.0):
                fake.calls.append(('add', ip, attempt_reservation))
                return Device()

        class Chans:
            def __init__(self, kind):
                self.kind = kind

            def add_do_chan(self, lines, line_grouping=None):
                fake.calls.append(('do', lines, line_grouping))

            def add_di_chan(self, lines, line_grouping=None):
                fake.calls.append(('di', lines, line_grouping))

            def add_ai_current_chan(self, ch, **kw):
                fake.calls.append(('ai', ch, kw['min_val'], kw['max_val']))

            def add_ai_rtd_chan(self, ch, **kw):
                fake.calls.append(('rtd', ch, kw['resistance_config'], kw['current_excit_source']))

        class Task:
            def __init__(self):
                self.do_channels, self.di_channels, self.ai_channels = Chans('do'), Chans('di'), Chans('ai')

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

            def read(self):
                run(('read',))
                return [False, True]

            def write(self, data, auto_start=None):
                run(('write', data))

            def close(self):
                fake.calls.append(('close',))

        system_mod = types.SimpleNamespace(
            System=types.SimpleNamespace(local=lambda: types.SimpleNamespace(devices=[])), Device=Device)
        self.module = types.SimpleNamespace(Task=Task, system=system_mod, constants=constants)
        self.modules = {'nidaqmx': self.module, 'nidaqmx.system': system_mod, 'nidaqmx.constants': constants}

    def patch(self):
        return mock.patch.dict(sys.modules, self.modules)


class TheRealLink(unittest.TestCase):
    def setUp(self):
        fresh()
    def test_it_reserves_without_override_and_writes_one_line(self):
        ni = FakeNi()
        with ni.patch():
            link = daqmx.open_link('daqmx:192.168.100.44')
            self.assertEqual(ni.calls, [('add', '192.168.100.44', False)])
            self.assertEqual(link.read_lines(['Mod1/port0/line4', 'Mod1/port0/line5']), [False, True])
            self.assertEqual([c for c in ni.calls if c[0] == 'reserve'], [('reserve', False)])
            ni.calls.clear()
            link._drop(('di', 'cDAQ9185-1F00Mod1/port0/line4,cDAQ9185-1F00Mod1/port0/line5'))
            link.read_lines(['Mod1/port0/line4', 'Mod1/port0/line5'])
            link.read_lines(['Mod1/port0/line4', 'Mod1/port0/line5'])
            self.assertFalse([c for c in ni.calls if c[0] in ('write', 'do')], 'a read wrote')
            # The input task is made once and kept.
            self.assertEqual(len([c for c in ni.calls if c[0] == 'di']), 1)
            self.assertIn(('di', 'cDAQ9185-1F00Mod1/port0/line4,cDAQ9185-1F00Mod1/port0/line5', 'per line'),
                          ni.calls)
            ni.calls.clear()
            link.write_line('Mod2/port0/line3', False)
            self.assertEqual(ni.calls, [('do', 'cDAQ9185-1F00Mod2/port0/line3', 'per line'), ('write', False),
                                        ('close',)])
            link.read_rtds([{'channel': 'Mod4/ai0', 'min_c': -220, 'max_c': 100, 'rtd_type': 'PT_3851',
                             'wires': 4, 'excitation_a': 0.001, 'r0': 100}])
            self.assertIn(('rtd', 'cDAQ9185-1F00Mod4/ai0', 4, 'internal'), ni.calls)
            with self.assertRaises(daqmx.DeviceError):
                link.write_line('Mod7/port0/line0', True)
            # Reserved once: a reconnect does not reserve again, but forgets
            # what was written (the chassis may have changed meanwhile).
            daqmx.remember(link.name, 'Mod2/port0/line3', False)
            ni.calls.clear()
            daqmx.open_link('daqmx:192.168.100.44').read_lines(['Mod1/port0/line4'])
            self.assertFalse([c for c in ni.calls if c[0] == 'reserve'])
            self.assertIsNone(daqmx.recalled(link.name, 'Mod2/port0/line3'))
            # Lost while in use (rebooted): said, a command is not sent again by
            # itself, and it is reserved when opened again.
            daqmx.remember(link.name, 'Mod2/port0/line3', False)
            ni.ours = False
            for use in (lambda: link.write_line('Mod2/port0/line3', True), lambda: link.read_lines(['Mod1/port0/line4'])):
                link._tasks.setdefault(('supply', 'x'), mock.Mock())
                with self.assertRaises(daqmx.DeviceError):
                    use()
            self.assertFalse([c for c in ni.calls if c[0] in ('reserve', 'write')])
            self.assertIsNone(daqmx.recalled(link.name, 'Mod2/port0/line3'))
            daqmx.open_link('daqmx:192.168.100.44').read_lines(['Mod1/port0/line4'])
            self.assertEqual([c for c in ni.calls if c[0] == 'reserve'], [('reserve', False)])

    def test_a_restart_keeps_the_reservation_and_so_the_relays(self):
        # Reserving a chassis may reset it, relays off: one this computer holds
        # already is used as it is, whichever read or command comes first.
        uses = {
            'supply': lambda link: link.supply(['Mod1/port0/line16', 'Mod1/port0/line17']),
            'lines': lambda link: link.read_lines(['Mod1/port0/line4', 'Mod1/port0/line5']),
            'outputs': lambda link: link.read_outputs(['Mod2/port0/line3', 'Mod2/port0/line6']),
            'currents': lambda link: link.read_currents([{'channel': 'Mod3/ai0'}, {'channel': 'Mod3/ai1'}]),
        }
        for held in (True, False):
            for name, use in uses.items():
                fresh()                                     # a new server process
                ni = FakeNi(ours=held)
                with self.subTest(first=name, held=held), ni.patch():
                    use(daqmx.open_link('daqmx:192.168.100.44'))
                    self.assertEqual([c for c in ni.calls if c[0] == 'reserve'], [] if held else [('reserve', False)])

    def test_take_over_overrides_once(self):
        ni = FakeNi(reserved_elsewhere=True)
        with ni.patch():
            daqmx.allow_take_over('daqmx:192.168.100.44')
            daqmx.open_link('daqmx:192.168.100.44').read_lines(['Mod1/port0/line4'])
            self.assertEqual([c for c in ni.calls if c[0] == 'reserve'], [('reserve', True)])
            ni.ours, ni.reserved_elsewhere = False, True    # taken back
            with self.assertRaises(daqmx.DeviceBusy):
                daqmx.open_link('daqmx:192.168.100.44').read_lines(['Mod1/port0/line4'])
            self.assertEqual([c for c in ni.calls if c[0] == 'reserve'], [('reserve', True), ('reserve', False)])

    def test_release_unreserves_and_writes_nothing(self):
        ni = FakeNi()
        with ni.patch():
            daqmx.open_link('daqmx:192.168.100.44').close()
            ni.calls.clear()
            daqmx.release('daqmx:192.168.100.44')
            self.assertEqual([c for c in ni.calls if c[0] != 'add'], [('unreserve',)])
            # Opened again: reserved again, without override.
            daqmx.open_link('daqmx:192.168.100.44').read_lines(['Mod1/port0/line4'])
            self.assertEqual([c for c in ni.calls if c[0] == 'reserve'], [('reserve', False)])

    def test_supply_is_written_once_and_outputs_read_back_without_writing(self):
        ni = FakeNi()
        with ni.patch():
            link = daqmx.open_link('daqmx:192.168.100.44')
            ni.calls.clear()
            self.assertTrue(link.supply(['Mod1/port0/line16', 'Mod1/port0/line17']))
            self.assertFalse(link.supply(['Mod1/port0/line16', 'Mod1/port0/line17']))
            self.assertEqual([c for c in ni.calls if c[0] == 'write'], [('write', [True, True])])
            ni.calls.clear()
            self.assertEqual(link.read_outputs(['Mod2/port0/line3', 'Mod2/port0/line6']), [False, True])
            self.assertFalse([c for c in ni.calls if c[0] == 'write'])
            self.assertIn(('do', 'cDAQ9185-1F00Mod2/port0/line3,cDAQ9185-1F00Mod2/port0/line6', 'per line'), ni.calls)

    def test_a_chassis_reserved_elsewhere_is_left_alone(self):
        ni = FakeNi(reserved_elsewhere=True)
        with ni.patch(), self.assertRaises(daqmx.DeviceError) as e:
            daqmx.open_link('daqmx:192.168.100.44').supply(['Mod1/port0/line16'])
        self.assertIn('reserved by another computer', str(e.exception))
        self.assertEqual([c for c in ni.calls if c[0] == 'reserve'], [('reserve', False)])
        self.assertFalse([c for c in ni.calls if c[0] == 'write'])

    def test_ni_saying_reserved_elsewhere_is_busy(self):
        ni = FakeNi(reserved_elsewhere=True)
        with ni.patch(), self.assertRaises(daqmx.DeviceBusy):
            daqmx.open_link('daqmx:192.168.100.44').read_lines(['Mod1/port0/line4'])

        class Coded(Exception):
            error_code = daqmx.RESERVED_ELSEWHERE
        self.assertTrue(daqmx.held_elsewhere(Coded('anything')))
        self.assertFalse(daqmx.held_elsewhere(RuntimeError('timeout')))

    def test_without_nidaqmx_it_says_so(self):
        with mock.patch.dict(sys.modules, {'nidaqmx': None}), self.assertRaises(daqmx.DeviceError) as e:
            daqmx.open_link('daqmx:192.168.100.44')
        self.assertIn('NI-DAQmx is not installed', str(e.exception))


class SetupFiles(unittest.TestCase):
    def setUp(self):
        fresh()
        self.m = service.Manager(path=os.devnull + '.x', write_metrics=lambda p: None)
        self.m._save = lambda: None
        with open(SETUP_12C12C) as f:
            self.setup = json.load(f)

    def test_the_12c12c_setup_loads_switched_off_and_runs_simulated(self):
        self.assertTrue(self.setup['devices'][0]['config']['read_only'])
        result = setups.load(self.m, self.setup, simulated=True)
        self.assertEqual(result['added'], ['cDAQ', 'Maxi Gauge', 'Scroll pump', 'Cryopump'])
        self.assertTrue(all(not d['enabled'] for d in self.m.devices))
        for d in list(self.m.devices):
            self.m.update(d['id'], {'enabled': True})
            self.m.poll(d['id'])
            self.assertEqual(self.m.state_of(self.m.get(d['id'])), 'ok', (d['label'], self.m.runtime[d['id']].error))
        cdaq = self.m.devices[0]
        self.assertEqual(self.m._specs(cdaq).actions(), [])      # read only until told otherwise
        self.m.update(cdaq['id'], {'config': dict(self.m.get(cdaq['id'])['config'], read_only=False)})
        self.m.poll(cdaq['id'])
        cdaq = self.m.get(cdaq['id'])
        actions = {a.id: a for a in self.m._specs(cdaq).actions()}
        self.assertTrue(actions['tetramm_power_cycle'].danger)
        self.assertEqual(actions['tetramm_power_cycle'].reading, 'tetramm_power')
        self.assertTrue(actions['venting_valve_on'].danger)
        # Venting needs the bypass and the cryo valve closed.
        self.m.act(cdaq['id'], 'bypass_valve_on', {}, confirm='Bypass valve')
        with self.assertRaises(service.SlowControlError):
            self.m.act(cdaq['id'], 'venting_valve_on', {}, confirm='Venting valve')

    def _twelve(self, vacuum=True):
        """The whole 12C12C setup on simulated devices, commands allowed, the
        beamline and the cryopump as asked (a frozen simulated world)."""
        self.setup['devices'][0]['config']['read_only'] = False
        for o in self.setup['devices'][0]['config']['outputs']:
            o['travel_s'] = 0
        w = simulators.reset_world(clock=lambda: 0.0)
        self.addCleanup(simulators.reset_world)
        setups.load(self.m, self.setup, simulated=True)
        for d in self.m.devices:
            self.m.update(d['id'], {'enabled': True})
        self.vacuum(vacuum)
        return self.m.devices[0], daqmx.simulated('sim:ni_cdaq:1'), w

    def vacuum(self, good):
        w = simulators.world()
        w.chamber, w.cryo['t2'] = (1e-6, 10.0) if good else (1000.0, 295.0)
        w.cryo['on'] = good                             # a cold cryopump is on: "ready"
        for d in self.m.devices:
            self.m.poll(d['id'])

    def act12(self, cdaq, action, word):
        try:
            return self.m.act(cdaq['id'], action, {}, confirm=word)['ok']
        except service.SlowControlError as e:
            # Refused by an interlock, or by a trip whose conditions hold now.
            self.assertIn(e.code, ('interlock', 'tripped'), str(e))
            return False

    def test_the_12c12c_interlocks_are_labviews(self):
        # Main.vi, event cases "Operate Cryo Valve" and "Operate Venting Valve":
        # the cryo valve opens only with "Bypass Valve CLOSED"; the venting valve
        # moves only with it and "IBF OK" ("Matthias said NO" otherwise).
        cdaq, chassis, _ = self._twelve()
        act = lambda action, word: self.act12(cdaq, action, word)
        chassis.lines['Mod1/port0/line15'] = False                 # IBF not OK
        self.assertTrue(act('bypass_valve_on', 'Bypass valve'))
        self.assertFalse(act('cryo_valve_on', 'Cryo valve'))       # bypass open
        self.assertTrue(act('cryo_valve_off', 'Cryo valve'))       # closing is always allowed
        self.assertFalse(act('venting_valve_on', 'Venting valve'))
        self.assertTrue(act('bypass_valve_off', 'Bypass valve'))
        self.assertFalse(act('venting_valve_on', 'Venting valve'))  # IBF not OK
        chassis.lines['Mod1/port0/line15'] = True
        self.m.poll(cdaq['id'])
        self.assertTrue(act('cryo_valve_on', 'Cryo valve'))
        self.assertFalse(act('venting_valve_on', 'Venting valve'))  # added: cryo valve open
        self.assertTrue(act('cryo_valve_off', 'Cryo valve'))
        self.assertTrue(act('venting_valve_on', 'Venting valve'))
        self.assertTrue(act('venting_valve_off', 'Venting valve'))
        lines = [w[0] for w in chassis.writes]
        self.assertEqual(lines, ['Mod2/port0/line2', 'Mod2/port0/line0', 'Mod2/port0/line2', 'Mod2/port0/line0',
                                 'Mod2/port0/line0', 'Mod2/port0/line1', 'Mod2/port0/line1'])

    def test_the_cryo_valve_opens_only_on_vacuum_and_a_cold_cryopump(self):
        cdaq, chassis, w = self._twelve(vacuum=False)
        self.assertFalse(self.act12(cdaq, 'cryo_valve_on', 'Cryo valve'))     # beamline at atmosphere
        w.chamber = 1e-6
        self.m.poll(self.m.devices[1]['id'])
        self.assertFalse(self.act12(cdaq, 'cryo_valve_on', 'Cryo valve'))     # cryopump warm
        self.vacuum(True)
        gauge = self.m.devices[1]
        self.m.update(gauge['id'], {'enabled': False})                         # gauge not read: refused
        self.assertFalse(self.act12(cdaq, 'cryo_valve_on', 'Cryo valve'))
        self.m.update(gauge['id'], {'enabled': True})
        self.m.poll(gauge['id'])
        self.assertTrue(self.act12(cdaq, 'cryo_valve_on', 'Cryo valve'))
        self.assertEqual([w[0] for w in chassis.writes], ['Mod2/port0/line0'])

    def test_the_interlocks_are_listed_with_what_holds_now(self):
        cdaq, chassis, _ = self._twelve(vacuum=False)
        from app.readers.slow_control import interlocks
        self.m.update(cdaq['id'], {'config': dict(self.m.get(cdaq['id'])['config'], read_only=True)})
        self.m.poll(cdaq['id'])
        got = interlocks.status(self.m, self.m.get(cdaq['id']))
        self.assertTrue(got['read_only'])                       # read only: listed all the same
        actions = {a['id']: a for a in got['actions']}
        cryo = actions['cryo_valve_on']
        self.assertFalse(cryo['allowed'])
        texts = {c['text']: c['ok'] for c in cryo['conditions']}
        self.assertEqual(texts, {'Bypass valve is Closed': True, 'Maxi Gauge: Gauge 1 below 0.01 mbar': False,
                                 'Cryopump: Second stage below 20 K': False, 'Its trip': False})
        now = [c['now'] for c in cryo['conditions'] if c['text'] != 'Its trip']
        self.assertEqual((now[0], now[1][-5:], now[2]), ('Closed', ' mbar', '295 K'))
        self.assertEqual([c['text'] for c in actions['tetramm_power_cycle']['conditions']], ['No run going'])
        self.assertTrue(actions['cryo_valve_off']['allowed'])
        self.assertEqual(actions['cryo_valve_off']['conditions'], [])
        self.assertEqual(actions['cryo_valve_on']['target'], 'Cryo valve')
        self.vacuum(True)
        cryo = {a['id']: a for a in interlocks.status(self.m, self.m.get(cdaq['id']))['actions']}['cryo_valve_on']
        self.assertTrue(cryo['allowed'], cryo)
        self.assertEqual(chassis.writes, [])
        self.assertEqual(len(got['requires']), len(self.setup['devices'][0]['config']['requires']))

    def test_a_pump_has_interlocks_too(self):
        cdaq, chassis, _ = self._twelve()
        cryo = [d for d in self.m.devices if d['label'] == 'Cryopump'][0]
        rule = [{'action': 'warm_up', 'when': [{'device': 'cDAQ', 'reading': 'cryo_valve', 'is': 'Closed'}],
                 'message': 'Close the cryo valve before warming up.'}]
        with self.assertRaises(service.SlowControlError):            # a reading it does not have
            self.m.update(cryo['id'], {'config': {'requires': [{'action': 'warm_up', 'when': [{'reading': 'nothing', 'is': 'x'}]}]}})
        with self.assertRaises(service.SlowControlError):            # nor a command
            self.m.update(cryo['id'], {'config': {'requires': [dict(rule[0], action='explode')]}})
        with self.assertRaises(service.SlowControlError):            # nor anything else
            self.m.update(cryo['id'], {'config': {'outputs': []}})
        self.m.update(cryo['id'], {'config': {'requires': rule}})
        for d in self.m.devices:
            self.m.poll(d['id'])
        self.assertTrue(self.act12(cdaq, 'cryo_valve_on', 'Cryo valve'))
        self.m.poll(cdaq['id'])
        with self.assertRaises(service.SlowControlError) as e:
            self.m.act(cryo['id'], 'warm_up', {}, confirm='Cryopump')
        self.assertEqual(e.exception.code, 'interlock')
        self.assertIn('Close the cryo valve', str(e.exception))
        from app.readers.slow_control import interlocks
        got = {a['id']: a for a in interlocks.status(self.m, self.m.get(cryo['id']))['actions']}
        self.assertEqual([c['text'] for c in got['warm_up']['conditions']], ['cDAQ: Cryo valve is Closed'])
        self.assertFalse(got['warm_up']['allowed'])
        self.assertTrue(got['cool_down']['allowed'])
        self.assertTrue(self.act12(cdaq, 'cryo_valve_off', 'Cryo valve'))
        self.m.poll(cdaq['id'])
        self.assertTrue(self.m.act(cryo['id'], 'warm_up', {}, confirm='Cryopump')['ok'])
        # Kept in a setup file and loaded back.
        exported = setups.export(self.m)
        self.assertEqual([d.get('config') for d in exported['devices'] if d['label'] == 'Cryopump'][0]['requires'][0]['action'],
                         'warm_up')

    def test_the_real_setup_names_the_real_chassis(self):
        ports = {d['label']: d['port'] for d in self.setup['devices']}
        self.assertEqual(ports['cDAQ'], 'daqmx:192.168.100.44')
        lines = {o['id']: o['line'] for o in self.setup['devices'][0]['config']['outputs']}
        self.assertEqual(lines['tetramm_power'], 'Mod2/port0/line3')

    def test_a_bad_device_loads_nothing(self):
        bad = copy.deepcopy(self.setup)
        bad['devices'][2]['driver'] = 'nothing'
        with self.assertRaises(service.SlowControlError):
            setups.load(self.m, bad, simulated=True)
        self.assertEqual(self.m.devices, [])

    def test_loading_again_updates_by_name_and_keeps_the_id(self):
        setups.load(self.m, self.setup, simulated=True)
        first = self.m.devices[0]['id']
        self.assertEqual(self.m._specs(self.m.devices[0]).actions(), [])     # read only: no buttons
        changed = copy.deepcopy(self.setup)
        changed['devices'][0]['config']['outputs'][3]['cycle_s'] = 8
        result = setups.load(self.m, changed, simulated=True)
        self.assertEqual(result, {'added': [], 'updated': ['cDAQ', 'Maxi Gauge', 'Scroll pump', 'Cryopump'],
                                  'scheme': True})
        self.assertEqual(self.m.devices[0]['id'], first)
        self.assertEqual(self.m.devices[0]['config']['outputs'][3]['cycle_s'], 8)

    def test_a_failed_update_puts_everything_back(self):
        setups.load(self.m, self.setup, simulated=True)
        before = copy.deepcopy(self.m.devices)
        changed = copy.deepcopy(self.setup)
        changed['devices'][0]['config']['outputs'][0]['travel_s'] = 30
        changed['devices'][0]['poll_s'] = 5
        changed['devices'][1]['readings'] = {'no_such_reading': {'graphite': True}}
        changed['devices'].append({'label': 'Extra', 'driver': 'edwards_next', 'port': 'sim:edwards_next:1'})
        with self.assertRaises(service.SlowControlError):
            setups.load(self.m, changed, simulated=True)
        self.assertEqual(self.m.devices, before)

    def test_a_failed_load_puts_the_stats_columns_back(self):
        setups.load(self.m, self.setup, simulated=True)
        changed = copy.deepcopy(self.setup)
        changed['devices'][0]['readings'] = {'t1': {'stats': True}}
        changed['devices'][1]['readings'] = {'no_such_reading': {'graphite': True}}
        # One sink for both modules: every stats.csv change goes through it.
        with mock.patch.object(setups.sink, 'sync_stats') as sync, self.assertRaises(service.SlowControlError):
            setups.load(self.m, changed, simulated=True)
        calls = [c.args for c in sync.call_args_list]
        self.assertTrue([c for c in calls if c[1]], 'the load put t1 in stats.csv first')
        self.assertIn(([mock.ANY], []), [(c[0], c[1]) for c in calls if len(c[0]) == 1 and not c[1]])

    def test_loading_never_switches_a_device_on_or_off(self):
        setups.load(self.m, self.setup, simulated=True)
        gauge = self.m.devices[1]
        self.m.update(gauge['id'], {'enabled': True})
        setups.load(self.m, self.setup, simulated=True)          # the file says enabled: false
        self.assertTrue(self.m.get(gauge['id'])['enabled'])

    def test_save_then_load_is_the_same(self):
        setups.load(self.m, self.setup, simulated=True)
        saved = setups.export(self.m)
        other = service.Manager(path=os.devnull + '.y', write_metrics=lambda p: None)
        other._save = lambda: None
        for d in self.m.devices:
            self.m.remove(d['id'])
        setups.load(other, saved)
        self.assertEqual(setups.export(other), saved)


class TheSetupRoutes(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        fresh()
        self.m = service.reset_manager(service.Manager(path=os.path.join('conf', 'slow_control.json'),
                                                       write_metrics=lambda p: None))
        self.addCleanup(service.reset_manager, None)
        self.make('ana', 'admin')
        self.make('olek', 'operator')
        self.ana, self.olek = self.login('ana'), self.login('olek')
        with open(SETUP_12C12C) as f:
            self.setup = json.load(f)

    def test_only_an_administrator_loads_and_saves(self):
        self.assertEqual(self.client.post('/slow_control/setup?simulated=1', json=self.setup,
                                          headers=self.olek).status_code, 403)
        self.assertEqual(self.client.get('/slow_control/setup', headers=self.olek).status_code, 403)
        done = self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        self.assertEqual(done.status_code, 200, done.get_json())
        saved = self.client.get('/slow_control/setup', headers=self.ana).get_json()
        self.assertEqual(len(saved['devices']), 4)
        entries = self.client.get('/audit', headers=self.ana).get_json()['entries']
        self.assertTrue([e for e in entries if e['summary'].startswith(
            'Loaded a slow-control setup: added cDAQ, Maxi Gauge, Scroll pump, Cryopump') and e['user'] == 'ana'],
            [e['summary'] for e in entries][:5])
        # Kept in the experiment's file.
        with open(os.path.join('conf', 'slow_control.json')) as f:
            self.assertEqual(len(json.load(f)['devices']), 4)

    def test_connect_is_for_operators_and_recorded(self):
        self.make('vera', 'viewer')
        vera = self.login('vera')
        self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        cdaq = self.m.devices[0]
        self.m.update(cdaq['id'], {'enabled': True})
        chassis = daqmx.simulated('sim:ni_cdaq:1')
        chassis.held_elsewhere = True
        self.m.poll(cdaq['id'])
        url = f"/slow_control/devices/{cdaq['id']}/connect"
        self.assertEqual(self.client.post(url, headers=vera).status_code, 403)
        r = self.client.post(url, headers=self.olek)
        self.assertEqual((r.status_code, r.get_json()['state']), (200, 'busy'))
        chassis.held_elsewhere = False
        self.assertEqual(self.client.post(url, headers=self.olek).get_json()['state'], 'ok')
        entries = self.client.get('/audit', headers=self.ana).get_json()['entries']
        self.assertTrue([e for e in entries if e['summary'].startswith('Asked cDAQ to connect') and e['user'] == 'olek'])

    def test_take_over_is_for_administrators_named_and_recorded(self):
        self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        cdaq = self.m.devices[0]
        self.m.update(cdaq['id'], {'enabled': True})
        chassis = daqmx.simulated('sim:ni_cdaq:1')
        chassis.held_elsewhere = True
        self.m.poll(cdaq['id'])
        url = f"/slow_control/devices/{cdaq['id']}/take_over"
        self.assertEqual(self.client.post(url, json={'confirm': 'cDAQ'}, headers=self.olek).status_code, 403)
        self.assertEqual(self.client.post(url, json={}, headers=self.ana).status_code, 400)
        self.assertEqual(self.m.state_of(self.m.get(cdaq['id'])), 'busy')
        r = self.client.post(url, json={'confirm': 'cDAQ'}, headers=self.ana)
        self.assertEqual((r.status_code, r.get_json()['state']), (200, 'ok'), r.get_json())
        self.assertEqual(chassis.writes, [])
        entries = self.client.get('/audit', headers=self.ana).get_json()['entries']
        self.assertTrue([e for e in entries if e['summary'].startswith('Took cDAQ over') and e['user'] == 'ana'])

    def test_an_acknowledge_names_the_trip_it_saw(self):
        self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        cdaq = self.m.devices[0]
        first = cdaq['config']['protect'][0]['action']
        url = f"/slow_control/devices/{cdaq['id']}/trips/0/ack"
        r = self.client.post(url, json={'action': 'not_this_one'}, headers=self.olek)
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertIn('changed meanwhile', r.get_json()['message'])
        r = self.client.post(url, json={'action': first}, headers=self.olek)
        self.assertNotIn('changed meanwhile', r.get_json()['message'] if r.status_code >= 400 else '')

    def test_everyone_who_reads_sees_the_interlocks(self):
        self.make('vera', 'viewer')
        self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        cdaq = self.m.devices[0]
        r = self.client.get(f"/slow_control/devices/{cdaq['id']}/interlocks", headers=self.login('vera'))
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertIn('cryo_valve_on', [a['id'] for a in r.get_json()['actions']])
        self.assertEqual(self.client.get('/slow_control/devices/nope/interlocks', headers=self.ana).status_code, 404)

    def test_an_administrator_changes_the_interlocks_checked_and_recorded(self):
        self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        cdaq = self.m.devices[0]
        url = f"/slow_control/devices/{cdaq['id']}/interlocks"
        rule = [{'action': 'bypass_valve_on', 'when': [{'reading': 'cryo_valve', 'is': 'Closed'}], 'message': 'Test.'}]
        self.assertEqual(self.client.put(url, json={'requires': rule}, headers=self.olek).status_code, 403)
        bad = [{'action': 'bypass_valve_on', 'when': [{'reading': 'nothing', 'is': 'Closed'}]}]
        r = self.client.put(url, json={'requires': bad}, headers=self.ana)
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertEqual(len(self.m.get(cdaq['id'])['config']['requires']), len(self.setup['devices'][0]['config']['requires']))
        r = self.client.put(url, json={'requires': rule}, headers=self.ana)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual([a['conditions'][0]['text'] for a in r.get_json()['actions'] if a['id'] == 'bypass_valve_on'],
                         ['Cryo valve is Closed'])
        self.assertEqual(self.m.get(cdaq['id'])['config']['requires'][0]['action'], 'bypass_valve_on')
        self.assertEqual(self.m.get(cdaq['id'])['config']['outputs'][0]['id'], 'cryo_valve')   # the rest kept
        entries = self.client.get('/audit', headers=self.ana).get_json()['entries']
        self.assertTrue([e for e in entries if e['summary'] == 'Changed the interlocks of cDAQ' and e['user'] == 'ana'])

    def test_an_administrator_reads_and_changes_the_channels(self):
        self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        cdaq = self.m.devices[0]
        url = f"/slow_control/devices/{cdaq['id']}/config"
        self.assertEqual(self.client.get(url, headers=self.olek).status_code, 403)
        config = self.client.get(url, headers=self.ana).get_json()['config']
        self.assertEqual(config['supply'][0], 'Mod1/port0/line16')
        config['outputs'][3]['label'] = 'TetrAMM supply'
        r = self.client.put(f"/slow_control/devices/{cdaq['id']}", json={'config': config}, headers=self.ana)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.m.get(cdaq['id'])['config']['outputs'][3]['label'], 'TetrAMM supply')
        # An output an interlock names cannot just go: nothing changes.
        config['outputs'] = [o for o in config['outputs'] if o['id'] != 'bypass_valve']
        r = self.client.put(f"/slow_control/devices/{cdaq['id']}", json={'config': config}, headers=self.ana)
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('bypass_valve', [o['id'] for o in self.m.get(cdaq['id'])['config']['outputs']])

    def test_release_is_for_administrators_named_and_recorded(self):
        self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        cdaq = self.m.devices[0]
        self.m.update(cdaq['id'], {'enabled': True})
        self.m.poll(cdaq['id'])
        chassis = daqmx.simulated('sim:ni_cdaq:1')
        url = f"/slow_control/devices/{cdaq['id']}/release"
        self.assertEqual(self.client.post(url, json={'confirm': 'cDAQ'}, headers=self.olek).status_code, 403)
        self.assertEqual(self.client.post(url, json={}, headers=self.ana).status_code, 400)
        self.assertTrue(chassis.reserved)
        r = self.client.post(url, json={'confirm': 'cDAQ'}, headers=self.ana)
        self.assertEqual((r.status_code, r.get_json()['state']), (200, 'released'), r.get_json())
        self.assertFalse(chassis.reserved)
        entries = self.client.get('/audit', headers=self.ana).get_json()['entries']
        self.assertTrue([e for e in entries if e['summary'].startswith('Released cDAQ') and e['user'] == 'ana'])

    def test_an_interlock_refusal_is_409_with_its_code(self):
        self.setup['devices'][0]['config']['read_only'] = False
        self.client.post('/slow_control/setup?simulated=1', json=self.setup, headers=self.ana)
        cdaq = self.m.devices[0]
        self.m.update(cdaq['id'], {'enabled': True})
        self.m.poll(cdaq['id'])
        self.m.act(cdaq['id'], 'bypass_valve_on', {}, confirm='Bypass valve')
        self.m.poll(cdaq['id'])
        r = self.client.post(f"/slow_control/devices/{cdaq['id']}/actions/venting_valve_on",
                             json={'confirm': 'Venting valve'}, headers=self.olek)
        self.assertEqual((r.status_code, r.get_json().get('code')), (409, 'interlock'), r.get_json())


class NetworkSerialPorts(unittest.TestCase):
    def test_a_serial_device_server_is_a_port(self):
        for name in ('socket://192.168.100.12:4001', 'rfc2217://moxa.lab:4002'):
            self.assertTrue(service.port_name_ok(name), name)
        for name in ('socket://192.168.100.12', 'http://x:80', 'socket://a b:1'):
            self.assertFalse(service.port_name_ok(name), name)

    def test_it_is_opened_by_url(self):
        fake = types.SimpleNamespace(serial_for_url=mock.MagicMock(), Serial=mock.MagicMock(),
                                     PARITY_NONE='N', PARITY_EVEN='E', PARITY_ODD='O', SEVENBITS=7, EIGHTBITS=8,
                                     STOPBITS_ONE=1, STOPBITS_TWO=2)
        with mock.patch.dict(sys.modules, {'serial': fake}):
            transport.open_link('socket://192.168.100.12:4001', registry.get('edwards_nxds').serial)
        fake.serial_for_url.assert_called_once()
        self.assertEqual(fake.serial_for_url.call_args[0][0], 'socket://192.168.100.12:4001')
        fake.Serial.assert_not_called()


class TheRegistry(unittest.TestCase):
    def test_the_cdaq_is_a_built_in_driver_that_needs_a_setup(self):
        cls = registry.get('ni_cdaq')
        self.assertEqual(cls.describe()['link'], 'daqmx')
        self.assertTrue(cls.describe()['configured'])
        self.assertEqual(cls(None).readings(), [])


if __name__ == '__main__':
    unittest.main()
