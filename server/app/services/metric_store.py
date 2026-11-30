"""
The built-in store of rates and trends: what a Graphite server is to the
laboratories that have one, for the ones that do not.

One SQLite file in the experiment directory (``metrics.db``, WAL mode,
standard library only) holds every time series under its dotted name
(``ancillary.rates.bo_0.ch_3.totalRate``, ``tetram.ch0``, whatever a
laboratory's own scripts send), so nothing else has to change its vocabulary.

It is laid out, on purpose, like a Graphite/whisper database with the schema

    retentions = 1s:3d, 1m:90d, 10m:5y      (the periods are settings)
    aggregationMethod = average, xFilesFactor = 0

so that a query gives the answer Graphite would give for the same data:

* three tiers. ``raw`` keeps one value per metric and second (a second value
  in the same second replaces the first, as in whisper), ``m1`` the average of
  each minute, ``m10`` the average of the minute averages of each ten minutes.
  A minute or ten-minute value is stamped with the START of its interval.
* a query reads ONE tier: the finest whose retention reaches back to the
  start of the window (``fetch``), and gets a regular grid with ``None`` where
  nothing was written. ``render`` then thins it to ``maxDataPoints`` exactly
  the way graphite-web's JSON renderer does.

Writing is done by one thread, in batches: callers (the Carbon listener, the
HTTP route, the picoammeter loops) only append to a queue and never wait for
the disk. A minute of lost points costs nothing; a stalled acquisition loop
does. The queue is bounded, so a flood is dropped and counted, not buffered
without end.

A batch is written every few seconds, not every second, and the averages
once a minute. Every metric's newest value lies on a page of its own, so each
transaction rewrites about one 4 kB page per metric whatever it adds: at 100
metrics a transaction a second would put some 35 GB a day through the disk to
store 0.2 GB. Reading does not wait for that: a query also sees the points
that are still in the queue (``_waiting``), so the latest value is the latest
one sent.

What keeps it safe:

* WAL with ``synchronous=NORMAL``: a crash or a power cut can lose the last
  few seconds, never the file. Every batch is one transaction.
* a second process (a backup from a terminal, a second server started by
  mistake) waits for the lock instead of failing; a writer that cannot get it
  keeps its batch and tries again.
* a file that is not a database any more is moved aside and a new one is
  started: trends are not worth refusing to start for.
* nothing here forks, and every connection is closed when it is done with, so
  the file can be moved or removed on Windows once the store is closed.
"""

import logging
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

FILE_NAME = 'metrics.db'

DAY_S = 86400

# (table, seconds per point). The retention of each is a setting.
TIERS = (('raw', 1), ('m1', 60), ('m10', 600))

# Full resolution for a few days (what a shift looks back at), minutes for a
# season, ten minutes for the life of the experiment. At 100 metrics written
# every second each of the three levels off near 0.7, 0.35 and 0.7 GB
# (measured: see doc/metrics.md).
DEFAULT_RETENTION_DAYS = {'raw_days': 3, 'minute_days': 90, 'ten_minute_days': 1825}
RETENTION_LIMITS = {'raw_days': (1, 366), 'minute_days': (2, 3660), 'ten_minute_days': (3, 36600)}

# A flood (a script in a tight loop, a port scan that happens to look like
# metrics) must not eat the disk or the memory.
MAX_QUEUE = 500_000          # points waiting for the writer
MAX_METRICS = 20_000         # distinct names
MAX_NAME_LENGTH = 255
# Clocks of two computers differ by seconds; a point from next week is a bug.
MAX_FUTURE_S = 300

# How often the queue is written, and the averages brought up to date. What
# a crash can lose is one interval of points (they are re-averaged from what
# was written). See the top of the file for why not more often.
FLUSH_INTERVAL_S = 5.0
ROLLUP_INTERVAL_S = 60.0
# Reading looks through what is queued. Past this many points (a backlog, a
# flood) it does not: the answer then lags by what is waiting.
MAX_OVERLAY = 50_000
PRUNE_INTERVAL_S = 3600.0
BUSY_TIMEOUT_S = 10.0

# What a name may be: dotted segments of the characters Graphite itself takes
# without quoting. No wildcards (they are for queries), no tags.
_NAME = re.compile(r'^[A-Za-z0-9_\-+%#@:=~]+(?:\.[A-Za-z0-9_\-+%#@:=~]+)*$')

