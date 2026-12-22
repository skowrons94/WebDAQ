"""
POST /live (many live-data reads in one request) and the thinning of spectra
to the plot's width.

What the pages rely on:

* each item is answered as its GET would be, in order, with a fingerprint;
  sent back as ``have``, an unchanged answer is only the fingerprint;
* only the read-only live-data paths go through it; a GET that acts does not;
* a viewer and a read-only API token may use it (it only reads), and it is not
  written to the audit trail; without a login it is refused;
* a thinned spectrum keeps the highest bin of each group, the under- and
  overflow, the entries and the axis; a TH2 or a short spectrum is untouched.
"""

import json
import unittest

import tests  # noqa: F401  (scratch installation directory and run database)

from app.routes.live import ALLOWED, fingerprint             # noqa: E402
from app.services import audit                               # noqa: E402
from app.utils.hist import thin_json                         # noqa: E402
from tests.test_api_tokens import WithTokens                 # noqa: E402


def th1(n=1024, xmin=0.0, xmax=1024.0):
    arr = [7.0] + [float(i % 13) for i in range(n)] + [9.0]
    arr[1 + min(500, n - 1)] = 1000.0
    return {'_typename': 'TH1F', 'fNcells': n + 2, 'fEntries': 12345,
            'fXaxis': {'_typename': 'TAxis', 'fNbins': n, 'fXmin': xmin, 'fXmax': xmax, 'fXbins': []},
            'fArray': arr, 'fSumw2': [1.0] * (n + 2)}


