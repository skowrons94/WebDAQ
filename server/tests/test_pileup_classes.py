"""
Leaving pile-up and saturated events out of a histogram view.

Each view of the Histograms page says whether it counts pile-up and saturated
events (includePileup / includeSaturated, stored with the view). The spectrum
routes and the ROI integrals ask the backend for exactly those events, for the
whole run so far: caendaq 1.3 keeps its spectra by event class, so does
EventDriver. A caendaq without that, and the SIS3316, give every event and the
page is told not to offer the switches.
"""

import importlib.util
import contextlib
import json
import os
import time
import types
import unittest
from unittest import mock

import numpy as np

os.environ.setdefault('TEST_FLAG', 'True')

from app import create_app                      # noqa: E402
from app.boards.drivers import listmode           # noqa: E402
from app.boards.acquisition import Acquisition, get_acquisition  # noqa: E402
from app.boards.drivers import registry          # noqa: E402
from app.boards.drivers.base import DaqDriver     # noqa: E402
from app.boards.drivers.events import EventDriver, _BoardRun  # noqa: E402
from app.boards.drivers.demo import DemoDriver  # noqa: E402
from app.services.histogram_config import HistogramConfigStore, get_histogram_config  # noqa: E402
from app.utils.jwt_utils import generate_token  # noqa: E402
from tests import test_account                  # noqa: E402

BINS = 1024
# (energy bin, events) per class: clean, pile-up, saturated, pile-up and saturated.
KNOWN = {0: (100, 5), 1: (200, 3), 2: (300, 2), 3: (400, 1)}
# Events counted with (pileup, saturated) included.
EXPECTED = {(True, True): 11, (False, True): 7, (True, False): 8, (False, False): 5}


def _class_arrays():
    arrays = {}
    for cls, (where, n) in KNOWN.items():
        a = np.zeros(BINS, dtype=np.uint32)
        a[where] = n
        arrays[cls] = a
    return arrays


class _NewDaq:
    """caendaq 1.3's read: the classes asked for, summed."""

    def __init__(self):
        self.arrays = _class_arrays()

    def energy(self, b, ch, pileup=True, saturated=True):
        out = np.zeros(BINS, dtype=np.uint32)
        for cls, a in self.arrays.items():
            if (cls & 1 and not pileup) or (cls & 2 and not saturated):
                continue
            out += a
        return out

    qlong = energy

    def channel_events(self, b, ch):
        return 11


class _OldDaq:
    """caendaq 1.2: one spectrum of every event, no keyword arguments."""

    def __init__(self):
        self.all = sum(_class_arrays().values())

    def energy(self, b, ch):
        return self.all.copy()

    qlong = energy

    def channel_events(self, b, ch):
        return 11


def _total(response):
    data = json.loads(response.get_data(as_text=True))
    return int(round(sum(data['fArray'])))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix='pileup-config.')
        self.path = os.path.join(self.dir, 'histograms.json')

    def test_defaults_to_every_event_and_round_trips(self):
        store = HistogramConfigStore(self.path)
        entry = store.add_histogram({'boardId': '0', 'channel': 1})
        self.assertTrue(entry['includePileup'])
        self.assertTrue(entry['includeSaturated'])
        store.update_histogram(entry['id'], {'includePileup': False})
        store.update_histogram(entry['id'], {'includeSaturated': 'false'})
        reread = HistogramConfigStore(self.path).get_histogram(entry['id'])
        self.assertFalse(reread['includePileup'])
        self.assertFalse(reread['includeSaturated'])

    def test_a_file_without_the_fields_counts_everything(self):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({'histograms': [{'id': 'h', 'boardId': '0', 'channel': 0}]}, f)
        entry = HistogramConfigStore(self.path).get_histogram('h')
        self.assertTrue(entry['includePileup'] and entry['includeSaturated'])

    def test_two_views_of_one_channel_counting_differently_are_two_reads(self):
        store = HistogramConfigStore(self.path)
        a = store.add_histogram({'boardId': '0', 'channel': 0})
        b = store.add_histogram({'boardId': '0', 'channel': 0, 'includePileup': False})
        c = store.add_histogram({'boardId': '0', 'channel': 0})
        for h in (a, b, c):
            store.add_roi(h['id'], {'low': 1, 'high': 2})
        targets = store.integral_targets()
        self.assertEqual(len(targets), 2)
        by_pileup = {t['includePileup']: t for t in targets}
        self.assertEqual(len(by_pileup[True]['rois']), 2)
        self.assertEqual([r['histogramId'] for r in by_pileup[False]['rois']], [b['id']])


