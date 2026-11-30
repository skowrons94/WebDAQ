"""
Record what Graphite answers, for tests/test_metric_backends.py.

    pip install whisper==1.1.10        (not a dependency of WebDAQ)
    python record.py

For every scenario below this writes the points into a real whisper file
(retentions 1s:3d,1m:90d,10m:5y, average, xFilesFactor 0: the schema the
built-in store is the equivalent of), reads them back with whisper.fetch, and
turns the result into the body of /render?format=json the way graphite-web
1.1.10 does (renderViewJson in webapp/graphite/render/views.py and
TimeSeries in render/datalib.py, copied below: graphite-web itself needs
Django and a configured site to run). The answers are saved next to this file,
one JSON file per scenario, with the points and the query that produced them.

The times are fixed (NOW below), so recording again gives the same files.
"""
import json
import math
import os
import tempfile

import whisper

HERE = os.path.dirname(os.path.abspath(__file__))
NOW = 1_764_500_000
ARCHIVES = [(1, 3 * 86400), (60, 90 * 1440), (600, 5 * 365 * 144)]   # (seconds per point, points)


def render_json(series, max_data_points=None):
    """graphite-web 1.1.10, renderViewJson + TimeSeries.consolidate/datapoints.

    series: [(name, start, end, step, values)] as whisper.fetch gave them.
    """
    out = []
    if not series:
        return out
    start_time = min(s[1] for s in series)
    end_time = max(s[2] for s in series)
    time_range = end_time - start_time
    for name, start, end, step, values in series:
        values = list(values)
        values_per_point = 1
        if max_data_points is not None:
            if max_data_points == 1:
                values_per_point = len(values)
            else:
                number_of_data_points = time_range / step
                if max_data_points < number_of_data_points:
                    values_per_point = math.ceil(float(number_of_data_points) / float(max_data_points))
                    seconds_per_point = int(values_per_point * step)
                    nudge = seconds_per_point + (start % step) - (start % seconds_per_point)
                    start = start + nudge
                    values_to_lose = int(nudge / step)
                    for _ in range(1, values_to_lose):
                        del values[0]
        values_per_point = int(values_per_point)
        if values_per_point > 1:
            consolidated, buf, count, non_null = [], [], 0, 0
            for x in values:
                count += 1
                if x is not None:
                    buf.append(x)
                    non_null += 1
                if count == values_per_point:
                    consolidated.append(sum(buf) / len(buf) if non_null else None)
                    buf, count, non_null = [], 0, 0
            if count > 0:
                consolidated.append(sum(buf) / len(buf) if non_null else None)
            values = consolidated
        timestamps = range(int(start), int(end) + 1, int(step * values_per_point))
        out.append({'target': name, 'tags': {'name': name},
                    'datapoints': [list(p) for p in zip(values, timestamps)]})
    return out


def resolve(when):
    """'now', a negative number of seconds from NOW, or an absolute time."""
    if when == 'now':
        return NOW
    return NOW + when if when <= 0 else when


def record(name, points, queries, written='live'):
    """
    points: {metric: [(timestamp, value), ...]}
    written: 'live' (each point written at its own time, as a running
             acquisition does) or 'late' (all written at NOW, as a script
             sending an old log does).
    queries: [{'targets', 'from', 'until', 'maxDataPoints'}], from/until as
             for resolve(). In the saved file they are absolute.
    """
    folder = tempfile.mkdtemp(prefix='whisper-record.')
    files = {}
    for metric, series in points.items():
        path = os.path.join(folder, metric + '.wsp')
        whisper.create(path, ARCHIVES, xFilesFactor=0.0, aggregationMethod='average')
        for stamp, value in series:
            whisper.update(path, value, stamp, now=stamp if written == 'live' else NOW)
        files[metric] = path
    recorded = []
    for query in queries:
        start, end = resolve(query['from']), resolve(query.get('until', 'now'))
        fetched = []
        for target in query['targets']:
            if target not in files:
                continue                   # no such metric: Graphite answers []
            answer = whisper.fetch(files[target], start, end, now=NOW)
            if answer is None:
                continue
            (first, last, step), values = answer
            fetched.append((target, first, last, step, values))
        recorded.append({
            'targets': query['targets'], 'from': start, 'until': end,
            'maxDataPoints': query.get('maxDataPoints'),
            'response': render_json(fetched, query.get('maxDataPoints')),
        })
    with open(os.path.join(HERE, name + '.json'), 'w', encoding='utf-8') as f:
        json.dump({
            'recorded_with': 'whisper 1.1.10, graphite-web 1.1.10 renderViewJson',
            'retentions': '1s:3d,1m:90d,10m:5y', 'xFilesFactor': 0, 'aggregationMethod': 'average',
            'now': NOW, 'written': written,
            'points': {metric: [[t, v] for t, v in series] for metric, series in points.items()},
            'queries': recorded,
        }, f, separators=(',', ':'))
    print(name, [len(q['response'][0]['datapoints']) if q['response'] else 0 for q in recorded])


