"""
One way to read a series, two places it can be kept.

1. The same query gives the same answer from the built-in store and from a
   Graphite server. The Graphite side is recorded: tests/data/graphite_render/
   holds, for a set of series and queries, the body of /render?format=json as
   whisper 1.1.10 and graphite-web 1.1.10's JSON renderer produce it (record.py
   there made them). Here the same points are written to the built-in store,
   the recorded body is served to the Graphite client by a stand-in for the
   server, and both back-ends are asked through the interface the pages use.

2. Which back-end an experiment uses: a new one the built-in store, one whose
   settings name a Graphite host that server, with nothing changing on upgrade.

3. Everything that reads goes through it: the latest value, the run's
   stats.csv, the alert rules' reader, "which metrics are alive", the current
   modules' push.
"""

import glob
import json
import math
import os
import shutil
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

from app.services import graphite_reader, metric_store, metrics, site
from app.runs import files as run_data
from app.services.metric_store import MetricStore
from app.services.stats_manager import StatsManager
from app.utils.graphite import GraphiteClient

FIXTURES = sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         'data', 'graphite_render', '*.json')))


def load(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


class InAnExperiment(unittest.TestCase):
    """A scratch experiment directory, with a built-in store whose clock the
    test sets."""

    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp(prefix='webdaq-backends-')
        os.chdir(self.tmp)
        os.makedirs('conf')
        self.now = time.time()
        self.store = MetricStore(metric_store.FILE_NAME, clock=lambda: self.now)
        metric_store.close_store()
        metric_store._store = self.store            # what get_store() hands out

    def tearDown(self):
        metric_store.close_store()
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp)

    def configure(self, **config):
        with open(os.path.join('conf', 'stats.json'), 'w', encoding='utf-8') as f:
            json.dump(config, f)
        return config

    def fill(self, fixture):
        """Write a fixture's points the way they were written when recorded:
        'live' as they happened, 'late' all at the time of the queries."""
        for metric, points in fixture['points'].items():
            self.now = max(t for t, _ in points) if fixture['written'] == 'live' else fixture['now']
            self.store.add_many([(metric, value, stamp) for stamp, value in points])
            self.assertTrue(self.store.flush())
        self.now = fixture['now']


class RecordedGraphite:
    """Stands in for requests.get: answers /render with what was recorded for
    exactly that query, and refuses anything else."""

    def __init__(self, fixture):
        self.fixture = fixture
        self.asked = []

    def __call__(self, url, params=None, timeout=None):
        params = params or {}
        self.asked.append((url, dict(params)))
        if not url.endswith('/render'):
            raise AssertionError(f'unexpected request to {url}')
        targets = params['target'] if isinstance(params['target'], list) else [params['target']]
        wanted = (targets, int(params['from']), int(params['until']), params.get('maxDataPoints'))
        for query in self.fixture['queries']:
            if (query['targets'], query['from'], query['until'], query['maxDataPoints']) == wanted:
                response = mock.Mock(status_code=200)
                response.json.return_value = json.loads(json.dumps(query['response']))
                response.raise_for_status.return_value = None
                return response
        raise AssertionError(f'no recorded answer for {wanted}')


