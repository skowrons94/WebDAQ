"""
Slow control: gauges and pumps on serial ports.

The drivers are run against the simulators, which speak each device's own
protocol (and the checksums are the manuals' own examples). The manager
reads, keeps, stores and refuses as it says; the routes follow the roles.
"""

import os
import time
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment

from app.readers.slow_control import (edwards, leybold_cryo, pfeiffer_gauge, pfeiffer_turbo, registry,
                                       simulators, transport)
from app.readers.slow_control.base import DeviceRefused


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def link(key):
    # A simulated port opens once at a time, like a real one: the test's
    # previous handle on it is closed first.
    name = f'sim:{key}:1'
    old = simulators._open.get(name)
    if old is not None:
        old.close()
    return transport.open_link(name, registry.get(key).serial)


class Protocols(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
        transport.forget_all()

    def test_the_leybold_checksum_is_the_manuals(self):
        # 300373558_002_C2 p.48: "e" -> "T", "P07S1" -> "k".
        self.assertEqual(leybold_cryo.checksum('e'), 'T')
        self.assertEqual(leybold_cryo.checksum('P07S1'), 'k')
        self.assertEqual(leybold_cryo.message(7, 'S1'), b'$P07S1k\r')

    def test_the_pfeiffer_telegram(self):
        t = pfeiffer_turbo.telegram(1, 0, 309, '=?')
        self.assertEqual(t[:12], b'0010030902=?')
        self.assertEqual(t[12:15].decode(), pfeiffer_turbo.checksum('0010030902=?'))

    def test_every_driver_finds_its_device_and_reads_it(self):
        for key, cls in registry.drivers().items():
            info = cls.probe(link(key))
            self.assertTrue(info, key)
            driver = cls(link(key), info=info)
            read = driver.read()
            self.assertEqual(set(read), {r.id for r in driver.readings()}, key)

    def test_a_driver_does_not_take_another_devices_port(self):
        # Serial ports only: a cDAQ chassis is not looked for (test_slow_control_cdaq).
        serial = [k for k, c in registry.drivers().items() if c.link_kind == 'serial']
        for key, cls in registry.drivers().items():
            for other in serial:
                if other == key:
                    continue
                self.assertIsNone(cls.probe(link(other)), f'{key} on {other}')

    def test_gauge_statuses_and_switching(self):
        info = pfeiffer_gauge.TPG256.probe(link('pfeiffer_tpg256'))
        gauge = pfeiffer_gauge.TPG256(link('pfeiffer_tpg256'), info=info)
        read = gauge.read()
        self.assertEqual(read['p5']['status'], 'no_sensor')
        self.assertIsNone(read['p5']['value'])
        self.assertEqual(read['p2']['status'], 'overrange')       # cold cathode at atmosphere
        self.assertEqual(gauge.act('gauge2_off', {}), 'Gauge 2 off.')
        self.assertEqual(gauge.read()['p2']['status'], 'off')
        with self.assertRaises(DeviceRefused):
            gauge.act('gauge1_off', {})                          # a Pirani cannot be switched

    def test_pumps_spin_up_and_the_vacuum_follows(self):
        nxds = edwards.NXDS(link('edwards_nxds'))
        self.assertEqual(nxds.read()['state']['value'], 'stopped')
        turbo = pfeiffer_turbo.HiPace(link('pfeiffer_turbo'))
        with self.assertRaises(DeviceRefused):
            turbo.act('start', {})                                # fore line at atmosphere
        nxds.act('start', {})
        self.clock.t += 5
        self.assertEqual(nxds.read()['state']['value'], 'running')
        self.clock.t += 60
        turbo.act('start', {})
        self.clock.t += 30
        self.assertEqual(turbo.read()['state']['value'], 'running')
        self.clock.t += 120
        self.assertLess(simulators.world().chamber, 1e-4)
        nxds.act('stop', {})
        self.clock.t += 1
        self.assertEqual(nxds.read()['state']['value'], 'stopping')

    def test_the_cryopump(self):
        cryo = leybold_cryo.CoolDrive(link('leybold_cryo'))
        self.assertEqual(cryo.read()['state']['value'], 'off')
        with self.assertRaises(DeviceRefused):
            cryo.act('regenerate', {})                            # no backing pump
        cryo.act('cool_down', {})
        self.clock.t += 600
        read = cryo.read()
        self.assertLess(read['t2']['value'], 20)
        self.assertEqual(read['state']['value'], 'ready')

    def test_an_edwards_refusal_says_why(self):
        sim = simulators.open_port('sim:edwards_nxds:1', edwards.NXDS.serial)
        sim.answer = lambda m: b'*C802 5\r'
        with self.assertRaisesRegex(DeviceRefused, 'front panel'):
            edwards.NXDS(transport.Link(sim, 'x')).act('start', {})


class TheManager(unittest.TestCase):
    def setUp(self):
        import tempfile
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

    def add(self, key, label=None, **extra):
        return self.m.add({'driver': key, 'port': f'sim:{key}:1', 'label': label or key, **extra})

    def test_add_read_store_and_reload(self):
        from app.readers.slow_control import service as slow_control
        gauges = self.add('pfeiffer_tpg36x', 'Chamber gauges')
        self.assertEqual(gauges['info']['model'], 'TPG362')
        self.m.poll(gauges['id'])
        device = self.m.list()[0]
        self.assertEqual(device['state'], 'ok')
        self.assertEqual([r['metric'] for r in device['readings']],
                         ['slowcontrol.chamber_gauges.gauge_1_pkr', 'slowcontrol.chamber_gauges.gauge_2_tpr'])
        self.assertEqual({p[0] for p in self.points}, {r['metric'] for r in device['readings']})
        # Renamed readings are stored under their new names.
        self.m.update(gauges['id'], {'readings': {'p1': {'label': 'Target chamber'}}})
        self.m.poll(gauges['id'])
        self.assertIn('slowcontrol.chamber_gauges.target_chamber', {p[0] for p in self.points})
        again = slow_control.Manager(path=self.m.path, clock=self.clock)
        self.assertEqual(again.list()[0]['readings'][0]['label'], 'Target chamber')

    def test_what_is_refused_when_adding(self):
        from app.readers.slow_control.service import SlowControlError
        self.add('edwards_nxds', 'Scroll')
        with self.assertRaisesRegex(SlowControlError, 'already used'):
            self.add('edwards_nxds', 'Scroll 2')
        with self.assertRaisesRegex(SlowControlError, 'is taken'):
            self.add('pfeiffer_tpg36x', 'scroll')
        with self.assertRaisesRegex(SlowControlError, 'No .* answered') as refused:
            self.m.add({'driver': 'edwards_nxds', 'port': 'sim:pfeiffer_tpg36x:1', 'label': 'Wrong'})
        # The page offers "Add anyway" on this code.
        self.assertEqual((refused.exception.status, refused.exception.code), (409, 'no_answer'))
        with self.assertRaisesRegex(SlowControlError, 'serial port'):
            self.m.add({'driver': 'edwards_nxds', 'port': '; rm -rf', 'label': 'x'})
        with self.assertRaisesRegex(SlowControlError, 'address is from'):
            self.m.add({'driver': 'pfeiffer_turbo', 'port': 'sim:pfeiffer_turbo:1', 'address': 300})
        with self.assertRaisesRegex(SlowControlError, 'read interval'):
            self.m.add({'driver': 'pfeiffer_turbo', 'port': 'sim:pfeiffer_turbo:1', 'poll_s': 0})

    def test_commands_only_to_a_device_that_answers(self):
        from app.readers.slow_control.service import SlowControlError
        pump = self.add('edwards_nxds', 'Scroll')
        with self.assertRaisesRegex(SlowControlError, 'not answered'):
            self.m.act(pump['id'], 'start', {})                   # never read yet
        self.m.poll(pump['id'])
        self.assertTrue(self.m.act(pump['id'], 'start', {}, who='ana')['ok'])
        self.assertEqual(self.m.list()[0]['last_action']['by'], 'ana')
        self.clock.t += 3 * 2 + 2                                 # three polls missed
        with self.assertRaisesRegex(SlowControlError, 'not answered'):
            self.m.act(pump['id'], 'stop', {}, confirm='Scroll')
        # Contact lost: the device is closed and read again, nothing is sent.
        self.m.poll(pump['id'])
        simulators._open['sim:edwards_nxds:1'].silent = True
        sent = []
        original = transport.Link.write
        with mock.patch.object(transport.Link, 'write', lambda s, d: (sent.append(d), original(s, d))):
            self.m.poll(pump['id'])
        self.assertEqual(self.m.list()[0]['state'], 'error')
        self.assertTrue(all(d.startswith(b'?') for d in sent), sent)

    def test_a_refusal_is_not_retried(self):
        turbo = self.add('pfeiffer_turbo', 'Turbo')
        self.m.poll(turbo['id'])
        sent = []
        original = transport.Link.write
        with mock.patch.object(transport.Link, 'write', lambda s, d: (sent.append(d), original(s, d))):
            result = self.m.act(turbo['id'], 'start', {})
        self.assertFalse(result['ok'])
        self.assertIn('not possible now', result['message'])
        self.assertEqual(len(sent), 1)

    def test_offered_to_the_alert_rules(self):
        from app.services import alarm_rules, alarm_sources
        from app.readers.slow_control import service as slow_control
        slow_control.reset_manager(self.m)
        self.addCleanup(slow_control.reset_manager, None)
        gauges = self.add('pfeiffer_tpg36x', 'Gauges')
        self.m.poll(gauges['id'])
        metric = 'slowcontrol.gauges.gauge_1_pkr'
        offered = {o['metric']: o for o in self.m.metrics_offered()}
        self.assertEqual(offered[metric]['unit'], 'mbar')
        params = alarm_rules.clean_params({'source': 'slow_control', 'metric': metric,
                                           'condition': 'above', 'threshold': 1e-3})
        self.assertEqual(params['metric'], metric)
        self.assertEqual(alarm_rules.source_label(params), 'Gauges: Gauge 1 (PKR)')
        reading = alarm_sources.read({'source': 'slow_control', 'metric': metric}, self.clock.t, None)
        self.assertGreater(reading.value, 100)
        self.assertEqual(alarm_rules.unit_of({'source': 'slow_control', 'metric': metric}), 'mbar')
        self.clock.t += 60                                        # gone quiet: "do not know"
        self.assertIsNone(alarm_sources.read({'source': 'slow_control', 'metric': metric}, self.clock.t, None))

    def test_discovery_finds_the_simulated_devices(self):
        self.add('edwards_nxds', 'Scroll')
        self.m.start_discovery(simulated=True)
        for _ in range(200):
            if self.m.discovery_status()['state'] == 'done':
                break
            time.sleep(0.02)
        status = self.m.discovery_status()
        found = {f['port']: f['driver'] for f in status['found']}
        self.assertNotIn('sim:edwards_nxds:1', found)             # in use: left alone
        self.assertEqual(found, {f'sim:{k}:1': k for k, c in registry.drivers().items()
                                 if k != 'edwards_nxds' and c.link_kind == 'serial'})

    def test_a_reading_in_stats_is_stored_and_listed(self):
        gauges = self.add('pfeiffer_tpg36x', 'Gauges')
        with mock.patch('app.readers.sink.stats') as stats_of:
            stats = stats_of.return_value
            self.m.update(gauges['id'], {'readings': {'p2': {'graphite': False, 'stats': True}}})
            stats.add_path.assert_called_once()
            self.assertEqual(stats.add_path.call_args.args[0], 'slowcontrol.gauges.gauge_2_tpr')
            reading = self.m.list()[0]['readings'][1]
            self.assertTrue(reading['graphite'] and reading['stats'])
            self.m.remove(gauges['id'])
            stats.remove_path.assert_called_once_with('slowcontrol.gauges.gauge_2_tpr')


class TheRoutes(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        from app.readers.slow_control import service as slow_control
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
        transport.forget_all()
        self.m = slow_control.reset_manager(slow_control.Manager(
            path=os.path.join('conf', 'slow_control.json'), clock=self.clock, write_metrics=lambda p: None))
        self.addCleanup(slow_control.reset_manager, None)
        self.make('ana', 'admin')
        self.make('olek', 'operator')
        self.make('vera', 'viewer')
        self.ana, self.olek, self.vera = self.login('ana'), self.login('olek'), self.login('vera')

    def test_roles(self):
        body = {'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll'}
        self.assertEqual(self.client.post('/slow_control/devices', json=body, headers=self.olek).status_code, 403)
        self.assertEqual(self.client.post('/slow_control/devices', json=body, headers=self.vera).status_code, 403)
        made = self.client.post('/slow_control/devices', json=body, headers=self.ana)
        self.assertEqual(made.status_code, 201, made.get_json())
        device = made.get_json()['id']
        self.m.poll(device)
        listed = self.client.get('/slow_control/devices', headers=self.vera).get_json()
        self.assertEqual(listed[0]['state'], 'ok')
        start = f'/slow_control/devices/{device}/actions/start'
        self.assertEqual(self.client.post(start, json={}, headers=self.vera).status_code, 403)
        done = self.client.post(start, json={}, headers=self.olek)
        self.assertEqual(done.status_code, 200, done.get_json())
        self.assertEqual(self.client.put(f'/slow_control/devices/{device}', json={'poll_s': 5},
                                         headers=self.olek).status_code, 403)
        self.assertEqual(self.client.delete(f'/slow_control/devices/{device}', headers=self.olek).status_code, 403)
        self.assertEqual(self.client.post('/slow_control/discover', json={}, headers=self.olek).status_code, 403)
        # A dangerous one carries the device's name, as the page asks it typed.
        stop = f'/slow_control/devices/{device}/actions/stop'
        bare = self.client.post(stop, json={}, headers=self.olek)
        self.assertEqual((bare.status_code, bare.get_json()['code']), (400, 'confirm'))
        self.assertEqual(self.client.post(stop, json={'confirm': 'Scroll'}, headers=self.olek).status_code, 200)
        # Recorded with who asked.
        entries = self.client.get('/audit', headers=self.ana).get_json()['entries']
        sent = [e for e in entries if e['summary'] == 'Sent "Start" to Scroll']
        self.assertTrue(sent, [e['summary'] for e in entries][:10])
        self.assertEqual(sent[0]['user'], 'olek')

    def test_drivers_ports_and_stale_refusal(self):
        drivers = self.client.get('/slow_control/drivers', headers=self.vera).get_json()
        self.assertEqual({d['key'] for d in drivers}, set(registry.drivers()))
        turbo = [d for d in drivers if d['key'] == 'pfeiffer_turbo'][0]
        self.assertEqual(turbo['address'], {'default': 1, 'min': 1, 'max': 255})
        self.assertTrue(any(a['danger'] for a in turbo['actions']))
        ports = self.client.get('/slow_control/ports?simulated=1', headers=self.vera).get_json()
        self.assertIn('sim:leybold_cryo:1', {p['port'] for p in ports})
        made = self.client.post('/slow_control/devices', headers=self.ana,
                                json={'driver': 'leybold_cryo', 'port': 'sim:leybold_cryo:1'}).get_json()
        refused = self.client.post(f"/slow_control/devices/{made['id']}/actions/cool_down", json={},
                                   headers=self.olek)
        self.assertEqual(refused.status_code, 409)
        self.assertIn('nothing was sent', refused.get_json()['message'])



class WhatTheReviewFound(unittest.TestCase):
    """Two devices on one RS-485 port, threads that stop and start, rules
    that outlive a rename, dangerous commands named, port names checked."""

    def setUp(self):
        import tempfile
        from app.readers.slow_control import service as slow_control
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
        transport.forget_all()
        self.m = slow_control.Manager(path=os.path.join(self.dir.name, 'sc.json'), clock=self.clock,
                                      write_metrics=lambda points: None)
        self.addCleanup(self.m.stop)

    def wait(self, check, seconds=6.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return True
            time.sleep(0.05)
        return False

    def state(self, device_id):
        return next(d for d in self.m.list() if d['id'] == device_id)['state']

    def test_two_devices_on_one_rs485_port_share_it(self):
        port = 'sim:pfeiffer_turbo:1'
        self.m.start()
        first = self.m.add({'driver': 'pfeiffer_turbo', 'port': port, 'label': 'Turbo A', 'address': 1,
                            'poll_s': 1})
        self.assertTrue(self.wait(lambda: self.state(first['id']) == 'ok'))
        # The port is held open by the first one's thread; the second is
        # asked through the same handle, then read through it.
        second = self.m.add({'driver': 'pfeiffer_turbo', 'port': port, 'label': 'Turbo B', 'address': 2,
                             'poll_s': 1})
        self.assertEqual(second['info']['address'], 2)
        self.assertTrue(self.wait(lambda: self.state(second['id']) == 'ok'))
        self.assertEqual(transport.references(port), 2)
        # Removing one gives its reference back; removing the other closes the port.
        self.m.remove(first['id'])
        self.assertEqual(transport.references(port), 1)
        self.assertEqual(self.state(second['id']), 'ok')
        self.m.remove(second['id'])
        self.assertEqual(transport.references(port), 0)
        self.assertFalse(simulators._open[port].is_open)

    def test_switched_off_and_on_at_once_it_is_read_again(self):
        self.m.start()
        pump = self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll', 'poll_s': 1})
        self.assertTrue(self.wait(lambda: self.state(pump['id']) == 'ok'))
        self.m.update(pump['id'], {'enabled': False})
        self.assertEqual(transport.references('sim:edwards_nxds:1'), 0)      # off: the port is given back
        self.m.update(pump['id'], {'enabled': True})
        rt = self.m.runtime[pump['id']]
        rt.last_ok = None
        self.assertTrue(self.wait(lambda: rt.last_ok is not None))
        self.assertTrue(rt.thread.is_alive() and not rt.stop.is_set())

    def test_one_failing_read_does_not_end_the_thread(self):
        self.m.start()
        original = self.m._read
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('a bug in a driver')
            return original(*args, **kwargs)

        with mock.patch.object(self.m, '_read', side_effect=flaky):
            pump = self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll',
                               'poll_s': 1})
            self.assertTrue(self.wait(lambda: len(calls) >= 2 and self.state(pump['id']) == 'ok'))
        self.assertTrue(self.m.runtime[pump['id']].thread.is_alive())

    def test_a_dangerous_command_names_its_device(self):
        from app.readers.slow_control.service import SlowControlError
        pump = self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll'})
        self.m.poll(pump['id'])
        self.assertTrue(self.m.act(pump['id'], 'start', {})['ok'])          # not dangerous
        for wrong in (None, '', 'Turbo'):
            with self.assertRaisesRegex(SlowControlError, 'device name as confirmation') as refused:
                self.m.act(pump['id'], 'stop', {}, confirm=wrong)
            self.assertEqual(refused.exception.code, 'confirm')
        self.assertTrue(self.m.act(pump['id'], 'stop', {}, confirm=' scroll ')['ok'])

    def test_no_command_on_a_link_that_failed(self):
        from app.readers.slow_control.service import SlowControlError
        pump = self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll'})
        self.m.poll(pump['id'])
        self.m.runtime[pump['id']].connected = False          # the last read failed, recently
        with self.assertRaisesRegex(SlowControlError, 'not answered'):
            self.m.act(pump['id'], 'start', {})

    def test_a_gauge_the_controller_does_not_have_reads_as_no_gauge(self):
        name = 'sim:pfeiffer_tpg36x:1'
        driver = pfeiffer_gauge.TPG36x(transport.open_link(name, pfeiffer_gauge.TPG36x.serial),
                                       info={'channels': 4})                 # a TPG 362 has two
        read = driver.read()
        self.assertEqual(read['p1']['status'], 'ok')
        self.assertEqual((read['p3']['status'], read['p4']['value']), ('no_sensor', None))

    def test_port_names(self):
        from app.readers.slow_control.service import SlowControlError, port_name_ok
        for good in ('/dev/ttyUSB0', '/dev/ttyS1', '/dev/ttyACM0', '/dev/cu.usbserial-A10K',
                     '/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A10KXYZ-if00-port0', 'COM3', 'sim:edwards_nxds:1'):
            self.assertTrue(port_name_ok(good), good)
        for bad in ('/dev/../etc/passwd', '/dev/watchdog', '/dev/sda', '/dev/tty/../../etc/shadow', '/etc/passwd',
                    'COM', '/dev/ttyUSB0 ; rm'):
            self.assertFalse(port_name_ok(bad), bad)
            with self.assertRaisesRegex(SlowControlError, 'serial port'):
                self.m.add({'driver': 'edwards_nxds', 'port': bad, 'label': 'x'})

    def test_a_port_of_a_current_monitor_is_not_taken(self):
        from app.readers.slow_control import service as slow_control
        with mock.patch.object(slow_control, '_current_monitor_ports', return_value=['/dev/ttyUSB7']):
            with self.assertRaisesRegex(slow_control.SlowControlError, 'current monitor') as refused:
                self.m.add({'driver': 'edwards_nxds', 'port': '/dev/ttyUSB7', 'label': 'x'})
        self.assertEqual(refused.exception.status, 409)

    def test_what_the_browser_testers_found(self):
        from app.readers.slow_control.service import SlowControlError
        # An unknown simulated port is refused like a real port that cannot be opened.
        with self.assertRaisesRegex(SlowControlError, 'could not be opened') as refused:
            self.m.add({'driver': 'edwards_nxds', 'port': 'sim:foo:9', 'label': 'x'})
        self.assertEqual(refused.exception.status, 409)
        # Numbers are numbers, and a serial setting the port cannot take is refused.
        for poll in (True, 0.5, 'x'):
            with self.assertRaisesRegex(SlowControlError, 'read interval'):
                self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'x', 'poll_s': poll})
        for serial in ({'baudrate': -5}, {'baudrate': 9601}, {'parity': 'X'}, {'baudrate': True}, {'speed': 1}):
            with self.assertRaises(SlowControlError):
                self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'x', 'serial': serial})
        # Never answered: "no answer", not an error of its own.
        pump = self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll',
                           'serial': {'baudrate': 19200}})
        self.assertEqual(self.state(pump['id']), 'stale')
        # A port in use is named by the device's name.
        ports = {p['port']: p for p in self.m.ports(simulated=True)}
        self.assertEqual(ports['sim:edwards_nxds:1']['in_use_by'], 'Scroll')
        # Switched off: the refusal says it as the switch does.
        self.m.update(pump['id'], {'enabled': False})
        with self.assertRaisesRegex(SlowControlError, 'Reading is off for Scroll'):
            self.m.act(pump['id'], 'start', {})

    def test_a_rule_outlives_renaming(self):
        from app.services import alarm_rules, alarm_sources
        from app.readers.slow_control import service as slow_control
        slow_control.reset_manager(self.m)
        self.addCleanup(slow_control.reset_manager, None)
        gauges = self.m.add({'driver': 'pfeiffer_tpg36x', 'port': 'sim:pfeiffer_tpg36x:1', 'label': 'Gauges'})
        self.m.poll(gauges['id'])
        # A rule written by name only takes the reading's ids.
        params = alarm_rules.clean_params({'source': 'slow_control', 'metric': 'slowcontrol.gauges.gauge_1_pkr',
                                           'condition': 'above', 'threshold': 1e-3})
        self.assertEqual((params['device'], params['reading']), (gauges['id'], 'p1'))
        self.m.update(gauges['id'], {'label': 'Chamber', 'readings': {'p1': {'label': 'Target'}}})
        self.m.poll(gauges['id'])
        reading = alarm_sources.read(params, self.clock.t, None)
        self.assertIsNotNone(reading)
        self.assertGreater(reading.value, 100)
        self.assertEqual(alarm_rules.source_label(params), 'Chamber: Target')
        # Cleaned again (a save, a restart), it carries the name it has now.
        self.assertEqual(alarm_rules.clean_params(params)['metric'], 'slowcontrol.chamber.target')


