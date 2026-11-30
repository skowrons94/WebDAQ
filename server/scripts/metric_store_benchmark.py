"""Measure the built-in store of rates and trends on this computer.

    python scripts/metric_store_benchmark.py [--metrics 100] [--hours 24] [--keep]

Writes a day of values, one a second, for a hundred metrics (8.64 million
points) into a scratch metrics.db, the way a run does — a batch per second —
and reports how fast they were written, how large the file is, and how long
the queries the pages make take on it. Nothing of an experiment is touched.

The figures in doc/metrics.md were measured with this.
"""
import argparse
import os
import shutil
import socket
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.carbon_listener import CarbonListener      # noqa: E402
from app.services.metric_store import MetricStore             # noqa: E402


def timed(function, repeat=5):
    """(median seconds, last result)."""
    times, result = [], None
    for _ in range(repeat):
        started = time.perf_counter()
        result = function()
        times.append(time.perf_counter() - started)
    return statistics.median(times), result


def size_of(path):
    return sum(os.path.getsize(path + suffix) for suffix in ('', '-wal') if os.path.exists(path + suffix))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--metrics', type=int, default=100)
    parser.add_argument('--hours', type=float, default=24.0)
    parser.add_argument('--values', choices=('fractions', 'whole'), default='fractions',
                        help="'fractions' (default): every value has decimals, which is the largest a "
                             "value gets on disk; 'whole': whole numbers, as counts are, which SQLite "
                             'stores in fewer bytes')
    parser.add_argument('--keep', action='store_true', help='leave the scratch directory in place')
    args = parser.parse_args()

    folder = tempfile.mkdtemp(prefix='webdaq-metric-benchmark.')
    path = os.path.join(folder, 'metrics.db')
    seconds = int(args.hours * 3600)
    now = int(time.time())
    start = now - seconds
    # A DAQ's names: a write rate and four rates per channel.
    names = [f'ancillary.rates.bo_{i // 65}.ch_{(i % 65) // 4}.{("totalRate", "pileRate", "lostRate", "satuRate")[i % 4]}'
             for i in range(args.metrics)]
    names = list(dict.fromkeys(names))
    while len(names) < args.metrics:
        names.append(f'lab.slowcontrol.value{len(names)}')
    total = seconds * len(names)
    print(f'{len(names)} metrics, one value a second for {args.hours:g} h: {total:,} points')

    store = MetricStore(path, max_queue=2_000_000)
    try:
        fraction = 0.137 if args.values == 'fractions' else 0.0
        started = time.perf_counter()
        queued = 0
        for second in range(seconds):
            stamp = start + second + 1
            batch = [(name, 1000.0 + (second * 7 + i * 13) % 500 + fraction * (1 + i % 5), stamp)
                     for i, name in enumerate(names)]
            queued += store.add_many(batch)
            if store.pending() > 1_500_000:
                store.flush(600)
        assert store.flush(600)
        elapsed = time.perf_counter() - started
        counters = store.info()['counters']
        assert counters['written'] == total and counters['dropped_overflow'] == 0, counters
        print(f'written and averaged in {elapsed:.1f} s: {total / elapsed:,.0f} points/s '
              f'({total / elapsed / len(names):,.0f} times faster than they arrive in a run)')

        size = size_of(path)
        print(f'file: {size / 1024 / 1024:.1f} MB, {size / total:.1f} bytes per value written '
              f'(one-minute and ten-minute averages included)')

        name = names[0]
        day, series = timed(lambda: store.render([name], start, now))
        print(f'one metric, the whole period at full resolution ({len(series[0]["datapoints"]):,} points): '
              f'{day * 1000:.0f} ms')
        thinned, series = timed(lambda: store.render([name], start, now, max_points=1000))
        print(f'the same thinned to at most 1000 points for a plot ({len(series[0]["datapoints"])}): '
              f'{thinned * 1000:.0f} ms')
        half_hour, series = timed(lambda: store.render([name], '-30min'), repeat=20)
        print(f'the last 30 minutes of one metric (a card\'s trend line): {half_hour * 1000:.1f} ms')
        last, _ = timed(lambda: store.render([name], '-10s'), repeat=50)
        print(f'the latest value of one metric (a card): {last * 1000:.2f} ms')
        every, _ = timed(lambda: [store.render([n], '-10s') for n in names], repeat=5)
        print(f'the latest value of all {len(names)}: {every * 1000:.0f} ms')
        tree, nodes = timed(lambda: store.find('ancillary.rates.*'), repeat=20)
        print(f'one level of the tree ({len(nodes)} nodes): {tree * 1000:.2f} ms')
        all_day, _ = timed(lambda: store.render(names, start, now, max_points=1000), repeat=1)
        print(f'every metric over the whole period, thinned to 1000 points each: {all_day:.1f} s')

        # What the hourly clean-up costs at its worst: a retention shortened
        # so that half of everything written is suddenly too old.
        store.set_retention_seconds(seconds // 2, 90 * 86400, 1825 * 86400)
        started = time.perf_counter()
        store.maintain(prune=True)
        print(f'removing the older half of the full-resolution values ({total // 2:,}): '
              f'{time.perf_counter() - started:.1f} s, in the background; the file is then '
              f'{size_of(path) / 1024 / 1024:.1f} MB')
    finally:
        store.close()

    # The same through the port, as the acquisition sends: one connection,
    # whole batches of lines.
    path2 = os.path.join(folder, 'listener.db')
    store = MetricStore(path2, max_queue=2_000_000)
    listener = CarbonListener(store.add_many, '127.0.0.1', 0)
    try:
        assert listener.start()
        lines = 1_000_000
        per_batch = len(names)
        payloads = []
        for second in range(lines // per_batch):
            stamp = now - lines // per_batch + second
            payloads.append(''.join(f'{name} {1000 + second % 500} {stamp}\n' for name in names).encode())
        started = time.perf_counter()
        with socket.create_connection(('127.0.0.1', listener.bound_port)) as sock:
            for payload in payloads:
                sock.sendall(payload)
        sent = len(payloads) * per_batch
        while listener.status()['lines'] < sent:
            time.sleep(0.01)
        assert store.flush(600)
        elapsed = time.perf_counter() - started
        counters = store.info()['counters']
        print(f'through the Graphite port: {sent:,} lines received, parsed and stored in {elapsed:.1f} s: '
              f'{sent / elapsed:,.0f} lines/s ({counters["dropped_overflow"]} dropped)')
    finally:
        listener.stop()
        store.close()
        if args.keep:
            print(f'kept: {folder}')
        else:
            shutil.rmtree(folder, ignore_errors=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
