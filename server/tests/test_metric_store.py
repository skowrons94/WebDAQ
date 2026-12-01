"""
The built-in store of rates and trends (app/services/metric_store.py).

What has to hold for a laboratory to rely on it instead of a Graphite server:
points written are read back, old ones are thinned to averages and then
removed on schedule, several threads and a second process can write at once,
a flood is dropped rather than buffered, and neither a crash nor a damaged
file stops the server from starting.

The comparison of its answers with Graphite's is in test_metric_backends.py.
"""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

from app.services import metric_store
from app.services.metric_store import DAY_S, MetricStore

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = 1_764_500_000          # a fixed "now", so the numbers below can be read


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-metrics-')
        self.path = os.path.join(self.tmp, 'metrics.db')
        self.now = NOW
        self.stores = []
        self.store = self.open()

    def open(self, **kwargs):
        store = MetricStore(self.path, clock=lambda: self.now, **kwargs)
        self.stores.append(store)
        return store

    def tearDown(self):
        for store in self.stores:
            store.close()
        # Closed stores hold no file: on Windows the directory can go.
        shutil.rmtree(self.tmp)

    def points(self, name='lab.rate', seconds=60, start=None, value=lambda i: float(i)):
        start = NOW - seconds if start is None else start
        return [(name, value(i), start + i + 1) for i in range(seconds)]

    def rows(self, table):
        # Closed whatever happens: a query that fails (no table yet) must not
        # leave the file open, or Windows cannot remove the directory.
        db = sqlite3.connect(self.path)
        try:
            return db.execute(f'SELECT m, t, v FROM {table} ORDER BY m, t').fetchall()
        finally:
            db.close()


class WritingAndReading(StoreTestCase):
    def test_what_is_written_is_read_back(self):
        self.assertEqual(self.store.add_many(self.points(seconds=30)), 30)
        self.assertTrue(self.store.flush())
        start, end, step, values = self.store.fetch('lab.rate', NOW - 30, NOW)
        self.assertEqual((start, end, step), (NOW - 29, NOW + 1, 1))
        self.assertEqual(values, [float(i) for i in range(30)])
        self.assertEqual(self.store.last('lab.rate'), (NOW, 29.0))

    def test_seconds_with_nothing_written_are_none(self):
        self.store.add_many([('lab.rate', 1.0, NOW - 10), ('lab.rate', 2.0, NOW - 4)])
        self.store.flush()
        _, _, _, values = self.store.fetch('lab.rate', NOW - 10, NOW)
        self.assertEqual(values, [None] * 5 + [2.0] + [None] * 4)

    def test_a_second_value_in_the_same_second_replaces_the_first(self):
        self.store.add('lab.rate', 1.0, NOW - 5)
        self.store.add('lab.rate', 7.5, NOW - 4.6)      # the same second, later
        self.store.flush()
        self.assertEqual(self.store.last('lab.rate'), (NOW - 5, 7.5))

    def test_no_timestamp_means_now(self):
        self.store.add('lab.rate', 3.0)
        self.store.add('lab.other', 4.0, -1)             # Carbon's way of saying it
        self.store.flush()
        self.assertEqual(self.store.last('lab.rate'), (NOW, 3.0))
        self.assertEqual(self.store.last('lab.other'), (NOW, 4.0))

    def test_a_metric_that_does_not_exist_is_nothing_not_an_error(self):
        self.assertIsNone(self.store.fetch('no.such.metric', NOW - 60, NOW))
        self.assertIsNone(self.store.last('no.such.metric'))
        self.assertEqual(self.store.render(['no.such.metric'], '-1h'), [])
        # ... and nothing was created by asking.
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self.store.names(), [])

    def test_what_is_not_a_point_is_counted_and_left_out(self):
        taken = self.store.add_many([
            ('good.name', 1, NOW),
            ('', 1, NOW), ('has space', 1, NOW), ('trailing.', 1, NOW), ('a..b', 1, NOW),
            ('wild.*', 1, NOW), ('x' * 300, 1, NOW), (None, 1, NOW), (12, 1, NOW),
            ('bad.value', 'eleven', NOW), ('nan.value', float('nan'), NOW),
            ('inf.value', float('inf'), NOW), ('none.value', None, NOW),
            ('zero.time', 1, 0), ('text.time', 1, 'yesterday'),
            ('short',),
        ])
        self.assertEqual(taken, 1)
        self.store.flush()
        self.assertEqual(self.store.names(), ['good.name'])
        self.assertEqual(self.store.info()['counters']['invalid'], 15)

    def test_a_point_from_next_week_is_refused_one_a_few_seconds_ahead_is_not(self):
        self.assertEqual(self.store.add_many([('lab.rate', 1, NOW + 7 * DAY_S)]), 0)
        self.assertEqual(self.store.add_many([('lab.rate', 1, NOW + 5)]), 1)
        self.assertEqual(self.store.info()['counters']['dropped_future'], 1)

    def test_times_are_read_the_way_graphite_reads_them(self):
        parse = metric_store.parse_time
        self.assertEqual(parse('now', NOW), NOW)
        self.assertEqual(parse('-10s', NOW), NOW - 10)
        self.assertEqual(parse('-30min', NOW), NOW - 1800)
        self.assertEqual(parse('-1h', NOW), NOW - 3600)
        self.assertEqual(parse('-2d', NOW), NOW - 2 * DAY_S)
        self.assertEqual(parse('-1w', NOW), NOW - 7 * DAY_S)
        self.assertEqual(parse('now-5min', NOW), NOW - 300)
        self.assertEqual(parse('-1h30min', NOW), NOW - 5400)
        self.assertEqual(parse(str(NOW - 99), NOW), NOW - 99)
        self.assertEqual(parse(NOW - 7, NOW), NOW - 7)
        # Graphite's own refusal, word for word: "m" is not minutes.
        with self.assertRaisesRegex(ValueError, "Invalid offset unit 'm'"):
            parse('-30m', NOW)
        for wrong in ('', 'soon', '-', '-10', '10 minutes ago', None):
            with self.assertRaises(ValueError, msg=repr(wrong)):
                parse(wrong, NOW)

    def test_a_window_that_ends_before_it_starts_is_refused(self):
        self.store.add('lab.rate', 1.0, NOW)
        self.store.flush()
        with self.assertRaises(ValueError):
            self.store.fetch('lab.rate', NOW, NOW - 60)