class BothBackEndsAnswerAlike(InAnExperiment):
    def assertSameSeries(self, ours, theirs, where):
        self.assertEqual(len(ours), len(theirs), where)
        for (our_time, our_value), (their_time, their_value) in zip(ours, theirs):
            self.assertEqual(our_time, their_time, where)
            if their_value is None or our_value is None:
                self.assertEqual(our_value, their_value, f'{where} at {their_time}')
            else:
                # SQLite and Python add the same doubles in the same order;
                # the last bit of an average is all that may differ.
                self.assertTrue(math.isclose(our_value, their_value, rel_tol=1e-12, abs_tol=1e-12),
                                f'{where} at {their_time}: {our_value} != {their_value}')

    def test_there_are_recordings(self):
        self.assertGreaterEqual(len(FIXTURES), 6)
        self.assertGreaterEqual(sum(len(load(path)['queries']) for path in FIXTURES), 25)

    def test_every_recorded_query_gives_the_same_answer_from_the_built_in_store(self):
        self.configure(metric_backend='builtin')
        builtin = metrics.get_backend()
        self.assertEqual(metrics.kind_of(builtin), 'builtin')
        for path in FIXTURES:
            fixture = load(path)
            self.store.close()
            if os.path.exists(metric_store.FILE_NAME):
                os.remove(metric_store.FILE_NAME)
            self.store = metric_store._store = MetricStore(metric_store.FILE_NAME, clock=lambda: self.now)
            self.fill(fixture)
            server = RecordedGraphite(fixture)
            graphite = GraphiteClient('graphite.example', 80)
            self.assertEqual(metrics.kind_of(graphite), 'graphite')

            for query in fixture['queries']:
                where = f"{os.path.basename(path)} {query['targets']} from {query['from'] - fixture['now']} " \
                        f"until {query['until'] - fixture['now']} max {query['maxDataPoints']}"
                arguments = (str(query['from']), str(query['until']))
                with mock.patch('app.utils.graphite.requests.get', server):
                    if len(query['targets']) == 1:
                        theirs = graphite.get_data(query['targets'][0], *arguments,
                                                   max_data_points=query['maxDataPoints'])
                    elif query['maxDataPoints'] is None:
                        theirs = graphite.get_multiple_targets(query['targets'], *arguments)
                    else:
                        continue        # the client has no call for several targets with a limit

                if len(query['targets']) == 1:
                    ours = builtin.get_data(query['targets'][0], *arguments,
                                            max_data_points=query['maxDataPoints'])
                    self.assertSameSeries(ours, theirs, where)
                else:
                    ours = builtin.get_multiple_targets(query['targets'], *arguments)
                    self.assertEqual(list(ours), list(theirs), where)
                    for name in theirs:
                        self.assertSameSeries(ours[name], theirs[name], f'{where} {name}')

                # The raw body too: what Graphite's /render would have sent.
                rendered = self.store.render(query['targets'], query['from'], query['until'],
                                             query['maxDataPoints'])
                self.assertEqual([s['target'] for s in rendered], [s['target'] for s in query['response']], where)
                for mine, recorded in zip(rendered, query['response']):
                    self.assertSameSeries([(t, v) for v, t in mine['datapoints']],
                                          [(t, v) for v, t in recorded['datapoints']], where)

    def test_a_window_given_as_an_offset_is_the_same_window(self):
        fixture = load(next(p for p in FIXTURES if p.endswith('dense_1hz.json')))
        self.configure(metric_backend='builtin')
        self.fill(fixture)
        target = fixture['queries'][0]['targets'][0]
        builtin = metrics.get_backend()
        for offset, absolute in (('-10s', fixture['now'] - 10), ('-10min', fixture['now'] - 600),
                                 ('-1h', fixture['now'] - 3600)):
            self.assertEqual(builtin.get_data(target, offset, 'now'),
                             builtin.get_data(target, str(absolute), str(fixture['now'])))
        recorded = next(q for q in fixture['queries']
                        if q['from'] == fixture['now'] - 10 and q['maxDataPoints'] is None)
        self.assertEqual([[v, datetime.fromtimestamp(t)] for v, t in recorded['response'][0]['datapoints']],
                         [[v, moment] for moment, v in builtin.get_data(target, '-10s')])

    def test_the_readers_of_history_get_the_same_points_either_way(self):
        # graphite_reader.fetch_series is what the alert rules, the beam
        # current's history and the monitored-value current module read with.
        fixture = load(next(p for p in FIXTURES if p.endswith('sparse_10s_with_gap.json')))
        self.fill(fixture)
        query = next(q for q in fixture['queries'] if q['maxDataPoints'] == 200)
        target = query['targets'][0]
        arguments = dict(from_time=str(query['from']), until_time=str(query['until']), max_points=200, scale=1e3)

        self.configure(metric_backend='builtin')
        ours = graphite_reader.fetch_series(target, **arguments)

        self.configure(metric_backend='graphite', graphite_host='graphite.example', graphite_port=80)
        with mock.patch('app.utils.graphite.requests.get', RecordedGraphite(fixture)):
            theirs = graphite_reader.fetch_series(target, **arguments)

        self.assertGreater(len(theirs), 100)
        self.assertEqual(len(ours), len(theirs))
        for (our_time, our_value), (their_time, their_value) in zip(ours, theirs):
            self.assertEqual(our_time, their_time)
            self.assertAlmostEqual(our_value, their_value, places=6)

    def test_the_latest_value_is_found_the_same_way(self):
        fixture = load(next(p for p in FIXTURES if p.endswith('dense_1hz.json')))
        self.fill(fixture)
        target = fixture['queries'][0]['targets'][0]
        newest = fixture['points'][target][-1]

        manager = StatsManager('graphite.example', 80)
        self.assertEqual(manager.get_backend_kind(), 'builtin')
        value, moment = manager.get_last_value(target)
        self.assertEqual((moment.timestamp(), value), (newest[0], newest[1]))

        # The same question to a Graphite server: the last ten seconds, as
        # recorded, and the newest value in them.
        manager.stats_config.update(metric_backend='graphite')
        answer = mock.Mock(status_code=200)
        answer.json.return_value = fixture['queries'][0]['response']
        with mock.patch('app.utils.graphite.requests.get', return_value=answer) as get:
            value, moment = manager.get_last_value(target)
        self.assertEqual(get.call_args.kwargs['params']['from'], '-10s')
        self.assertEqual((moment.timestamp(), value), (newest[0], newest[1]))

    def test_the_tree_is_listed_in_graphites_shape(self):
        self.configure(metric_backend='builtin')
        self.store.add_many([('accelerator.terminal_voltage', 1.0, self.now),
                             ('ancillary.rates.bo_0.ch_0.totalRate', 2.0, self.now)])
        self.store.flush()
        builtin = metrics.get_backend()
        self.assertEqual(builtin.find_metrics('*'), [{'path': 'accelerator', 'is_leaf': False},
                                                     {'path': 'ancillary', 'is_leaf': False}])
        self.assertEqual(builtin.find_metrics('accelerator.*'),
                         [{'path': 'accelerator.terminal_voltage', 'is_leaf': True}])
        # GraphiteClient.find_metrics gives the same shape from Graphite's two.
        graphite = GraphiteClient('graphite.example', 80)
        answer = mock.Mock(status_code=200)
        answer.json.return_value = [{'id': 'accelerator', 'text': 'accelerator', 'leaf': 0},
                                    {'path': 'ancillary', 'is_leaf': False}]
        with mock.patch('app.utils.graphite.requests.get', return_value=answer):
            self.assertEqual(graphite.find_metrics('*'), builtin.find_metrics('*'))
        self.assertTrue(builtin.check_connection())
        self.assertTrue(builtin.breaker_state()['available'])