class EventDriverTests(unittest.TestCase):
    def driver_with_known_events(self):
        driver = EventDriver()
        state = _BoardRun({'id': 'x'}, channels=2, bins=BINS)
        driver._runs = {'x': state}
        rows = []
        for cls, (where, n) in KNOWN.items():
            rows += [(i, 1, where, cls) for i in range(n)]
        rows.append((99, 1, 0, listmode.FLAG_PILEUP))     # no energy: counted, not filled
        driver._take(state, listmode.events_array(*map(np.array, zip(*rows))))
        return driver, state

    def test_spectrum_of_each_combination(self):
        driver, state = self.driver_with_known_events()
        for (pileup, saturated), n in EXPECTED.items():
            spectrum = driver.spectrum('x', 1, 'energy', pileup=pileup, saturated=saturated)
            self.assertEqual(len(spectrum), BINS)
            self.assertEqual(int(spectrum.sum()), n, (pileup, saturated))
        self.assertEqual(int(driver.spectrum('x', 1).sum()), 11)
        self.assertEqual(int(state.events[1]), 12)
        self.assertEqual(int(state.pileup[1]), 5)
        self.assertEqual(int(state.saturated[1]), 3)
        # Only the classes that occurred are kept.
        self.assertEqual(sorted(state.spectra), [0, 1, 2, 3])

    def test_a_channel_with_only_clean_events_keeps_one_array(self):
        driver = EventDriver()
        state = _BoardRun({'id': 'x'}, channels=1, bins=BINS)
        driver._take(state, listmode.events_array(np.array([1, 2]), 0, np.array([5, 6])))
        self.assertEqual(list(state.spectra), [0])

    def test_a_driver_that_does_not_split_is_not_asked_to(self):
        class Plain(DaqDriver):
            def spectrum(self, board_id, channel, kind='energy'):
                return np.ones(4, dtype=np.uint32)
        runs = Acquisition()
        runs._boards, runs._by_board = [{'id': '7'}], {'7': Plain()}
        self.assertEqual(int(runs.spectrum(0, 0, 'energy', pileup=False, saturated=False).sum()), 4)

    def test_the_demo_board_makes_pileup_and_saturated_events(self):
        driver = DemoDriver()
        rng = np.random.default_rng(3)
        cumulative = np.linspace(0, 1, driver.energy_bins)
        energies = rng.integers(100, 20000, 20000)
        out, flags = driver._pileup_and_saturation(energies.copy(), 900.0, cumulative, rng)
        pile = (flags & listmode.FLAG_PILEUP) != 0
        satu = (flags & listmode.FLAG_SATURATED) != 0
        self.assertTrue(0.05 < pile.mean() < 0.15, pile.mean())
        self.assertTrue(0.002 < satu.mean() < 0.02, satu.mean())
        self.assertTrue((out[satu] == driver.energy_bins - 1).all())
        self.assertTrue((out[pile & ~satu] >= energies[pile & ~satu]).all())
        self.assertTrue((out[~pile & ~satu] == energies[~pile & ~satu]).all())


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.token = generate_token(test_account())
        cls.client = cls.app.test_client()
        cls.auth = {'Authorization': f'Bearer {cls.token}'}
        cls.acq = get_acquisition()

    @contextlib.contextmanager
    def backend(self, daq, module):
        """Board 0 (the CAEN board of the test set-up) answered by `daq`."""
        caen = registry.get('caen').driver
        board = {'id': '0', 'name': 'V1730', 'chan': 16, 'dpp': 'DPP-PSD'}
        with mock.patch.multiple(caen, daq=daq, _boards=[board], _caendaq=module), \
                mock.patch.multiple(self.acq, _boards=[board], _by_board={'0': caen}):
            yield

    def spectrum(self, pileup, saturated, path='/histograms/0/0/energy'):
        query = {'raw': 1}
        if not pileup:
            query['pileup'] = 0
        if not saturated:
            query['saturated'] = 0
        r = self.client.get(path, headers=self.auth, query_string=query)
        self.assertEqual(r.status_code, 200)
        return _total(r)

    def test_each_combination_with_a_caendaq_that_splits(self):
        module = types.SimpleNamespace(HISTOGRAM_CLASSES=True)
        with self.backend(_NewDaq(), module):
            for (pileup, saturated), n in EXPECTED.items():
                self.assertEqual(self.spectrum(pileup, saturated), n, (pileup, saturated))
            config = self.client.get('/histograms/config', headers=self.auth).get_json()
            self.assertIs(config['eventClasses']['0'], True)

    def test_an_older_caendaq_gives_every_event_and_no_switches(self):
        module = types.SimpleNamespace()        # no HISTOGRAM_CLASSES
        with self.backend(_OldDaq(), module):
            for pileup, saturated in EXPECTED:
                self.assertEqual(self.spectrum(pileup, saturated), 11, (pileup, saturated))
            config = self.client.get('/histograms/config', headers=self.auth).get_json()
            self.assertIs(config['eventClasses']['0'], False)

    def test_roi_integrals_count_what_the_plot_shows(self):
        store = get_histogram_config()
        made = []
        try:
            for pileup, saturated in EXPECTED:
                h = store.add_histogram({'boardId': '0', 'channel': 0, 'includePileup': pileup,
                                         'includeSaturated': saturated})
                store.add_roi(h['id'], {'low': 150, 'high': 450})
                made.append((h['id'], pileup, saturated))
            module = types.SimpleNamespace(HISTOGRAM_CLASSES=True)
            with self.backend(_NewDaq(), module):
                r = self.client.get('/histograms/roi_integrals', headers=self.auth)
            self.assertEqual(r.status_code, 200)
            gross = {row['histogramId']: row['gross'] for row in r.get_json()['results']}
            # Bins 200 (pile-up, 3), 300 (saturated, 2) and 400 (both, 1).
            want = {(True, True): 6, (False, True): 2, (True, False): 3, (False, False): 0}
            for hid, pileup, saturated in made:
                self.assertEqual(gross[hid], want[(pileup, saturated)], (pileup, saturated))
        finally:
            for hid, _, _ in made:
                store.delete_histogram(hid)

    def test_the_view_settings_are_saved_through_the_route(self):
        store = get_histogram_config()
        h = store.add_histogram({'boardId': '0', 'channel': 3})
        try:
            r = self.client.put(f'/histograms/config/histograms/{h["id"]}', headers=self.auth,
                                json={'includePileup': False})
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.get_json()['includePileup'])
            self.assertTrue(r.get_json()['includeSaturated'])
            self.assertFalse(store.get_histogram(h['id'])['includePileup'])
        finally:
            store.delete_histogram(h['id'])


