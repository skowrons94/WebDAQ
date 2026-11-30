"""
The port on which the built-in store takes Graphite (Carbon) lines.

Anything that already sends to a Graphite server must work by being pointed
here: one line per point, any number per connection, connections opened and
closed at will. And nothing a sender does — rubbish, a line without end, a
flood, a hundred connections — may take the listener or the server down, nor
may a port that is already taken.
"""

import os
import shutil
import socket
import tempfile
import threading
import time
import unittest

from app.services import carbon_listener
from app.services.carbon_listener import CarbonListener, parse_line, parse_lines
from app.services.metric_store import MetricStore

NOW = int(time.time())


def wait_for(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def send(port, payload: bytes, pause=0.0, pieces=1):
    with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
        size = max(1, len(payload) // pieces)
        for i in range(0, len(payload), size):
            sock.sendall(payload[i:i + size])
            if pause:
                time.sleep(pause)


class ListenerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-carbon-')
        self.store = MetricStore(os.path.join(self.tmp, 'metrics.db'))
        self.listener = CarbonListener(self.store.add_many, '127.0.0.1', 0)
        self.assertTrue(self.listener.start())
        self.port = self.listener.bound_port

    def tearDown(self):
        self.listener.stop()
        self.store.close()
        shutil.rmtree(self.tmp)

    def received(self, n):
        ok = wait_for(lambda: self.listener.status()['lines'] >= n)
        self.assertTrue(ok, f"{self.listener.status()['lines']} of {n} lines arrived")
        self.assertTrue(self.store.flush())


class TheProtocol(unittest.TestCase):
    def test_a_line_is_a_name_a_value_and_a_time(self):
        self.assertEqual(parse_line(b'lab.pressure 2.5e-6 1764500000'), ('lab.pressure', 2.5e-6, 1764500000.0))
        self.assertEqual(parse_line(b'  lab.pressure\t3   1764500000.7  '), ('lab.pressure', 3.0, 1764500000.7))
        # Carbon's "now".
        self.assertEqual(parse_line(b'lab.pressure 3 -1'), ('lab.pressure', 3.0, None))

    def test_what_is_not_a_line_is_none(self):
        for wrong in (b'', b'lab.pressure', b'lab.pressure 3', b'lab.pressure 3 4 5',
                      b'lab.pressure three 1764500000', b'lab.pressure 3 now',
                      b'lab.pressure nan 1764500000', b'\xff\xfe\x00 3 1764500000',
                      b'GET / HTTP/1.1'):
            self.assertIsNone(parse_line(wrong), wrong)

    def test_a_block_is_split_on_newlines_whatever_their_kind(self):
        points, bad = parse_lines(b'a.b 1 100\r\nrubbish\n\n   \nc.d 2 200\nx' + b'y' * 2000 + b' 1 1\n')
        self.assertEqual(points, [('a.b', 1.0, 100.0), ('c.d', 2.0, 200.0)])
        self.assertEqual(bad, 2)


class Receiving(ListenerTestCase):
    def test_what_caendaq_sends_arrives(self):
        # One batch as StatsCollector::formatGraphite writes it.
        lines = [f'ancillary.rates.bo_0.writeRate 1024.5 {NOW}']
        for ch in range(16):
            for name, value in (('totalRate', 1000 + ch), ('pileRate', 3), ('lostRate', 0), ('satuRate', 0)):
                lines.append(f'ancillary.rates.bo_0.ch_{ch}.{name} {value} {NOW}')
        send(self.port, ('\n'.join(lines) + '\n').encode())
        self.received(65)
        self.assertEqual(len(self.store.names()), 65)
        self.assertEqual(self.store.last('ancillary.rates.bo_0.ch_7.totalRate'), (NOW, 1007.0))
        status = self.listener.status()
        self.assertEqual((status['accepted'], status['rejected']), (65, 0))
        self.assertIsNotNone(status['last_point'])

    def test_a_line_may_arrive_in_pieces_and_the_last_without_a_newline(self):
        payload = f'lab.a 1 {NOW}\nlab.b 2 {NOW}\nlab.c 3 {NOW}'.encode()
        send(self.port, payload, pause=0.02, pieces=11)
        self.received(3)
        self.assertEqual(self.store.names(), ['lab.a', 'lab.b', 'lab.c'])

    def test_one_connection_can_stay_open_and_several_can_be_open(self):
        socks = [socket.create_connection(('127.0.0.1', self.port), timeout=5) for _ in range(5)]
        try:
            for round_ in range(4):
                for n, sock in enumerate(socks):
                    sock.sendall(f'lab.sender{n} {round_} {NOW - 10 + round_}\n'.encode())
                time.sleep(0.02)
            self.received(20)
            self.assertEqual(self.listener.status()['connections'], 5)
        finally:
            for sock in socks:
                sock.close()
        self.assertTrue(wait_for(lambda: self.listener.status()['connections'] == 0))
        for n in range(5):
            self.assertEqual(self.store.last(f'lab.sender{n}'), (NOW - 7, 3.0))


class WhatASenderCanDoWrong(ListenerTestCase):
    def test_malformed_lines_are_counted_and_the_good_ones_between_them_kept(self):
        payload = b'\n'.join([
            f'lab.good 1 {NOW - 3}'.encode(),
            b'',
            b'no value here',
            b'lab.word eleven 1764500000',
            b'lab.nan nan 1764500000',
            b'lab.inf inf 1764500000',
            b'has/slash 1 1764500000',
            b'lab..empty 1 1764500000',
            b'lab.tagged;host=a 1 1764500000',
            b'\x00\x01\x02\xff binary \x9c',
            f'lab.future 1 {NOW + 10 ** 7}'.encode(),
            b'lab.negative 1 -5',
            f'lab.good 2 {NOW - 2}'.encode(),
            b'{"json": "is not a line"}',
            f'lab.good 3 {NOW - 1}\r'.encode(),
        ]) + b'\n'
        send(self.port, payload)
        self.received(14)
        self.assertEqual(self.store.names(), ['lab.good'])
        _, _, _, values = self.store.fetch('lab.good', NOW - 4, NOW)
        self.assertEqual(values[:3], [1.0, 2.0, 3.0])
        status = self.listener.status()
        self.assertEqual((status['accepted'], status['rejected']), (3, 11))

    def test_a_line_without_end_is_cut_off_and_the_next_line_still_read(self):
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sock:
            sock.sendall(b'x' * 200_000)                 # no newline in sight
            sock.sendall(b'yyyy 1 1\n' + f'lab.after 5 {NOW}\n'.encode())
        self.received(2)
        self.assertEqual(self.store.names(), ['lab.after'])
        self.assertEqual(self.listener.status()['rejected'], 1)

    def test_a_web_browser_or_a_port_scan_does_no_harm(self):
        send(self.port, b'GET / HTTP/1.1\r\nHost: localhost\r\nUser-Agent: curl\r\n\r\n')
        send(self.port, os.urandom(4096))
        with socket.create_connection(('127.0.0.1', self.port), timeout=5):
            pass                                         # connects and says nothing
        send(self.port, f'lab.still.here 1 {NOW}\n'.encode())
        self.assertTrue(wait_for(lambda: self.listener.status()['accepted'] == 1))
        self.assertTrue(self.listener.status()['listening'])

    def test_more_connections_than_it_takes_are_turned_away_not_queued(self):
        limit = 8
        saved, carbon_listener.MAX_CONNECTIONS = carbon_listener.MAX_CONNECTIONS, limit
        socks = []
        try:
            for _ in range(limit + 6):
                socks.append(socket.create_connection(('127.0.0.1', self.port), timeout=5))
            self.assertTrue(wait_for(lambda: self.listener.status()['connections_refused'] >= 6))
            self.assertEqual(self.listener.status()['connections'], limit)
            # The ones that were let in still work.
            socks[0].sendall(f'lab.first 1 {NOW}\n'.encode())
            self.received(1)
        finally:
            carbon_listener.MAX_CONNECTIONS = saved
            for sock in socks:
                sock.close()

    def test_a_flood_is_taken_or_dropped_but_never_stops_the_listener(self):
        # Twenty senders, 400 000 lines in all, as fast as they can go, into
        # a store whose queue holds 50 000.
        self.listener.stop()
        self.store.close()
        self.store = MetricStore(os.path.join(self.tmp, 'flood.db'), max_queue=50_000)
        self.listener = CarbonListener(self.store.add_many, '127.0.0.1', 0)
        self.assertTrue(self.listener.start())
        port = self.listener.bound_port

        senders, per_sender = 20, 20_000
        block = [''.join(f'flood.s{n}.m{i % 25} {i} {NOW - (i % 3000)}\n' for i in range(per_sender)).encode()
                 for n in range(senders)]
        threads = [threading.Thread(target=send, args=(port, block[n])) for n in range(senders)]
        started = time.monotonic()
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
        total = senders * per_sender
        self.assertTrue(wait_for(lambda: self.listener.status()['lines'] == total, timeout=120),
                        self.listener.status())
        elapsed = time.monotonic() - started
        self.assertTrue(self.store.flush(60))

        status, counters = self.listener.status(), self.store.info()['counters']
        # Every line is accounted for: stored, or counted as dropped.
        self.assertEqual(status['accepted'] + status['rejected'], total)
        self.assertEqual(counters['received'], total)
        self.assertEqual(counters['written'] + counters['dropped_overflow'], total)
        self.assertGreater(counters['written'], 0)
        self.assertLessEqual(self.store.info()['pending'], 50_000)
        # ... and it is still listening, and takes the next point.
        self.assertTrue(status['listening'])
        send(port, f'lab.after.flood 1 {NOW}\n'.encode())
        self.assertTrue(wait_for(lambda: self.listener.status()['lines'] == total + 1))
        self.store.flush()
        self.assertEqual(self.store.last('lab.after.flood'), (NOW, 1.0))
        print(f'\n    flood: {total} lines in {elapsed:.1f} s ({total / elapsed:,.0f} lines/s), '
              f"{counters['written']} stored, {counters['dropped_overflow']} dropped", end=' ')


class ThePortIsTaken(unittest.TestCase):
    def setUp(self):
        self.taken = socket.socket()
        self.taken.bind(('127.0.0.1', 0))
        self.taken.listen(1)
        self.port = self.taken.getsockname()[1]
        self.points = []

    def tearDown(self):
        self.taken.close()

    def test_it_says_so_in_words_and_does_not_raise(self):
        listener = CarbonListener(self.points.extend, '127.0.0.1', self.port)
        try:
            with self.assertLogs('app.services.carbon_listener', level='WARNING') as logs:
                self.assertFalse(listener.start())
            status = listener.status()
            self.assertFalse(status['listening'])
            self.assertIn(f'Port {self.port}', status['error'])
            self.assertIn('already used by another program', status['error'])
            self.assertIn('Graphite', status['error'])
            # Once, not every time it tries again.
            self.assertEqual(len(logs.output), 1)
        finally:
            listener.stop()

    def test_it_takes_the_port_when_it_becomes_free(self):
        listener = CarbonListener(lambda points: len(points), '127.0.0.1', self.port, retry_bind_s=0.1)
        try:
            self.assertFalse(listener.start())
            self.taken.close()
            self.assertTrue(wait_for(lambda: listener.status()['listening']))
            self.assertIsNone(listener.status()['error'])
            send(self.port, f'lab.a 1 {NOW}\n'.encode())
            self.assertTrue(wait_for(lambda: listener.status()['accepted'] == 1))
        finally:
            listener.stop()

    def test_stopping_frees_the_port_at_once(self):
        self.taken.close()
        first = CarbonListener(lambda points: len(points), '127.0.0.1', self.port)
        self.assertTrue(first.start())
        first.stop()
        second = CarbonListener(lambda points: len(points), '127.0.0.1', self.port)
        try:
            self.assertTrue(second.start())
        finally:
            second.stop()

    def test_an_address_this_computer_does_not_have(self):
        listener = CarbonListener(self.points.extend, '192.0.2.1', self.port)     # TEST-NET-1
        try:
            with self.assertLogs('app.services.carbon_listener', level='WARNING'):
                self.assertFalse(listener.start())
            self.assertTrue(listener.status()['error'])
        finally:
            listener.stop()


if __name__ == '__main__':
    unittest.main()
