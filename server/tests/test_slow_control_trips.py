"""
Trips (protection.py) and the chassis watchdog, on the 12C12C setup with
simulated devices: the cryo valve closes when the beamline or the cryopump
is not as it must be, the bypass when the venting valve is not closed; a
trip latches until acknowledged; nothing opens by itself.
"""

import copy
import json
import os
import time
import unittest
from unittest import mock

import tests  # noqa: F401
from tests.test_slow_control_cdaq import SETUP_12C12C, VALVES, Clock, fresh
from app.readers.slow_control import daqmx, ni_cdaq, protection, service, setups, simulators


class Trips(unittest.TestCase):
    def setUp(self):
        fresh()
        self.clock = Clock()
        self.m = service.Manager(path=os.devnull + '.x', clock=self.clock, write_metrics=lambda p: None)
        self.m._save = lambda: None
        self.now = [0.0]
        self.m.guard.clock = lambda: self.now[0]
        self.told = []
        patch = mock.patch.object(protection.Guard, '_announce', lambda g, d, r, text: self.told.append(text))
        patch.start()
        self.addCleanup(patch.stop)
        self.world = simulators.reset_world(clock=lambda: 0.0)
        self.addCleanup(simulators.reset_world)
        with open(SETUP_12C12C) as f:
            setup = json.load(f)
        setup['devices'][0]['config']['read_only'] = False
        for o in setup['devices'][0]['config']['outputs']:
            o['travel_s'] = 0
        self.setup = setup
        setups.load(self.m, setup, simulated=True)
        for d in self.m.devices:
            self.m.update(d['id'], {'enabled': True})
        self.cdaq = self.m.devices[0]
        self.chassis = daqmx.simulated('sim:ni_cdaq:1')
        self.vacuum(True)

    def vacuum(self, good=True, t2=10.0):
        self.world.chamber = 1e-6 if good else 1000.0
        self.world.cryo['t2'] = t2
        self.world.cryo['on'] = True
        self.poll()

    def poll(self):
        for d in self.m.devices:
            self.m.poll(d['id'])

    def act(self, action, word):
        return self.m.act(self.cdaq['id'], action, {}, confirm=word)

    def value(self, reading):
        self.m.poll(self.cdaq['id'])
        return self.m.runtime[self.cdaq['id']].values[reading]['value']

    def check(self, seconds=0.0):
        self.now[0] += seconds
        self.poll()
        self.m.guard.check_all()
        self.poll()

    def open_cryo(self):
        self.assertTrue(self.act('cryo_valve_on', 'Cryo valve')['ok'])
        self.check()
        self.assertEqual(self.value('cryo_valve'), 'Open')
        self.chassis.writes.clear()

    def trips(self):
        return {t['action']: t for t in self.m.guard.describe(self.m.get(self.cdaq['id']))}

    def test_the_cryo_valve_closes_when_the_beamline_loses_its_vacuum(self):
        self.open_cryo()
        self.check()
        self.assertEqual(self.chassis.writes, [])            # all well: nothing written
        self.vacuum(False)
        self.check()
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line0', False)])
        self.assertEqual(self.value('cryo_valve'), 'Closed')
        trip = self.trips()['cryo_valve_off']
        self.assertTrue(trip['tripped'])
        self.assertIn('Gauge 1 above 0.01', trip['why'])
        self.assertTrue(any('Cryo valve tripped' in t for t in self.told))
        # Latched: opening is refused, also once the vacuum is back, until acknowledged.
        self.vacuum(True)
        with self.assertRaises(service.SlowControlError) as e:
            self.act('cryo_valve_on', 'Cryo valve')
        self.assertEqual(e.exception.code, 'tripped')
        self.m.guard.acknowledge(self.cdaq['id'], 0)
        self.assertTrue(self.act('cryo_valve_on', 'Cryo valve')['ok'])

    def test_the_acknowledgement_waits_for_the_danger_to_pass(self):
        self.open_cryo()
        self.vacuum(False)
        self.check()
        with self.assertRaises(service.SlowControlError) as e:
            self.m.guard.acknowledge(self.cdaq['id'], 0)
        self.assertIn('Still', str(e.exception))
        self.assertTrue(self.trips()['cryo_valve_off']['tripped'])
        # Closing stays allowed while tripped; so does the other valves' business.
        self.assertTrue(self.act('cryo_valve_off', 'Cryo valve')['ok'])

    def test_a_warming_cryopump_closes_the_cryo_valve(self):
        self.open_cryo()
        self.vacuum(True, t2=40.0)
        self.check()
        self.assertEqual(self.value('cryo_valve'), 'Closed')
        self.assertIn('Second stage above 20', self.trips()['cryo_valve_off']['why'])

    def test_the_venting_valve_open_closes_the_cryo_valve_and_the_bypass(self):
        self.open_cryo()
        # The bypass and the venting valve opened behind WebDAQ's back (by hand).
        self.chassis.lines.update({'Mod2/port0/line2': True, 'Mod2/port0/line1': True})
        self.check()
        self.assertEqual(self.value('cryo_valve'), 'Closed')
        self.assertEqual(self.value('bypass_valve'), 'Closed')
        self.assertEqual(sorted(self.chassis.writes), [('Mod2/port0/line0', False), ('Mod2/port0/line2', False)])
        # Only ever closed: the venting valve is not touched by a trip.
        self.assertFalse([w for w in self.chassis.writes if w[0] == 'Mod2/port0/line1'])

    def test_a_closed_valve_does_not_trip(self):
        self.vacuum(False)
        self.check()
        self.assertEqual(self.chassis.writes, [])
        self.assertFalse(self.trips()['cryo_valve_off']['tripped'])
        self.assertTrue(self.trips()['cryo_valve_off']['danger_now'])
        self.assertEqual(self.told, [])

    def test_a_lost_gauge_closes_the_cryo_valve_after_its_time(self):
        self.open_cryo()
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        self.m.update(gauge['id'], {'enabled': False})
        self.check(1)                                          # found silent: the count starts
        self.check(5)
        self.assertEqual(self.chassis.writes, [])              # not yet
        self.check(5)
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line0', False)])
        self.assertIn('not known for 10 s', self.trips()['cryo_valve_off']['why'])

    def test_two_short_gaps_of_two_readings_do_not_add_up(self):
        self.open_cryo()
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        cryo = [d for d in self.m.devices if d['label'] == 'Cryopump'][0]
        self.m.update(gauge['id'], {'enabled': False})
        self.check(1)                                          # t=1: the gauge unknown
        self.check(4)                                          # t=5
        self.m.update(cryo['id'], {'enabled': False})
        self.check(1)                                          # t=6: the cryopump unknown too
        self.m.update(gauge['id'], {'enabled': True})
        self.check(0)                                          # the gauge back
        self.check(5)                                          # t=11: 10 s of some reading, 5 s of this one
        self.assertEqual(self.chassis.writes, [])
        self.check(6)                                          # t=17: the cryopump 11 s
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line0', False)])
        self.assertIn('Cryopump', self.trips()['cryo_valve_off']['why'])

    def test_lost_s_0_tells_each_reading_lost(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][0]['lost_s'] = 0
        self.m.update(self.cdaq['id'], {'config': config})
        self.poll()
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        cryo = [d for d in self.m.devices if d['label'] == 'Cryopump'][0]
        self.m.update(gauge['id'], {'enabled': False})
        self.check(1)
        self.check(11)
        self.m.update(cryo['id'], {'enabled': False})
        self.check(1)
        self.m.update(gauge['id'], {'enabled': True})
        self.check(0)
        self.check(11)
        lost = [t for t in self.told if 'lost' in t]
        self.assertEqual(len(lost), 2, self.told)
        self.assertIn('Cryopump', lost[1])

    def test_an_error_in_the_check_does_not_end_the_trips(self):
        calls = []

        def once(*a):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('a bug')
        stop = mock.MagicMock()
        stop.wait.side_effect = [False, False, True]
        with mock.patch.object(self.m.guard, 'check_all', side_effect=once):
            self.m.guard._loop(stop)
        self.assertEqual(len(calls), 2)

    def test_lost_s_0_only_tells(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][0]['lost_s'] = 0
        self.m.update(self.cdaq['id'], {'config': config})
        self.poll()
        self.open_cryo()
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        self.m.update(gauge['id'], {'enabled': False})
        self.check(1)
        self.check(30)
        self.assertEqual(self.chassis.writes, [])
        self.assertEqual(self.value('cryo_valve'), 'Open')
        self.assertTrue(any('lost' in t and 'nothing released' in t for t in self.told), self.told)

    def test_a_read_only_chassis_is_not_written_nor_latched_but_told(self):
        self.open_cryo()
        config = dict(self.m.get(self.cdaq['id'])['config'], read_only=True)
        self.m.update(self.cdaq['id'], {'config': config})
        self.vacuum(False)
        self.check()
        self.check(5)
        self.assertEqual(self.chassis.writes, [])
        self.assertEqual(len([t for t in self.told if 'read only: nothing sent' in t]), 1, self.told)
        self.assertFalse(self.trips()['cryo_valve_off']['tripped'])
        # Commands allowed again once the danger has passed: nothing released on the old danger.
        self.vacuum(True)
        self.check()
        self.m.update(self.cdaq['id'], {'config': dict(config, read_only=False)})
        self.check(protection.RESEND_S + 1)
        self.assertEqual(self.chassis.writes, [])
        self.assertEqual(self.value('cryo_valve'), 'Open')

    def test_a_relay_switched_on_again_by_hand_is_released_again(self):
        self.open_cryo()
        self.vacuum(False)
        self.check()
        self.chassis.lines['Mod2/port0/line0'] = True          # someone on the chassis
        self.check(protection.RESEND_S + 1)
        self.assertEqual(self.chassis.lines['Mod2/port0/line0'], False)

    def test_a_trip_can_only_close(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        for action in ('cryo_valve_on', 'tetramm_power_off', 'venting_valve_cycle', 'nothing'):
            bad = dict(config, protect=[{'action': action, 'when': [{'reading': 'ibf_ok', 'is': 'OK'}]}])
            with self.subTest(action), self.assertRaises(service.SlowControlError):
                self.m.update(self.cdaq['id'], {'config': bad})
        # The TetrAMM relay is inverted: released is "On".
        good = dict(config, protect=[{'action': 'tetramm_power_on', 'when': [{'reading': 'ibf_ok', 'is': 'Not OK'}]}])
        self.m.update(self.cdaq['id'], {'config': good})
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': dict(config, protect=[{'action': 'cryo_valve_off',
                                                                              'when': [{'run': 'stopped'}]}])})

    def test_the_rules_are_the_setups(self):
        self.assertEqual([r['action'] for r in self.setup['devices'][0]['config']['protect']],
                         ['cryo_valve_off', 'bypass_valve_off'])
        self.assertEqual(self.setup['devices'][0]['config']['watchdog_s'], 0)
        self.assertEqual(setups.export(self.m)['devices'][0]['config']['protect'][1]['action'], 'bypass_valve_off')