class BeforeItIsOnDisk(StoreTestCase):
    """The store writes every few seconds, to spare the disk; a query must
    not wait for that."""

    def setUp(self):
        super().setUp()
        self.slow = self.open(flush_interval_s=3600)     # would not write for an hour
        # Held back for good, as a slow disk would: nothing below is on disk.
        self.gate = threading.Event()
        real_write = self.slow._write
        self.slow._write = lambda conn, batch: (self.gate.wait(30), real_write(conn, batch))[1]

    def tearDown(self):
        self.gate.set()
        super().tearDown()

    def test_a_value_is_read_the_moment_it_is_sent(self):
        self.slow.add_many([('lab.rate', 1.0, NOW - 2), ('lab.rate', 2.0, NOW - 1), ('lab.other', 9.0, NOW)])
        self.assertEqual(self.slow.last('lab.rate'), (NOW - 1, 2.0))
        self.assertEqual(self.slow.fetch('lab.rate', NOW - 3, NOW)[3], [1.0, 2.0, None])
        self.assertEqual(self.slow.names(), ['lab.other', 'lab.rate'])
        self.assertEqual([n['path'] for n in self.slow.find('lab.*')], ['lab.other', 'lab.rate'])
        self.assertEqual(self.slow.render(['lab.*'], NOW - 3, NOW)[0]['datapoints'][-1], [9.0, NOW])
        self.assertEqual(self.slow.info()['metrics'], 2)
        self.assertEqual(self.rows_or_none(), None)

    def rows_or_none(self):
        try:
            return self.rows('raw') or None
        except sqlite3.OperationalError:
            return None

    def test_what_is_queued_is_laid_over_what_is_written(self):
        self.store.add_many([('lab.rate', 1.0, NOW - 5), ('lab.rate', 2.0, NOW - 4)])
        self.assertTrue(self.store.flush())
        # Newer points, and a correction of one that is on disk, still queued.
        self.slow.add_many([('lab.rate', 3.0, NOW - 3), ('lab.rate', 20.0, NOW - 4), ('lab.rate', 21.0, NOW - 4)])
        self.assertEqual(self.slow.fetch('lab.rate', NOW - 6, NOW - 2)[3], [1.0, 21.0, 3.0, None])
        self.assertEqual(self.slow.last('lab.rate'), (NOW - 3, 3.0))
        # While it is being written (taken from the queue, not yet committed) too.
        self.slow._wake.set()
        deadline = time.monotonic() + 5
        while not self.slow._writing and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.slow._writing), 3)
        self.assertEqual(self.slow.fetch('lab.rate', NOW - 6, NOW - 2)[3], [1.0, 21.0, 3.0, None])
        # And once it is written, the same answer from the file alone.
        self.gate.set()
        self.assertTrue(self.slow.flush())
        self.assertEqual(self.slow._writing, [])
        self.assertEqual(self.slow.fetch('lab.rate', NOW - 6, NOW - 2)[3], [1.0, 21.0, 3.0, None])

    def test_a_backlog_is_not_searched_on_every_query(self):
        saved, metric_store.MAX_OVERLAY = metric_store.MAX_OVERLAY, 100
        try:
            self.slow.add_many([('lab.rate', float(i), NOW - 500 + i) for i in range(101)])
            self.assertIsNone(self.slow.last('lab.rate'))
            self.assertEqual(self.slow.names(), [])
        finally:
            metric_store.MAX_OVERLAY = saved
        self.assertEqual(self.slow.last('lab.rate'), (NOW - 400, 100.0))