_SCHEMA = """
CREATE TABLE IF NOT EXISTS metric (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS raw (m INTEGER NOT NULL, t INTEGER NOT NULL, v REAL NOT NULL,
                                PRIMARY KEY (m, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS m1  (m INTEGER NOT NULL, t INTEGER NOT NULL, v REAL NOT NULL,
                                PRIMARY KEY (m, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS m10 (m INTEGER NOT NULL, t INTEGER NOT NULL, v REAL NOT NULL,
                                PRIMARY KEY (m, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""

Point = Tuple[str, float, Optional[float]]


class MetricStoreError(Exception):
    """The store cannot be read or written (the file, the disk, a lock)."""


# ── Names, values, times ─────────────────────────────────────────────────────

def valid_name(name: Any) -> bool:
    return isinstance(name, str) and 0 < len(name) <= MAX_NAME_LENGTH and bool(_NAME.match(name))


def clean_retention(raw: Any) -> Dict[str, int]:
    """
    The three periods, in days, from what a settings file or a page holds.

    Anything unusable falls back to the default for that tier; each coarser
    tier is kept at least a day longer than the finer one, since it is what a
    query falls back to when the finer one no longer reaches.
    """
    raw = raw if isinstance(raw, dict) else {}
    out: Dict[str, int] = {}
    for key, default in DEFAULT_RETENTION_DAYS.items():
        low, high = RETENTION_LIMITS[key]
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
            value = default
        out[key] = int(max(low, min(high, int(value))))
    out['minute_days'] = max(out['minute_days'], out['raw_days'] + 1)
    out['ten_minute_days'] = max(out['ten_minute_days'], out['minute_days'] + 1)
    return out


def check_retention(raw: Any) -> Dict[str, int]:
    """As clean_retention, for a page: a refusal instead of a silent default."""
    if not isinstance(raw, dict):
        raise ValueError('The retention is given as {"raw_days", "minute_days", "ten_minute_days"}.')
    labels = {'raw_days': 'Full resolution', 'minute_days': 'One-minute averages',
              'ten_minute_days': 'Ten-minute averages'}
    out: Dict[str, int] = {}
    for key, default in DEFAULT_RETENTION_DAYS.items():
        low, high = RETENTION_LIMITS[key]
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f'{labels[key]}: a whole number of days.')
        if not low <= value <= high:
            raise ValueError(f'{labels[key]}: from {low} to {high} days.')
        out[key] = value
    if not out['raw_days'] < out['minute_days'] < out['ten_minute_days']:
        raise ValueError('Each coarser level is kept longer than the finer one: '
                         'full resolution, then one-minute, then ten-minute averages.')
    return out


_UNITS = (('s', 1), ('min', 60), ('h', 3600), ('d', DAY_S), ('w', 7 * DAY_S),
          ('mon', 30 * DAY_S), ('y', 365 * DAY_S))


def _unit_seconds(unit: str) -> int:
    # Graphite's own rule (render/attime.py): by how the unit begins, so
    # "s", "sec", "seconds" are one unit and a bare "m" is none.
    if unit.startswith('s'):
        return 1
    if unit.startswith('min'):
        return 60
    if unit.startswith('h'):
        return 3600
    if unit.startswith('d'):
        return DAY_S
    if unit.startswith('w'):
        return 7 * DAY_S
    if unit.startswith('mon'):
        return 30 * DAY_S
    if unit.startswith('y'):
        return 365 * DAY_S
    raise ValueError(f"Invalid offset unit '{unit}'")


_OFFSET_PART = re.compile(r'(\d+)([A-Za-z]+)')


def parse_offset(text: str) -> int:
    """'-30min', '+1h', '2d12h' as a signed number of seconds."""
    sign = 1
    if text[:1] in '+-':
        sign = -1 if text[0] == '-' else 1
        text = text[1:]
    position, total = 0, 0
    if not text:
        raise ValueError('An offset needs a number and a unit, such as -30min.')
    while position < len(text):
        part = _OFFSET_PART.match(text, position)
        if not part:
            raise ValueError(f"Not a time offset: '{text}'. Write it as -10s, -30min, -1h or -2d.")
        total += int(part.group(1)) * _unit_seconds(part.group(2).lower())
        position = part.end()
    return sign * total


def parse_time(value: Any, now: float) -> int:
    """
    A ``from``/``until`` of a render query as epoch seconds, the way Graphite
    reads the forms WebDAQ uses: ``now``, an offset from now (``-10s``,
    ``-30min``, ``-1h``, ``-2d``, ``now-5min``), epoch seconds, ``YYYYMMDD``.

    Raises ValueError, with a sentence for the person who typed it.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value if value is not None else '').strip().replace(' ', '')
    if not text:
        raise ValueError('A time is missing: write it as -10s, -30min, -1h, or as epoch seconds.')
    lowered = text.lower()
    if lowered == 'now':
        return int(now)
    if text.isdigit():
        if len(text) == 8 and 1900 < int(text[:4]) < 3000 and 1 <= int(text[4:6]) <= 12 \
                and 1 <= int(text[6:]) <= 31:
            try:
                return int(datetime(int(text[:4]), int(text[4:6]), int(text[6:])).timestamp())
            except (ValueError, OverflowError, OSError):
                raise ValueError(f"Not a date: '{text}'.")
        return int(text)
    if lowered.startswith('now'):
        lowered = lowered[3:]
    if lowered[:1] in '+-':
        return int(now) + parse_offset(lowered)
    raise ValueError(f"Not a time: '{text}'. Write it as -10s, -30min, -1h, now, or as epoch seconds.")


# ── Patterns (Graphite's globs, one path segment at a time) ──────────────────

def is_pattern(text: str) -> bool:
    return any(c in text for c in '*?[{')