class RoundTwo(Trips):
    """From the second probe (December 2026)."""

    def test_a_closed_valve_cannot_be_opened_while_its_trip_would_fire(self):
        self.chassis.lines['Mod2/port0/line1'] = True             # venting open (by hand)
        self.check()
        for action, word in (('cryo_valve_on', 'Cryo valve'), ('bypass_valve_on', 'Bypass valve')):
            with self.subTest(action), self.assertRaises(service.SlowControlError) as e:
                self.act(action, word)
            self.assertEqual(e.exception.code, 'tripped')
        self.assertFalse([w for w in self.chassis.writes if w[1]])
        self.assertTrue(self.act('cryo_valve_off', 'Cryo valve')['ok'])   # closing stays allowed

    def test_a_venting_valve_leaving_closed_trips_at_once(self):
        self.open_cryo()
        self.chassis.follows.pop('Mod2/port0/line1', None)     # the venting valve's switches as set here
        self.chassis.follow = lambda mapping: None
        self.chassis.lines.update({'Mod1/port0/line2': False, 'Mod1/port0/line3': False})   # neither switch
        self.check()
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line0', False)])

    def test_a_trip_survives_a_reorder_and_a_restart(self):
        self.open_cryo()
        self.vacuum(False)
        self.check()
        self.vacuum(True)
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'].reverse()
        self.m.update(self.cdaq['id'], {'config': config})
        self.check()
        self.assertTrue(self.trips()['cryo_valve_off']['tripped'])
        saved = self.m.guard.latched()
        again = service.Manager(path=os.devnull + '.y', clock=self.clock, write_metrics=lambda p: None)
        again.guard.restore(saved)
        self.assertTrue(again.guard.latched()[self.cdaq['id']]['cryo_valve_off'])

    def test_a_chassis_back_from_a_network_drop_closes_nothing_without_danger(self):
        self.open_cryo()
        self.chassis.fail = 'network down'
        for _ in range(12):
            self.check(1)
        self.chassis.fail = None
        self.check(1)
        self.check(1)
        self.assertEqual(self.chassis.writes, [])
        self.assertEqual(self.value('cryo_valve'), 'Open')

    def test_a_trip_that_cannot_be_sent_is_told_once(self):
        self.open_cryo()
        self.vacuum(False)
        with mock.patch.object(self.m, 'act', side_effect=service.SlowControlError('Another command is being sent.', 409)):
            for _ in range(8):
                self.check(protection.RESEND_S)
        self.assertEqual(len([t for t in self.told if 'could not be sent' in t]), 1, self.told)
        self.check(protection.RESEND_S)                         # sent once it can be
        self.assertEqual(self.value('cryo_valve'), 'Closed')

    def test_a_chassis_not_read_says_its_trips_are_not_watched(self):
        self.m.update(self.cdaq['id'], {'enabled': False})
        self.check()
        self.check()
        self.assertEqual(len([t for t in self.told if 'not watched' in t]), 1, self.told)

    def test_the_acknowledgement_waits_for_every_reading_to_be_known(self):
        self.open_cryo()
        self.vacuum(False)
        self.check()
        self.vacuum(True)
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        self.m.update(gauge['id'], {'enabled': False})
        with self.assertRaises(service.SlowControlError):
            self.m.guard.acknowledge(self.cdaq['id'], 0)

    def test_a_power_cycle_is_not_switched_on_again_into_a_trip(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        next(o for o in config['outputs'] if o['id'] == 'cryo_valve')['cycle_s'] = 0.3
        self.m.update(self.cdaq['id'], {'config': config})
        self.poll()
        self.open_cryo()
        import threading
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]

        def vacuum_lost():                                       # read by the server's loop meanwhile
            self.world.chamber = 1000.0
            self.m.poll(gauge['id'])
        t = threading.Timer(0.1, vacuum_lost)
        t.start()
        result = self.act('cryo_valve_cycle', 'Cryo valve')
        t.join()
        self.assertFalse(result['ok'])
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line0', False)])

    def test_a_trip_command_must_still_release_when_it_is_sent(self):
        with self.assertRaises(service.SlowControlError):
            self.m.act(self.cdaq['id'], 'cryo_valve_on', {}, protective=True)
        self.assertEqual(self.chassis.writes, [])

    def test_only_the_tripped_outputs_commands_are_held(self):
        self.assertIsNone(self.m.guard.blocks(self.cdaq['id'], 'cryo_valve_off'))
        self.assertIsNone(self.m.guard.blocks(self.cdaq['id'], 'tetramm_power_off'))


class RoundTwoPage(Trips):
    """From the second page test."""

    def test_a_settings_save_does_not_trip_a_closed_valve(self):
        self.vacuum(False)
        self.check()
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['rtds'][2]['label'] = 'Temperature three'
        self.m.update(self.cdaq['id'], {'config': config})         # readings forgotten
        self.m.guard.check_all()                                   # before the next read
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': dict(config, watchdog_s=3)})   # refused
        self.check()
        self.assertFalse(self.trips()['cryo_valve_off']['tripped'])
        self.assertEqual(self.chassis.writes, [])
        self.assertEqual(self.told, [])

    def test_a_word_its_reading_cannot_show_is_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'] = [{'reading': 'venting_valve', 'is_not': 'Clsoed'}]
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('Closed', str(e.exception))

    def test_a_held_command_is_said_with_the_device(self):
        self.vacuum(False)
        self.check()
        held = self.m.describe(self.m.get(self.cdaq['id']))['held']
        self.assertIn('cryo_valve_on', held)
        self.assertNotIn('cryo_valve_off', held)