class TheTree(StoreTestCase):
    NAMES = ['ancillary.rates.bo_0.writeRate', 'ancillary.rates.bo_0.ch_0.totalRate',
             'ancillary.rates.bo_0.ch_1.totalRate', 'ancillary.rates.bo_0.ch_1.pileRate',
             'accelerator.terminal_voltage', 'accelerator.upcharge_current', 'tetram.ch0']

    def setUp(self):
        super().setUp()
        self.store.add_many([(name, 1.0, NOW) for name in self.NAMES])
        self.store.flush()

    def paths(self, query):
        return [(n['path'], n['is_leaf']) for n in self.store.find(query)]

    def test_one_level_at_a_time_as_graphite_does(self):
        self.assertEqual(self.paths('*'), [('accelerator', False), ('ancillary', False), ('tetram', False)])
        self.assertEqual(self.paths('accelerator.*'), [('accelerator.terminal_voltage', True),
                                                       ('accelerator.upcharge_current', True)])
        self.assertEqual(self.paths('ancillary.rates.bo_0.*'),
                         [('ancillary.rates.bo_0.ch_0', False), ('ancillary.rates.bo_0.ch_1', False),
                          ('ancillary.rates.bo_0.writeRate', True)])

    def test_the_patterns_graphite_has(self):
        self.assertEqual(self.paths('*.*volt*'), [('accelerator.terminal_voltage', True)])
        self.assertEqual(self.paths('tetram.ch?'), [('tetram.ch0', True)])
        self.assertEqual(self.paths('ancillary.rates.bo_0.ch_[0-1].totalRate'),
                         [('ancillary.rates.bo_0.ch_0.totalRate', True),
                          ('ancillary.rates.bo_0.ch_1.totalRate', True)])
        self.assertEqual(self.paths('ancillary.rates.bo_0.ch_1.{totalRate,pileRate}'),
                         [('ancillary.rates.bo_0.ch_1.pileRate', True),
                          ('ancillary.rates.bo_0.ch_1.totalRate', True)])
        self.assertEqual(self.paths('nothing.*'), [])
        self.assertEqual(self.paths(''), [])
        # A pattern that is not one finds nothing; it does not raise.
        self.assertEqual(self.paths('accelerator.[bad'), [])

    def test_a_target_with_a_pattern_stands_for_the_metrics_it_matches(self):
        rendered = self.store.render(['ancillary.rates.bo_0.ch_*.totalRate'], '-10s')
        self.assertEqual([series['target'] for series in rendered],
                         ['ancillary.rates.bo_0.ch_0.totalRate', 'ancillary.rates.bo_0.ch_1.totalRate'])
        # A Graphite function is not a metric here: no data, no failure.
        self.assertEqual(self.store.render(['scale(tetram.ch0,1000)'], '-10s'), [])