class Thinning(unittest.TestCase):
    def test_merges_to_the_plot_width_keeping_the_highest(self):
        out = json.loads(thin_json(json.dumps(th1()), 200))
        self.assertEqual(out['fXaxis']['fNbins'], 256)          # 1024 / 4: still >= 200 bins
        self.assertEqual(out['fNcells'], 258)
        self.assertEqual(len(out['fArray']), 258)
        self.assertEqual(out['fArray'][0], 7.0)
        self.assertEqual(out['fArray'][-1], 9.0)
        self.assertEqual(out['fArray'][1 + 500 // 4], 1000.0)    # the peak is not averaged away
        self.assertEqual(max(out['fArray'][1:-1]), 1000.0)
        self.assertEqual(out['fEntries'], 12345)
        self.assertEqual((out['fXaxis']['fXmin'], out['fXaxis']['fXmax']), (0.0, 1024.0))
        self.assertEqual(out['fSumw2'], [])
        self.assertEqual(out['fThinned'], 4)

    def test_a_zoom_asks_for_finer_bins(self):
        whole = json.loads(thin_json(json.dumps(th1()), 100))
        zoomed = json.loads(thin_json(json.dumps(th1()), 100, lo=0, hi=256))
        self.assertEqual(whole['fXaxis']['fNbins'], 128)
        self.assertEqual(zoomed['fXaxis']['fNbins'], 512)
        # Zoomed far enough, every bin.
        text = json.dumps(th1())
        self.assertEqual(thin_json(text, 100, lo=10, hi=60), text)

    def test_leaves_alone_what_it_cannot_thin(self):
        for h in ({**th1(), '_typename': 'TH2F'},
                  {**th1(), 'fXaxis': {**th1()['fXaxis'], 'fXbins': [0, 1, 5]}},
                  {**th1(), 'fArray': {'$arr': 'Float32', 'len': 1026}}):
            text = json.dumps(h)
            self.assertEqual(thin_json(text, 100), text)
        self.assertEqual(thin_json(json.dumps(th1(n=128)), 200), json.dumps(th1(n=128)))
        self.assertEqual(thin_json('', 100), '')
        self.assertIsNone(thin_json(None, 100))
        self.assertEqual(thin_json('not json', 100), 'not json')

    def test_a_bin_count_that_is_not_a_power_of_two(self):
        out = json.loads(thin_json(json.dumps(th1(n=1000)), 100))
        self.assertEqual(out['fXaxis']['fNbins'], 125)           # 8 divides 1000; 16 does not


class Paths(unittest.TestCase):
    def test_only_live_reads(self):
        for path in ('/histograms/0/3', '/histograms/0/3/energy', '/histograms/roi_integrals',
                     '/experiment/stats', '/waveforms/1/0/2', '/psd/0/1',
                     '/coincidences/fb/spectrum/0/0', '/coincidences/fb/dt/0/0/0:1',
                     '/coincidences/status', '/current/history', '/experiment/get_run_status',
                     '/histograms/config', '/digitizer/connectivity'):
            self.assertTrue(ALLOWED.match(path), path)
        for path in ('/current/connect', '/current/start/12', '/current/set/RNG', '/current/reset',
                     '/experiment/start_run', '/histograms/config/order', '/users', '/live',
                     '/histograms/0/3/../../users', 'histograms/0/3'):
            self.assertFalse(ALLOWED.match(path), path)

    def test_every_path_the_pages_ask_for(self):
        # A path refused here fails in the page with nothing shown: the
        # Histograms page never saw the revision move (ROIs made elsewhere).
        import os
        import re
        src = os.path.join(os.path.dirname(__file__), '..', '..', 'frontend', 'src')
        if not os.path.isdir(src):
            self.skipTest('no frontend sources')
        found = set()
        for root, _, files in os.walk(src):
            for name in files:
                if name.endswith(('.ts', '.tsx')):
                    with open(os.path.join(root, name), encoding='utf-8') as f:
                        text = f.read()
                    for call in re.findall(r'live\.get(?:<[^>]*>)?\(([^,)]*)', text):
                        found.update(re.findall(r"[`'\"](/[^`'\"]+)[`'\"]", call))
        self.assertGreater(len(found), 20)
        for path in found:
            concrete = re.sub(r'\$\{[^}]*\}', '0', path)
            self.assertTrue(ALLOWED.match(concrete), path)


class LiveRoute(WithTokens):
    def live(self, auth, items, expect=200):
        r = self.client.post('/live', headers=auth, json={'items': items})
        self.assertEqual(r.status_code, expect, r.get_data(as_text=True)[:300])
        return r.get_json()

    def test_answers_each_as_its_get_and_then_only_what_changed(self):
        alone = self.client.get('/experiment/stats', headers=self.olga)
        first = self.live(self.olga, [{'path': '/experiment/stats'}, {'path': '/current/reset'}])['items']
        self.assertEqual(first[0]['status'], alone.status_code)
        self.assertEqual(first[0]['data'], alone.get_json())
        self.assertEqual(first[0]['v'], fingerprint(alone.status_code, alone.get_data()))
        self.assertEqual(first[1]['status'], 400)
        again = self.live(self.olga, [{'path': '/experiment/stats', 'have': first[0]['v']}])['items']
        self.assertEqual(again, [{'v': first[0]['v'], 'same': True}])
        stale = self.live(self.olga, [{'path': '/experiment/stats', 'have': 'something else'}])['items']
        self.assertIn('data', stale[0])

    def test_a_viewer_and_a_read_only_token_may_use_it(self):
        self.assertEqual(self.live(self.victor, [{'path': '/experiment/stats'}])['items'][0]['status'], 200)
        token = self.token(self.olga, role='operator', read_only=True)
        self.assertEqual(self.live(token, [{'path': '/experiment/stats'}])['items'][0]['status'], 200)

    def test_needs_a_login_and_a_list(self):
        self.client.post('/live', json={'items': []})
        self.assertEqual(self.client.post('/live', json={'items': []}).status_code, 401)
        self.live(self.olga, [{'path': '/experiment/stats'}] * 257, expect=400)
        self.live(self.olga, 'nope', expect=400)
        self.assertEqual(self.live(self.olga, [{'nopath': 1}, 5])['items'][0]['status'], 400)

    def test_not_in_the_audit_trail(self):
        self.assertFalse(audit.should_record('live.live', 'POST'))


if __name__ == '__main__':
    unittest.main()
