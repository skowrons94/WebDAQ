"""
Slow control: the scheme, a drawing of the setup kept with the devices
(readers/slow_control/scheme.py), loaded and saved with a setup file.
"""

import copy
import json
import os
import unittest

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment

from app.readers.slow_control import daqmx, scheme, service, setups

HERE = os.path.dirname(os.path.abspath(__file__))
SETUP_12C12C = os.path.join(HERE, '..', '..', 'doc', 'examples', 'slow_control', '12C12C.json')

GOOD = {'size': [800, 400], 'items': [
    {'type': 'pipe', 'points': [[10, 200], [790, 200]], 'width': 6},
    {'type': 'valve', 'at': [300, 200], 'device': 'cDAQ', 'reading': 'bypass_valve', 'rotate': 90, 'label': 'Bypass'},
    {'type': 'pump', 'at': [300, 350], 'device': 'Scroll pump', 'reading': 'state'},
    {'type': 'gauge', 'at': [500, 100], 'device': 'Maxi Gauge', 'reading': 'p1'},
    {'type': 'value', 'at': [600, 300], 'device': 'cDAQ', 'reading': 't1'},
    {'type': 'relay', 'at': [700, 100], 'device': 'cDAQ', 'reading': 'tetramm_power'},
    {'type': 'box', 'at': [650, 150], 'size': [120, 100], 'label': 'Chamber'},
    {'type': 'text', 'at': [20, 30], 'text': 'Beamline', 'size': 18}]}


class TheSchemeIsChecked(unittest.TestCase):
    def test_a_good_scheme_is_kept(self):
        self.assertEqual(len(scheme.check(GOOD)['items']), 8)
        with_picture = dict(GOOD, background='data:image/png;base64,iVBORw0KGgo=')
        self.assertIn('background', scheme.check(with_picture))

    def test_mistakes_are_named(self):
        cases = {
            'no size': lambda s: s.pop('size'),
            'too large': lambda s: s.update(size=[9000, 400]),
            'an unknown part': lambda s: s.update(layers=[]),
            'an unknown type': lambda s: s['items'][1].update(type='heater'),
            'outside the drawing': lambda s: s['items'][1].update(at=[900, 200]),
            'a live item without a reading': lambda s: s['items'][1].pop('reading'),
            'a field another type has': lambda s: s['items'][1].update(points=[[0, 0], [1, 1]]),
            'a pipe of one point': lambda s: s['items'][0].update(points=[[10, 10]]),
            'a slanted valve': lambda s: s['items'][1].update(rotate=45),
            'a picture that is not an image': lambda s: s.update(background='data:text/html;base64,PHNjcmlwdD4='),
            'an SVG picture (scripts)': lambda s: s.update(background='data:image/svg+xml;base64,PHN2Zz4='),
            'a picture by address': lambda s: s.update(background='http://example.org/a.png'),
            'a coordinate as text': lambda s: s['items'][4].update(at=['600', 300]),
            'a coordinate as true': lambda s: s['items'][4].update(at=[True, 300]),
            'empty text': lambda s: s['items'][7].update(text='  '),
        }
        for name, spoil in cases.items():
            bad = copy.deepcopy(GOOD)
            spoil(bad)
            with self.subTest(name), self.assertRaises(ValueError):
                scheme.check(bad)

    def test_the_12c12c_draft_is_a_valid_scheme_on_its_own_readings(self):
        with open(SETUP_12C12C) as f:
            setup = json.load(f)
        checked = scheme.check(setup['scheme'])
        m = service.Manager(path=os.devnull + '.x', write_metrics=lambda p: None)
        m._save = lambda: None
        daqmx.forget_simulated()
        setups.load(m, setup, simulated=True)
        known = {(d['label'], r.id) for d in m.devices for r in m._specs(d).readings()}
        for item in checked['items']:
            if item['type'] in scheme.LIVE:
                self.assertIn((item['device'], item['reading']), known, item)


class TheSchemeIsKept(unittest.TestCase):
    def setUp(self):
        daqmx.forget_simulated()
        self.path = os.path.join('conf', 'slow_control_scheme_test.json')
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def test_saved_with_the_devices_and_read_back(self):
        m = service.Manager(path=self.path, write_metrics=lambda p: None)
        m.set_scheme(GOOD)
        again = service.Manager(path=self.path, write_metrics=lambda p: None)
        self.assertEqual(again.scheme['items'], scheme.check(GOOD)['items'])
        m.set_scheme(None)
        self.assertIsNone(service.Manager(path=self.path, write_metrics=lambda p: None).scheme)

    def test_a_bad_scheme_changes_nothing(self):
        m = service.Manager(path=self.path, write_metrics=lambda p: None)
        m.set_scheme(GOOD)
        with self.assertRaises(service.SlowControlError):
            m.set_scheme({'size': [1, 1], 'items': []})
        self.assertEqual(len(m.scheme['items']), 8)

    def test_a_setup_loads_and_saves_its_scheme_and_a_bad_one_loads_nothing(self):
        m = service.Manager(path=self.path, write_metrics=lambda p: None)
        with open(SETUP_12C12C) as f:
            setup = json.load(f)
        bad = copy.deepcopy(setup)
        bad['scheme']['items'][0]['type'] = 'heater'
        with self.assertRaises(service.SlowControlError):
            setups.load(m, bad, simulated=True)
        self.assertEqual((m.devices, m.scheme), ([], None))
        self.assertTrue(setups.load(m, setup, simulated=True)['scheme'])
        self.assertEqual(setups.export(m)['scheme'], scheme.check(setup['scheme']))
        # A file without a scheme leaves it; "scheme": null removes it.
        setups.load(m, {'devices': setup['devices']}, simulated=True)
        self.assertIsNotNone(m.scheme)
        setups.load(m, {'devices': setup['devices'], 'scheme': None}, simulated=True)
        self.assertIsNone(m.scheme)


class TheSchemeRoutes(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.m = service.reset_manager(service.Manager(path=os.path.join('conf', 'slow_control.json'),
                                                       write_metrics=lambda p: None))
        self.addCleanup(service.reset_manager, None)
        self.make('ana', 'admin')
        self.make('olek', 'operator')
        self.ana, self.olek = self.login('ana'), self.login('olek')

    def test_everyone_reads_it_administrators_change_it(self):
        self.assertEqual(self.client.get('/slow_control/scheme', headers=self.olek).get_json(), {'scheme': None})
        self.assertEqual(self.client.put('/slow_control/scheme', json={'scheme': GOOD}, headers=self.olek).status_code, 403)
        r = self.client.put('/slow_control/scheme', json={'scheme': GOOD}, headers=self.ana)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(len(self.client.get('/slow_control/scheme', headers=self.olek).get_json()['scheme']['items']), 8)
        bad = self.client.put('/slow_control/scheme', json={'scheme': {'size': [10, 10]}}, headers=self.ana)
        self.assertEqual(bad.status_code, 400)
        self.client.put('/slow_control/scheme', json={'scheme': None}, headers=self.ana)
        entries = [e['summary'] for e in self.client.get('/audit', headers=self.ana).get_json()['entries']]
        self.assertIn('Changed the slow-control scheme', entries)
        self.assertIn('Removed the slow-control scheme', entries)


if __name__ == '__main__':
    unittest.main()