def wave(i):
    return round(1000 + 200 * math.sin(i / 37.0) + (i % 7) * 0.25, 3)


def main():
    # A rate written every second for half an hour, up to now.
    dense = [(NOW - 1800 + i, wave(i)) for i in range(1, 1801)]
    record('dense_1hz', {'lab.rates.bo_0.ch_1.totalRate': dense}, [
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -10},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -60},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -600},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -1800, 'maxDataPoints': 100},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -1800, 'maxDataPoints': 7},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -1800, 'maxDataPoints': 1},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -1799, 'maxDataPoints': 60},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -1800, 'maxDataPoints': 5000},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -1500, 'until': -600},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -3600, 'maxDataPoints': 300},
    ])

    # A slow-control value every 10 s for two hours, with ten minutes missing.
    sparse = [(NOW - 7200 + i * 10 + 3, round(4.2 + i * 0.001, 6)) for i in range(720)
              if not 300 <= i < 360]
    record('sparse_10s_with_gap', {'accelerator.terminal_voltage': sparse}, [
        {'targets': ['accelerator.terminal_voltage'], 'from': -300},
        {'targets': ['accelerator.terminal_voltage'], 'from': -1800},
        {'targets': ['accelerator.terminal_voltage'], 'from': -7200, 'maxDataPoints': 200},
        {'targets': ['accelerator.terminal_voltage'], 'from': -7200, 'maxDataPoints': 50},
        {'targets': ['accelerator.terminal_voltage'], 'from': -4300, 'until': -3500},
    ])

    # Two metrics in one request, a third that does not exist, one written
    # twice in the same second (the later value stands).
    twice = [(NOW - 120 + i, float(i)) for i in range(1, 121)] + [(NOW - 60, -1.0), (NOW - 30, 999.5)]
    other = [(NOW - 120 + i, 100.0 - i) for i in range(1, 121, 2)]
    record('several_targets', {'tetram.ch0': twice, 'tetram.ch1': other}, [
        {'targets': ['tetram.ch0', 'tetram.ch1', 'tetram.ch7'], 'from': -120},
        {'targets': ['tetram.ch1', 'tetram.ch0'], 'from': -120, 'maxDataPoints': 20},
        {'targets': ['tetram.ch7'], 'from': -120},
    ])

    # Five days ago, every second for two hours: only the one-minute averages
    # still reach that far back.
    start = NOW - 5 * 86400
    aged = [(start + i, wave(i)) for i in range(7200)]
    record('five_days_ago_minutes', {'lab.rates.bo_0.ch_1.totalRate': aged}, [
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': start - 600, 'until': start + 7800},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': start - 600, 'until': start + 7800,
         'maxDataPoints': 25},
        {'targets': ['lab.rates.bo_0.ch_1.totalRate'], 'from': -6 * 86400, 'maxDataPoints': 400},
    ])

    # A hundred days ago, every 20 s for three hours: ten-minute averages (of
    # the minute averages).
    start = NOW - 100 * 86400 + 17
    old = [(start + i * 20, wave(i)) for i in range(540)]
    record('hundred_days_ago_ten_minutes', {'lab.vacuum.pressure': old}, [
        {'targets': ['lab.vacuum.pressure'], 'from': start - 3600, 'until': start + 4 * 3600},
        {'targets': ['lab.vacuum.pressure'], 'from': -101 * 86400, 'until': -99 * 86400,
         'maxDataPoints': 100},
    ])

    # A script sends last week's log today: each point goes straight into its
    # minute, and the last one sent for a minute stands.
    start = NOW - 7 * 86400
    late = [(start + i * 25, round(50 + i * 0.5, 3)) for i in range(60)]
    record('sent_a_week_late', {'lab.cooling.flow': late}, [
        {'targets': ['lab.cooling.flow'], 'from': start - 120, 'until': start + 1800},
        {'targets': ['lab.cooling.flow'], 'from': -8 * 86400, 'maxDataPoints': 500},
    ], written='late')


if __name__ == '__main__':
    main()
