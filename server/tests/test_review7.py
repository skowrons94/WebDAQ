"""
What the review of the parts nobody had read found, and the shift tester's
server-side findings, kept found: coincidence offsets and rollback, the
coincidence file after a failed write, exports during a conversion and of
monitor logs, deposit drafts, charge per time bin, ROI records, gauges out of
range in alarm rules, "sent" only when sent, Grafana not set up, discovery
on several bus addresses.
"""

import json
import math
import os
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class Coincidences(unittest.TestCase):
    def test_an_offset_must_be_a_finite_small_number(self):
        from app.services import coincidences
        for bad in ('nan', 'inf', 1e300, -2e9, 'x'):
            with self.assertRaises(ValueError, msg=bad):
                coincidences.normalise_config({'offsets_ns': {'0:1': bad}})
        ok = coincidences.normalise_config({'offsets_ns': {'0:1': -12.5}})
        self.assertEqual(ok['offsets_ns'], {'0:1': -12.5})

    def test_a_refused_change_is_not_left_on_disk(self):
        from app.services import coincidences
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'coincidences.json')
            builder = coincidences.CoincidenceBuilder(config_path=path) \
                if 'config_path' in coincidences.CoincidenceBuilder.__init__.__code__.co_varnames \
                else coincidences.CoincidenceBuilder(path)
            before = builder.get_config()
            builder._acq = mock.Mock(get_boards=lambda: [])
            with mock.patch.object(builder, '_setup', side_effect=[RuntimeError('refused'), None]):
                with self.assertRaises(RuntimeError):
                    builder.set_config({**before, 'latency_ms': 5000})
            self.assertEqual(builder.get_config()['latency_ms'], before['latency_ms'])
            if os.path.exists(path):
                with open(path) as f:
                    self.assertEqual(json.load(f).get('latency_ms', before['latency_ms']), before['latency_ms'])
            builder._acq = None


class TheCoincidenceFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def records(self, events):
        from app.services.coincidence_file import RECORD_DTYPE
        recs = np.zeros(len(events), dtype=RECORD_DTYPE)
        recs['event'] = events
        return recs

    def test_a_failed_write_leaves_whole_records(self):
        from app.services import coincidence_file as cf
        writer = cf.CoincidenceFileWriter(self.dir.name, 3, {'boards': []})
        writer.write(self.records([1, 1, 2]))
        real = writer._file

        class HalfThenFull:
            def __getattr__(self, name):
                return getattr(real, name)

            def write(self, data):
                real.write(data[:len(data) // 2 + 3])
                raise OSError('disk full')

        writer._file = HalfThenFull()
        with self.assertRaises(OSError):
            writer.write(self.records([3, 3]))
        writer._file = real
        writer.write(self.records([4]))
        writer.close()
        _, hits = cf.read_coincidence_file(writer.paths[0])
        self.assertEqual(list(hits['event']), [1, 1, 2, 4])

    def test_a_new_part_that_cannot_be_opened_keeps_the_old_one(self):
        from app.services import coincidence_file as cf
        writer = cf.CoincidenceFileWriter(self.dir.name, 3, {'boards': []})
        writer.write(self.records([1]))
        with mock.patch('builtins.open', side_effect=OSError('no more files')):
            with self.assertRaises(OSError):
                writer.new_settings({'boards': [], 'changed': True})
        writer.write(self.records([2]))
        writer.close()
        self.assertEqual(len(writer.paths), 1)
        _, hits = cf.read_coincidence_file(writer.paths[0])
        self.assertEqual(list(hits['event']), [1, 2])

    def test_a_run_that_did_not_end_drops_its_last_event(self):
        from app.services import coincidence_file as cf
        writer = cf.CoincidenceFileWriter(self.dir.name, 3, {'boards': []})
        writer.write(self.records([1, 2, 2]))
        writer.close()
        self.assertEqual(list(cf.read_coincidence_file(writer.paths[0])[1]['event']), [1, 2, 2])
        self.assertEqual(list(cf.read_coincidence_file(writer.paths[0], complete=False)[1]['event']), [1])

    def test_a_failed_conversion_leaves_no_part_file(self):
        from app.services import coincidence_file as cf
        out = os.path.join(self.dir.name, 'run3_coinc.root')
        with mock.patch.object(cf, '_to_root', side_effect=RuntimeError('boom')):
            open(out + '.part', 'w').close()
            with self.assertRaises(RuntimeError):
                cf.to_root(['x.wdqc'], out)
        self.assertFalse(os.path.exists(out + '.part'))


class Exports(InItsOwnExperiment):
    def test_monitor_logs_are_monitoring_files(self):
        from app.services import dataset
        self.assertEqual(dataset.classify('current_faraday_cup.txt'), 'monitoring')
        self.assertEqual(dataset.classify('current_source.json'), 'configuration')
        self.assertEqual(dataset._role('current_faraday_cup.txt', 'monitoring'), 'beam-current')

    def test_a_root_file_being_converted_is_left_out(self):
        from app import db
        from app.models.run_metadata import RunMetadata
        from app.services import dataset
        from datetime import datetime
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=21, start_time=datetime(2026, 1, 1, 1), end_time=datetime(2026, 1, 1, 2)))
            db.session.commit()
        os.makedirs(os.path.join('data', 'run21'), exist_ok=True)
        for name in ('run21.caendat', 'run21.root'):
            with open(os.path.join('data', 'run21', name), 'wb') as f:
                f.write(b'x' * 10)
        with self.app.app_context(), mock.patch.object(dataset, '_converting', return_value=True):
            planned = dataset.plan({'runs': [21]}, ['raw', 'converted'])
        names = [f['name'] for run in planned['runs'] for f in run['files']] if 'runs' in planned else \
            [f['name'] for run in planned.get('planned_runs', []) for f in run['files']]
        self.assertNotIn('run21.root', names)
        self.assertTrue(any('converted' in s.get('reason', '') for s in planned.get('skipped', [])))

    def test_a_viewer_does_not_download_a_deposit_draft(self):
        from app.services import exports
        self.make('vera', 'viewer')
        vera = self.login('vera')
        with mock.patch.object(exports, 'get', return_value={'id': 'x', 'kind': 'deposit'}):
            response = self.client.get('/exports/20260101T000000Z-abcdef/download', headers=vera)
        self.assertEqual(response.status_code, 403)

    def test_the_folder_of_an_admins_export_is_not_shown_to_others(self):
        from flask import g
        from app.services import exports
        state = {'id': 'x', 'location': '/srv/data', 'directory': '/srv/data/x', 'status': 'done', 'outputs': []}
        with self.app.test_request_context():
            g.experiment_role = 'operator'
            shown = exports.public(state)
            self.assertNotIn('directory', shown)
            g.experiment_role = 'admin'
            self.assertEqual(exports.public(state)['directory'], '/srv/data/x')

    def test_an_operator_does_not_cancel_a_deposit_build(self):
        from app.services import exports
        self.make('olek', 'operator')
        olek = self.login('olek')
        with mock.patch.object(exports, 'get', return_value={'id': 'x', 'kind': 'deposit', 'description': 'd'}):
            response = self.client.post('/exports/20260101T000000Z-abcdef/cancel', headers=olek)
        self.assertEqual(response.status_code, 409)