class WhichBackEnd(InAnExperiment):
    def test_a_new_experiment_keeps_its_series_itself(self):
        self.assertEqual(metrics.backend_kind(), 'builtin')             # no settings at all
        manager = StatsManager(graphite_host='localhost', graphite_port=80)
        self.assertEqual(manager.get_backend_kind(), 'builtin')
        with open('conf/stats.json', encoding='utf-8') as f:
            self.assertEqual(json.load(f)['metric_backend'], 'builtin')
        self.assertIs(manager.metric_client, metrics.builtin_backend())
        self.assertIs(graphite_reader.get_client(), metrics.builtin_backend())
        self.assertTrue(graphite_reader.is_configured())

    def test_settings_that_name_a_graphite_host_keep_using_it(self):
        # A file from before the choice existed, as an upgrade finds it.
        old = self.configure(graphite_host='lunaserver', graphite_port=8080, carbon_port=2013,
                             graphite_prefix='ancillary.rates.12c12c', paths=[], pinned=[])
        self.assertEqual(metrics.backend_kind(), 'graphite')
        client = graphite_reader.get_client()
        self.assertEqual((client.host, client.port), ('lunaserver', 8080))
        self.assertEqual(metrics.push_target(), ('lunaserver', 2013))
        self.assertEqual(metrics.local_target(), ('lunaserver', 2013))

        manager = StatsManager(graphite_host='localhost', graphite_port=80)
        self.assertEqual(manager.get_backend_kind(), 'graphite')
        self.assertIs(manager.metric_client, manager.graphite_client)
        self.assertEqual((manager.graphite_client.host, manager.graphite_client.port), ('lunaserver', 8080))
        # Written down once; nothing else in the file changed.
        with open('conf/stats.json', encoding='utf-8') as f:
            saved = json.load(f)
        self.assertEqual(saved, {**old, 'metric_backend': 'graphite'})

    def test_the_file_says_it_and_a_change_is_followed_without_a_restart(self):
        self.configure(metric_backend='builtin', graphite_host='lunaserver')
        self.assertEqual(metrics.kind_of(graphite_reader.get_client()), 'builtin')
        self.assertEqual(metrics.push_target(), ('127.0.0.1', 2003))
        self.configure(metric_backend='graphite', graphite_host='lunaserver', graphite_port=81)
        os.utime('conf/stats.json', (time.time() + 5, time.time() + 5))
        client = graphite_reader.get_client()
        self.assertEqual((metrics.kind_of(client), client.host, client.port), ('graphite', 'lunaserver', 81))
        self.configure(metric_backend='nonsense', graphite_host='')
        self.assertEqual(metrics.backend_kind(), 'builtin')

    def test_the_choice_travels_with_the_experiment_template(self):
        self.assertIn('stats.json', site.TEMPLATE_FILES)
        home = os.path.join(self.tmp, 'home')
        os.makedirs(home)
        self.configure(metric_backend='builtin', listener_port=2113,
                       retention={'raw_days': 2, 'minute_days': 30, 'ten_minute_days': 400})
        with mock.patch.dict(os.environ, {'WEBDAQ_HOME': home}):
            site.save_template('conf')
            new = os.path.join(self.tmp, 'next-experiment', 'conf')
            self.assertIn('stats.json', site.apply_template(new))
        current = metrics.settings(metrics.read_config(os.path.join(new, 'stats.json')))
        self.assertEqual((current['backend'], current['listener_port'], current['retention']['raw_days']),
                         ('builtin', 2113, 2))

    def test_the_settings_have_defaults_and_survive_rubbish(self):
        current = metrics.settings({})
        self.assertEqual((current['backend'], current['listener_host'], current['listener_port'],
                          current['listener_enabled'], current['retention']),
                         ('builtin', '127.0.0.1', 2003, True, metric_store.DEFAULT_RETENTION_DAYS))
        current = metrics.settings({'listener_port': 'x', 'carbon_port': 70000, 'graphite_port': None,
                                    'retention': 'long', 'listener_host': '  '})
        self.assertEqual((current['listener_port'], current['carbon_port'], current['graphite_port'],
                          current['listener_host']), (2003, 2003, 80, '127.0.0.1'))
        with open('conf/stats.json', 'w', encoding='utf-8') as f:
            f.write('{not json')
        self.assertEqual(metrics.backend_kind(), 'builtin')

    def test_the_retention_in_the_settings_is_the_stores(self):
        self.configure(metric_backend='builtin',
                       retention={'raw_days': 1, 'minute_days': 5, 'ten_minute_days': 50})
        metrics.builtin_backend().find_metrics('*')
        self.assertEqual(self.store.retention_days, {'raw_days': 1, 'minute_days': 5, 'ten_minute_days': 50})