class RoundThree(Trips):
    """From the third probe."""

    def test_one_trip_per_output(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'].append({'action': 'cryo_valve_off', 'when': [{'reading': 'ibf_ok', 'is': 'Not OK'}]})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('one trip per output', str(e.exception))

    def test_a_failing_analog_module_leaves_the_valves_and_trips_working(self):
        self.open_cryo()
        def broken(channels):
            raise daqmx.DeviceError('No module in slot 4')
        with mock.patch.object(self.chassis, 'read_rtds', broken):
            self.vacuum(False)
            self.check()
            values = self.m.runtime[self.cdaq['id']].values
            self.assertEqual(values['t1']['status'], 'error')
            self.assertEqual(self.value('cryo_valve'), 'Closed')

    def test_a_chassis_not_read_while_in_danger_says_its_trip_cannot_act(self):
        self.open_cryo()
        self.chassis.fail = 'network down'
        self.vacuum(False)
        for _ in range(12):
            self.check(1)
        self.assertEqual(len([t for t in self.told if 'the trip cannot act' in t]), 1, self.told)

    def test_the_lost_count_starts_again_when_the_chassis_is_back(self):
        self.open_cryo()
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        self.chassis.fail = 'network down'
        self.m.update(gauge['id'], {'enabled': False})
        for _ in range(15):
            self.check(1)
        self.chassis.fail = None                                # the chassis first
        self.check(1)
        self.check(1)
        self.assertEqual(self.chassis.writes, [])
        self.m.update(gauge['id'], {'enabled': True})           # then the gauge
        self.check(1)
        self.assertEqual(self.chassis.writes, [])
        self.assertEqual(self.value('cryo_valve'), 'Open')

    def test_a_broken_saved_trip_does_not_stop_slow_control(self):
        for bad in ({'x': {'cryo_valve_off': 'y'}}, {'x': 3}, {'x': {'a': {'at': [1], 'why': {}}}}, 'nonsense'):
            g = protection.Guard(self.m)
            g.restore(bad)

    def test_a_device_named_by_a_trip_cannot_be_removed(self):
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        self.assertTrue(any(r.startswith('cDAQ: the trip of') for r in self.m.rules_naming(gauge['id'])))

    def test_a_release_takes_no_interlock(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['requires'].append({'action': 'venting_valve_off', 'when': [{'reading': 'ibf_ok', 'is': 'OK'}]})
        with self.assertRaises(service.SlowControlError) as e:      # given now: refused, said why
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('always allowed', str(e.exception))
        cleaned = ni_cdaq.NiCDaq.check_config(config, stored=True)  # stored by an older version: dropped
        self.assertFalse([r for r in cleaned['requires'] if r['action'] == 'venting_valve_off'])


class RoundFour(Trips):
    def test_a_flapping_chassis_does_not_keep_a_dead_gauge_from_tripping(self):
        self.open_cryo()
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        self.m.update(gauge['id'], {'enabled': False})
        for i in range(30):
            self.chassis.fail = 'glitch' if i % 5 == 4 else None
            self.check(1)
        self.chassis.fail = None
        self.check(1)
        self.assertEqual(self.value('cryo_valve'), 'Closed')

    def test_a_chassis_not_read_says_its_trips_cannot_act(self):
        self.chassis.fail = 'network down'
        for _ in range(12):
            self.check(1)
        self.assertEqual(len([t for t in self.told if 'its trips cannot act' in t]), 1, self.told)


class RoundFive(Trips):
    def test_reading_switched_off_and_on_restarts_the_lost_counts(self):
        self.open_cryo()
        gauge = [d for d in self.m.devices if d['label'] == 'Maxi Gauge'][0]
        self.m.update(gauge['id'], {'enabled': False})
        self.check(3)
        self.m.update(self.cdaq['id'], {'enabled': False})
        for _ in range(10):
            self.check(10)
        self.m.update(self.cdaq['id'], {'enabled': True})
        self.check(1)
        self.check(1)
        self.assertEqual(self.chassis.writes, [])

    def test_the_device_says_which_trips_act_when_commands_are_allowed(self):
        self.open_cryo()
        self.m.update(self.cdaq['id'], {'config': dict(self.m.get(self.cdaq['id'])['config'], read_only=True)})
        self.vacuum(False)
        self.check()
        now = self.m.describe(self.m.get(self.cdaq['id']))['trips_now']
        self.assertTrue(any(t.startswith('Cryo valve:') for t in now), now)

    def test_a_trip_does_not_wait_for_peoples_commands(self):
        from app.readers.slow_control import commands
        self.open_cryo()
        self.vacuum(False)
        with commands._commands:                               # a person's command under way
            self.check()
        self.assertEqual(self.value('cryo_valve'), 'Closed')


class RoundSix(Trips):
    def test_a_command_waiting_for_the_port_is_judged_again_by_the_trips(self):
        import threading
        from app.readers.slow_control import transport
        lock = transport.port_lock(self.cdaq['port'])
        lock.acquire()                                         # a power cycle or a read holds the port
        result = {}
        t = threading.Thread(target=lambda: result.update(r=self._try('bypass_valve_on', 'Bypass valve')))
        t.start()
        time.sleep(0.2)
        self.chassis.lines['Mod2/port0/line1'] = True          # the venting valve opens meanwhile
        self.m.poll(self.cdaq['id'])                           # read by the holder (a cycle's last read)
        lock.release()
        t.join(5)
        self.assertNotIn(('Mod2/port0/line2', True), self.chassis.writes, result)

    def _try(self, action, word):
        try:
            return self.act(action, word)
        except service.SlowControlError as e:
            return {'refused': str(e)}

    def test_a_stored_device_not_loaded_can_be_taken_out(self):
        self.m.unloaded.append({'label': 'Ghost', 'driver': 'nope', 'port': 'x'})
        with self.m.lock:
            self.m.unloaded = [d for d in self.m.unloaded if d.get('label') != 'Ghost']
        self.assertEqual(self.m.unloaded, [])


class PageSix(Trips):
    def test_an_old_word_kept_does_not_block_saving_other_rules(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['requires'].append({'action': 'bypass_valve_on', 'when': [{'reading': 'ibf_ok', 'is_not': 'Good'}]})
        cdaq = self.m.get(self.cdaq['id'])
        self.m.devices = [dict(cdaq, config=dict(config)) if d['id'] == cdaq['id'] else d for d in self.m.devices]
        from app.readers.slow_control import interlocks
        # As a stored setup of an older version is loaded: the old word is grandfathered.
        self.m.grandfathered.setdefault(self.cdaq['id'], {})[
            interlocks.condition_key('bypass_valve_on', {'reading': 'ibf_ok', 'is_not': 'Good'})] = 'old'
        changed = copy.deepcopy(config)
        changed['requires'][0]['message'] = 'Edited elsewhere.'
        self.m.update(self.cdaq['id'], {'config': changed})      # not refused for the old word
        bad = copy.deepcopy(changed)
        bad['requires'].append({'action': 'cryo_valve_on', 'when': [{'reading': 'ibf_ok', 'is': 'Fine'}]})
        with self.assertRaises(service.SlowControlError):     # a new one still is
            self.m.update(self.cdaq['id'], {'config': bad})

    def test_trips_now_lists_only_what_would_be_released(self):
        self.m.update(self.cdaq['id'], {'config': dict(self.m.get(self.cdaq['id'])['config'], read_only=True)})
        self.vacuum(False)                                      # danger, the cryo valve already closed
        self.check()
        self.assertEqual(self.m.describe(self.m.get(self.cdaq['id']))['trips_now'], [])
        self.assertTrue(self.trips()['cryo_valve_off']['released'])


class RoundSeven(Trips):
    def test_an_is_condition_fires_on_a_value_in_error(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'] = [{'reading': 'venting_valve', 'is': 'Open'}]
        self.m.update(self.cdaq['id'], {'config': config})
        self.poll()
        self.assertTrue(self.act('bypass_valve_on', 'Bypass valve')['ok'])
        self.check()
        self.chassis.writes.clear()
        # The venting valve opened by hand: its switches say Open, its relay off.
        self.chassis.follows.pop('Mod2/port0/line1', None)
        self.chassis.follow = lambda mapping: None
        self.chassis.lines.update({'Mod1/port0/line2': True, 'Mod1/port0/line3': False})
        self.check()
        self.assertEqual(self.value('venting_valve'), 'Open')
        self.assertEqual(self.chassis.writes, [('Mod2/port0/line2', False)])

    def test_another_devices_words_are_checked_both_ways(self):
        cryo = [d for d in self.m.devices if d['label'] == 'Cryopump'][0]
        self.assertTrue(hasattr(self.m._specs(self.m.get(self.cdaq['id'])), 'state_words'))
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        # A rule on the cDAQ naming itself by its name, with a word its IBF input never shows.
        config['protect'][1]['when'].append({'device': 'cDAQ', 'reading': 'ibf_ok', 'is': 'Fine'})
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertEqual(cryo['label'], 'Cryopump')

    def test_a_device_taken_out_unloaded_gets_its_id_and_latch_back(self):
        self.m.unloaded.append({'id': 'old1', 'label': 'Gauge B', 'driver': 'nope', 'port': 'x'})
        self.m.guard.state[('old1', 'cryo_valve_off')] = dict(protection._fresh(), tripped=True, why='before')
        self.m.unloaded = []
        self.m.retired['gauge_b'] = 'old1'
        self.m.guard.check_all()
        self.assertIn('old1', self.m.guard.latched())
        added = self.m.add({'driver': 'pfeiffer_tpg256', 'port': 'sim:pfeiffer_tpg256:7', 'label': 'Gauge B'}, probe=False)
        self.assertEqual(added['id'], 'old1')


class RoundEight(Trips):
    def test_changing_a_readings_words_judges_the_rules_on_them(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'reading': 'ibf_ok', 'is_not': 'OK'})
        self.m.update(self.cdaq['id'], {'config': config})
        words = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        next(i for i in words['inputs'] if i['id'] == 'ibf_ok').update(on='Good', off='Bad')
        words.pop('requires'); words.pop('protect')              # as the Channels dialog saves
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': words})

    def test_other_devices_rules_are_judged_on_add_and_on_a_reading_removed(self):
        other = copy.deepcopy(VALVES)
        other['protect'] = [{'action': 'bypass_off', 'when': [{'device': 'cDAQ', 'reading': 'ibf_ok', 'is': 'Fine'}]}]
        with self.assertRaises(service.SlowControlError):
            self.m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:2', 'label': 'cDAQ 2', 'config': other}, probe=False)
        other['protect'][0]['when'][0]['is'] = 'Not OK'
        self.m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:2', 'label': 'cDAQ 2', 'config': other}, probe=False)
        gone = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        gone['inputs'] = [i for i in gone['inputs'] if i['id'] != 'ibf_ok']
        gone['requires'] = [r for r in gone['requires'] if not any(c.get('reading') == 'ibf_ok' for c in r['when'])]
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': gone})

    def test_a_failed_add_keeps_the_retired_id(self):
        self.m.retired['gauge_b'] = 'old1'
        with self.assertRaises(service.SlowControlError):
            self.m.add({'driver': 'pfeiffer_tpg256', 'port': 'sim:pfeiffer_tpg256:7', 'label': 'Gauge B', 'poll_s': -1},
                       probe=False)
        self.assertEqual(self.m.retired, {'gauge_b': 'old1'})


class PageSeven(Trips):
    def test_a_pump_word_typo_is_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'device': 'Cryopump', 'reading': 'state', 'is': 'faulty'})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('faulty', str(e.exception))
        config['protect'][1]['when'][-1]['is'] = 'fault'
        self.m.update(self.cdaq['id'], {'config': config})


class RoundNine(Trips):
    def test_a_rule_naming_a_device_not_here_is_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'device': 'Maxi Guage', 'reading': 'p1', 'above': 0.01})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('Maxi Guage', str(e.exception))

    def test_an_old_condition_made_valid_is_judged_again(self):
        from app.readers.slow_control import interlocks
        cdaq = self.m.get(self.cdaq['id'])
        config = copy.deepcopy(cdaq['config'])
        old = {'reading': 'ibf_ok', 'is_not': 'Good'}
        config['protect'][1]['when'].append(old)
        self.m.devices = [dict(cdaq, config=config) if d['id'] == cdaq['id'] else d for d in self.m.devices]
        self.m.grandfathered[cdaq['id']] = {interlocks.condition_key(config['protect'][1]['action'], old): 'old'}
        good = copy.deepcopy(config)
        next(i for i in good['inputs'] if i['id'] == 'ibf_ok').update(on='Good', off='Bad')
        for kind in ('requires', 'protect'):
            for r in good[kind]:
                r['when'] = [c for c in r['when'] if c == old or c.get('reading') != 'ibf_ok']
            good[kind] = [r for r in good[kind] if r['when']]
        self.m.update(cdaq['id'], {'config': good})          # the old word now shown: no longer spared
        self.assertEqual(self.m.grandfathered[cdaq['id']], {})
        with self.assertRaises(service.SlowControlError):
            self.m.update(cdaq['id'], {'config': config})    # back to words that never show it

    def test_a_failed_load_gives_the_retired_id_back(self):
        m = service.Manager(path=os.devnull + '.y', clock=self.clock, write_metrics=lambda p: None)
        m._save = lambda: None
        m.retired = {'cdaq': 'old1'}
        bad = copy.deepcopy(self.setup)
        bad['devices'][1]['poll_s'] = -1
        with self.assertRaises(service.SlowControlError):
            setups.load(m, bad, simulated=True)
        self.assertEqual(m.retired, {'cdaq': 'old1'})
        self.assertEqual(m.devices, [])


