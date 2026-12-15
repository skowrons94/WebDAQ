"""
The stats and monitoring routes with either back-end, and with none reachable.

A laboratory that installs WebDAQ has no Graphite server. Its pages must then
show "no data yet", and with a Graphite server that is down "the metric server
is not answering" — in both cases from an answer that says so (200 with
nothing in it, 503 with a reason, 400 for a question that cannot be answered),
never from a server error.
"""

import json
import os
import shutil
import socket
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

from app import create_app                      # noqa: E402
from app.services import audit, metric_store, metrics  # noqa: E402
from app.utils.jwt_utils import generate_token  # noqa: E402
from tests import test_account                  # noqa: E402


def closed_port() -> int:
    """A port of this computer with nothing behind it."""
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class MetricRouteCase(unittest.TestCase):
    """The application in a scratch experiment directory, whose settings the
    test chooses."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.viewer = {'Authorization': f"Bearer {generate_token(test_account('viewer'))}"}
        cls.client = cls.app.test_client()

    def setUp(self):
        from app.routes.stats import stats_manager
        from app.services import metric_discovery
        self.manager = stats_manager
        self.before = json.loads(json.dumps(stats_manager.stats_config))
        self.before_client = (stats_manager.graphite_client.host, stats_manager.graphite_client.port,
                              stats_manager.graphite_client.base_url)
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp(prefix='webdaq-metric-routes-')
        os.chdir(self.tmp)
        os.makedirs('conf')
        metric_store.close_store()
        metric_discovery._cache.update(at=0.0, key=None, result=None)

    def tearDown(self):
        metrics.stop()
        self.manager.stats_config.clear()
        self.manager.stats_config.update(self.before)
        client = self.manager.graphite_client
        client.host, client.port, client.base_url = self.before_client
        client.reset_breaker()
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp)

    def use(self, **config):
        """Make these the experiment's monitoring settings, in the file and
        in the statistics manager that the routes share."""
        self.manager.stats_config.clear()
        self.manager.stats_config.update({'paths': [], 'pinned': [], **config})
        self.assertTrue(self.manager._save_config(self.manager.stats_config))
        if config.get('graphite_host'):
            client = self.manager.graphite_client
            client.host, client.port = config['graphite_host'], config.get('graphite_port', 80)
            client.base_url = f'http://{client.host}:{client.port}'
            client.reset_breaker()

    def get(self, url, **kwargs):
        return self.client.get(url, headers=self.auth, **kwargs)

    def post(self, url, payload=None, **kwargs):
        return self.client.post(url, headers=self.auth, json=payload, **kwargs)


READING_ROUTES = (
    '/stats/metric/accelerator.terminal_voltage',
    '/stats/metric/accelerator.terminal_voltage?from=-30min',
    '/stats/metric/accelerator.terminal_voltage/last',
    '/stats/terminal_voltage', '/stats/column_current', '/stats/extraction_voltage',
    '/stats/board_rates?board_id=0&board_name=V1730&channel=1',
    '/stats/board_rates_pu?board_id=0&board_name=V1730&channel=1',
    '/stats/board_rates_satu?board_id=0&board_name=V1730&channel=1',
    '/stats/board_rates_lost?board_id=0&board_name=V1730&channel=1',
    '/stats/board_rates_dt?board_id=0&board_name=V1730&channel=1',
    '/stats/browse', '/stats/browse?prefix=accelerator', '/stats/browse?search=volt',
    '/stats/recent', '/stats/recent?refresh=1',
    '/stats/connection', '/stats/graphite_config', '/stats/paths', '/stats/pinned',
    '/stats/run/status', '/stats/sampling',
    '/monitoring/status', '/metrics/status',
    '/current/graphite_config', '/current/history?seconds=30',
)


class NoGraphiteAnywhere(MetricRouteCase):
    """A new installation: the built-in store, and not one point in it yet."""

    def setUp(self):
        super().setUp()
        self.use(metric_backend='builtin')

    def test_every_route_answers_and_none_of_them_with_an_error(self):
        for url in READING_ROUTES:
            response = self.get(url)
            self.assertEqual(response.status_code, 200, f'{url}: {response.get_data(as_text=True)[:200]}')
        # Nothing was created by looking.
        self.assertFalse(os.path.exists(metric_store.FILE_NAME))

    def test_the_four_that_used_to_be_server_errors_say_no_data(self):
        for url in ('/stats/metric/accelerator.terminal_voltage', '/stats/terminal_voltage',
                    '/stats/column_current', '/stats/extraction_voltage'):
            response = self.get(url)
            self.assertEqual((response.status_code, response.get_json()), (200, []), url)
        self.assertEqual(self.get('/stats/metric/accelerator.terminal_voltage/last').get_json(),
                         {'value': None, 'timestamp': None})

    def test_the_light_is_green_and_says_which_store(self):
        body = self.get('/stats/connection').get_json()
        self.assertEqual((body['reachable'], body['backend'], body['label'], body['error']),
                         (True, 'builtin', 'Built-in store', ''))
        status = self.get('/monitoring/status').get_json()
        self.assertEqual(status['backend'], 'builtin')
        self.assertFalse(status['graphite']['reachable'])
        self.assertEqual(status['builtin']['listener']['port'], 2003)
        self.assertEqual(status['builtin']['store']['metrics'], 0)

    def test_what_is_sent_is_then_there(self):
        now = int(time.time())
        metrics.write([('accelerator.terminal_voltage', 350.0 + i, now - 9 + i) for i in range(10)]
                      + [('accelerator.upcharge_current', 42.0, now - 1)])
        metric_store.get_store().flush()

        series = self.get('/stats/metric/accelerator.terminal_voltage?from=-30s').get_json()
        values = [value for _moment, value in series if value is not None]
        self.assertEqual(values, [350.0 + i for i in range(10)])
        # The same values by the older name. Not the same grid: "-30s" is read
        # again at the second request, which can fall in the next second.
        alias = self.get('/stats/terminal_voltage?from=-30s').get_json()
        self.assertEqual([value for _moment, value in alias if value is not None], values)
        last = self.get('/stats/metric/accelerator.terminal_voltage/last').get_json()
        self.assertEqual(last['value'], 359.0)
        self.assertTrue(last['timestamp'])
        self.assertEqual([v for _m, v in self.get('/stats/column_current?from=-30s').get_json()
                          if v is not None], [42.0])

        self.assertEqual(self.get('/stats/browse').get_json()['nodes'],
                         [{'path': 'accelerator', 'is_leaf': False}])
        self.assertEqual([n['path'] for n in self.get('/stats/browse?prefix=accelerator').get_json()['nodes']],
                         ['accelerator.terminal_voltage', 'accelerator.upcharge_current'])
        self.assertEqual([n['path'] for n in self.get('/stats/browse?search=volt').get_json()['nodes']],
                         ['accelerator.terminal_voltage'])
        recent = self.get('/stats/recent?refresh=1').get_json()
        self.assertEqual([m['path'] for m in recent['metrics']],
                         ['accelerator.terminal_voltage', 'accelerator.upcharge_current'])

    def test_a_sample_carries_the_moment_it_was_taken_in_any_time_zone(self):
        # The overview's metric cards show the sample time and call a reading
        # stale from it: a server off UTC must not shift it by its offset.
        from datetime import datetime, timezone
        from email.utils import parsedate_to_datetime
        stamp = int(time.time()) - 3
        metrics.write([('lab.vacuum', 1.5e-6, stamp)])
        metric_store.get_store().flush()
        # Windows has no time.tzset: there the request runs in the runner's own zone.
        tzset = getattr(time, 'tzset', lambda: None)
        with mock.patch.dict(os.environ, {'TZ': 'Asia/Tokyo'}):
            tzset()
            series = self.get('/stats/metric/lab.vacuum?from=-30s').get_json()
            last = self.get('/stats/metric/lab.vacuum/last').get_json()
        tzset()
        moments = [parsedate_to_datetime(m) for m, v in series if v is not None]
        self.assertEqual(len(moments), 1)
        self.assertLessEqual(abs(moments[0].timestamp() - stamp), 10)
        when = datetime.fromisoformat(last['timestamp'])
        self.assertIsNotNone(when.tzinfo)
        self.assertLessEqual(abs(when.astimezone(timezone.utc).timestamp() - stamp), 10)

    def test_a_board_rate_is_scaled_only_where_it_has_a_value(self):
        now = int(time.time())
        metrics.write([('ancillary.rates.V1730.ch_1.deadTime', 0.25, now - 2)])
        metric_store.get_store().flush()
        body = self.get('/stats/board_rates_dt?board_id=0&board_name=V1730&channel=1&from=-5s').get_json()
        self.assertEqual(sorted({value for _m, value in body}, key=lambda v: (v is not None, v)), [None, 25.0])
        self.assertEqual(self.get('/stats/board_rates_dt?board_id=0').status_code, 400)

    def test_a_window_that_is_not_one_is_refused_in_words(self):
        for url in ('/stats/metric/lab.x?from=-30m', '/stats/metric/lab.x?from=yesterday',
                    '/stats/metric/lab.x?until=soon', '/stats/terminal_voltage?from=-5',
                    '/stats/metric/lab.x/last?from=-30m'):
            response = self.get(url)
            self.assertEqual(response.status_code, 400, url)
            body = response.get_json()
            self.assertEqual((body['reason'], body['backend']), ('bad_request', 'builtin'), url)
            self.assertTrue(body['error'])
        self.assertEqual(self.get('/stats/recent?window=-1parsec').status_code, 400)
        self.assertEqual(self.get('/stats/recent?window=1h').status_code, 400)

    def test_a_store_that_cannot_be_read_is_503_with_the_reason(self):
        with open(metric_store.FILE_NAME, 'wb') as f:
            f.write(b'not a database at all' * 400)
        for url in ('/stats/metric/accelerator.terminal_voltage', '/stats/terminal_voltage'):
            response = self.get(url)
            self.assertEqual(response.status_code, 503, url)
            body = response.get_json()
            self.assertEqual((body['reason'], body['backend']), ('unreachable', 'builtin'))
            self.assertIn('built-in store', body['message'])
        self.assertEqual(self.get('/stats/metric/accelerator.terminal_voltage/last').get_json()['value'], None)
        self.assertEqual(self.get('/stats/browse').get_json()['nodes'], [])
        self.assertEqual(self.get('/stats/recent?refresh=1').status_code, 200)
        connection = self.get('/stats/connection').get_json()
        self.assertFalse(connection['reachable'])
        self.assertIn('metrics.db', connection['error'])

    def test_they_all_need_a_session(self):
        for url in READING_ROUTES + ('/metrics/push',):
            if url.startswith('/current/history'):
                continue
            method = self.client.post if url == '/metrics/push' else self.client.get
            self.assertEqual(method(url).status_code, 401, url)


class AGraphiteServerThatIsNotThere(MetricRouteCase):
    """Settings that name a Graphite server, and nothing answers there."""

    def setUp(self):
        super().setUp()
        self.use(graphite_host='127.0.0.1', graphite_port=closed_port(), metric_backend='graphite')

    def test_no_route_is_a_server_error(self):
        for url in READING_ROUTES:
            response = self.get(url)
            self.assertIn(response.status_code, (200, 503), f'{url}: {response.get_data(as_text=True)[:200]}')
            self.assertTrue(response.is_json, url)

    def test_reading_a_series_says_the_server_is_unreachable(self):
        for url in ('/stats/metric/accelerator.terminal_voltage', '/stats/terminal_voltage',
                    '/stats/column_current', '/stats/extraction_voltage',
                    '/stats/board_rates?board_id=0&board_name=V1730&channel=1',
                    '/stats/board_rates_dt?board_id=0&board_name=V1730&channel=1'):
            response = self.get(url)
            self.assertEqual(response.status_code, 503, url)
            body = response.get_json()
            self.assertEqual((body['reason'], body['backend']), ('unreachable', 'graphite'), url)
            self.assertIn('Graphite at 127.0.0.1:', body['message'])
            self.assertIn('not answering', body['message'])

    def test_what_a_card_polls_is_empty_not_an_error(self):
        self.assertEqual(self.get('/stats/metric/accelerator.terminal_voltage/last').get_json(),
                         {'value': None, 'timestamp': None})
        self.assertEqual(self.get('/stats/browse').get_json()['nodes'], [])
        self.assertEqual(self.get('/stats/recent?refresh=1').get_json()['metrics'], [])
        connection = self.get('/stats/connection').get_json()
        self.assertEqual((connection['reachable'], connection['backend']), (False, 'graphite'))
        self.assertEqual(connection['error'], 'No answer from the Graphite server.')

    def test_a_server_known_to_be_down_is_not_asked_again_and_still_503(self):
        for _ in range(4):
            self.get('/stats/terminal_voltage')
        self.assertFalse(self.manager.graphite_client.available)
        with mock.patch('app.utils.graphite.requests.get', side_effect=AssertionError('asked')):
            response = self.get('/stats/terminal_voltage')
        self.assertEqual((response.status_code, response.get_json()['reason']), (503, 'unreachable'))

    def test_a_query_graphite_refuses_is_400_and_one_it_answers_oddly_502(self):
        import requests
        refused = mock.Mock(status_code=400)
        refused.raise_for_status.side_effect = requests.exceptions.HTTPError('400 Client Error', response=refused)
        with mock.patch('app.utils.graphite.requests.get', return_value=refused):
            response = self.get('/stats/metric/lab.x?from=-30m')
        self.assertEqual((response.status_code, response.get_json()['reason']), (400, 'bad_request'))

        odd = mock.Mock(status_code=200)
        odd.raise_for_status.return_value = None
        odd.json.side_effect = ValueError('Expecting value: line 1 column 1')
        with mock.patch('app.utils.graphite.requests.get', return_value=odd):
            response = self.get('/stats/metric/lab.x')
        self.assertEqual((response.status_code, response.get_json()['reason']), (502, 'bad_answer'))

    def test_graphite_that_answers_is_passed_through_as_before(self):
        answer = mock.Mock(status_code=200)
        answer.raise_for_status.return_value = None
        answer.json.return_value = [{'target': 'accelerator.terminal_voltage',
                                     'datapoints': [[350.5, 1764500000], [None, 1764500001]]}]
        with mock.patch('app.utils.graphite.requests.get', return_value=answer) as get:
            body = self.get('/stats/terminal_voltage?from=-1h&until=-5min').get_json()
        self.assertEqual([value for _moment, value in body], [350.5, None])
        params = get.call_args.kwargs['params']
        self.assertEqual((params['target'], params['from'], params['until']),
                         ('accelerator.terminal_voltage', '-1h', '-5min'))


class TheSettings(MetricRouteCase):
    def setUp(self):
        super().setUp()
        self.use(graphite_host='lunaserver', graphite_port=80, carbon_port=2003, metric_backend='graphite')

    def saved(self):
        with open('conf/stats.json', encoding='utf-8') as f:
            return json.load(f)

    def test_they_are_read_with_the_built_in_stores(self):
        body = self.get('/stats/graphite_config').get_json()
        self.assertEqual((body['metric_backend'], body['graphite_host'], body['graphite_port'],
                          body['carbon_port']), ('graphite', 'lunaserver', 80, 2003))
        self.assertEqual((body['listener_enabled'], body['listener_host'], body['listener_port']),
                         (True, '127.0.0.1', 2003))
        self.assertEqual(body['retention'], metric_store.DEFAULT_RETENTION_DAYS)
        self.assertEqual(body['retention_limits']['raw_days'], [1, 366])

    def test_choosing_the_built_in_store_keeps_the_graphite_address_for_later(self):
        port = closed_port()
        response = self.post('/stats/graphite_config', {
            'metric_backend': 'builtin', 'listener_port': port, 'listener_host': '127.0.0.1',
            'retention': {'raw_days': 2, 'minute_days': 30, 'ten_minute_days': 730}})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['metric_backend'], 'builtin')
        saved = self.saved()
        self.assertEqual((saved['metric_backend'], saved['listener_port'], saved['graphite_host'],
                          saved['retention']['minute_days']), ('builtin', port, 'lunaserver', 30))
        self.assertEqual(self.get('/stats/connection').get_json()['backend'], 'builtin')
        self.assertEqual(metrics.push_target(), ('127.0.0.1', port))
        self.assertEqual(metric_store.get_store().retention_days['raw_days'], 2)

        # And back: the server is still known.
        response = self.post('/stats/graphite_config', {'metric_backend': 'graphite'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.get('/stats/connection').get_json()['label'], 'lunaserver:80')
        self.assertEqual(metrics.push_target(), ('lunaserver', 2003))

    def test_the_old_way_of_saving_the_server_still_works(self):
        response = self.post('/stats/graphite_config', {
            'graphite_host': 'http://graphite.lab/', 'graphite_port': 8080,
            'graphite_prefix': 'lab rates', 'carbon_port': 2013})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['graphite_prefix'], 'lab_rates')
        saved = self.saved()
        self.assertEqual((saved['graphite_host'], saved['graphite_port'], saved['carbon_port'],
                          saved['metric_backend']), ('graphite.lab', 8080, 2013, 'graphite'))
        self.assertEqual(self.manager.graphite_client.base_url, 'http://graphite.lab:8080')

    def test_what_cannot_be_used_is_refused_and_nothing_is_saved(self):
        before = self.saved()
        for payload in ({}, {'graphite_host': 'x'},
                        {'metric_backend': 'influx'}, {'metric_backend': None},
                        {'listener_port': 0}, {'listener_port': 'two thousand'}, {'listener_port': True},
                        {'listener_host': 'http://x/'}, {'listener_host': ''}, {'listener_enabled': 'yes'},
                        {'retention': 'forever'}, {'retention': {'raw_days': 0}},
                        {'retention': {'raw_days': 30, 'minute_days': 7, 'ten_minute_days': 3650}},
                        {'metric_backend': 'builtin', 'graphite_host': 'a b', 'graphite_port': 80},
                        {'metric_backend': 'builtin', 'graphite_host': 12, 'graphite_port': 80},
                        {'metric_backend': 'builtin', 'carbon_port': 99999},
                        {'metric_backend': 'builtin', 'graphite_prefix': '...'}):
            response = self.post('/stats/graphite_config', payload)
            self.assertEqual(response.status_code, 400, payload)
            self.assertTrue(response.get_json()['error'], payload)
            self.assertEqual(self.saved(), before, payload)
        for body in ('[1, 2]', '"text"', '{broken'):
            response = self.client.post('/stats/graphite_config', data=body,
                                        headers={**self.auth, 'Content-Type': 'application/json'})
            self.assertEqual(response.status_code, 400, body)

    def test_graphite_cannot_be_chosen_without_a_server(self):
        self.use(metric_backend='builtin')
        response = self.post('/stats/graphite_config', {'metric_backend': 'graphite'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('host', response.get_json()['error'])
        self.assertEqual(self.saved()['metric_backend'], 'builtin')
        response = self.post('/stats/graphite_config', {'metric_backend': 'graphite',
                                                        'graphite_host': 'graphite.lab', 'graphite_port': 80})
        self.assertEqual(response.status_code, 200)

    def test_a_viewer_reads_them_and_does_not_change_them(self):
        self.assertEqual(self.client.get('/stats/graphite_config', headers=self.viewer).status_code, 200)
        self.assertEqual(self.client.get('/metrics/status', headers=self.viewer).status_code, 200)
        response = self.client.post('/stats/graphite_config', headers=self.viewer,
                                    json={'metric_backend': 'builtin'})
        self.assertEqual(response.status_code, 403)

    def test_the_change_is_in_the_audit_trail(self):
        self.assertIn('stats.set_graphite_config', audit.SENTENCES)
        self.assertIn('metrics.push', audit.NOT_RECORDED)


class TheListenerFollowsTheSettings(MetricRouteCase):
    """Only where the server started it (main.py): here the test does."""

    def setUp(self):
        super().setUp()
        self.port = closed_port()
        self.use(metric_backend='builtin', listener_port=self.port)
        metrics.start()

    def send(self, port, text):
        with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
            sock.sendall(text.encode())

    def wait(self, condition, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not condition():
            time.sleep(0.02)
        return condition()

    def test_lines_sent_to_the_port_are_on_the_pages(self):
        status = self.get('/metrics/status').get_json()
        self.assertEqual((status['backend'], status['listener']['listening'], status['listener']['port']),
                         ('builtin', True, self.port))
        now = int(time.time())
        self.send(self.port, ''.join(f'ancillary.rates.bo_0.ch_{ch}.totalRate {100 + ch} {now}\n'
                                     for ch in range(4)) + 'rubbish\n')
        self.assertTrue(self.wait(lambda: self.get('/metrics/status').get_json()['listener']['lines'] == 5))
        metric_store.get_store().flush()
        listener = self.get('/metrics/status').get_json()['listener']
        self.assertEqual((listener['accepted'], listener['rejected']), (4, 1))
        self.assertEqual(self.get('/stats/metric/ancillary.rates.bo_0.ch_3.totalRate/last').get_json()['value'], 103.0)
        store = self.get('/metrics/status').get_json()['store']
        self.assertEqual(store['metrics'], 4)
        self.assertGreater(store['size_bytes'], 0)

    def test_it_moves_when_the_port_is_changed_and_closes_for_graphite(self):
        other = closed_port()
        response = self.post('/stats/graphite_config', {'listener_port': other})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.get_json()['listener']['listening'], response.get_json()['listener']['port']),
                         (True, other))
        with self.assertRaises(OSError):
            self.send(self.port, 'lab.a 1 -1\n')
        self.send(other, 'lab.a 1 -1\n')

        response = self.post('/stats/graphite_config', {'listener_enabled': False})
        self.assertFalse(response.get_json()['listener']['listening'])
        self.assertFalse(response.get_json()['listener']['enabled'])
        with self.assertRaises(OSError):
            self.send(other, 'lab.a 1 -1\n')
        self.assertEqual(metrics.push_target()[0], '')

        self.post('/stats/graphite_config', {'listener_enabled': True})
        self.send(other, 'lab.a 1 -1\n')
        self.post('/stats/graphite_config', {'metric_backend': 'graphite', 'graphite_host': 'graphite.lab',
                                             'graphite_port': 80})
        with self.assertRaises(OSError):
            self.send(other, 'lab.a 1 -1\n')

    def test_a_port_that_is_taken_is_said_on_the_settings_page_not_fatal(self):
        with socket.socket() as taken:
            taken.bind(('127.0.0.1', 0))
            taken.listen(1)
            port = taken.getsockname()[1]
            with self.assertLogs('app.services.carbon_listener', level='WARNING'):
                response = self.post('/stats/graphite_config', {'listener_port': port})
            self.assertEqual(response.status_code, 200)
            listener = response.get_json()['listener']
            self.assertFalse(listener['listening'])
            self.assertIn('already used by another program', listener['error'])
            status = self.get('/monitoring/status').get_json()
            self.assertEqual(status['builtin']['listener']['error'], listener['error'])
            # The pages still work, and values still arrive the other way.
            self.assertEqual(self.post('/metrics/push', {'name': 'lab.a', 'value': 1}).status_code, 200)
            self.assertEqual(self.get('/stats/connection').get_json()['reachable'], True)

    def test_the_running_acquisition_is_told_where_to_send(self):
        acquisition = mock.Mock()
        with mock.patch('app.boards.get_acquisition', return_value=acquisition):
            other = closed_port()
            self.post('/stats/graphite_config', {'listener_port': other})
            acquisition.set_graphite.assert_called_with('127.0.0.1', port=other, prefix='ancillary.rates')
            self.post('/stats/graphite_config', {'metric_backend': 'graphite', 'graphite_host': 'graphite.lab',
                                                 'graphite_port': 80, 'carbon_port': 2013})
            acquisition.set_graphite.assert_called_with('graphite.lab', port=2013, prefix='ancillary.rates')


class Pushing(MetricRouteCase):
    def setUp(self):
        super().setUp()
        self.use(metric_backend='builtin')

    def last(self, name):
        metric_store.get_store().flush()
        return self.get(f'/stats/metric/{name}/last').get_json()['value']

    def test_a_script_sends_values_and_they_are_on_the_stats_page(self):
        now = int(time.time())
        response = self.post('/metrics/push', {'metrics': [
            {'name': 'lab.vacuum.pressure', 'value': 2.1e-6},
            {'name': 'lab.cooling.flow', 'value': 3, 'timestamp': now - 5},
            {'name': 'lab.cooling.flow', 'value': 3.5, 'timestamp': now - 1}]})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual((response.get_json()['accepted'], response.get_json()['rejected'],
                          response.get_json()['backend']), (3, [], 'builtin'))
        self.assertEqual(self.last('lab.vacuum.pressure'), 2.1e-6)
        self.assertEqual(self.last('lab.cooling.flow'), 3.5)

        self.assertEqual(self.post('/metrics/push', {'name': 'lab.one', 'value': 7}).get_json()['accepted'], 1)
        self.assertEqual(self.last('lab.one'), 7.0)

    def test_graphite_lines_as_plain_text_are_taken_too(self):
        now = int(time.time())
        response = self.client.post('/metrics/push', headers={**self.auth, 'Content-Type': 'text/plain'},
                                    data=f'lab.a 1.5 {now}\nlab.b 2.5 -1\nnot a line\nbad/name 1 {now}\n')
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body['accepted'], 2)
        self.assertIn('2 line(s)', body['rejected'][0]['reason'])
        self.assertEqual((self.last('lab.a'), self.last('lab.b')), (1.5, 2.5))

    def test_what_is_wrong_in_a_request_is_said_per_value(self):
        response = self.post('/metrics/push', {'metrics': [
            {'name': 'lab.good', 'value': 1},
            {'name': 'has space', 'value': 1}, {'name': 'lab.text', 'value': 'high'},
            {'name': 'lab.bool', 'value': True}, {'name': 'lab.when', 'value': 1, 'timestamp': 'now'},
            {'name': 'lab.future', 'value': 1, 'timestamp': time.time() + 10 ** 6},
            'lab.bare 1', None]})
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body['accepted'], 1)
        self.assertEqual([r['index'] for r in body['rejected']], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(body['rejected_count'], 7)

    def test_a_request_with_nothing_usable_is_refused(self):
        for payload in ({}, {'metrics': 'lab.a 1'}, {'metrics': []}, {'metrics': [{'name': 'x y', 'value': 1}]},
                        {'name': 'lab.a'}, {'name': 'lab.a', 'value': None}, {'value': 1},
                        {'metrics': [{'name': 'lab.a', 'value': 1}] * 10001}):
            response = self.post('/metrics/push', payload)
            self.assertEqual(response.status_code, 400, str(payload)[:80])
            self.assertTrue(response.get_json()['message'])
        for body, kind in (('[1]', 'application/json'), ('{broken', 'application/json'),
                           ('', 'text/plain'), ('\n\n', 'text/plain'), ('hello', 'text/plain')):
            response = self.client.post('/metrics/push', data=body, headers={**self.auth, 'Content-Type': kind})
            self.assertEqual(response.status_code, 400, body)
        response = self.client.post('/metrics/push', data=b'x' * (3 * 1024 * 1024),
                                    headers={**self.auth, 'Content-Type': 'text/plain'})
        self.assertEqual(response.status_code, 413)

    def test_only_operators_send(self):
        self.assertEqual(self.client.post('/metrics/push', json={'name': 'lab.a', 'value': 1}).status_code, 401)
        response = self.client.post('/metrics/push', headers=self.viewer, json={'name': 'lab.a', 'value': 1})
        self.assertEqual(response.status_code, 403)

    def test_it_is_not_written_to_the_audit_trail_every_second(self):
        before = len(audit.read_entries()) if hasattr(audit, 'read_entries') else None
        for _ in range(3):
            self.post('/metrics/push', {'name': 'lab.a', 'value': 1})
        if before is not None:
            self.assertEqual(len(audit.read_entries()), before)
        self.assertFalse(os.path.exists(os.path.join('conf', 'audit.jsonl'))
                         and 'metrics.push' in open(os.path.join('conf', 'audit.jsonl'), encoding='utf-8').read())

    def test_with_a_graphite_server_the_values_go_to_its_carbon_port(self):
        received = []
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        server.settimeout(5)
        self.use(metric_backend='graphite', graphite_host='127.0.0.1', graphite_port=closed_port(),
                 carbon_port=server.getsockname()[1])
        try:
            import threading

            def accept():
                conn, _ = server.accept()
                with conn:
                    conn.settimeout(5)
                    received.append(conn.recv(65536))
            thread = threading.Thread(target=accept)
            thread.start()
            response = self.post('/metrics/push', {'name': 'lab.pressure', 'value': 2.5, 'timestamp': 1764500000})
            thread.join(timeout=10)
        finally:
            server.close()
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['backend'], 'graphite')
        self.assertEqual(received, [b'lab.pressure 2.5 1764500000\n'])
        self.assertFalse(os.path.exists(metric_store.FILE_NAME))

        # ... and with that server down, the script is told, calmly.
        self.use(metric_backend='graphite', graphite_host='127.0.0.1', graphite_port=closed_port(),
                 carbon_port=closed_port())
        response = self.post('/metrics/push', {'name': 'lab.pressure', 'value': 2.5})
        self.assertEqual((response.status_code, response.get_json()['reason']), (503, 'unreachable'))


if __name__ == '__main__':
    unittest.main()