def _segment_regex(segment: str) -> str:
    out, i = [], 0
    while i < len(segment):
        c = segment[i]
        if c == '*':
            out.append('[^.]*')
        elif c == '?':
            out.append('[^.]')
        elif c == '[':
            end = segment.find(']', i + 1)
            if end == -1:
                out.append(re.escape(c))
            else:
                body = segment[i + 1:end]
                negate = body[:1] in '!^'
                body = body[1:] if negate else body
                out.append('[' + ('^' if negate else '') + re.escape(body).replace('\\-', '-') + ']')
                i = end
        elif c == '{':
            end = segment.find('}', i + 1)
            if end == -1:
                out.append(re.escape(c))
            else:
                choices = segment[i + 1:end].split(',')
                out.append('(?:' + '|'.join(_segment_regex(choice) for choice in choices) + ')')
                i = end
        else:
            out.append(re.escape(c))
        i += 1
    return ''.join(out)


def _split_pattern(query: str) -> List[str]:
    """Split on the dots that separate segments, not the ones inside {a.b,c}."""
    parts, depth, current = [], 0, []
    for c in query:
        if c == '{':
            depth += 1
        elif c == '}':
            depth = max(0, depth - 1)
        if c == '.' and depth == 0:
            parts.append(''.join(current))
            current = []
        else:
            current.append(c)
    parts.append(''.join(current))
    return parts


def compile_pattern(query: str) -> List[Any]:
    return [re.compile(_segment_regex(segment) + r'\Z') for segment in _split_pattern(query)]


def find_nodes(names: Iterable[str], query: str) -> List[Dict[str, Any]]:
    """
    One level of the tree, as Graphite's /metrics/find gives it: the nodes
    whose path has as many segments as the query and matches it, each a leaf
    (a metric) or a branch (something below it).
    """
    query = (query or '').strip().strip('.')
    if not query:
        return []
    try:
        patterns = compile_pattern(query)
    except re.error:
        return []
    depth = len(patterns)
    found: Dict[str, bool] = {}
    for name in names:
        segments = name.split('.')
        if len(segments) < depth:
            continue
        if all(patterns[i].match(segments[i]) for i in range(depth)):
            path = '.'.join(segments[:depth])
            # Something below it: a branch, which is what can be opened.
            found[path] = found.get(path, True) and len(segments) == depth
    return [{'path': path, 'is_leaf': leaf} for path, leaf in sorted(found.items())]


# ── graphite-web's thinning of a series to maxDataPoints ─────────────────────

def consolidate(start: int, end: int, step: int, values: List[Optional[float]],
                max_points: Optional[int], time_range: Optional[int] = None) -> List[List[Any]]:
    """
    ``[[value, timestamp], ...]`` for one fetched series, thinned as
    graphite-web 1.1 does for ``format=json&maxDataPoints=N``
    (render/views.py, renderViewJson; datalib.TimeSeries):

    * nothing happens when the series already has at most N points;
    * otherwise ceil(points / N) neighbours become one, the average of those
      that have a value (``None`` when none has);
    * the first band is shifted so that bands fall on the same boundaries at
      every refresh. graphite-web drops one value fewer than it shifts by
      there; that is copied, so both back-ends give the same numbers.
    """
    values = list(values)
    if time_range is None:
        time_range = end - start
    per_point = 1
    if max_points:
        if max_points == 1:
            per_point = max(1, len(values))
        else:
            points = time_range / step
            if max_points < points:
                per_point = int(math.ceil(float(points) / float(max_points)))
                seconds = per_point * step
                nudge = seconds + (start % step) - (start % seconds)
                start = start + nudge
                del values[:max(0, int(nudge / step) - 1)]
    if per_point > 1:
        thinned: List[Optional[float]] = []
        for i in range(0, len(values), per_point):
            usable = [v for v in values[i:i + per_point] if v is not None]
            thinned.append(sum(usable) / len(usable) if usable else None)
        values = thinned
    stamps = range(int(start), int(end) + 1, int(step * per_point))
    return [[v, t] for v, t in zip(values, stamps)]


# ── The store ────────────────────────────────────────────────────────────────