class Deposits(unittest.TestCase):
    def test_a_late_upload_step_leaves_a_discarded_deposit_discarded(self):
        from app.services import deposits
        stored = [{'id': 'd1', 'status': 'discarded'}]
        with mock.patch.object(deposits, '_all', return_value=stored), \
                mock.patch.object(deposits, '_save_all'):
            deposits._change('d1', _unless_discarded=True, status='interrupted')
        self.assertEqual(stored[0]['status'], 'discarded')


class Analysis(unittest.TestCase):
    def test_a_slow_monitor_still_gives_charge_per_bin(self):
        from app.services.analysis_nodes import charge_per_bin
        t = np.arange(0, 121, 15.0)                       # read every 15 s
        v = np.full(t.size, 2.0)                          # 2 µA
        charge, covered = charge_per_bin(t, v, np.array([0, 60, 120.0]), 0.0, 120.0)
        self.assertAlmostEqual(float(np.sum(charge)), 240.0, places=6)

    def test_no_sliver_of_a_last_bin(self):
        from app.services.analysis_nodes import time_edges
        self.assertEqual(list(time_edges(0, 10.2, 1)), list(range(10)) + [10.2])
        self.assertEqual(list(time_edges(0, 10.7, 1)), list(range(11)) + [10.7])


class ROIs(unittest.TestCase):
    def test_a_bound_past_the_axis_takes_no_overflow(self):
        from app.services.roi_analysis import _integrate
        from app.utils.hist import TH1F
        h = TH1F('h', 'h', 10, 0, 10)
        # Underflow (bin 0) and overflow (bin 11) hold one count each.
        for index in (0, 1, 10, 11):
            h.SetBinContent(index, 1.0)
        self.assertEqual(_integrate(h, -100, 100), 2.0)

    def test_an_unread_spectrum_is_no_count_in_the_record(self):
        from app.services import roi_analysis
        store = mock.Mock()
        store.list_histograms.return_value = [{'id': 'h1', 'boardId': '0', 'channel': 0, 'customLabel': '',
                                               'label': 'ch0', 'includePileup': True, 'includeSaturated': True,
                                               'rois': [{'id': 'r1', 'name': 'peak', 'low': 1, 'high': 2}]}]
        store.get_settings.return_value = {}
        with mock.patch.object(roi_analysis, 'get_histogram_config', return_value=store), \
                mock.patch.object(roi_analysis, 'compute_integrals', return_value=[
                    {'histogramId': 'h1', 'roiId': 'r1', 'unread': True, 'gross': 0.0,
                     'background': None, 'net': 0.0}]):
            snapshot = roi_analysis.build_snapshot(5)
        roi = snapshot['histograms'][0]['rois'][0]
        self.assertIsNone(roi['gross'])
        self.assertIn('could not be read', roi['error'])