# The installed caendaq itself, in a run with its simulated board, which flags
# about 5 % of its events as pile-up.
@unittest.skipUnless(importlib.util.find_spec('caendaq'), 'needs the CAEN backend: pip install server/native/caendaq')
class LiveCaendaqTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import caendaq
        if not getattr(caendaq, 'HISTOGRAM_CLASSES', False):
            raise unittest.SkipTest('the installed caendaq is older than 1.3')
        cls.app = create_app()
        with cls.app.app_context():
            cls.token = generate_token(test_account())
        cls.client = cls.app.test_client()
        cls.auth = {'Authorization': f'Bearer {cls.token}'}
        cls.client.post('/experiment/set_save_data', headers=cls.auth, json={'value': False})
        r = cls.client.post('/experiment/start_run', headers=cls.auth)
        assert r.status_code == 200, r.get_json()
        time.sleep(2.5)

    @classmethod
    def tearDownClass(cls):
        cls.client.post('/experiment/stop_run', headers=cls.auth)

    def total(self, **query):
        r = self.client.get('/histograms/0/0/qlong', headers=self.auth,
                            query_string=dict(query, raw=1))
        self.assertEqual(r.status_code, 200)
        return _total(r)

    def test_leaving_pileup_out_applies_to_what_was_already_counted(self):
        without = self.total(pileup=0)
        every = self.total()            # read after: the run only adds
        self.assertGreater(without, 0)
        self.assertLess(without, every)
        self.assertGreater(self.total(saturated=0), 0)


if __name__ == '__main__':
    unittest.main()