class MetricStore:
    """
    One metrics.db. Thread-safe; meant to be one per process and file
    (``get_store()``), though a second one on the same file is safe.
    """

    def __init__(self, path: str = FILE_NAME, retention_days: Optional[Dict[str, int]] = None,
                 clock: Callable[[], float] = time.time,
                 flush_interval_s: float = FLUSH_INTERVAL_S,
                 max_queue: int = MAX_QUEUE, max_metrics: int = MAX_METRICS):
        self.path = os.path.abspath(path)
        self.clock = clock
        self.flush_interval_s = float(flush_interval_s)
        self.max_queue = int(max_queue)
        self.max_metrics = int(max_metrics)
        self._retention_s = (0, 0, 0)
        self.set_retention(retention_days)

        self._lock = threading.Lock()              # the queue and the counters
        self._cv = threading.Condition(self._lock)
        self._queue: List[Tuple[str, int, float]] = []
        self._writing: List[Tuple[str, int, float]] = []   # taken by the writer, not yet committed
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._closed = False
        self._flush_requested = 0
        self._flush_done = 0

        # Writer thread only.
        self._conn: Optional[sqlite3.Connection] = None
        self._ids: Dict[str, int] = {}
        self._dirty1: Dict[int, set] = {}          # minute start -> metric ids
        self._dirty10: Dict[int, set] = {}         # ten-minute start -> metric ids
        self._dirty_saved: Optional[int] = None    # what meta.dirty_from says
        self._last_rollup = float('-inf')      # time.monotonic() of the last one
        self._last_prune = float('-inf')

        self.counters = {'received': 0, 'written': 0, 'invalid': 0, 'dropped_overflow': 0,
                         'dropped_too_old': 0, 'dropped_future': 0, 'dropped_new_names': 0,
                         'write_errors': 0}
        self.last_error: Optional[str] = None
        self.last_write: Optional[float] = None

    # ── settings ─────────────────────────────────────────────────────────────
    def set_retention(self, retention_days: Optional[Dict[str, int]]) -> Dict[str, int]:
        cleaned = clean_retention(retention_days)
        self.retention_days = cleaned
        self._retention_s = (cleaned['raw_days'] * DAY_S, cleaned['minute_days'] * DAY_S,
                             cleaned['ten_minute_days'] * DAY_S)
        return cleaned

    def set_retention_seconds(self, raw_s: int, minute_s: int, ten_minute_s: int) -> None:
        """For tests and benchmarks: periods no page would offer."""
        self._retention_s = (int(raw_s), int(minute_s), int(ten_minute_s))

    # ── writing: any thread ──────────────────────────────────────────────────
    def add(self, name: str, value: Any, timestamp: Optional[float] = None) -> bool:
        return self.add_many([(name, value, timestamp)]) == 1

    def add_many(self, points: Iterable[Sequence[Any]]) -> int:
        """
        Queue ``(name, value, timestamp)`` points; returns how many were taken.

        Never blocks on the disk and never raises for a bad point: it is
        counted and left out. ``timestamp`` None (or Carbon's -1) means now.
        """
        if self._closed:
            return 0
        now = self.clock()
        horizon = now + MAX_FUTURE_S
        accepted: List[Tuple[str, int, float]] = []
        received = invalid = future = 0
        known = self._ids
        for point in points:
            received += 1
            try:
                name, value, stamp = point[0], point[1], (point[2] if len(point) > 2 else None)
                if name not in known and not valid_name(name):
                    invalid += 1
                    continue
                value = float(value)
                if value != value or value in (float('inf'), float('-inf')):
                    invalid += 1
                    continue
                if stamp is None or stamp == -1:
                    stamp = now
                stamp = int(stamp)
                if stamp <= 0:
                    invalid += 1
                    continue
                if stamp > horizon:
                    future += 1
                    continue
            except (TypeError, ValueError, IndexError, OverflowError):
                invalid += 1
                continue
            accepted.append((name, stamp, value))

        with self._lock:
            self.counters['received'] += received
            self.counters['invalid'] += invalid
            self.counters['dropped_future'] += future
            room = self.max_queue - len(self._queue)
            if len(accepted) > room:
                self.counters['dropped_overflow'] += len(accepted) - max(0, room)
                accepted = accepted[:max(0, room)]
            self._queue.extend(accepted)
            pending = len(self._queue)
        if accepted:
            self._ensure_writer()
            # A large batch need not wait for the next tick.
            if pending >= 5000:
                self._wake.set()
        return len(accepted)

    def pending(self) -> int:
        """How many points are waiting to be written."""
        with self._lock:
            return len(self._queue) + len(self._writing)

    def flush(self, timeout: float = 15.0) -> bool:
        """
        Wait until everything queued so far is on disk and averaged into the
        coarser tiers. For tests, for a backup, and before the process ends.
        """
        if self._closed:
            return False
        self._ensure_writer()
        deadline = time.monotonic() + timeout
        with self._cv:
            self._flush_requested += 1
            mine = self._flush_requested
            self._wake.set()
            while self._flush_done < mine:
                left = deadline - time.monotonic()
                if left <= 0 or self._closed:
                    return False
                self._cv.wait(min(left, 0.2))
                self._wake.set()
        return True

    def close(self) -> None:
        """Write what is queued and let go of the file."""
        if self._closed:
            return
        # First: nothing queued from here on starts the writer again.
        self._closed = True
        with self._lock:
            thread = self._thread
        self._stop.set()
        self._wake.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=20)
        with self._cv:
            self._cv.notify_all()

    # ── the writer thread ────────────────────────────────────────────────────
    def _ensure_writer(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._lock:
            if self._closed or (self._thread is not None and self._thread.is_alive()):
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._writer_loop, name='metric-store', daemon=True)
            self._thread.start()

    def _writer_loop(self) -> None:
        backoff = 0.0
        while True:
            self._wake.wait(self.flush_interval_s + backoff)
            self._wake.clear()
            stopping = self._stop.is_set()
            with self._lock:
                # Still readable (_waiting) until it is committed.
                batch, self._queue = self._queue, []
                self._writing = batch
                requested = self._flush_requested
            ok = True
            unwritten = batch
            try:
                conn = self._writer_connection()
                if batch:
                    self._write(conn, batch)
                # On disk: a failure below is not a reason to write it again.
                unwritten = []
                now = self.clock()
                wall = time.monotonic()
                if (requested > self._flush_done or stopping
                        or wall - self._last_rollup >= ROLLUP_INTERVAL_S):
                    self._rollup(conn)
                    self._last_rollup = wall
                if wall - self._last_prune >= PRUNE_INTERVAL_S and not stopping:
                    self._last_prune = wall
                    self._prune(conn, now)
                backoff = 0.0
            except Exception as e:
                ok = False
                self._write_failed(e, unwritten)
                backoff = min(5.0, backoff + 0.5)
            if ok:
                with self._cv:
                    self._writing = []
                    self._flush_done = max(self._flush_done, requested)
                    self._cv.notify_all()
            if stopping:
                break
        self._close_writer()

    def _write_failed(self, error: Exception, batch: List[Tuple[str, int, float]]) -> None:
        message = str(error).split('\n')[0][:200]
        with self._lock:
            self.counters['write_errors'] += 1
            first = self.last_error != message
            self.last_error = message
            # Kept for the next try, ahead of what has arrived since; where
            # there is no room for all of it, the newest of it.
            room = self.max_queue - len(self._queue)
            if len(batch) > room:
                self.counters['dropped_overflow'] += len(batch) - max(0, room)
                batch = batch[len(batch) - max(0, room):]
            self._queue[:0] = batch
            self._writing = []
        if first:
            # Once per kind of failure, not once per try.
            logger.error(f'The built-in metric store could not write to {self.path}: {message}. '
                         f'It keeps trying; the acquisition is not affected.')
        try:
            if self._conn is not None:
                self._conn.rollback()
        except sqlite3.Error:
            pass
        if isinstance(error, sqlite3.DatabaseError) and not isinstance(error, sqlite3.OperationalError):
            # Not a lock or a full disk: the file itself. Open it again (and
            # set a broken one aside) on the next round.
            self._close_writer()

    def _close_writer(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def _writer_connection(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        try:
            conn = self._open_for_writing()
        except sqlite3.DatabaseError as e:
            if isinstance(e, sqlite3.OperationalError) or not os.path.isfile(self.path):
                raise
            # "file is not a database", "database disk image is malformed".
            aside = f'{self.path}.damaged-{datetime.now().strftime("%Y%m%dT%H%M%S")}'
            logger.error(f'{self.path} is not a usable database ({e}). It is kept as '
                         f'{os.path.basename(aside)} and a new one is started.')
            for suffix in ('', '-wal', '-shm'):
                try:
                    os.replace(self.path + suffix, aside + suffix)
                except OSError:
                    pass
            conn = self._open_for_writing()
        self._conn = conn
        self._ids = {name: ident for ident, name in conn.execute('SELECT id, name FROM metric')}
        self._recover_dirty(conn)
        with self._lock:
            self.last_error = None
        return conn

    def _open_for_writing(self) -> sqlite3.Connection:
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        # Autocommit: every transaction below is opened and closed by name.
        conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, isolation_level=None)
        try:
            # Before the first table: lets the file give space back after a
            # shorter retention is chosen (see _prune).
            conn.execute('PRAGMA auto_vacuum=INCREMENTAL')
            mode = conn.execute('PRAGMA journal_mode=WAL').fetchone()
            if not mode or str(mode[0]).lower() != 'wal':
                # A file system without shared memory (some network shares):
                # slower and readers wait for writers, but correct.
                logger.warning(f'{self.path}: write-ahead logging is not available here '
                               f'({mode[0] if mode else "?"}); the store works without it.')
            conn.execute('PRAGMA synchronous=NORMAL')
            conn.executescript(_SCHEMA)
            # Raises DatabaseError on a file that only looks like one.
            conn.execute('SELECT count(*) FROM metric').fetchone()
        except Exception:
            conn.close()
            raise
        return conn

    def _recover_dirty(self, conn: sqlite3.Connection) -> None:
        """After a stop that was not clean: average again what was written to
        ``raw`` but may not have reached the coarser tiers."""
        row = conn.execute("SELECT v FROM meta WHERE k='dirty_from'").fetchone()
        self._dirty1, self._dirty10 = {}, {}
        self._dirty_saved = None
        if not row or row[0] in (None, ''):
            return
        try:
            since = int(row[0])
        except ValueError:
            return
        self._dirty_saved = since
        for ident in self._ids.values():
            for (minute,) in conn.execute(
                    'SELECT DISTINCT t - t % 60 FROM raw WHERE m=? AND t>=?', (ident, since)):
                self._dirty1.setdefault(minute, set()).add(ident)
                self._dirty10.setdefault(minute - minute % 600, set()).add(ident)

    def _ids_for(self, conn: sqlite3.Connection, names: Iterable[str]) -> None:
        missing = [name for name in names if name not in self._ids]
        if not missing:
            return
        room = self.max_metrics - len(self._ids)
        if len(missing) > room:
            refused = missing[max(0, room):]
            missing = missing[:max(0, room)]
            with self._lock:
                first = self.counters['dropped_new_names'] == 0
            if first and refused:
                logger.warning(f'The built-in metric store holds {len(self._ids)} metrics, its limit: '
                               f'new names are not taken ({refused[0]}, ...).')
        for name in missing:
            cursor = conn.execute('INSERT OR IGNORE INTO metric (name) VALUES (?)', (name,))
            ident = cursor.lastrowid if cursor.rowcount else conn.execute(
                'SELECT id FROM metric WHERE name=?', (name,)).fetchone()[0]
            self._ids[name] = ident

    def _write(self, conn: sqlite3.Connection, batch: List[Tuple[str, int, float]]) -> None:
        now = int(self.clock())
        raw_s, minute_s, ten_s = self._retention_s
        conn.execute('BEGIN IMMEDIATE')
        try:
            # In the order they came: when the limit on names is reached,
            # it is the first ones that are kept.
            self._ids_for(conn, dict.fromkeys(name for name, _, _ in batch))
            ids = self._ids
            raw_rows, minute_rows, ten_rows = [], [], []
            too_old = unnamed = 0
            lowest: Optional[int] = None
            for name, stamp, value in batch:
                ident = ids.get(name)
                if ident is None:
                    unnamed += 1
                    continue
                age = now - stamp
                # As whisper files a point: into the finest archive that
                # still reaches back to it. An old point (a script sending
                # last week's log) goes straight to the averages.
                if age <= raw_s:
                    raw_rows.append((ident, stamp, value))
                    minute = stamp - stamp % 60
                    self._dirty1.setdefault(minute, set()).add(ident)
                    self._dirty10.setdefault(minute - minute % 600, set()).add(ident)
                    if lowest is None or minute < lowest:
                        lowest = minute
                elif age <= minute_s:
                    minute = stamp - stamp % 60
                    minute_rows.append((ident, minute, value))
                    self._dirty10.setdefault(minute - minute % 600, set()).add(ident)
                elif age < ten_s:
                    ten_rows.append((ident, stamp - stamp % 600, value))
                else:
                    too_old += 1
            if raw_rows:
                conn.executemany('INSERT OR REPLACE INTO raw (m, t, v) VALUES (?, ?, ?)', raw_rows)
            if minute_rows:
                conn.executemany('INSERT OR REPLACE INTO m1 (m, t, v) VALUES (?, ?, ?)', minute_rows)
            if ten_rows:
                conn.executemany('INSERT OR REPLACE INTO m10 (m, t, v) VALUES (?, ?, ?)', ten_rows)
            # Where to average again from, should this process die before
            # the next roll-up. Written only when it moves back.
            if lowest is not None and (self._dirty_saved is None or lowest < self._dirty_saved):
                conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('dirty_from', ?)", (str(lowest),))
                self._dirty_saved = lowest
            conn.execute('COMMIT')
        except Exception:
            try:
                conn.execute('ROLLBACK')
            except sqlite3.Error:
                pass
            # What this batch marked is marked again when it is written.
            raise
        with self._lock:
            self.counters['written'] += len(raw_rows) + len(minute_rows) + len(ten_rows)
            self.counters['dropped_too_old'] += too_old
            self.counters['dropped_new_names'] += unnamed
            self.last_write = time.time()
            self.last_error = None

    @staticmethod
    def _id_list(ids: Iterable[int]) -> str:
        return ','.join(str(int(i)) for i in ids)

    def _rollup(self, conn: sqlite3.Connection) -> None:
        """Average the minutes and ten-minutes that got new points."""
        if not self._dirty1 and not self._dirty10 and self._dirty_saved is None:
            return
        dirty1, dirty10 = self._dirty1, self._dirty10
        conn.execute('BEGIN IMMEDIATE')
        try:
            for minute, ids in dirty1.items():
                conn.execute(
                    f'INSERT OR REPLACE INTO m1 (m, t, v) SELECT m, ?, AVG(v) FROM raw '
                    f'WHERE m IN ({self._id_list(ids)}) AND t>=? AND t<? GROUP BY m',
                    (minute, minute, minute + 60))
            for ten, ids in dirty10.items():
                conn.execute(
                    f'INSERT OR REPLACE INTO m10 (m, t, v) SELECT m, ?, AVG(v) FROM m1 '
                    f'WHERE m IN ({self._id_list(ids)}) AND t>=? AND t<? GROUP BY m',
                    (ten, ten, ten + 600))
            conn.execute("DELETE FROM meta WHERE k='dirty_from'")
            conn.execute('COMMIT')
        except Exception:
            try:
                conn.execute('ROLLBACK')
            except sqlite3.Error:
                pass
            raise
        self._dirty1, self._dirty10 = {}, {}
        self._dirty_saved = None

    def _prune(self, conn: sqlite3.Connection, now: float) -> int:
        """Remove what is older than each tier is kept, and names left with nothing."""
        removed = 0
        cutoffs = [int(now) - seconds for seconds in self._retention_s]
        idents = sorted(self._ids.items(), key=lambda item: item[1])
        # A few metrics per transaction: a reader or another process is never
        # kept waiting for long.
        for start in range(0, len(idents), 50):
            conn.execute('BEGIN IMMEDIATE')
            try:
                for name, ident in idents[start:start + 50]:
                    left = False
                    for (table, _step), cutoff in zip(TIERS, cutoffs):
                        removed += conn.execute(
                            f'DELETE FROM {table} WHERE m=? AND t<?', (ident, cutoff)).rowcount
                        left = left or conn.execute(
                            f'SELECT 1 FROM {table} WHERE m=? LIMIT 1', (ident,)).fetchone() is not None
                    if not left:
                        conn.execute('DELETE FROM metric WHERE id=?', (ident,))
                        self._ids.pop(name, None)
                conn.execute('COMMIT')
            except Exception:
                try:
                    conn.execute('ROLLBACK')
                except sqlite3.Error:
                    pass
                raise
        try:
            # Space freed for good (a shorter retention was chosen) goes back
            # to the disk; what the next hour will fill again stays.
            free = conn.execute('PRAGMA freelist_count').fetchone()[0]
            if free > 20000:
                conn.execute(f'PRAGMA incremental_vacuum({free - 5000})').fetchall()
        except sqlite3.Error:
            pass
        if removed:
            logger.debug(f'metric store: {removed} old points removed')
        return removed

    def maintain(self, prune: bool = True) -> None:
        """Write, average and (prune=True) remove what is too old, now. The
        writer does this on its own schedule; a test or a settings change
        need not wait for it."""
        if prune:
            self._last_prune = float('-inf')
        self.flush()

    # ── reading: any thread, any process ─────────────────────────────────────
    def _reader(self) -> Optional[sqlite3.Connection]:
        if not os.path.isfile(self.path):
            return None
        try:
            conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
            conn.execute('PRAGMA query_only=ON')
            return conn
        except sqlite3.Error as e:
            raise MetricStoreError(f'{self.path} cannot be opened: {e}') from e

    def _read_failed(self, error: sqlite3.Error) -> None:
        """Raise for a file that cannot be read; return for one that is only
        new (made a moment ago by the writer, its tables not there yet)."""
        if isinstance(error, sqlite3.OperationalError) and 'no such table' in str(error):
            return
        raise MetricStoreError(f'{self.path} cannot be read: {error}') from error

    def _waiting(self) -> List[Tuple[str, int, float]]:
        """
        The points taken but not yet on disk, oldest first, for a query to
        look through. To be asked for BEFORE the file is read: a point is
        then in one of the two (or in both, which is the same value twice).
        """
        with self._lock:
            if len(self._writing) + len(self._queue) > MAX_OVERLAY:
                return []
            return self._writing + self._queue

    def names(self) -> List[str]:
        waiting = {name for name, _stamp, _value in self._waiting()}
        conn = self._reader()
        if conn is None:
            return sorted(waiting)
        try:
            with closing(conn):
                stored = {row[0] for row in conn.execute('SELECT name FROM metric')}
        except sqlite3.Error as e:
            self._read_failed(e)
            stored = set()
        return sorted(stored | waiting)

    def find(self, query: str) -> List[Dict[str, Any]]:
        return find_nodes(self.names(), query)

    def expand(self, target: str) -> List[str]:
        """The metric names a target stands for: itself, or what its pattern matches."""
        target = (target or '').strip()
        if not is_pattern(target):
            return [target] if valid_name(target) else []
        return [node['path'] for node in find_nodes(self.names(), target) if node['is_leaf']]

    def _tier_for(self, from_time: int, now: int) -> Tuple[str, int]:
        age = now - from_time
        for (table, step), kept in zip(TIERS, self._retention_s):
            if kept >= age:
                return table, step
        return TIERS[-1]

    def fetch(self, name: str, from_time: int, until_time: Optional[int] = None,
              now: Optional[float] = None) -> Optional[Tuple[int, int, int, List[Optional[float]]]]:
        """
        ``(start, end, step, values)`` — whisper's fetch. The values are the
        points stamped ``start, start+step, ...`` (``end`` not included), the
        ones in ``(from_time, until_time]``; ``None`` where nothing was
        written. None when the metric does not exist or the window lies
        outside what is kept.
        """
        fetched = self.fetch_many([name], from_time, until_time, now)
        return fetched.get(name)

    def fetch_many(self, names: Sequence[str], from_time: int, until_time: Optional[int] = None,
                   now: Optional[float] = None) -> Dict[str, Tuple[int, int, int, List[Optional[float]]]]:
        now = int(self.clock() if now is None else now)
        from_time = int(from_time)
        until_time = now if until_time is None else int(until_time)
        if from_time > until_time:
            raise ValueError('The start of the time window is after its end.')
        oldest = now - self._retention_s[-1]
        if from_time > now or until_time < oldest:
            return {}
        from_time = max(from_time, oldest)
        until_time = min(until_time, now)
        table, step = self._tier_for(from_time, now)
        start = from_time - from_time % step + step
        end = until_time - until_time % step + step
        if start == end:
            end += step
        count = (end - start) // step

        # What is queued first, the file second (see _waiting). Only the
        # full-resolution level is looked through: an average that is a few
        # seconds behind is still the average.
        waiting: Dict[str, List[Tuple[int, float]]] = {}
        if step == 1:
            wanted = set(names)
            for name, stamp, value in self._waiting():
                if name in wanted and start <= stamp < end:
                    waiting.setdefault(name, []).append((stamp, value))

        out: Dict[str, Tuple[int, int, int, List[Optional[float]]]] = {}
        conn = self._reader()
        try:
            if conn is not None:
                with closing(conn):
                    for name in names:
                        row = conn.execute('SELECT id FROM metric WHERE name=?', (name,)).fetchone()
                        if row is None:
                            continue
                        values: List[Optional[float]] = [None] * count
                        for stamp, value in conn.execute(
                                f'SELECT t, v FROM {table} WHERE m=? AND t>=? AND t<?', (row[0], start, end)):
                            offset = stamp - start
                            if offset % step == 0:
                                values[offset // step] = value
                        out[name] = (start, end, step, values)
        except sqlite3.Error as e:
            self._read_failed(e)
            out = {}
        for name, points in waiting.items():
            if name not in out:
                out[name] = (start, end, step, [None] * count)
            values = out[name][3]
            for stamp, value in points:
                values[stamp - start] = value
        return out

    def render(self, targets: Sequence[str], from_time: Any, until_time: Any = 'now',
               max_points: Optional[int] = None, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """
        The answer of Graphite's ``/render?format=json`` for these targets:
        ``[{'target': name, 'datapoints': [[value, timestamp], ...]}, ...]``,
        nothing for a metric that does not exist.

        A target is a metric name or a pattern (``lab.*.pressure``). Graphite
        functions (``scale(...)``, ``movingAverage(...)``) are not known here.
        """
        now = self.clock() if now is None else now
        start_time = parse_time(from_time, now)
        end_time = parse_time(until_time, now)
        names: List[str] = []
        for target in targets:
            for name in self.expand(str(target)):
                if name not in names:
                    names.append(name)
        if not names:
            return []
        fetched = self.fetch_many(names, start_time, end_time, now)
        if not fetched:
            return []
        time_range = (max(series[1] for series in fetched.values())
                      - min(series[0] for series in fetched.values()))
        return [{'target': name,
                 'datapoints': consolidate(*fetched[name], max_points=max_points, time_range=time_range)}
                for name in names if name in fetched]

    def last(self, name: str) -> Optional[Tuple[int, float]]:
        """The newest point of a metric at full resolution, as (timestamp, value)."""
        newest: Optional[Tuple[int, float]] = None
        for queued, stamp, value in self._waiting():
            if queued == name and (newest is None or stamp >= newest[0]):
                newest = (stamp, value)
        conn = self._reader()
        if conn is None:
            return newest
        try:
            with closing(conn):
                row = conn.execute('SELECT id FROM metric WHERE name=?', (name,)).fetchone()
                point = None if row is None else conn.execute(
                    'SELECT t, v FROM raw WHERE m=? ORDER BY t DESC LIMIT 1', (row[0],)).fetchone()
        except sqlite3.Error as e:
            self._read_failed(e)
            point = None
        if point is not None and (newest is None or point[0] > newest[0]):
            newest = (int(point[0]), float(point[1]))
        return newest

    def readable(self) -> bool:
        """Whether a query would be answered (an empty store is)."""
        try:
            conn = self._reader()
            if conn is None:
                return os.access(os.path.dirname(self.path) or '.', os.W_OK)
            with closing(conn):
                conn.execute('SELECT count(*) FROM metric').fetchone()
            return True
        except sqlite3.Error as e:
            return isinstance(e, sqlite3.OperationalError) and 'no such table' in str(e)
        except MetricStoreError:
            return False

    def info(self) -> Dict[str, Any]:
        """What the settings page says about the store."""
        size = 0
        for suffix in ('', '-wal'):
            try:
                size += os.path.getsize(self.path + suffix)
            except OSError:
                pass
        try:
            metrics: Optional[int] = len(self.names())
        except MetricStoreError:
            metrics = None
        with self._lock:
            counters = dict(self.counters)
            pending = len(self._queue)
            error, last_write = self.last_error, self.last_write
        return {
            'path': self.path,
            'exists': os.path.isfile(self.path),
            'size_bytes': size,
            'metrics': metrics,
            'pending': pending,
            'retention': dict(self.retention_days),
            'counters': counters,
            'last_write': last_write,
            'error': error,
        }

    def snapshot(self, destination: str) -> bool:
        """
        A copy that is a database, whatever is being written meanwhile
        (SQLite's own backup, as for the run database). False when there is
        no store to copy.
        """
        if not os.path.isfile(self.path):
            return False
        with closing(sqlite3.connect(self.path, timeout=30)) as original, \
                closing(sqlite3.connect(destination)) as copy:
            original.backup(copy)
        return True


def snapshot_file(source: str, destination: str) -> bool:
    """The same for a store that is not open in this process (a backup made
    from a terminal)."""
    return MetricStore(source).snapshot(destination)


# ── The store of the running experiment ──────────────────────────────────────

_store_lock = threading.Lock()
_store: Optional[MetricStore] = None


def get_store() -> MetricStore:
    """The store of the working directory (the experiment); made on first use.
    Its file appears with the first point written."""
    global _store
    with _store_lock:
        if _store is None or _store._closed or _store.path != os.path.abspath(FILE_NAME):
            if _store is not None and not _store._closed:
                _store.close()
            _store = MetricStore(FILE_NAME)
        return _store


def close_store() -> None:
    global _store
    with _store_lock:
        if _store is not None:
            _store.close()
            _store = None