class GaugesOutOfRange(unittest.TestCase):
    def test_a_rule_is_settled_only_where_the_range_tells(self):
        from app.services.alarm_sources import out_of_range_value as v
        above = {'condition': 'above', 'threshold': 1e-6}
        # Below a range that ends at 5e-4: maybe above 1e-6, maybe not.
        self.assertIsNone(v('underrange', 5e-4, above))
        # Below a range that ends at 1e-8: surely not above 1e-6.
        self.assertFalse(v('underrange', 1e-8, above) > 1e-6)
        below = {'condition': 'below', 'threshold': 1e-3}
        self.assertTrue(v('underrange', 5e-4, below) < 1e-3)
        self.assertTrue(v('overrange', 1000.0, {'condition': 'above', 'threshold': 10}) > 10)
        self.assertIsNone(v('overrange', 1.0, {'condition': 'above', 'threshold': 10}))
        self.assertIsNone(v('underrange', 1e-8, {'condition': 'changed'}))


class Alerts(InItsOwnExperiment):
    def test_grafana_never_set_up_lists_no_rules_and_no_error(self):
        from app.routes import grafana as grafana_routes
        client = grafana_routes.grafana_client
        with mock.patch.object(client, 'explicit', False), \
                mock.patch.object(client, 'list_alert_rules', side_effect=AssertionError('asked')):
            self.make('ana', 'admin')
            response = self.client.get('/grafana/alert-rules', headers=self.login('ana'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), [])

    def test_an_alarm_says_sent_only_when_it_went_somewhere(self):
        from app.services import alerting
        manager = alerting.get_alert_manager() if hasattr(alerting, 'get_alert_manager') else None
        if manager is None:
            self.skipTest('no alert manager here')
        rule = {'id': 'r-test', 'type': 'rule', 'name': 'Beam low', 'transports': [], 'severity': 'warning',
                'params': {'source': 'beam_current', 'condition': 'below', 'threshold': 1, 'unit': 'µA'}}
        # Not the logbook entry: its background write would still hold the
        # test's database when the folder is removed (Windows refuses that).
        with mock.patch.object(manager._aside, 'submit'):
            fired = manager._fire(rule, '', 'Beam low', ['Beam is 0.5 µA'], time.time() + 1e6, 0.5)
        alarm = manager.alarms.find_open('r-test', '')
        self.assertIsNotNone(alarm)
        self.assertEqual(alarm['notifications'], 0)
        manager.alarms.clear('r-test', '', time.time() + 1e6)

    def test_the_rebin_factor_is_checked(self):
        self.make('ana', 'admin')
        ana = self.login('ana')
        for bad in ('x', 0, 1.5, True, 1e9):
            response = self.client.post('/histograms/rebin', json={'factor': bad}, headers=ana)
            self.assertEqual(response.status_code, 400, bad)
        self.assertEqual(self.client.post('/histograms/rebin', json={'factor': 4}, headers=ana).status_code, 200)
        self.client.post('/histograms/rebin', json={'factor': 1}, headers=ana)


class Discovery(unittest.TestCase):
    def test_every_answering_bus_address_is_found(self):
        from app.readers.slow_control import registry, simulators, transport
        from app.readers.slow_control import service as slow_control
        from tests.test_slow_control import Clock
        clock = Clock()
        simulators.reset_world(clock)
        simulators.forget_ports()
        transport.forget_all()
        with tempfile.TemporaryDirectory() as folder:
            m = slow_control.Manager(path=os.path.join(folder, 'sc.json'), clock=clock,
                                     write_metrics=lambda points: None)
            try:
                m.start_discovery(ports=['sim:pfeiffer_turbo:1'], drivers=['pfeiffer_turbo'], simulated=True)
                for _ in range(300):
                    if m.discovery_status()['state'] == 'done':
                        break
                    time.sleep(0.02)
                found = sorted(f['address'] for f in m.discovery_status()['found'])
            finally:
                m.stop()
        self.assertEqual(found, [1, 2])
        self.assertEqual(slow_control._discovery_addresses(registry.get('pfeiffer_turbo'))[:1],
                         [registry.get('pfeiffer_turbo').address[0]])


if __name__ == '__main__':
    unittest.main()
