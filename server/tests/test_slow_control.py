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

from app.hardware.slow_control import (edwards, leybold_cryo, pfeiffer_gauge, pfeiffer_turbo, registry,
                                       simulators, transport)
from app.hardware.slow_control.base import DeviceRefused


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def link(key):
    return transport.open_link(f'sim:{key}:1', registry.get(key).serial)


class Protocols(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()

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
        for key, cls in registry.DRIVERS.items():
            info = cls.probe(link(key))
            self.assertTrue(info, key)
            driver = cls(link(key), info=info)
            read = driver.read()
            self.assertEqual(set(read), {r.id for r in driver.readings()}, key)

    def test_a_driver_does_not_take_another_devices_port(self):
        for key, cls in registry.DRIVERS.items():
            for other in registry.DRIVERS:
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
        from app.services import slow_control
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
        self.points = []
        self.m = slow_control.Manager(path=os.path.join(self.dir.name, 'sc.json'), clock=self.clock,
                                      write_metrics=self.points.extend)

    def add(self, key, label=None, **extra):
        return self.m.add({'driver': key, 'port': f'sim:{key}:1', 'label': label or key, **extra})

    def test_add_read_store_and_reload(self):
        from app.services import slow_control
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
        from app.services.slow_control import SlowControlError
        self.add('edwards_nxds', 'Scroll')
        with self.assertRaisesRegex(SlowControlError, 'already used'):
            self.add('edwards_nxds', 'Scroll 2')
        with self.assertRaisesRegex(SlowControlError, 'already has that name'):
            self.add('pfeiffer_tpg36x', 'scroll')
        with self.assertRaisesRegex(SlowControlError, 'No .* answered'):
            self.m.add({'driver': 'edwards_nxds', 'port': 'sim:pfeiffer_tpg36x:1', 'label': 'Wrong'})
        with self.assertRaisesRegex(SlowControlError, 'serial port'):
            self.m.add({'driver': 'edwards_nxds', 'port': '; rm -rf', 'label': 'x'})
        with self.assertRaisesRegex(SlowControlError, 'address is from'):
            self.m.add({'driver': 'pfeiffer_turbo', 'port': 'sim:pfeiffer_turbo:1', 'address': 300})
        with self.assertRaisesRegex(SlowControlError, 'read interval'):
            self.m.add({'driver': 'pfeiffer_turbo', 'port': 'sim:pfeiffer_turbo:1', 'poll_s': 0})

    def test_commands_only_to_a_device_that_answers(self):
        from app.services.slow_control import SlowControlError
        pump = self.add('edwards_nxds', 'Scroll')
        with self.assertRaisesRegex(SlowControlError, 'not answered'):
            self.m.act(pump['id'], 'start', {})                   # never read yet
        self.m.poll(pump['id'])
        self.assertTrue(self.m.act(pump['id'], 'start', {}, who='ana')['ok'])
        self.assertEqual(self.m.list()[0]['last_action']['by'], 'ana')
        self.clock.t += 3 * 2 + 2                                 # three polls missed
        with self.assertRaisesRegex(SlowControlError, 'not answered'):
            self.m.act(pump['id'], 'stop', {})
        # Contact lost: the device is closed and read again, nothing is sent.
        self.m.poll(pump['id'])
        simulators.open_port('sim:edwards_nxds:1', pump and registry.get('edwards_nxds').serial).silent = True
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
        from app.services import alarm_rules, alarm_sources, slow_control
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
        self.assertEqual(found, {f'sim:{k}:1': k for k in registry.DRIVERS if k != 'edwards_nxds'})

    def test_a_reading_in_stats_is_stored_and_listed(self):
        gauges = self.add('pfeiffer_tpg36x', 'Gauges')
        with mock.patch('app.routes.stats.stats_manager') as stats:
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
        from app.services import slow_control
        self.clock = Clock()
        simulators.reset_world(self.clock)
        simulators.forget_ports()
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
        # Recorded with who asked.
        entries = self.client.get('/audit', headers=self.ana).get_json()['entries']
        sent = [e for e in entries if e['summary'] == 'Sent "Start" to Scroll']
        self.assertTrue(sent, [e['summary'] for e in entries][:10])
        self.assertEqual(sent[0]['user'], 'olek')

    def test_drivers_ports_and_stale_refusal(self):
        drivers = self.client.get('/slow_control/drivers', headers=self.vera).get_json()
        self.assertEqual({d['key'] for d in drivers}, set(registry.DRIVERS))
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


if __name__ == '__main__':
    unittest.main()