class EverythingGoesThroughIt(InAnExperiment):
    def test_the_current_modules_write_into_the_store_without_a_socket(self):
        from app.services import monitoring
        from app.utils.carbon import CarbonPusher
        self.configure(metric_backend='builtin')
        host, port = monitoring.carbon_target()
        self.assertEqual(host, metrics.BUILTIN_HOST)
        pusher = CarbonPusher('tetramm')
        with mock.patch('socket.create_connection', side_effect=AssertionError('no socket')):
            self.assertTrue(pusher.send(
                host, port, [('tetram.ch0', 1.25e-6), ('tetram.ch1', -3.0)], self.now - 1))
        self.assertEqual((pusher.state()['target'], pusher.state()['available']), ('the built-in store', True))
        self.store.flush()
        self.assertEqual(self.store.last('tetram.ch0'), (int(self.now - 1), 1.25e-6))
        self.assertEqual(self.store.last('tetram.ch1'), (int(self.now - 1), -3.0))

    def test_a_picoammeter_follows_the_setting_into_the_store(self):
        from app.routes.current import _push_to_monitoring
        from app.utils.rbd9103 import RBD9103Controller
        self.configure(metric_backend='builtin')
        controller = RBD9103Controller(graphite_host='localhost', graphite_port=2003)
        _push_to_monitoring(controller)
        controller._push_metrics([('rbd9103.current', 4.5e-9)], self.now)
        self.store.flush()
        self.assertEqual(self.store.last('rbd9103.current'), (int(self.now), 4.5e-9))

    def test_the_runs_stats_file_is_written_from_the_built_in_store(self):
        manager = StatsManager(graphite_host='localhost', graphite_port=80)
        manager.add_path('accelerator.terminal_voltage', 'Terminal voltage', 'kV')
        manager.add_path('lab.vacuum.pressure', 'Pressure', 'mbar')
        manager.add_path('lab.not.sent', 'Never sent', '')
        stop = [False]

        def feed():
            i = 0
            while not stop[0]:
                self.now = time.time()
                self.store.add_many([('accelerator.terminal_voltage', 350.0 + i, None),
                                     ('lab.vacuum.pressure', 2.5e-6, None)])
                i += 1
                time.sleep(0.1)
        import threading
        feeder = threading.Thread(target=feed)
        feeder.start()
        try:
            time.sleep(0.8)
            with mock.patch('app.services.daq_manager.get_daq_manager'):
                self.assertTrue(manager.start_run(7))
            time.sleep(2.6)
            self.assertTrue(manager.stop_run())
        finally:
            stop[0] = True
            feeder.join()

        recorded = run_data.read_stats(7)
        self.assertTrue(recorded['available'])
        self.assertEqual(recorded['columns'], ['Time [s]', 'Terminal voltage [kV]', 'Pressure [mbar]',
                                               'Never sent'])
        self.assertEqual([m['source'] for m in recorded['metrics']],
                         ['accelerator.terminal_voltage', 'lab.vacuum.pressure', 'lab.not.sent'])
        self.assertGreaterEqual(len(recorded['samples']), 2)
        for _elapsed, voltage, pressure, never in recorded['samples']:
            self.assertGreaterEqual(voltage, 350.0)
            self.assertEqual(pressure, 2.5e-6)
            self.assertEqual(never, 0.0)              # a metric with no data is 0, as with Graphite

    def test_the_metrics_that_are_alive_are_found_in_the_built_in_store(self):
        from app.services import metric_discovery
        self.configure(metric_backend='builtin')
        now = int(self.now)
        self.store.add_many(
            [('accelerator.terminal_voltage', 350.0 + i, now - 60 + i) for i in range(60)]
            + [('lab.vacuum.pressure', 2e-6, now - 30)]
            + [('ancillary.rates.bo_0.ch_0.totalRate', 100.0, now - 5)]      # the DAQ's own: left out
            + [('tetram.ch0', 1e-6, now - 5)])                               # the current module's too
        self.store.flush()
        found = metric_discovery.recent_metrics(metrics.get_backend(), ['ancillary.rates'], '-1h', refresh=True)
        self.assertEqual([m['path'] for m in found['metrics']],
                         ['accelerator.terminal_voltage', 'lab.vacuum.pressure'])
        voltage = found['metrics'][0]
        self.assertEqual(voltage['value'], 409.0)
        self.assertEqual(voltage['trend'], [350.0 + i for i in range(60)])

    def test_an_alert_rule_reads_its_value_from_the_built_in_store(self):
        from app.services import alerting
        self.configure(metric_backend='builtin')
        self.assertIsNone(alerting._live_metric_value('lab.vacuum.pressure'))
        self.store.add_many([('lab.vacuum.pressure', 3e-6, self.now - 20), ('lab.vacuum.pressure', 4e-6, self.now - 2)])
        self.store.flush()
        self.assertEqual(alerting._live_metric_value('lab.vacuum.pressure'), 4e-6)