class RoundTen(Trips):
    def typo(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'device': 'Maxi Guage', 'reading': 'p1', 'above': 0.01})
        return config

    def test_a_device_not_here_is_refused_on_add_and_on_a_rename_with_settings(self):
        with self.assertRaises(service.SlowControlError):
            self.m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:7', 'label': 'cDAQ two', 'config': self.typo()},
                       probe=False)
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'label': 'cDAQ renamed', 'config': self.typo()})

    def test_another_requests_load_does_not_spare_a_save(self):
        self.m.loading = -1                      # a load going on in another request
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': self.typo()})


class PageEight(Trips):
    def test_a_refused_load_names_the_device_of_the_rule(self):
        setup = copy.deepcopy(self.setup)
        setup['devices'][0]['config']['protect'][1]['when'].append(
            {'device': 'Gauge Nowhere', 'reading': 'p1', 'above': 0.01})
        m = service.Manager(path=os.devnull + '.z', clock=self.clock, write_metrics=lambda p: None)
        m._save = lambda: None
        with self.assertRaises(service.SlowControlError) as e:
            setups.load(m, setup, simulated=True)
        self.assertTrue(str(e.exception).startswith('cDAQ: '), str(e.exception))
        self.assertIn('Nothing was loaded', str(e.exception))

    def test_messages_name_commands_and_readings_by_their_labels(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'device': 'Cryopump', 'reading': 'state', 'is': 'faulty'})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertNotIn('_off', str(e.exception))
        self.assertIn('the trip of', str(e.exception).lower())
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'reading': 'ibf_ok', 'is': 'Fine'})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertNotIn('requires of', str(e.exception))
        self.assertIn('the trip of', str(e.exception).lower())


class RoundEleven(Trips):
    def second_chassis(self, label):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        return self.m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:5', 'label': label, 'config': config}, probe=False)

    def test_a_device_named_x_takes_no_own_conditions_on_a_rename(self):
        before = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        other = self.second_chassis('X')                 # slugs as an empty name would
        self.assertEqual(self.m.rules_naming(other['id']), [])
        self.m.update(other['id'], {'label': 'cDAQ B'})
        after = self.m.get(self.cdaq['id'])['config']
        self.assertEqual(after['requires'], before['requires'])
        self.assertEqual(after['protect'], before['protect'])
        self.assertFalse(any(i.get('device') == 'cDAQ B' for i in (self.m.scheme or {}).get('items', [])
                             if not i.get('device')))
        # The cryo trip still watches this chassis' readings.
        self.open_cryo()
        self.vacuum(False)
        self.check(1)
        self.assertEqual(self.value('cryo_valve'), 'Closed')

    def test_a_device_named_by_a_spared_rule_is_judged_once_added(self):
        cdaq = self.m.get(self.cdaq['id'])
        config = copy.deepcopy(cdaq['config'])
        cond = {'device': 'cDAQ B', 'reading': 'ibf_ok', 'is': 'Not OK'}
        config['protect'][1]['when'].append(cond)
        self.m.devices = [dict(cdaq, config=config) if d['id'] == cdaq['id'] else d for d in self.m.devices]
        from app.readers.slow_control import interlocks
        self.m.grandfathered[cdaq['id']] = {interlocks.condition_key(config['protect'][1]['action'], cond): 'old'}
        other = self.second_chassis('cDAQ B')
        self.assertEqual(self.m.grandfathered[cdaq['id']], {})
        gone = copy.deepcopy(self.m.get(other['id'])['config'])
        gone['inputs'] = [i for i in gone['inputs'] if i['id'] != 'ibf_ok']
        for kind in ('requires', 'protect'):
            for r in gone[kind]:
                r['when'] = [c for c in r['when'] if c.get('reading') != 'ibf_ok']
            gone[kind] = [r for r in gone[kind] if r['when']]
        with self.assertRaises(service.SlowControlError):
            self.m.update(other['id'], {'config': gone})

    def test_a_rename_into_a_name_rules_wait_for_is_refused(self):
        cdaq = self.m.get(self.cdaq['id'])
        config = copy.deepcopy(cdaq['config'])
        config['protect'][1]['when'].append({'device': 'Pirani', 'reading': 'p1', 'above': 0.01})
        self.m.devices = [dict(cdaq, config=config) if d['id'] == cdaq['id'] else d for d in self.m.devices]
        pump = next(d for d in self.m.devices if d['label'] == 'Scroll pump')
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(pump['id'], {'label': 'Pirani'})
        self.assertIn('Rules wait for a device "Pirani"', str(e.exception))
        self.assertEqual(self.m.get(pump['id'])['label'], 'Scroll pump')

    def test_a_device_rules_name_is_not_removed_by_the_manager(self):
        gauge = next(d for d in self.m.devices if d['label'] == 'Maxi Gauge')
        with self.assertRaises(service.SlowControlError):
            self.m.remove(gauge['id'])
        self.assertIsNotNone(self.m.get(gauge['id']))


class RoundTwelve(Trips):
    def test_a_blank_device_name_is_this_devices_own_reading(self):
        for blank in ('   ', '\t', '\u00a0'):
            config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
            config['protect'][1]['when'].append({'device': blank, 'reading': 'p1', 'above': 0.01})
            with self.assertRaises(service.SlowControlError, msg=repr(blank)):
                self.m.update(self.cdaq['id'], {'config': config})
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'device': ' ', 'reading': 'ibf_ok', 'is': 'Not OK'})
        self.m.update(self.cdaq['id'], {'config': config})        # its own reading: saved without the name
        self.assertIn({'reading': 'ibf_ok', 'is': 'Not OK'}, self.m.get(self.cdaq['id'])['config']['protect'][1]['when'])

    def test_a_failed_load_keeps_the_old_conditions_spared(self):
        cdaq = self.m.get(self.cdaq['id'])
        self.m.grandfathered[cdaq['id']] = {'["x", {}]': 'old'}
        bad = copy.deepcopy(self.setup)
        bad['devices'] = [dict(copy.deepcopy(self.setup['devices'][1]), label='New gauge', port='sim:pfeiffer_tpg256:9',
                               poll_s=-1)]
        with self.assertRaises(service.SlowControlError):
            setups.load(self.m, bad, simulated=True)
        self.assertEqual(self.m.grandfathered[cdaq['id']], {'["x", {}]': 'old'})

    def test_two_words_that_read_the_same_are_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        out = next(o for o in config['outputs'] if o['id'] == 'tetramm_power')
        out.update(on='Close', off='Closed')
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': config})
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        next(i for i in config['inputs'] if i['id'] == 'ibf_ok').update(on='OK', off='ok')
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': config})


class PageNine(Trips):
    def test_own_refusals_name_commands_and_readings_by_their_labels(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['requires'].append({'action': 'venting_valve_on', 'when': [{'reading': 'bypass_valve', 'is': 'Opn'}]})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        text = str(e.exception)
        self.assertTrue(text.startswith('cDAQ: the interlock of Venting valve: Open'), text)
        self.assertIn('state of Bypass valve', text)
        self.assertNotIn('Setup of', text)
        self.assertNotIn('venting_valve_on', text)
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'].append({'action': 'bypass_valve_on', 'when': [{'reading': 'ibf_ok', 'is': 'OK'}]})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('Bypass valve: Open', str(e.exception))
        self.assertNotIn('_off', str(e.exception))

    def test_a_note_follows_a_device_that_arrives_without_the_reading(self):
        cdaq = self.m.get(self.cdaq['id'])
        config = copy.deepcopy(cdaq['config'])
        cond = {'device': 'Future pump', 'reading': 'p1', 'above': 0.5}
        config['protect'][1]['when'].append(cond)
        self.m.devices = [dict(cdaq, config=config) if d['id'] == cdaq['id'] else d for d in self.m.devices]
        from app.readers.slow_control import interlocks
        key = interlocks.condition_key(config['protect'][1]['action'], cond)
        self.m.grandfathered[cdaq['id']] = {key: 'no device "Future pump" here'}
        self.m.add({'driver': 'edwards_next', 'port': 'sim:edwards_next:1', 'label': 'Future pump'}, probe=False)
        note = self.m.grandfathered[cdaq['id']][key]
        self.assertIn('Future pump has no channel "p1"', note)
        self.assertTrue(note.startswith('cDAQ: the trip of'), note)


class PageTen(Trips):
    def refused(self, config):
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        return str(e.exception)

    def test_a_number_test_on_another_devices_word_is_refused(self):
        for kind in ('protect', 'requires'):
            config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
            config[kind][1]['when'].append({'device': 'Cryopump', 'reading': 'state', 'above': 2})
            self.assertIn('is a word, not a number', self.refused(config))

    def test_own_refusals_are_written_one_way(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['requires'].append({'action': 'venting_valve_on', 'when': [{'reading': 'bypass_valve', 'below': 1}]})
        text = self.refused(config)
        self.assertTrue(text.startswith('cDAQ: the interlock of Venting valve: Open'), text)
        self.assertIn('Bypass valve is a word, not a number', text)
        config['requires'][-1]['when'] = [{'reading': 'gone', 'is': 'OK'}]
        self.assertIn('no channel "gone"', self.refused(config))
        config['requires'][-1]['when'] = [{'reading': 'ibf_ok', 'is_not': ''}]
        self.assertIn('"is not" takes a word or a number', self.refused(config))

    def test_a_load_names_each_device_once(self):
        setup = copy.deepcopy(self.setup)
        setup['devices'][0]['config']['protect'][1]['when'].append(
            {'device': 'Cryopump', 'reading': 'state', 'is': 'chilly'})
        with self.assertRaises(service.SlowControlError) as e:
            setups.load(self.m, setup, simulated=True)
        text = str(e.exception)
        self.assertTrue(text.startswith('cDAQ: the trip of'), text)
        self.assertEqual(text.count('cDAQ'), 1, text)
        pump = copy.deepcopy(self.setup)
        scroll = next(d for d in pump['devices'] if d['label'] == 'Scroll pump')
        scroll['config'] = {'requires': [{'action': 'start', 'when': [{'reading': 'state', 'is': 'flying'}]}]}
        with self.assertRaises(service.SlowControlError) as e:
            setups.load(self.m, pump, simulated=True)
        self.assertEqual(str(e.exception).count('Scroll pump'), 1, str(e.exception))


class RoundFifteen(Trips):
    def one_switch(self, side, lost_s):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        venting = next(o for o in config['outputs'] if o['id'] == 'venting_valve')
        venting['feedback'] = {k: v for k, v in venting['feedback'].items() if k == side}
        for r in config['protect']:
            r['lost_s'] = lost_s
        self.m.update(self.cdaq['id'], {'config': config})
        self.poll()

    def test_another_devices_relay_without_switches_is_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        self.m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:5', 'label': 'cDAQ B', 'config': copy.deepcopy(config)},
                   probe=False)
        config['protect'][1]['when'].append({'device': 'cDAQ B', 'reading': 'tetramm_power', 'is': 'Off'})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('not measured', str(e.exception))

    def test_a_word_test_on_a_number_is_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'reading': 'inlet_i2', 'is': 'Wire broken'})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('is a number, not a word', str(e.exception))
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['when'].append({'device': 'Maxi Gauge', 'reading': 'p1', 'is_not': 'Closed'})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('is a number, not a word', str(e.exception))

    def test_two_words_equal_as_numbers_are_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        next(i for i in config['inputs'] if i['id'] == 'ibf_ok').update(on='1', off='1.0')
        for kind in ('requires', 'protect'):
            for r in config[kind]:
                r['when'] = [c for c in r['when'] if c.get('reading') != 'ibf_ok']
            config[kind] = [r for r in config[kind] if r['when']]
        with self.assertRaises(service.SlowControlError):
            self.m.update(self.cdaq['id'], {'config': config})


