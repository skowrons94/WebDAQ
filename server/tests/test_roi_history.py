"""
The ROI counts are sampled with the run's charge, so the Overview can show the
yield and how the counts grow with the charge.

* each sample has the time since the run started, the charge (or nothing
  when no current module measures it) and one count per ROI the Overview shows;
* the file roi_history.csv says what each column is, gets a new column when a
  ROI is added or changed mid-run, and is read back as it was written;
* a server restarted mid-run carries on with the file;
* the route gives the run being taken and a finished run from its file;
* the file is listed with the run's other files (metadata.json, the RO-Crate,
  the dataset export).
"""

import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

import tests  # noqa: F401,E402  (scratch installation directory and run database)

from app import create_app                                   # noqa: E402
from app.services import dataset, ro_crate, roi_history as RH  # noqa: E402
from app.runs import files as run_data  # noqa: E402
from app.services import run_metadata_snapshot               # noqa: E402
from app.services.histogram_config import get_histogram_config  # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402
from tests import test_account                               # noqa: E402

START = '2026-12-02T10:00:00+00:00'
T0 = 1796205600.0          # START as seconds since 1970


def target(hid='h1', rid='r1', counts=0.0, label='Germanium / Al 1779', low=1770.0, high=1790.0,
           pileup=True, saturated=True):
    return {'key': RH._column_key(hid, rid, low, high, pileup, saturated), 'histogram': hid, 'roi': rid,
            'label': label, 'low': low, 'high': high, 'pileup': pileup, 'saturated': saturated,
            'color': '#ff0000', 'counts': float(counts)}


class _Scratch(unittest.TestCase):
    """A run directory of run 7 in a scratch working directory."""

    def setUp(self):
        self.old = os.getcwd()
        self.dir = tempfile.mkdtemp(prefix='roi-history.')
        os.chdir(self.dir)
        os.makedirs(run_data.run_dir(7))
        self.h = RH.RoiHistory()
        self.h.start(7, START, thread=False)
        self.addCleanup(self._clean)

    def _clean(self):
        os.chdir(self.old)
        shutil.rmtree(self.dir, ignore_errors=True)

    def feed(self, t, targets, charge=None):
        with mock.patch.object(RH, '_targets', return_value=targets), \
                mock.patch.object(RH, '_read_charge', return_value=charge):
            self.h.sample(now=T0 + t)

    def text(self):
        with open(self.h.path(), encoding='utf-8') as f:
            return f.read()


