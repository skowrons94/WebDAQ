"""
The plots without ROOT (app/utils/hist.py).

The stand-in must write what ROOT writes, or JSROOT draws something else. The
files in tests/data/root_reference/ were written by ROOT itself (ref.C there,
ROOT 6) for a handful of histograms; the same histograms built with the
stand-in must come out the same, field for field.
"""

import json
import os
import unittest

import numpy as np

from app.utils import hist
from app.utils.hist import TH1F, TH2F

REFERENCE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'root_reference')

# What ROOT keeps that nothing reads: the first/last bin left behind by
# SetBinContent on an axis without a range, and the colour index it allocates
# for a transparent fill (the colour itself is not in the JSON either way).
IGNORED = {'rebin': {'fBits', 'fXaxis.fFirst', 'fXaxis.fLast'},
           'th2rebin': {'fBits', 'fXaxis.fFirst', 'fXaxis.fLast', 'fYaxis.fFirst', 'fYaxis.fLast'},
           'th1b': {'fFillColor'}}


def flat(obj, prefix=''):
    out = {}
    for key, value in obj.items():
        if isinstance(value, dict):
            out.update(flat(value, f'{prefix}{key}.'))
        else:
            out[prefix + key] = value
    return out


class SameAsRootTests(unittest.TestCase):
    def check(self, name, histogram):
        with open(os.path.join(REFERENCE, f'{name}.json')) as f:
            expected = flat(json.load(f))
        got = flat(json.loads(hist.to_json(histogram)))
        self.assertEqual(list(got), list(expected), f'{name}: the fields, in ROOT\'s order')
        for key in expected:
            if key in IGNORED.get(name, ()):
                continue
            self.assertEqual(got[key], expected[key], f'{name}: {key}')

    def spectrum(self):
        h = TH1F('h_name', 'h_title', 4, 0, 4)
        h.SetContent(np.array([0, 1, 2, 3, 4, 0], dtype=np.float64))
        h.SetEntries(10)
        h.SetStats(0)
        return h

    def test_a_spectrum(self):
        self.check('th1', self.spectrum())

    def test_a_styled_spectrum_with_a_title_new_limits_and_a_range(self):
        h = self.spectrum()
        h.SetLineColor(hist._StandIn.kGreen)
        h.GetXaxis().SetTitle('x title')
        h.GetXaxis().SetLimits(10, 18)
        h.GetXaxis().SetRange(2, 3)
        h.SetFillStyle(3001)
        h.SetFillColorAlpha(2, 0.3)
        h.SetLineWidth(2)
        self.check('th1b', h)

    def test_bins_of_unequal_width(self):
        v = TH1F('v', 'var', 3, np.array([1, 10, 100, 1000], dtype=np.float64))
        v.SetContent(np.array([0, 5, 6, 7, 0], dtype=np.float64))
        v.SetEntries(18)
        v.SetStats(0)
        self.check('th1v', v)

    def test_a_map(self):
        m = TH2F('m', 'm', 2, 0, 20, 3, 0, 1)
        cells = np.zeros(20)
        cells[1 * 4 + 1], cells[1 * 4 + 2], cells[2 * 4 + 1], cells[3 * 4 + 2] = 1, 2, 3, 4
        m.SetContent(cells)
        m.SetEntries(10)
        m.SetStats(0)
        self.check('th2', m)

    def test_rebinning_puts_the_bins_left_over_in_the_overflow(self):
        r = TH1F('r', 'r', 10, 0, 10)
        for i in range(1, 11):
            r.SetBinContent(i, i)
        r.SetEntries(55)
        r.Rebin(3)
        self.check('rebin', r)

    def test_rebinning_a_map_along_x(self):
        m = TH2F('m2', 'm2', 4, 0, 40, 2, 0, 1)
        grid = np.zeros((4, 6))
        for ix in range(1, 5):
            for iy in range(1, 3):
                grid[iy, ix] = ix * 10 + iy
        m.SetContent(grid.ravel())
        m.SetEntries(8)
        m.RebinX(2)
        self.check('th2rebin', m)


class BehaviourTests(unittest.TestCase):
    """The numbers ROOT printed for the same calls (ref.C)."""

    def test_finding_a_bin(self):
        h = TH1F('q', 'q', 4, 0, 4)
        self.assertEqual([h.FindBin(x) for x in (-1, 0, 3.999, 4)], [0, 1, 4, 5])
        v = TH1F('v', 'v', 3, np.array([1.0, 10.0, 100.0, 1000.0]))
        self.assertEqual([v.FindBin(x) for x in (0.5, 1, 9.99, 10, 999, 1000)], [0, 1, 1, 2, 3, 4])

    def test_an_integral_includes_both_ends(self):
        h = TH1F('h', 'h', 4, 0, 4)
        h.SetContent(np.array([9, 1, 2, 3, 4, 9], dtype=np.float64))
        self.assertEqual(h.Integral(2, 3), 5)
        self.assertEqual(h.Integral(), 10)             # without under- and overflow
        self.assertEqual(h.Integral(3, 2), 16)         # a reversed range runs on to the overflow, as in ROOT

    def test_bin_centres_follow_the_limits(self):
        h = TH1F('h', 'h', 4, 0, 4)
        h.GetXaxis().SetLimits(10, 18)
        self.assertEqual([h.GetXaxis().GetBinCenter(i) for i in (1, 4)], [11.0, 17.0])

    def test_a_copy_is_its_own_histogram(self):
        h = TH1F('h', 'h', 4, 0, 4)
        h.SetContent(np.arange(6, dtype=np.float64))
        copy = TH1F(h)
        copy.Rebin(2)
        copy.GetXaxis().SetRange(1, 1)
        self.assertEqual(h.GetNbinsX(), 4)
        self.assertEqual(h.GetXaxis().first, 0)
        self.assertEqual(copy.content.tolist(), [0, 3, 7, 5])

    def test_content_of_the_wrong_size_is_refused(self):
        with self.assertRaises(ValueError):
            TH1F('h', 'h', 4, 0, 4).SetContent(np.zeros(4))

    def test_counts_are_written_as_whole_numbers_and_fractions_kept(self):
        h = TH1F('h', 'h', 2, 0, 2)
        h.SetContent(np.array([0, 3, 4, 0], dtype=np.float64))
        self.assertIn('"fArray":[0,3,4,0]', hist.to_json(h))
        h.SetContent(np.array([0, 0.5, 4, 0]))
        self.assertIn('"fArray":[0.0,0.5,4.0,0.0]', hist.to_json(h))
        self.assertIsNone(hist.to_json(None))


if __name__ == '__main__':
    unittest.main()