class PageEleven(Trips):
    def test_a_channel_named_by_rules_is_kept_with_its_name(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config.pop('requires'); config.pop('protect')               # as the Channels dialog saves
        config['outputs'] = [o for o in config['outputs'] if o['id'] != 'bypass_valve']
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertTrue(str(e.exception).startswith('Bypass valve is named by cDAQ: the '), str(e.exception))

    def test_a_load_names_the_rules_device_only(self):
        setup = copy.deepcopy(self.setup)
        setup['devices'].append({'label': 'Turbo', 'driver': 'pfeiffer_turbo', 'port': 'sim:pfeiffer_turbo:1'})
        setup['devices'][0]['config']['protect'][1]['when'].append({'device': 'Turbo', 'reading': 'state', 'above': 1})
        with self.assertRaises(service.SlowControlError) as e:
            setups.load(self.m, setup, simulated=True)
        self.assertTrue(str(e.exception).startswith('cDAQ: the trip of'), str(e.exception))

    def test_a_file_naming_a_device_twice_says_so(self):
        setup = copy.deepcopy(self.setup)
        setup['devices'].append(dict(copy.deepcopy(setup['devices'][-1]), label=setup['devices'][-1]['label'].lower()))
        with self.assertRaises(service.SlowControlError) as e:
            setups.load(self.m, setup, simulated=True)
        self.assertIn('names', str(e.exception))
        self.assertIn('twice', str(e.exception))


class RoundSixteen(Trips):
    def test_a_watchdog_rule_blocks_no_other_save(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['watchdog_s'] = 5
        config['protect'][0]['when'].append({'reading': 'watchdog', 'is': 'Expired'})
        self.m.update(self.cdaq['id'], {'config': config, 'poll_s': 1})
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['protect'][1]['lost_s'] = 20
        self.m.update(self.cdaq['id'], {'config': config})
        config.pop('requires'); config.pop('protect')
        config['read_only'] = True
        self.m.update(self.cdaq['id'], {'config': config})

    def test_hiding_an_input_rules_name_is_refused_with_its_name(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config.pop('requires'); config.pop('protect')
        next(i for i in config['inputs'] if i['id'] == 'ibf_ok')['show'] = False
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertTrue(str(e.exception).startswith('IBF OK is named by'), str(e.exception))

    def one_switch_stored(self, side, rule):
        cdaq = self.m.get(self.cdaq['id'])
        config = copy.deepcopy(cdaq['config'])
        venting = next(o for o in config['outputs'] if o['id'] == 'venting_valve')
        venting['feedback'] = {k: v for k, v in venting['feedback'].items() if k == side}
        config['protect'][0]['when'] = [rule]
        self.m.devices = [dict(cdaq, config=config) if d['id'] == cdaq['id'] else d for d in self.m.devices]
        self.poll()

    def test_a_stored_rule_on_the_missing_side_is_false_while_the_other_side_shows(self):
        self.one_switch_stored('off', {'reading': 'venting_valve', 'is': 'Open'})
        self.open_cryo()
        self.check(1)
        self.check(11)
        self.assertEqual(self.value('cryo_valve'), 'Open')      # Closed shows: surely not Open

    def test_a_number_in_error_is_not_known(self):
        from app.readers.slow_control import interlocks
        cdaq = self.m.get(self.cdaq['id'])
        self.poll()
        self.m.runtime[cdaq['id']].values['inlet_i2'] = {'value': None, 'status': 'error', 'text': 'Wire broken',
                                                         'at': self.m.clock()}
        self.assertIsNone(interlocks.holds(self.m, cdaq, {'reading': 'inlet_i2', 'is': 0}))


class PageTwelve(Trips):
    def test_an_own_relay_without_switches_is_not_measured(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config['requires'].append({'action': 'cryo_valve_on', 'when': [{'reading': 'inlet_valve', 'is': 'Open'}]})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('Inlet valve is not measured', str(e.exception))
        tests = {r['id']: r['test'] for r in self.m.describe(self.m.get(self.cdaq['id']))['readings']}
        self.assertEqual((tests['inlet_valve'], tests['venting_valve'], tests['inlet_i2']), (None, 'word', 'number'))

    def test_a_word_test_on_a_number_cannot_be_told_but_a_number_is(self):
        from app.readers.slow_control import interlocks
        cdaq = self.m.get(self.cdaq['id'])
        self.poll()
        self.assertIsNone(interlocks.holds(self.m, cdaq, {'device': 'Maxi Gauge', 'reading': 'p1', 'is_not': 'low'}))
        self.assertIsNotNone(interlocks._check(self.m, cdaq, {'device': 'Maxi Gauge', 'reading': 'p1', 'is_not': 'low'}))
        self.assertIsNotNone(interlocks.holds(self.m, cdaq, {'reading': 'inlet_i2', 'is_not': 0}))

    def test_a_channel_another_device_names_is_kept_with_its_name(self):
        cryo = next(d for d in self.m.devices if d['label'] == 'Cryopump')
        rtd = self.m.get(self.cdaq['id'])['config']['rtds'][0]
        self.m.update(cryo['id'], {'config': {'requires': [
            {'action': 'cool_down', 'when': [{'device': 'cDAQ', 'reading': rtd['id'], 'below': 30}]}]}})
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config.pop('requires'); config.pop('protect')
        config['rtds'] = [r for r in config['rtds'] if r['id'] != rtd['id']]
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertTrue(str(e.exception).startswith(f"{rtd['label']} is named by Cryopump: the interlock of"),
                        str(e.exception))


class RoundSeventeen(Trips):
    def test_a_venting_valve_stuck_closed_while_driven_open_closes_the_bypass(self):
        self.assertTrue(self.act('bypass_valve_on', 'Bypass valve')['ok'])
        self.check()
        self.chassis.writes.clear()
        self.chassis.follows.pop('Mod2/port0/line1', None)
        self.chassis.follow = lambda mapping: None
        # Its relay asked open, its switches still say Closed: it may open any moment.
        self.chassis.lines.update({'Mod2/port0/line1': True, 'Mod1/port0/line2': False, 'Mod1/port0/line3': True})
        self.check()
        self.assertIn(('Mod2/port0/line2', False), self.chassis.writes)


class RoundEighteen(Trips):
    def test_a_stored_rule_on_another_devices_relay_is_judged(self):
        from app.readers.slow_control import interlocks
        other = copy.deepcopy(self.m.get(self.cdaq['id']))
        other.update(id='b0000002', label='cDAQ B', port='sim:ni_cdaq:6')
        cond = {'device': 'cDAQ', 'reading': 'inlet_valve', 'is': 'Closed'}
        self.poll()
        word = self.value('inlet_valve')
        self.assertIsNotNone(interlocks.holds(self.m, other, dict(cond, **{'is': word})))

class PageFifteen(Trips):
    def test_a_relay_its_own_rules_name_is_kept_with_its_name(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        config.pop('requires'); config.pop('protect')
        config['outputs'] = [o for o in config['outputs'] if o['id'] != 'tetramm_power']
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertTrue(str(e.exception).startswith('TetrAMM power is named by cDAQ: the '), str(e.exception))

    def test_a_must_not_refusal_says_what_it_is(self):
        from app.readers.slow_control import interlocks
        self.poll()
        cdaq = self.m.get(self.cdaq['id'])
        text = interlocks._check(self.m, cdaq, {'reading': 'venting_valve', 'is_not': 'Closed'})
        self.assertIn('(it is Closed)', text)


class RoundTwentyOne(Trips):
    def setUp(self):
        import time as real_time
        self.now = [0.0]                    # the test clock from the first read on
        patch = mock.patch.object(real_time, 'monotonic', lambda: 1e6 + self.now[0])   # travel on the test clock
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def test_a_valve_stuck_open_after_a_trip_is_said_with_a_long_travel(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        next(o for o in config['outputs'] if o['id'] == 'cryo_valve')['travel_s'] = 10
        self.m.update(self.cdaq['id'], {'config': config})
        self.poll()
        self.open_cryo_slow()
        self.chassis.follows.pop('Mod2/port0/line0', None)
        self.chassis.follow = lambda mapping: None              # stuck open: its switches stay
        self.vacuum(False)
        for _ in range(40):
            self.check(1)
        self.assertTrue(any('did not reach closed' in t for t in self.told), self.told)

    def open_cryo_slow(self):
        self.assertTrue(self.act('cryo_valve_on', 'Cryo valve')['ok'])
        for _ in range(12):
            self.check(1)
        self.assertEqual(self.value('cryo_valve'), 'Open')
        self.chassis.writes.clear()

    def open_only_venting(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        venting = next(o for o in config['outputs'] if o['id'] == 'venting_valve')
        venting['feedback'] = {'on': venting['feedback']['on']}
        venting['travel_s'] = 10
        for r in config['protect']:
            for c in r['when']:
                if c.get('reading') == 'venting_valve':
                    c.pop('is_not', None)
                    c['is'] = 'Open'
        self.m.update(self.cdaq['id'], {'config': config})
        for _ in range(11):                 # just read: held for its travel time
            self.check(1)

class RoundTwentyTwo(Trips):
    """Real travel times (10 s) on the test clock."""

    def setUp(self):
        import time as real_time
        self.now = [0.0]                    # the test clock from the first read on
        patch = mock.patch.object(real_time, 'monotonic', lambda: 1e6 + self.now[0])
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def configure(self, open_only=()):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        for o in config['outputs']:
            if o['id'] in ('cryo_valve', 'venting_valve', 'bypass_valve'):
                o['travel_s'] = 10
                if o['id'] in open_only:
                    o['feedback'] = {'on': o['feedback']['on']}
        for group in (config['requires'], config['protect']):
            for r in group:
                for c in r['when']:
                    if c.get('reading') in open_only:
                        if c.get('is') == 'Closed':
                            c.pop('is')
                            c['is_not'] = 'Open'
                        elif c.get('is_not') == 'Closed':
                            c.pop('is_not')
                            c['is'] = 'Open'
        self.m.update(self.cdaq['id'], {'config': config})
        self.chassis.lines['Mod1/port0/line15'] = True     # IBF OK: venting refused only for the valve
        self.run_s(11)                                      # just read: one-switch valves held for their travel

    def run_s(self, n):
        for _ in range(n):
            self.check(1)

    def closing_twice_then(self, valve, word, then, then_word, second=None):
        self.configure(open_only=(valve,) if valve != 'two' else ())
        valve = 'cryo_valve' if valve == 'two' else valve
        word = word or 'Cryo valve'
        self.assertTrue(self.act(f'{valve}_on', word)['ok'])
        self.run_s(12)
        self.assertTrue(self.act(f'{valve}_off', word)['ok'])
        self.run_s(1)
        (second or (lambda: self.act(f'{valve}_off', word)))()      # the same command again
        self.run_s(1)
        self.assertIsNone(self.value(valve))                        # still Moving
        self.assertEqual(self.m.runtime[self.cdaq['id']].values[valve]['status'], 'moving')
        with self.assertRaises(service.SlowControlError):
            self.act(then, then_word)

    def test_a_trip_closing_a_closing_valve_keeps_moving(self):
        self.closing_twice_then('two', None, 'venting_valve_on', 'Venting valve', second=lambda: self.vacuum(False))

    def test_a_second_open_keeps_moving(self):
        self.configure()
        self.assertTrue(self.act('cryo_valve_on', 'Cryo valve')['ok'])
        self.run_s(1)
        self.assertTrue(self.act('cryo_valve_on', 'Cryo valve')['ok'])
        self.run_s(1)
        self.assertEqual(self.m.runtime[self.cdaq['id']].values['cryo_valve']['status'], 'moving')

    def test_a_relay_changed_outside_then_closed_moves(self):
        self.configure()
        self.assertTrue(self.act('cryo_valve_off', 'Cryo valve')['ok'])     # a Close this server remembers
        self.run_s(12)
        self.chassis.lines['Mod2/port0/line0'] = True                      # then switched on by another program
        self.run_s(12)
        self.assertTrue(self.act('cryo_valve_off', 'Cryo valve')['ok'])
        self.run_s(1)
        self.assertEqual(self.m.runtime[self.cdaq['id']].values['cryo_valve']['status'], 'moving')

    def test_a_redundant_close_starts_no_travel(self):
        self.configure()
        self.assertTrue(self.act('venting_valve_off', 'Venting valve')['ok'])   # already closed, read back
        self.run_s(1)
        self.assertEqual(self.value('venting_valve'), 'Closed')

    def test_a_second_close_of_a_two_switch_valve_keeps_moving(self):
        self.closing_twice_then('two', None, 'venting_valve_on', 'Venting valve')

    def open_cryo_after(self, n):
        self.assertTrue(self.act('cryo_valve_on', 'Cryo valve')['ok'])
        self.run_s(n)
        self.chassis.writes.clear()

    def test_did_not_reach_counts_from_the_first_send_that_went(self):
        self.configure()
        self.open_cryo_after(12)
        act, calls = self.m.act, []

        def first_fails(*a, **k):
            calls.append(1)
            if k.get('protective') and len([c for c in calls]) == 1:
                raise service.SlowControlError('a write that failed')
            return act(*a, **k)
        with mock.patch.object(self.m, 'act', side_effect=first_fails):
            self.vacuum(False)
            self.run_s(22)
        self.assertEqual(self.value('cryo_valve'), 'Closed')
        self.assertFalse(any('did not reach' in t for t in self.told), self.told)


class RoundTwentySeven(Trips):
    def judged(self, value, status, test):
        from app.readers.slow_control import interlocks
        self.poll()
        gauge = next(d for d in self.m.devices if d['label'] == 'Maxi Gauge')
        self.m.runtime[gauge['id']].values['p2'] = {'value': value, 'status': status, 'at': self.m.clock()}
        return interlocks.holds(self.m, self.m.get(self.cdaq['id']), dict({'device': 'Maxi Gauge', 'reading': 'p2'}, **test))

    def test_past_the_end_of_its_range_a_gauge_decides_only_what_it_can(self):
        # Over range at a top of 0.01: above 0.005 surely, above 0.02 not known (never "surely not").
        self.assertIs(self.judged(0.01, 'overrange', {'above': 0.005}), True)
        self.assertIsNone(self.judged(0.01, 'overrange', {'above': 0.02}))
        self.assertIs(self.judged(0.01, 'overrange', {'below': 0.005}), False)
        # Under range at a bottom of 1e-9: below 1e-8 surely, below 1e-10 not known.
        self.assertIs(self.judged(1e-9, 'underrange', {'below': 1e-8}), True)
        self.assertIsNone(self.judged(1e-9, 'underrange', {'below': 1e-10}))
        self.assertIs(self.judged(1e-9, 'underrange', {'above': 1e-8}), False)


class RoundTwentyEight(Trips):
    def test_a_number_that_is_not_one_cannot_be_told(self):
        from app.readers.slow_control import interlocks
        self.poll()
        gauge = next(d for d in self.m.devices if d['label'] == 'Maxi Gauge')
        cdaq = self.m.get(self.cdaq['id'])
        for nan in (float('nan'), float('inf')):
            self.m.runtime[gauge['id']].values['p1'] = {'value': nan, 'status': 'ok', 'at': self.m.clock()}
            for test in ({'above': 0.01}, {'below': 0.01}):
                self.assertIsNone(interlocks.holds(self.m, cdaq, dict({'device': 'Maxi Gauge', 'reading': 'p1'}, **test)))

    def test_a_pump_status_not_read_cannot_be_told(self):
        from app.readers.slow_control import interlocks
        self.poll()
        pump = next(d for d in self.m.devices if d['label'] == 'Scroll pump')
        self.m.runtime[pump['id']].values['state'] = {'value': None, 'status': 'error', 'text': 'Status not read',
                                                       'at': self.m.clock()}
        cdaq = self.m.get(self.cdaq['id'])
        for test in ({'is_not': 'running'}, {'is_not': 'stopped'}, {'is': 'running'}):
            self.assertIsNone(interlocks.holds(self.m, cdaq, dict({'device': 'Scroll pump', 'reading': 'state'}, **test)))
        # A valve moving is still surely not a clean side.
        self.m.runtime[cdaq['id']].values['venting_valve'] = {'value': None, 'status': 'moving', 'text': 'Moving',
                                                              'at': self.m.clock()}
        self.assertIs(interlocks.holds(self.m, cdaq, {'reading': 'venting_valve', 'is_not': 'Closed'}), True)

    def test_a_damaged_pump_reply_is_never_stopped(self):
        from app.readers.slow_control import edwards

        class Link:
            def __init__(self, replies):
                self.replies = replies
        for cls, key, reply in ((edwards.NXDS, '?V802', '=V802 1500;0\x8b0B;0000;0000;0000'),
                                (edwards.NXDS, '?V802', '=V802 1500'),
                                (edwards.NEXT, '?V852', '=V852 15\x8b0;000A')):
            replies = {key: reply, '?V808': '=V808 30;30', '?V859': '=V859 30;30'}
            with mock.patch.object(edwards, 'query', lambda link, q: replies.get(q, '').split(' ', 1)[-1]):
                state = cls(Link(replies), None, {}).read()['state']
            self.assertEqual(state['status'], 'error', (cls.__name__, reply, state))


class OneSwitch(Trips):
    """A valve with one end switch is shown and switched, never tested by a rule."""

    def one_switch(self, valve, side='on', rules=None):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        o = next(x for x in config['outputs'] if x['id'] == valve)
        o['feedback'] = {side: o['feedback'][side]}
        for kind in ('requires', 'protect'):
            for r in config[kind]:
                r['when'] = [c for c in r['when'] if c.get('reading') != valve]
            config[kind] = [r for r in config[kind] if r['when']]
        if rules:
            rules(config)
        self.m.update(self.cdaq['id'], {'config': config})
        self.poll()
        return config

    def test_no_rule_may_test_it(self):
        self.one_switch('venting_valve')
        for kind, cond in (('requires', {'reading': 'venting_valve', 'is_not': 'Open'}),
                           ('protect', {'reading': 'venting_valve', 'is': 'Open'})):
            config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
            config[kind][0]['when'].append(cond)
            with self.assertRaises(service.SlowControlError) as e:
                self.m.update(self.cdaq['id'], {'config': config})
            self.assertIn('needs both end switches', str(e.exception))
        tests = {r['id']: r['test'] for r in self.m.describe(self.m.get(self.cdaq['id']))['readings']}
        self.assertIsNone(tests['venting_valve'])
        self.assertEqual(tests['cryo_valve'], 'word')

    def test_another_devices_rule_may_not_test_it(self):
        self.one_switch('venting_valve')
        other = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        other['protect'][0]['when'].append({'device': 'cDAQ', 'reading': 'venting_valve', 'is': 'Open'})
        with self.assertRaises(service.SlowControlError) as e:
            self.m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:5', 'label': 'cDAQ B', 'config': other},
                       probe=False)
        self.assertIn('only one end switch', str(e.exception))

    def test_two_valves_on_one_switch_are_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        cryo = next(x for x in config['outputs'] if x['id'] == 'cryo_valve')
        venting = next(x for x in config['outputs'] if x['id'] == 'venting_valve')
        venting['feedback'] = dict(venting['feedback'], on=cryo['feedback']['on'])
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('share the end switch', str(e.exception))

    def test_another_devices_stored_interlock_on_it_says_refused(self):
        from app.readers.slow_control import interlocks
        self.assertTrue(interlocks.spared_note('Scroll pump: the interlock of Stop: cDAQ: Inlet valve has only one '
                                               'end switch').endswith('(refused)'))
        self.assertIn('lost wait', interlocks.spared_note('cDAQ B: the trip of Bypass valve: Close: cDAQ: Inlet valve '
                                                          'has only one end switch'))

    def test_two_switches_on_one_input_are_refused(self):
        config = copy.deepcopy(self.m.get(self.cdaq['id'])['config'])
        o = next(x for x in config['outputs'] if x['id'] == 'venting_valve')
        o['feedback'] = {'on': o['feedback']['on'], 'off': o['feedback']['on']}
        with self.assertRaises(service.SlowControlError) as e:
            self.m.update(self.cdaq['id'], {'config': config})
        self.assertIn('one input', str(e.exception))

    def test_it_is_shown(self):
        self.one_switch('venting_valve')
        self.assertEqual(self.value('venting_valve'), None)
        self.assertEqual(self.m.runtime[self.cdaq['id']].values['venting_valve']['text'], 'Not open')
        self.chassis.lines['Mod2/port0/line1'] = True                # opened (by hand): its switch says Open
        self.check()
        self.assertEqual(self.value('venting_valve'), 'Open')

    def test_a_trip_on_it_is_confirmed_released(self):
        self.one_switch('cryo_valve')
        self.open_cryo_one_switch()
        self.vacuum(False)
        for _ in range(15):
            self.check(1)
        t = self.trips()['cryo_valve_off']
        self.assertTrue(t['tripped'])
        self.assertTrue(t['released'], t)
        self.assertFalse(any('did not reach' in x for x in self.told), self.told)

    def open_cryo_one_switch(self):
        self.assertTrue(self.act('cryo_valve_on', 'Cryo valve')['ok'])
        self.check()
        self.assertEqual(self.value('cryo_valve'), 'Open')
        self.chassis.writes.clear()


class Upgrade(unittest.TestCase):
    """A setup stored by an older version still loads; one that cannot is never erased."""

    def setUp(self):
        fresh()
        import tempfile
        self.dir = tempfile.mkdtemp(prefix='sc-upgrade-')
        self.path = os.path.join(self.dir, 'slow_control.json')
        with open(SETUP_12C12C) as f:
            self.setup = json.load(f)

    def stored(self, devices, **more):
        with open(self.path, 'w') as f:
            json.dump(dict({'devices': devices}, **more), f)
        m = service.Manager(path=self.path, write_metrics=lambda p: None)
        return m

    def test_another_devices_old_word_is_spared_said_and_blocks_nothing(self):
        cdaq = copy.deepcopy(self.setup['devices'][0])
        other = copy.deepcopy(cdaq)
        other.update(id='b0000001', label='cDAQ B', port='sim:ni_cdaq:9')
        other['config']['protect'][1]['when'].append({'device': 'cDAQ', 'reading': 'ibf_ok', 'is_not': 'Good'})
        m = self.stored([cdaq, other] + self.setup['devices'][1:])
        self.assertEqual(len(m.devices), 5)
        self.assertTrue(any('Good' in n for n in m.grandfathered.get('b0000001', {}).values()), m.grandfathered)
        m.update(m.devices[0]['id'], {'config': copy.deepcopy(m.devices[0]['config'])})   # unrelated: saved

    def test_a_rename_keeps_the_old_conditions_naming_it(self):
        cdaq = copy.deepcopy(self.setup['devices'][0])
        other = copy.deepcopy(cdaq)
        other.update(id='b0000001', label='cDAQ B', port='sim:ni_cdaq:9')
        other['config']['protect'][1]['when'].append({'device': 'cDAQ', 'reading': 'ibf_ok', 'is_not': 'Good'})
        m = self.stored([cdaq, other] + self.setup['devices'][1:])
        m.update(m.devices[0]['id'], {'label': 'cDAQ A'})
        self.assertEqual(len(m.grandfathered['b0000001']), 1)
        m.update(m.devices[0]['id'], {'config': copy.deepcopy(m.devices[0]['config'])})   # unrelated: saved

    def test_rules_naming_a_device_not_loaded_are_spared_and_it_stays_in_the_file(self):
        devices = copy.deepcopy(self.setup['devices'])
        gauge = next(d for d in devices if d['label'] == 'Maxi Gauge')
        gauge['driver'] = 'no_such_driver'
        m = self.stored(devices)
        self.assertEqual([d['label'] for d in m.unloaded], ['Maxi Gauge'])
        notes = [n for keys in m.grandfathered.values() for n in keys.values()]
        self.assertTrue(any('Maxi Gauge' in n for n in notes), notes)
        m.update(m.devices[0]['id'], {'config': copy.deepcopy(m.devices[0]['config'])})   # unrelated: saved
        from app.readers.slow_control import interlocks
        self.assertTrue(interlocks.rules_naming_label(m, 'Maxi Gauge'))   # so it is not taken out

    def test_an_old_word_test_on_a_number_is_said_and_blocks_nothing(self):
        cdaq = copy.deepcopy(self.setup['devices'][0])
        cdaq['config']['requires'].append({'action': 'cryo_valve_on', 'when': [{'reading': 't1', 'is_not': 'cold'}]})
        m = self.stored([cdaq] + self.setup['devices'][1:])
        notes = [n for keys in m.grandfathered.values() for n in keys.values()]
        self.assertTrue(any('"cold"' in n for n in notes), notes)
        for lost in (20, 30):                                       # other rules saved, twice
            config = copy.deepcopy(m.devices[0]['config'])
            config['protect'][1]['lost_s'] = lost
            m.update(m.devices[0]['id'], {'config': config})
        m.update(m.devices[1]['id'], {'poll_s': 3})                 # and another device
        config['protect'][1]['lost_s'] = 40
        m.update(m.devices[0]['id'], {'config': config})
        notes = [n for keys in m.grandfathered.values() for n in keys.values()]
        self.assertTrue(any('number' in n for n in notes), notes)

    def test_a_setup_with_an_old_word_is_saved_and_loaded_back(self):
        cdaq = copy.deepcopy(self.setup['devices'][0])
        cdaq['config']['protect'][1]['when'].append({'reading': 'ibf_ok', 'is_not': 'Good'})
        m = self.stored([cdaq] + self.setup['devices'][1:])
        setups.load(m, setups.export(m))
        self.assertIn({'reading': 'ibf_ok', 'is_not': 'Good'}, m.devices[0]['config']['protect'][1]['when'])

    def test_equal_waits_of_merged_trips_are_one_wait(self):
        cdaq = copy.deepcopy(self.setup['devices'][0])
        cdaq['config']['protect'][1]['lost_s'] = 10
        cdaq['config']['protect'].append(dict(copy.deepcopy(cdaq['config']['protect'][1]), lost_s=10.0))
        m = self.stored([cdaq] + self.setup['devices'][1:])
        said = [n for n in m.load_notes if 'made one' in n]
        self.assertTrue(said and 'lost reading now' not in said[0] and 'Bypass valve: Close' in said[0], m.load_notes)

    def test_a_stored_rule_on_a_one_switch_valve_is_kept_and_said(self):
        cdaq = copy.deepcopy(self.setup['devices'][0])
        venting = next(o for o in cdaq['config']['outputs'] if o['id'] == 'venting_valve')
        venting['feedback'] = {'on': venting['feedback']['on']}
        m = self.stored([cdaq] + self.setup['devices'][1:])
        self.assertEqual([d['label'] for d in m.unloaded], [])                    # the chassis loads
        notes = [n for keys in m.grandfathered.values() for n in keys.values()]
        self.assertTrue(any('only one end switch' in n and 'lost wait' in n for n in notes), notes)
        config = copy.deepcopy(m.devices[0]['config'])
        config['protect'][1]['lost_s'] = 20
        m.update(m.devices[0]['id'], {'config': config})                          # other rules saved

    def test_two_trips_on_one_output_become_one_and_old_words_load(self):
        cdaq = copy.deepcopy(self.setup['devices'][0])
        cdaq['config']['protect'].append({'action': 'cryo_valve_off', 'lost_s': 5,
                                          'when': [{'reading': 'ibf_ok', 'is': 'Not OK'}], 'message': 'IBF.'})
        cdaq['config']['protect'][1]['when'].append({'reading': 'ibf_ok', 'is_not': 'Good'})
        cdaq['config']['requires'].append({'action': 'venting_valve_off', 'when': [{'reading': 'ibf_ok', 'is': 'OK'}]})
        cdaq['config']['requires'].append({'action': 'bypass_valve_on', 'when': [{'reading': 'ibf_ok', 'is_not': 'Good'}]})
        m = self.stored([cdaq] + self.setup['devices'][1:])
        self.assertEqual([d['label'] for d in m.devices], ['cDAQ', 'Maxi Gauge', 'Scroll pump', 'Cryopump'])
        config = m.devices[0]['config']
        cryo = [r for r in config['protect'] if r['action'] == 'cryo_valve_off']
        self.assertEqual(len(cryo), 1)
        self.assertEqual(cryo[0]['lost_s'], 5.0)
        self.assertIn({'reading': 'ibf_ok', 'is': 'Not OK'}, cryo[0]['when'])
        # An old word: kept as written (the file is not rewritten), judged "cannot be
        # told" (the interlock refuses, the trip fires after its lost wait); said.
        bypass = [r for r in config['protect'] if r['action'] == 'bypass_valve_off'][0]
        self.assertIn({'reading': 'ibf_ok', 'is_not': 'Good'}, bypass['when'])
        held = [r for r in config['requires'] if r['action'] == 'bypass_valve_on'][0]
        self.assertEqual(held['when'][0], {'reading': 'ibf_ok', 'is_not': 'Good'})
        self.assertTrue(any('Good' in n for keys in m.grandfathered.values() for n in keys.values()), m.grandfathered)
        from app.readers.slow_control import interlocks
        m.runtime[m.devices[0]['id']].values['ibf_ok'] = {'value': 'OK', 'status': 'ok'}
        m.runtime[m.devices[0]['id']].last_ok = m.clock()
        m.runtime[m.devices[0]['id']].connected = True
        m.devices[0]['enabled'] = True
        self.assertIsNone(interlocks.holds(m, m.devices[0], {'reading': 'ibf_ok', 'is_not': 'Good'}))
        self.assertIn('not a state', interlocks._check(m, m.devices[0], {'reading': 'ibf_ok', 'is_not': 'Good'}))

    def test_a_device_not_loaded_keeps_its_name_port_and_latch(self):
        bad = dict(copy.deepcopy(self.setup['devices'][0]), id='cdaq1', config={'outputs': 'nonsense'})
        m = self.stored([bad] + self.setup['devices'][1:], trips={'cdaq1': {'cryo_valve_off': {'at': 1.0, 'why': 'x'}}})
        with self.assertRaises(service.SlowControlError):
            m.add({'driver': 'ni_cdaq', 'port': 'daqmx:192.168.100.44', 'label': 'Other',
                   'config': {'outputs': []}}, probe=False)
        with self.assertRaises(service.SlowControlError):
            m.add({'driver': 'pfeiffer_tpg256', 'port': 'sim:pfeiffer_tpg256:9', 'label': 'cDAQ'}, probe=False)
        with mock.patch.object(protection.Guard, '_announce') as told:
            m.guard.check_all()
        self.assertIn('cdaq1', m.guard.latched())
        self.assertTrue(any('not loaded' in str(c) for c in told.call_args_list))

    def test_a_device_that_cannot_load_is_kept_in_the_file(self):
        bad = dict(copy.deepcopy(self.setup['devices'][0]), config={'outputs': 'nonsense'})
        m = self.stored([bad] + self.setup['devices'][1:])
        self.assertEqual([d['label'] for d in m.devices], ['Maxi Gauge', 'Scroll pump', 'Cryopump'])
        self.assertIn('not loaded', m.load_error)
        m.update(m.devices[0]['id'], {'poll_s': 3})                 # any save
        m.guard.check_all()
        with open(self.path) as f:
            kept = json.load(f)['devices']
        self.assertEqual(kept[-1]['config'], {'outputs': 'nonsense'})
        self.assertEqual(len(kept), 4)


class Watchdog(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_a_silent_server_lets_the_chassis_release_its_relays(self):
        chassis = daqmx.simulated('sim:ni_cdaq:1')
        chassis.lines.update({'Mod2/port0/line0': True, 'Mod2/port0/line3': True})
        chassis.watchdog(0.4, ['Mod2/port0/line0', 'Mod2/port0/line3'])
        for _ in range(6):                                     # alive: reads keep it fed
            chassis.read_lines(['Mod1/port0/line0'])
            time.sleep(0.1)
        self.assertFalse(chassis.watchdog_expired())
        time.sleep(0.8)                                        # the server went silent
        self.assertTrue(chassis.watchdog_expired())
        self.assertEqual((chassis.lines['Mod2/port0/line0'], chassis.lines['Mod2/port0/line3']), (False, False))
        with self.assertRaises(daqmx.DeviceError):
            chassis.write_line('Mod2/port0/line0', True)
        chassis.clear_watchdog()
        chassis.write_line('Mod2/port0/line0', True)
        chassis.close()

    def test_closing_on_purpose_disarms_it(self):
        chassis = daqmx.simulated('sim:ni_cdaq:1')
        chassis.lines['Mod2/port0/line0'] = True
        chassis.watchdog(0.3, ['Mod2/port0/line0'])
        chassis.close()
        time.sleep(0.6)
        self.assertFalse(chassis.watchdog_expired())
        self.assertTrue(chassis.lines['Mod2/port0/line0'])

    def test_the_setup_arms_it_over_every_relay_and_shows_it(self):
        m = service.Manager(path=os.devnull + '.x', write_metrics=lambda p: None)
        m._save = lambda: None
        d = m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:1', 'label': 'cDAQ', 'poll_s': 1,
                   'config': dict(copy.deepcopy(VALVES), watchdog_s=5)}, probe=False)
        m.running = True
        m._start_device(m.get(d['id']))
        time.sleep(0.3)
        chassis = daqmx.simulated('sim:ni_cdaq:1')
        self.assertEqual(chassis.wd_timeout, 5.0)
        self.assertEqual(sorted(chassis.wd_lines), ['Mod2/port0/line1', 'Mod2/port0/line2', 'Mod2/port0/line3'])
        self.assertEqual(m.runtime[d['id']].values['watchdog']['value'], 'OK')
        self.assertIn('watchdog_clear', [a.id for a in m._specs(m.get(d['id'])).actions()])
        m.stop()

    def test_its_time_fits_the_reads_and_it_is_off_by_default(self):
        m = service.Manager(path=os.devnull + '.x', write_metrics=lambda p: None)
        m._save = lambda: None
        with self.assertRaises(service.SlowControlError):
            m.add({'driver': 'ni_cdaq', 'port': 'sim:ni_cdaq:1', 'label': 'cDAQ', 'poll_s': 5,
                   'config': dict(copy.deepcopy(VALVES), watchdog_s=5)}, probe=False)
        cleaned = ni_cdaq.NiCDaq.check_config(VALVES)
        self.assertEqual((cleaned['watchdog_s'], cleaned['watchdog_network']), (0.0, False))
        for bad in (1, 61, 'yes', True):
            with self.subTest(bad), self.assertRaises(ValueError):
                ni_cdaq.NiCDaq.check_config(dict(copy.deepcopy(VALVES), watchdog_s=bad))

    def test_the_real_link_arms_releases_on_purpose_and_only_watches_the_network_when_asked(self):
        import sys
        import types
        from tests.test_slow_control_cdaq import FakeNi
        ni = FakeNi()
        made = []

        class Task:
            def __init__(self, device, timeout):
                self.device, self.timeout, self.states, self.net, self.closed = device, timeout, None, None, False
                self.expired = False
                made.append(self)

            def cfg_watchdog_do_expir_states(self, states):
                self.states = states

            @property
            def expir_trig_trig_on_network_conn_loss(self):
                return self.net

            @expir_trig_trig_on_network_conn_loss.setter
            def expir_trig_trig_on_network_conn_loss(self, v):
                self.net = v

            def start(self):
                pass

            def reset_timer(self):
                pass

            def close(self):
                self.closed = True

        modules = dict(ni.modules, **{
            'nidaqmx.system.watchdog': types.SimpleNamespace(WatchdogTask=lambda name, timeout: Task(name, timeout)),
            'nidaqmx.types': types.SimpleNamespace(DOExpirationState=lambda physical_channel, expiration_state:
                                                   (physical_channel, expiration_state)),
            'nidaqmx.constants': types.SimpleNamespace(**vars(ni.modules['nidaqmx.constants']),
                                                       Level=types.SimpleNamespace(LOW='low'))})
        with mock.patch.dict(sys.modules, modules):
            link = daqmx.open_link('daqmx:192.168.100.44')
            link.watchdog(5, ['Mod2/port0/line0'])
            self.assertEqual(made[0].states, [('cDAQ9185-1F00Mod2/port0/line0', 'low')])
            self.assertIsNone(made[0].net)                     # the network is not watched
            link.watchdog(5, ['Mod2/port0/line0'], network=True)
            self.assertTrue(made[0].closed)
            self.assertTrue(made[1].net)
            link.close()
            self.assertTrue(made[1].closed)
            self.assertFalse([c for c in ni.calls if c[0] == 'write'])


if __name__ == '__main__':
    unittest.main()