class SamplingTests(_Scratch):
    def test_time_charge_and_counts_every_sample(self):
        self.feed(10, [target(counts=100)], charge=2.0)
        self.feed(20, [target(counts=210)], charge=4.0)
        snap = self.h.snapshot()
        self.assertEqual(snap['points'], [[10.0, 2.0, 100.0], [20.0, 4.0, 210.0]])
        self.assertTrue(snap['charge_known'])
        self.assertEqual(snap['columns'][0]['label'], 'Germanium / Al 1779')
        self.assertEqual(snap['columns'][0]['histogramId'], 'h1')
        self.assertTrue(snap['columns'][0]['active'])

    def test_file_has_units_and_reads_back(self):
        self.feed(10, [target(counts=100)], charge=2.5)
        self.feed(20, [target(counts=200)], charge=5.0)
        text = self.text()
        self.assertIn('time_s: seconds since the run started', text)
        self.assertIn('charge_uC: beam charge accumulated in the run, in microcoulomb', text)
        self.assertIn('time_s,charge_uC,Germanium / Al 1779\n10,2.5,100\n20,5,200\n', text)
        back = RH.read_file(self.h.path())
        self.assertEqual(back['rows'], [[10.0, 2.5, 100.0], [20.0, 5.0, 200.0]])
        self.assertEqual(back['start_time'], START)
        self.assertEqual(back['columns'][0]['histogram'], 'h1')
        self.assertEqual(back['columns'][0]['low'], 1770.0)

    def test_without_a_current_module_time_only(self):
        self.feed(10, [target(counts=5)], charge=None)
        snap = self.h.snapshot()
        self.assertFalse(snap['charge_known'])
        self.assertEqual(snap['points'], [[10.0, None, 5.0]])
        self.assertIn('\n10,,5\n', self.text())

    def test_roi_added_and_removed_mid_run(self):
        self.feed(10, [target(counts=10)], charge=1.0)
        self.feed(20, [target(counts=20), target('h1', 'r2', 3, 'Germanium / F 6130', 6100, 6160)], charge=2.0)
        self.feed(30, [target('h1', 'r2', 7, 'Germanium / F 6130', 6100, 6160)], charge=3.0)
        back = RH.read_file(self.h.path())
        self.assertEqual([c['label'] for c in back['columns']], ['Germanium / Al 1779', 'Germanium / F 6130'])
        self.assertEqual(back['rows'], [[10.0, 1.0, 10.0, None], [20.0, 2.0, 20.0, 3.0], [30.0, 3.0, None, 7.0]])
        self.assertEqual(back['columns'][0]['recorded'], [[10.0, 30.0]])
        self.assertEqual(back['columns'][1]['recorded'], [[20.0, None]])
        self.assertIn('gets a column of its own from then on', self.text())

    def test_a_changed_window_or_pileup_choice_is_a_new_column(self):
        self.feed(10, [target(counts=10)], charge=1.0)
        self.feed(20, [target(counts=8, pileup=False)], charge=2.0)
        snap = self.h.snapshot()
        self.assertEqual([c['label'] for c in snap['columns']], ['Germanium / Al 1779', 'Germanium / Al 1779 (2)'])
        self.assertEqual([c['includePileup'] for c in snap['columns']], [True, False])
        self.assertEqual([c['active'] for c in snap['columns']], [False, True])

    def test_restart_mid_run_continues_the_file(self):
        self.feed(10, [target(counts=10)], charge=1.0)
        self.feed(20, [target(counts=20)], charge=2.0)
        later = RH.RoiHistory()
        later.start(7, START, resume=True, thread=False)
        self.h = later
        self.feed(30, [target(counts=30)], charge=3.0)
        back = RH.read_file(self.h.path())
        self.assertEqual([r[0] for r in back['rows']], [10.0, 20.0, 30.0])
        self.assertEqual(len(back['columns']), 1)            # the same ROI, not a new column
        self.assertEqual(self.text().count('# column '), 1)

    def test_an_unsaved_run_is_kept_in_memory_only(self):
        self.h.start(None, START, thread=False)
        self.feed(10, [target(counts=1)], charge=1.0)
        self.assertEqual(len(self.h.snapshot()['points']), 1)
        self.assertEqual(os.listdir(run_data.run_dir(7)), [])

    def test_long_runs_are_thinned_with_the_last_sample_kept(self):
        with mock.patch.object(RH, 'MAX_RETURNED_POINTS', 10):
            for i in range(1, 36):
                self.feed(10 * i, [target(counts=i)], charge=float(i))
            points = self.h.snapshot()['points']
        self.assertLessEqual(len(points), 11)
        self.assertEqual(points[-1][0], 350.0)


