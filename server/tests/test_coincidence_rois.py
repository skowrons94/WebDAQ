"""
ROIs on the spectra of the coincidence gates (Histograms page, Coincidences tab).

Each enabled gate's spectra are histograms of the dashboard configuration (ids
that follow the gate), and their ROIs are counted from the gate's own spectra:
a channel's on its calibrated axis, the sum's in keV.
"""

import os
import tempfile
import unittest
from unittest import mock

import numpy as np

os.environ.setdefault('TEST_FLAG', 'True')

import tests  # noqa: F401,E402
from app.services import roi_analysis  # noqa: E402
from app.services.histogram_config import HistogramConfigStore  # noqa: E402

GATE = {'id': 'g1', 'name': 'HPGe anti NaI', 'enabled': True, 'mode': 'anticoincidence',
        'channels': [{'board': '0', 'channel': 0}], 'partners': [{'board': '1', 'channel': 3}],
        'min_partners': 1, 'sum': False}
SUM = {'id': 'g2', 'name': 'NaI sum', 'enabled': True, 'mode': 'coincidence',
       'channels': [{'board': '1', 'channel': 0}, {'board': '1', 'channel': 1}],
       'partners': [{'board': '1', 'channel': 0}, {'board': '1', 'channel': 1}],
       'min_partners': 0, 'sum': True}


class Builder:
    def __init__(self):
        self.gated = np.zeros(100)
        self.gated[40:43] = 10          # values 40, 41, 42
        self.summed = np.zeros(50)
        self.summed[30] = 7             # 2 keV bins: 60-62 keV, centre 61

    def spectrum(self, gate, key):
        return self.gated.copy() if (gate, key) == ('g1', '0:0') else None

    def sum_spectrum(self, gate):
        return (self.summed.copy(), 2.0) if gate == 'g2' else None


class CoincidenceRoiTests(unittest.TestCase):
    def setUp(self):
        self.store = HistogramConfigStore(os.path.join(tempfile.mkdtemp(prefix='coinc-roi.'), 'h.json'))

    def test_gates_make_their_spectra_once(self):
        self.assertTrue(self.store.sync_coincidences([GATE, SUM]))
        ids = sorted(h['id'] for h in self.store.list_histograms())
        # A sum of detectors has its sum spectrum, no gated one.
        self.assertEqual(ids, ['coinc_g1_0_0', 'coinc_g2_sum'])
        self.assertFalse(self.store.sync_coincidences([GATE, SUM]))
        disabled = dict(GATE, enabled=False)
        self.store.sync_coincidences([disabled, SUM])
        self.assertEqual([h['id'] for h in self.store.list_histograms()], ['coinc_g2_sum'])

    def test_rois_counted_on_the_gate_spectra(self):
        self.store.sync_coincidences([GATE, SUM])
        a = self.store.add_roi('coinc_g1_0_0', {'name': 'line', 'low': 100.0, 'high': 104.0})
        b = self.store.add_roi('coinc_g2_sum', {'name': 'sum', 'low': 60.0, 'high': 62.0})
        spy = mock.Mock()
        spy._read_calibration.return_value = (20.0, 2.0)   # value 41 at 102 keV
        boards = [{'id': '0', 'name': 'V1724'}, {'id': '1', 'name': 'V1724'}]
        with mock.patch.object(roi_analysis, 'get_histogram_config', return_value=self.store), \
                mock.patch.object(roi_analysis, 'get_spy_manager', return_value=spy), \
                mock.patch('app.services.coincidences.get_coincidence_builder', return_value=Builder()), \
                mock.patch.object(roi_analysis.board_domain, 'get_manager') as mgr:
            mgr.return_value.get_boards.return_value = boards
            got = {r['roiId']: r for r in roi_analysis.compute_integrals()}
            # 100..104 keV holds the values 40, 41, 42 (at 100, 102, 104).
            self.assertEqual(got[a['id']]['net'], 30.0)
            self.assertEqual(got[b['id']]['net'], 7.0)
            self.assertFalse(got[a['id']]['unread'])
            snap = roi_analysis.build_snapshot(5)
            self.assertEqual({h['id']: h.get('coincidence') for h in snap['histograms']},
                             {'coinc_g1_0_0': {'gate': 'g1', 'sum': False},
                              'coinc_g2_sum': {'gate': 'g2', 'sum': True}})

    def test_a_removed_gate_keeps_its_rois_uncounted(self):
        self.store.sync_coincidences([GATE])
        self.store.add_roi('coinc_g1_0_0', {'name': 'line', 'low': 1.0, 'high': 2.0})
        self.store.sync_coincidences([])
        entry = self.store.get_histogram('coinc_g1_0_0')
        self.assertFalse(entry['coinc']['active'])
        self.assertEqual(self.store.integral_targets(), [])
        self.store.sync_coincidences([GATE])
        self.assertTrue(self.store.get_histogram('coinc_g1_0_0')['coinc']['active'])
        self.assertEqual(len(self.store.get_histogram('coinc_g1_0_0')['rois']), 1)

    def test_a_calibration_change_leaves_the_sum_in_kev(self):
        self.store.sync_coincidences([SUM])
        self.store.add_roi('coinc_g2_sum', {'low': 60.0, 'high': 62.0})
        self.store.rescale_axis('1', 0, lambda x: 2 * x)
        roi = self.store.get_histogram('coinc_g2_sum')['rois'][0]
        self.assertEqual((roi['low'], roi['high']), (60.0, 62.0))


if __name__ == '__main__':
    unittest.main()