class ThinningAndRetention(StoreTestCase):
    def test_minutes_and_ten_minutes_are_averages_stamped_at_their_start(self):
        base = NOW - NOW % 600 - 1200            # the start of a ten-minute interval
        self.store.add_many([('lab.rate', float(i // 60), base + i) for i in range(1200)])
        self.store.flush()
        minutes = [(t, v) for _m, t, v in self.rows('m1')]
        self.assertEqual(minutes, [(base + 60 * i, float(i)) for i in range(20)])
        tens = [(t, v) for _m, t, v in self.rows('m10')]
        self.assertEqual(tens, [(base, 4.5), (base + 600, 14.5)])

    def test_a_late_point_brings_its_minute_up_to_date(self):
        base = NOW - NOW % 600 - 600
        self.store.add_many([('lab.rate', 10.0, base + i) for i in range(0, 60, 2)])
        self.store.flush()
        self.assertEqual([(t, v) for _m, t, v in self.rows('m1')], [(base, 10.0)])
        self.store.add_many([('lab.rate', 20.0, base + i) for i in range(1, 60, 2)])
        self.store.flush()
        self.assertEqual([(t, v) for _m, t, v in self.rows('m1')], [(base, 15.0)])
        self.assertEqual([(t, v) for _m, t, v in self.rows('m10')], [(base, 15.0)])

    def test_a_query_reads_the_finest_level_that_reaches_back_far_enough(self):
        self.store.set_retention({'raw_days': 1, 'minute_days': 10, 'ten_minute_days': 100})
        self.store.add_many(self.points(seconds=7200))
        self.store.flush()
        self.assertEqual(self.store.fetch('lab.rate', NOW - 3600, NOW)[2], 1)
        self.assertEqual(self.store.fetch('lab.rate', NOW - 2 * DAY_S, NOW)[2], 60)
        self.assertEqual(self.store.fetch('lab.rate', NOW - 20 * DAY_S, NOW)[2], 600)
        # Beyond everything that is kept: what is kept is answered.
        start, _end, step, _values = self.store.fetch('lab.rate', NOW - 1000 * DAY_S, NOW)
        self.assertEqual(step, 600)
        self.assertGreaterEqual(start, NOW - 100 * DAY_S)

    def test_what_is_older_than_a_level_is_kept_is_removed_from_it(self):
        self.store.set_retention({'raw_days': 1, 'minute_days': 3, 'ten_minute_days': 10})
        start = NOW - 3600
        self.store.add_many(self.points(seconds=3600, start=start))
        self.store.flush()
        self.assertEqual(len(self.rows('raw')), 3600)

        self.now = NOW + 2 * DAY_S               # two days on: past full resolution
        self.store.maintain()
        self.assertEqual(self.rows('raw'), [])
        self.assertGreaterEqual(len(self.rows('m1')), 60)
        self.assertEqual(self.store.names(), ['lab.rate'])
        # The trend is still there, as minutes.
        _s, _e, step, values = self.store.fetch('lab.rate', start, start + 3600)
        self.assertEqual(step, 60)
        self.assertGreaterEqual(sum(v is not None for v in values), 59)

        self.now = NOW + 5 * DAY_S               # past the minutes
        self.store.maintain()
        self.assertEqual(self.rows('m1'), [])
        self.assertGreaterEqual(len(self.rows('m10')), 6)

        self.now = NOW + 11 * DAY_S              # past everything
        self.store.maintain()
        self.assertEqual(self.rows('m10'), [])
        # A metric with nothing left is not offered any more.
        self.assertEqual(self.store.names(), [])
        # ... and can come back.
        self.store.add('lab.rate', 5.0)
        self.store.flush()
        self.assertEqual(self.store.last('lab.rate'), (self.now, 5.0))

    def test_a_point_older_than_full_resolution_goes_straight_to_the_averages(self):
        old = NOW - 10 * DAY_S
        ancient = NOW - 200 * DAY_S
        beyond = NOW - 3000 * DAY_S
        self.store.add_many([('lab.rate', 5.0, old), ('lab.rate', 6.0, ancient), ('lab.rate', 7.0, beyond)])
        self.store.flush()
        self.assertEqual(self.rows('raw'), [])
        self.assertEqual([(t, v) for _m, t, v in self.rows('m1')], [(old - old % 60, 5.0)])
        self.assertEqual(sorted((t, v) for _m, t, v in self.rows('m10')),
                         [(ancient - ancient % 600, 6.0), (old - old % 600, 5.0)])
        self.assertEqual(self.store.info()['counters']['dropped_too_old'], 1)

    def test_the_periods_are_checked(self):
        self.assertEqual(metric_store.clean_retention(None), metric_store.DEFAULT_RETENTION_DAYS)
        self.assertEqual(metric_store.clean_retention({'raw_days': 'x', 'minute_days': -3}),
                         {'raw_days': 3, 'minute_days': 4, 'ten_minute_days': 1825})
        cleaned = metric_store.clean_retention({'raw_days': 30, 'minute_days': 7, 'ten_minute_days': 7})
        self.assertTrue(cleaned['raw_days'] < cleaned['minute_days'] < cleaned['ten_minute_days'])
        self.assertEqual(metric_store.check_retention({'raw_days': 2, 'minute_days': 30, 'ten_minute_days': 365}),
                         {'raw_days': 2, 'minute_days': 30, 'ten_minute_days': 365})
        for wrong in ('x', {'raw_days': 0}, {'raw_days': 2.5}, {'raw_days': True},
                      {'raw_days': 30, 'minute_days': 7, 'ten_minute_days': 3650},
                      {'raw_days': 3, 'minute_days': 90, 'ten_minute_days': 10 ** 9}):
            with self.assertRaises(ValueError, msg=repr(wrong)):
                metric_store.check_retention(wrong)


class ManyWriters(StoreTestCase):
    def test_threads_writing_at_once_lose_nothing(self):
        threads, per_thread, writers = [], 2000, 8

        def write(n):
            for i in range(0, per_thread, 50):
                self.store.add_many([(f'lab.thread{n}', float(i + j), NOW - per_thread + i + j)
                                     for j in range(50)])

        for n in range(writers):
            threads.append(threading.Thread(target=write, args=(n,)))
        # Readers at the same time: they see a database, never half of one.
        stop, failures = threading.Event(), []

        def read():
            while not stop.is_set():
                try:
                    self.store.names()
                    self.store.fetch('lab.thread0', NOW - 100, NOW)
                except Exception as e:      # pragma: no cover - the failure being tested for
                    failures.append(e)
        reader = threading.Thread(target=read)
        reader.start()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertTrue(self.store.flush())
        stop.set()
        reader.join()

        self.assertEqual(failures, [])
        self.assertEqual(len(self.rows('raw')), writers * per_thread)
        for n in range(writers):
            _, _, _, values = self.store.fetch(f'lab.thread{n}', NOW - per_thread, NOW)
            # (from, until]: the first second asked for is not in it, the last is.
            self.assertEqual(values, [float(i) for i in range(1, per_thread)] + [None])

    def test_a_second_process_can_write_to_the_same_file(self):
        self.store.add_many(self.points('lab.here', seconds=500))
        script = textwrap.dedent(f'''
            import sys
            sys.path.insert(0, {SERVER_DIR!r})
            from app.services.metric_store import MetricStore
            store = MetricStore({self.path!r}, clock=lambda: {NOW})
            for i in range(0, 5000, 100):
                store.add_many([("lab.there", float(i + j), {NOW} - 5000 + i + j + 1) for j in range(100)])
            ok = store.flush(30)
            store.close()
            sys.exit(0 if ok else 3)
        ''')
        other = subprocess.Popen([sys.executable, '-c', script])
        for round_ in range(20):
            self.store.add_many([('lab.here', float(round_), NOW - 1000 - round_)])
            self.store.flush()
        self.assertEqual(other.wait(timeout=60), 0)
        self.assertTrue(self.store.flush())

        there = self.store.fetch('lab.there', NOW - 5000, NOW)[3]
        self.assertEqual(there, [float(i) for i in range(5000)])
        self.assertEqual(self.store.last('lab.here'), (NOW, 499.0))
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
        db.close()

    def test_a_writer_that_cannot_get_the_file_keeps_its_points_and_tries_again(self):
        self.store.add('lab.rate', 1.0, NOW - 3)
        self.store.flush()
        # Another program holds the file for writing (a long transaction).
        holder = sqlite3.connect(self.path, isolation_level=None)
        holder.execute('BEGIN IMMEDIATE')
        try:
            with mock_busy_timeout(0.2):
                # A store opened while the file is held: its writer cannot begin.
                store = self.open()
                store.add('lab.rate', 2.0, NOW - 2)
                self.assertFalse(store.flush(timeout=1.5))
                self.assertGreaterEqual(store.info()['counters']['write_errors'], 1)
                self.assertIn('locked', store.info()['error'])
                self.assertEqual(store.info()['counters']['dropped_overflow'], 0)
        finally:
            holder.execute('ROLLBACK')
            holder.close()
        self.assertTrue(store.flush())
        self.assertEqual(store.last('lab.rate'), (NOW - 2, 2.0))
        self.assertIsNone(store.info()['error'])


class mock_busy_timeout:
    """A shorter wait for a locked file than the ten seconds of production."""

    def __init__(self, seconds):
        self.seconds = seconds

    def __enter__(self):
        self.saved = metric_store.BUSY_TIMEOUT_S
        metric_store.BUSY_TIMEOUT_S = self.seconds

    def __exit__(self, *exc):
        metric_store.BUSY_TIMEOUT_S = self.saved


class Floods(StoreTestCase):
    def test_more_than_the_queue_holds_is_dropped_and_counted(self):
        store = self.open(max_queue=1000, flush_interval_s=30)
        # Hold the writer back, as a slow disk would.
        gate = threading.Event()
        real_write = store._write

        def slow_write(conn, batch):
            gate.wait(10)
            return real_write(conn, batch)
        store._write = slow_write

        taken = 0
        for i in range(50):
            taken += store.add_many([(f'flood.m{j % 20}', float(i), NOW - 5000 + i * 100 + j)
                                     for j in range(100)])
        counters = store.info()['counters']
        self.assertEqual(counters['received'], 5000)
        self.assertLessEqual(taken, 2000)                 # one batch written, one queue full
        self.assertEqual(counters['dropped_overflow'], 5000 - taken)
        self.assertLessEqual(store.info()['pending'], 1000)
        gate.set()
        self.assertTrue(store.flush())
        self.assertEqual(len(self.rows('raw')), taken)

    def test_names_without_end_are_not_all_taken(self):
        store = self.open(max_metrics=50)
        store.add_many([(f'flood.name{i}', 1.0, NOW) for i in range(500)])
        self.assertTrue(store.flush())
        self.assertEqual(len(store.names()), 50)
        self.assertEqual(store.info()['counters']['dropped_new_names'], 450)
        # The ones it has still take values.
        self.assertTrue(store.add('flood.name3', 2.0, NOW))
        store.flush()
        self.assertEqual(store.last('flood.name3'), (NOW, 2.0))


class CrashesAndDamage(StoreTestCase):
    def test_a_process_killed_in_the_middle_of_writing_leaves_a_database(self):
        script = textwrap.dedent(f'''
            import os, sys, time
            sys.path.insert(0, {SERVER_DIR!r})
            from app.services.metric_store import MetricStore
            store = MetricStore({self.path!r}, flush_interval_s=0.01)
            n = 0
            while True:
                now = time.time()
                store.add_many([("crash.m%d" % (j % 50), float(n), now - (n % 3000) - j // 50)
                                for j in range(500)])
                n += 1
                if n == 20:
                    store.flush()
                    print("writing", flush=True)
                time.sleep(0.001)
        ''')
        victim = subprocess.Popen([sys.executable, '-c', script], stdout=subprocess.PIPE)
        try:
            self.assertEqual(victim.stdout.readline().strip(), b'writing')
            time.sleep(0.5)
        finally:
            victim.kill()                       # no warning, no cleanup
            victim.wait(timeout=20)
            victim.stdout.close()

        self.now = time.time()
        store = self.open()
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            raw = db.execute('SELECT count(*) FROM raw').fetchone()[0]
        db.close()
        self.assertGreater(raw, 0)
        # It takes points again, and what was written before the kill is
        # averaged even if the killed process had not got to it.
        store.add('crash.m0', 1.0)
        self.assertTrue(store.flush())
        with sqlite3.connect(self.path) as db:
            unaveraged = db.execute(
                'SELECT count(*) FROM (SELECT DISTINCT m, t - t % 60 AS minute FROM raw) AS r '
                'WHERE NOT EXISTS (SELECT 1 FROM m1 WHERE m1.m = r.m AND m1.t = r.minute)').fetchone()[0]
            self.assertIsNone(db.execute("SELECT v FROM meta WHERE k='dirty_from'").fetchone())
        db.close()
        self.assertEqual(unaveraged, 0)

    def test_a_file_that_is_not_a_database_is_set_aside_not_fatal(self):
        with open(self.path, 'wb') as f:
            f.write(b'this was a database once' * 500)
        store = self.open()
        with self.assertLogs('app.services.metric_store', level='ERROR'):
            store.add('lab.rate', 1.0, NOW)
            self.assertTrue(store.flush())
        self.assertEqual(store.last('lab.rate'), (NOW, 1.0))
        kept = [name for name in os.listdir(self.tmp) if '.damaged-' in name]
        self.assertEqual(len(kept), 1)
        with open(os.path.join(self.tmp, kept[0]), 'rb') as f:
            self.assertTrue(f.read().startswith(b'this was a database once'))

    def test_reading_a_damaged_file_is_an_error_with_a_name_not_a_crash(self):
        with open(self.path, 'wb') as f:
            f.write(b'not a database' * 500)
        with self.assertRaises(metric_store.MetricStoreError):
            self.store.names()
        self.assertFalse(self.store.readable())

    def test_closing_writes_what_was_queued_and_lets_go_of_the_file(self):
        store = self.open(flush_interval_s=30)       # would not write for half a minute
        store.add_many(self.points(seconds=100))
        store.close()
        self.assertEqual(store.add('lab.rate', 1.0), False)
        self.assertEqual(len(self.rows('raw')), 100)
        os.replace(self.path, self.path + '.moved')  # refused on Windows while open
        os.replace(self.path + '.moved', self.path)

    def test_a_snapshot_is_a_database_while_points_are_being_written(self):
        stop = threading.Event()

        def write():
            i = 0
            while not stop.is_set():
                self.store.add_many([(f'lab.m{j}', float(i), NOW - (i % 5000)) for j in range(20)])
                i += 1
                time.sleep(0.001)
        writer = threading.Thread(target=write)
        writer.start()
        try:
            self.store.flush()
            for n in range(3):
                copy = os.path.join(self.tmp, f'copy{n}.db')
                self.assertTrue(self.store.snapshot(copy))
                with sqlite3.connect(copy) as db:
                    self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                    self.assertGreater(db.execute('SELECT count(*) FROM raw').fetchone()[0], 0)
                db.close()
        finally:
            stop.set()
            writer.join()
        self.assertFalse(MetricStore(os.path.join(self.tmp, 'none.db')).snapshot(
            os.path.join(self.tmp, 'nothing.db')))


if __name__ == '__main__':
    unittest.main()