class PileupTests(unittest.TestCase):
    def test_counts_are_those_of_the_view(self):
        """The sample takes each view's integral, which counts what its plot shows."""
        store = get_histogram_config()
        a = store.add_histogram({'boardId': '0', 'channel': 0, 'includePileup': True})
        b = store.add_histogram({'boardId': '0', 'channel': 0, 'includePileup': False})
        ra = store.add_roi(a['id'], {'low': 1, 'high': 2, 'name': 'Peak'})
        rb = store.add_roi(b['id'], {'low': 1, 'high': 2, 'name': 'Peak'})
        try:
            results = [{'histogramId': a['id'], 'roiId': ra['id'], 'net': 11.0},
                       {'histogramId': b['id'], 'roiId': rb['id'], 'net': 7.0}]
            with mock.patch('app.services.roi_analysis.compute_integrals', return_value=results) as compute:
                found = {t['histogram']: t for t in RH._targets()}
            compute.assert_called_once_with()            # the visible, switched-on ROIs
            self.assertEqual(found[a['id']]['counts'], 11.0)
            self.assertEqual(found[b['id']]['counts'], 7.0)
            self.assertNotEqual(found[a['id']]['key'], found[b['id']]['key'])
            self.assertFalse(found[b['id']]['pileup'])
        finally:
            store.delete_histogram(a['id'])
            store.delete_histogram(b['id'])

    def test_no_charge_without_a_current_module(self):
        from app.readers.current import service as current_routes
        from app.readers.current.none import NoCurrentController
        with mock.patch.object(current_routes, 'controller', NoCurrentController()):
            self.assertIsNone(RH._read_charge())
        fake = types.SimpleNamespace(get_accumulated_charge=lambda: 12.5)
        with mock.patch.object(current_routes, 'controller', fake):
            self.assertEqual(RH._read_charge(), 12.5)


class RouteTests(_Scratch):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.token = generate_token(test_account())
        cls.client = cls.app.test_client()
        cls.auth = {'Authorization': f'Bearer {cls.token}'}

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(RH, '_history', self.h)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_run_being_taken(self):
        self.feed(10, [target(counts=100)], charge=2.0)
        r = self.client.get('/histograms/roi_history', headers=self.auth)
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertTrue(body['running'])
        self.assertEqual(body['run_number'], 7)
        self.assertEqual(body['interval_s'], RH.SAMPLE_INTERVAL_S)
        self.assertEqual(body['points'], [[10.0, 2.0, 100.0]])

    def test_a_finished_run_from_its_file(self):
        self.feed(10, [target(counts=100)], charge=2.0)
        self.feed(20, [target(counts=200)], charge=4.0)
        with open(os.path.join(run_data.run_dir(7), 'roi.json'), 'w', encoding='utf-8') as f:
            json.dump({'histograms': [{'id': 'h1', 'rois': [{'id': 'r1', 'color': '#00aa00'}]}]}, f)
        # Another run is being taken now: run 7 is read from its file.
        RH._history = RH.RoiHistory()
        try:
            r = self.client.get('/histograms/roi_history?run=7', headers=self.auth)
        finally:
            RH._history = self.h
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertFalse(body['running'])
        self.assertTrue(body['charge_known'])
        self.assertEqual(body['points'], [[10.0, 2.0, 100.0], [20.0, 4.0, 200.0]])
        self.assertEqual(body['columns'][0]['color'], '#00aa00')
        self.assertEqual(body['columns'][0]['roiId'], 'r1')

    def test_a_run_without_history_and_a_bad_number(self):
        self.assertEqual(self.client.get('/histograms/roi_history?run=99', headers=self.auth).status_code, 404)
        r = self.client.get('/histograms/roi_history?run=seven', headers=self.auth)
        self.assertEqual(r.status_code, 400)
        self.assertIn('message', r.get_json())


class ListingTests(_Scratch):
    def test_listed_with_the_runs_files(self):
        self.feed(10, [target(counts=1)], charge=1.0)
        self.assertEqual(run_data.list_files(7)['roi_history']['name'], 'roi_history.csv')
        manifest = run_metadata_snapshot._artifact_manifest(run_data.run_dir(7))
        self.assertEqual([(a['Name'], a['Role']) for a in manifest], [('roi_history.csv', 'statistics')])
        self.assertIn('region of interest', ro_crate._file_description('roi_history.csv', 'statistics'))
        self.assertEqual(dataset.classify('roi_history.csv'), 'monitoring')
        self.assertTrue(any(mark == 'roi_history.csv' for _, mark, _ in dataset._HOW_TO_READ))


if __name__ == '__main__':
    unittest.main()