if __name__ == '__main__':
    unittest.main()


class SecondReview(unittest.TestCase):
    """What the second code review found, kept found: one port under two
    names, two adds at once, removing a device an alert rule watches."""

    def setUp(self):
        import tempfile
        from app.readers.slow_control import service as slow_control
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
        transport.forget_all()
        self.m = slow_control.Manager(path=os.path.join(self.dir.name, 'sc.json'), clock=self.clock,
                                      write_metrics=lambda points: None)
        self.addCleanup(self.m.stop)

    @unittest.skipIf(os.name != 'posix', 'serial port links are a POSIX thing')
    def test_a_port_is_the_same_under_another_name(self):
        from app.utils.serial_ports import identity
        real = os.path.join(self.dir.name, 'ttyUSB7')
        open(real, 'w').close()
        alias = os.path.join(self.dir.name, 'usb-FTDI_FT232R-if00-port0')
        os.symlink(real, alias)
        self.assertEqual(identity(alias), identity(real))
        self.assertEqual(identity('com3'), 'COM3')
        self.assertEqual(identity('\\\\.\\COM12'), 'COM12')
        self.assertEqual(identity('sim:edwards_nxds:1'), 'sim:edwards_nxds:1')

    @unittest.skipIf(os.name != 'posix', 'serial port links are a POSIX thing')
    def test_a_current_monitor_port_under_another_name_is_refused(self):
        from app.readers.slow_control import service as slow_control
        from app.utils.serial_ports import identity
        real = os.path.join(self.dir.name, 'ttyUSB7')
        open(real, 'w').close()
        alias = os.path.join(self.dir.name, 'by-id-rbd')
        os.symlink(real, alias)
        with mock.patch.object(slow_control, 'port_name_ok', return_value=True), \
                mock.patch.object(slow_control, '_current_monitor_ports', return_value={identity(real)}):
            with self.assertRaises(slow_control.SlowControlError) as refused:
                self.m.add({'driver': 'edwards_nxds', 'port': alias, 'label': 'Scroll'}, probe=False)
        self.assertEqual(refused.exception.status, 409)
        self.assertIn('current monitor', str(refused.exception))

    def test_two_adds_at_once_make_one_device(self):
        import threading
        from app.readers.slow_control import service as slow_control
        results = []

        def slow_probe(*args, **kwargs):
            time.sleep(0.2)
            return {'model': 'nXDS'}

        def add():
            try:
                results.append(self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1',
                                           'label': 'Scroll'}))
            except slow_control.SlowControlError as e:
                results.append(e)

        with mock.patch.object(self.m, '_probe', side_effect=slow_probe):
            threads = [threading.Thread(target=add) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
        self.assertEqual(len(self.m.devices), 1)
        refusals = [r for r in results if isinstance(r, slow_control.SlowControlError)]
        self.assertEqual(len(refusals), 1)
        self.assertEqual(refusals[0].status, 409)

    def test_limits_without_a_minimum_or_maximum_are_said(self):
        from app.readers.slow_control.base import ActionSpec, ParamSpec, check_params
        spec = ActionSpec('set', 'Set', params=(ParamSpec('speed', 'Speed', 'Hz', min=None, max=100),))
        with self.assertRaises(DeviceRefused) as refused:
            check_params(spec, {'speed': 200})
        self.assertIn('at most 100 Hz', str(refused.exception))


class RemovingAWatchedDevice(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        from app.readers.slow_control import service as slow_control
        simulators.forget_ports()
        transport.forget_all()
        self.make('ana', 'admin')
        self.ana = self.login('ana')
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.m = slow_control.reset_manager(slow_control.Manager(
            path=os.path.join(self.dir.name, 'sc.json'), write_metrics=lambda points: None))
        self.addCleanup(self.m.stop)

    def test_removing_a_device_a_rule_watches_asks_first(self):
        device = self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll'},
                            probe=False)
        rule = {'name': 'Scroll hot', 'params': {'source': 'slow_control', 'device': device['id']}}
        with mock.patch('app.readers.slow_control.routes._rules_watching', return_value=[rule['name']]):
            refused = self.client.delete(f"/slow_control/devices/{device['id']}", headers=self.ana)
            self.assertEqual(refused.status_code, 409)
            self.assertEqual(refused.get_json()['code'], 'used_by_rules')
            self.assertEqual(len(self.m.devices), 1)
            gone = self.client.delete(f"/slow_control/devices/{device['id']}?force=1", headers=self.ana)
        self.assertEqual(gone.status_code, 200, gone.get_json())
        self.assertEqual(self.m.devices, [])


class BrowserRoundFive(unittest.TestCase):
    """What the fifth browser round found, kept found."""

    def setUp(self):
        import tempfile
        from app.readers.slow_control import service as slow_control
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
        transport.forget_all()
        self.m = slow_control.Manager(path=os.path.join(self.dir.name, 'sc.json'), clock=self.clock,
                                      write_metrics=lambda points: None)
        self.addCleanup(self.m.stop)

    def test_only_switchable_gauges_have_on_and_off(self):
        driver = pfeiffer_gauge.TPG256(None, info={'channels': 6,
                                                       'gauges': ['TPR', 'IKR', 'PKR', 'CMR', 'noSEn', '']})
        ids = [a.id for a in driver.actions()]
        self.assertEqual(ids, ['gauge2_on', 'gauge2_off', 'gauge3_on', 'gauge3_off', 'gauge6_on', 'gauge6_off'])

    def test_a_device_in_stats_is_not_renamed_during_a_run(self):
        from app.readers.slow_control import service as slow_control
        device = self.m.add({'driver': 'edwards_nxds', 'port': 'sim:edwards_nxds:1', 'label': 'Scroll'}, probe=False)
        with mock.patch('app.readers.sink.sync_stats'):
            self.m.update(device['id'], {'readings': {'speed': {'stats': True}}})
            with mock.patch.object(slow_control, '_run_going', return_value=True):
                with self.assertRaises(slow_control.SlowControlError) as refused:
                    self.m.update(device['id'], {'label': 'Roots'})
                self.assertEqual(refused.exception.status, 409)
                self.m.update(device['id'], {'poll_s': 3})          # anything else still goes
            self.assertEqual(self.m.update(device['id'], {'label': 'Roots'})['label'], 'Roots')

    def test_a_refused_add_is_recorded_as_tried(self):
        from app.services.audit import sentence
        body = {'label': 'Scroll', 'port': '/dev/ttyUSB3'}
        self.assertTrue(sentence('slow_control.add_device', 409, {}, body).startswith('Tried to add'))
        self.assertTrue(sentence('slow_control.add_device', 201, {}, body,
                                 {'device': 'Scroll', 'port': '/dev/ttyUSB3'}).startswith('Added'))


class PlugIns(unittest.TestCase):
    """A laboratory's own slow-control driver: a file in plugins/slow_control/,
    found and listed as the other kinds of plug-in are (core/plugins.py)."""

    GOOD = '''
from app.readers.slow_control.base import Driver, ReadingSpec, value

class Thermometer(Driver):
    key = 'lab_thermo'
    label = 'Lab thermometer'

    @classmethod
    def probe(cls, link, address=None):
        return {'model': 'T1'}

    def readings(self):
        return [ReadingSpec('t', 'Temperature', 'K', 'temperature')]

    def read(self):
        return {'t': value(4.2)}
'''

    def setUp(self):
        self.folder = registry.plugins_dir()
        self.assertTrue(self.folder.startswith(os.environ['WEBDAQ_HOME']),
                        'the tests must not write into a real installation')
        self.addCleanup(registry.load_plugins)
        self.addCleanup(self.clear)
        self.clear()

    def clear(self):
        import shutil
        for name in os.listdir(self.folder):
            path = os.path.join(self.folder, name)
            shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)

    def write(self, name, source):
        with open(os.path.join(self.folder, name), 'w', encoding='utf-8') as f:
            f.write(source)

    def test_a_file_becomes_a_driver_after_the_built_in_ones(self):
        self.write('thermo.py', self.GOOD)
        registry.load_plugins()
        # Probe order: the built-in ones first, as they always were.
        self.assertEqual(list(registry.drivers()), [cls.key for cls in registry.BUILTINS] + ['lab_thermo'])
        self.assertEqual(registry.get('lab_thermo').__name__, 'Thermometer')
        self.assertIn('lab_thermo', [d['key'] for d in registry.describe()])

    def test_a_broken_file_or_a_taken_key_is_listed_with_the_reason(self):
        self.write('broken.py', 'def (:\n')
        self.write('taken.py', self.GOOD.replace("'lab_thermo'", "'edwards_nxds'"))
        with self.assertLogs('app.readers.slow_control.registry', level='ERROR'):
            registry.load_plugins()
        refused = {info.key: info.error for info in registry.listing() if not info.available}
        self.assertIn('SyntaxError', refused['broken'])
        self.assertIn('built-in', refused['edwards_nxds'])
        self.assertIs(registry.get('edwards_nxds'), edwards.NXDS)