class Failures(unittest.TestCase):
    """What a query that could not be answered becomes: never a 500."""

    def test_each_kind_has_an_honest_status(self):
        import requests
        from app.utils.graphite import GraphiteUnavailable
        graphite = GraphiteClient('lunaserver', 80)
        builtin = metrics.builtin_backend()
        refused = requests.exceptions.HTTPError('400 Client Error')
        refused.response = mock.Mock(status_code=400)
        wrapped = requests.RequestException('HTTP error from Graphite server: 400')
        wrapped.__context__ = refused
        broken = requests.exceptions.HTTPError('502 Bad Gateway')
        broken.response = mock.Mock(status_code=502)
        for error, backend, status, reason in (
                (GraphiteUnavailable('marked unavailable'), graphite, 503, 'unreachable'),
                (requests.RequestException('Connection error to Graphite server'), graphite, 503, 'unreachable'),
                (TimeoutError('Timeout querying Graphite'), graphite, 503, 'unreachable'),
                (wrapped, graphite, 400, 'bad_request'),
                (broken, graphite, 503, 'unreachable'),
                (ValueError('Expecting value: line 1'), graphite, 502, 'bad_answer'),
                (ValueError("Invalid offset unit 'm'"), builtin, 400, 'bad_request'),
                (metric_store.MetricStoreError('file is not a database'), builtin, 503, 'unreachable'),
                (RuntimeError('anything else'), graphite, 503, 'unreachable')):
            got_status, body = metrics.explain(error, backend)
            self.assertEqual((got_status, body['reason']), (status, reason), repr(error))
            self.assertEqual(body['backend'], metrics.kind_of(backend))
            self.assertTrue(body['error'] and body['message'])
        _status, body = metrics.explain(GraphiteUnavailable('x'), graphite)
        self.assertEqual(body['message'], 'Graphite at lunaserver:80 is not answering.')


if __name__ == '__main__':
    unittest.main()
