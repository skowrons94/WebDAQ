"""
What the third round of testers found, kept found:

* an ROI edit made on values someone changed since is refused (409), and an
  edit of one field leaves the others as they are now;
* a gate save made on gates someone changed since is refused (409);
* the dashboard configuration has a revision that moves with every change,
  for an open page to pick other people's changes up;
* an ROI added with no colour takes one its histogram does not use, never
  the spectrum's blue.
"""

import os
import tempfile
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class FoundInRoundThree(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.ana = self.login('ana')

    def post(self, path, body):
        return self.client.post(path, json=body, headers=self.ana)

    def put(self, path, body):
        return self.client.put(path, json=body, headers=self.ana)

    def _histogram(self, **extra):
        made = self.post('/histograms/config/histograms', {'boardId': '0', 'channel': 0, **extra})
        self.assertEqual(made.status_code, 201, made.get_json())
        return made.get_json()

    def test_an_roi_edit_on_values_changed_since_is_refused(self):
        histogram = self._histogram()
        path = f"/histograms/config/histograms/{histogram['id']}/rois"
        roi = self.post(path, {'low': 4000, 'high': 5600, 'name': 'ROI 2'}).get_json()
        # A colleague moves it.
        self.assertEqual(self.put(f"{path}/{roi['id']}", {'low': 4200, 'high': 5400,
                                                          'name': 'Colleague'}).status_code, 200)
        # This page renames it, made on the old name: refused, nothing changed.
        stale = self.put(f"{path}/{roi['id']}", {'name': 'Mine', 'base': {'name': 'ROI 2'}})
        self.assertEqual(stale.status_code, 409, stale.get_json())
        self.assertEqual(stale.get_json()['code'], 'stale')
        # Only the colour, made on the colour it had: the colleague's edges stay.
        done = self.put(f"{path}/{roi['id']}", {'color': '#00ff00', 'base': {'color': roi['color']}})
        self.assertEqual(done.status_code, 200, done.get_json())
        self.assertEqual((done.get_json()['low'], done.get_json()['high'], done.get_json()['name']),
                         (4200.0, 5400.0, 'Colleague'))
        # Gone elsewhere: 404.
        self.client.delete(f"{path}/{roi['id']}", headers=self.ana)
        self.assertEqual(self.put(f"{path}/{roi['id']}", {'name': 'x', 'base': {'name': 'Colleague'}}).status_code, 404)

    def test_the_configuration_revision_moves_with_every_change(self):
        before = self.client.get('/histograms/config/revision', headers=self.ana).get_json()['revision']
        self.assertEqual(self.client.get('/histograms/config', headers=self.ana).get_json()['revision'], before)
        histogram = self._histogram()
        after = self.client.get('/histograms/config/revision', headers=self.ana).get_json()['revision']
        self.assertNotEqual(after, before)
        self.post(f"/histograms/config/histograms/{histogram['id']}/rois", {'low': 1, 'high': 2})
        self.assertNotEqual(self.client.get('/histograms/config/revision', headers=self.ana).get_json()['revision'], after)

    def test_an_roi_without_a_colour_takes_a_free_one_never_blue(self):
        histogram = self._histogram()
        path = f"/histograms/config/histograms/{histogram['id']}/rois"
        colours = [self.post(path, {'low': i, 'high': i + 1}).get_json()['color'] for i in range(15)]
        self.assertEqual(colours[:3], ['#ff0000', '#00ff00', '#ff7f00'])
        self.assertEqual(len(set(colours[:14])), 14)
        self.assertNotIn('#0000ff', colours)
        self.assertNotIn('#000080', colours)
        # A colour given is kept.
        self.assertEqual(self.post(path, {'low': 50, 'high': 60, 'color': '#0000ff'}).get_json()['color'], '#0000ff')

    def test_a_gate_save_on_gates_changed_since_is_refused(self):
        from app.services import coincidences as C
        from app.routes import coincidences as routes
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        builder = C.CoincidenceBuilder(os.path.join(tmp.name, 'coincidences.json'))
        gate = {'id': 'g', 'name': 'Front/back', 'channels': [{'board': '0', 'channel': 0}],
                'partners': [{'board': '0', 'channel': 1}], 'window_ns': 50, 'dt_range_ns': 200}
        with mock.patch.object(routes, '_builder', return_value=builder):
            builder.set_config({'gates': [gate]})
            mine = self.client.get('/coincidences/config', headers=self.ana).get_json()
            # A colleague widens the window.
            theirs = self.put('/coincidences/config', {**mine, 'gates': [{**gate, 'window_ns': 200}]})
            self.assertEqual(theirs.status_code, 200, theirs.get_json())
            # This page saves its change made on the old gates: refused, theirs kept.
            stale = self.put('/coincidences/config', {**mine, 'gates': [{**gate, 'window_ns': 30}],
                                                      'baseRevision': mine['revision']})
            self.assertEqual(stale.status_code, 409, stale.get_json())
            self.assertEqual(stale.get_json()['config']['gates'][0]['window_ns'], 200)
            self.assertEqual(builder.get_config()['gates'][0]['window_ns'], 200)
            # Made on theirs: saved.
            fresh = stale.get_json()['config']
            done = self.put('/coincidences/config', {**fresh, 'gates': [{**gate, 'window_ns': 30}],
                                                     'baseRevision': fresh['revision']})
            self.assertEqual(done.status_code, 200, done.get_json())
            self.assertEqual(builder.get_config()['gates'][0]['window_ns'], 30)
            # What runs save is the run panel's: changing it moves no revision.
            self.assertEqual(C.revision({**builder.get_config(), 'raw_data': False}),
                             C.revision(builder.get_config()))
