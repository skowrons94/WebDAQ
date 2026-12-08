"""
Where a measurement rule gets its number.

alarm_rules.py says what can be watched; this file reads it, from the live
services of this server. Each reader answers a ``Reading`` (a value and the
time it belongs to), ``Reading(None, None)`` when it asked and there was
nothing, or None when it could not ask at all — which the rules treat as "do
not know", never as good news or bad.

Everything is imported at the moment of reading, so that the rule engine can
be imported — and tested — without a DAQ, a store or a database. Nothing here
raises.
"""

import logging
import math
import os
import shutil
from typing import Any, Dict, List, Optional

from .alarm_rules import Reading, STALE_AFTER_S

logger = logging.getLogger(__name__)


class NoHistory(Exception):
    """This source keeps no past to try a rule on. The message says why."""


# ── Live readers, each replaceable through AlertSources ──────────────────────

def live_metric_reading(metric: str) -> Optional[Reading]:
    """The newest point of a metric within the last five minutes."""
    if not metric:
        return None
    try:
        from . import metrics
        points = metrics.get_backend().get_data(metric, '-5min', 'now')
    except Exception as e:
        logger.debug(f'alarms: metric {metric} could not be read: {e}')
        return None
    for moment, value in reversed(points or []):
        if value is not None:
            try:
                return Reading(float(value), moment.timestamp())
            except (AttributeError, TypeError, ValueError, OverflowError):
                continue
    return Reading(None, None)


def slow_control_reading(metric: str, device: str = '', reading: str = '',
                         params: Optional[Dict[str, Any]] = None) -> Optional[Reading]:
    """A gauge or pump reading, live from the slow-control threads; None
    while its device does not answer (which is "do not know"). By the
    device and reading ids when the rule has them (they survive a rename).

    A gauge below or above its range reports the end of the range, not the
    pressure: that number is only used where it settles the rule's question
    (below a range that ends under the limit is "not above"), and otherwise
    the answer is "do not know"."""
    try:
        from .slow_control import get_manager
        manager = get_manager()
        found = manager.live_value_by_id(device, reading) if device and reading else \
            manager.live_value(metric)
        status = _slow_status(manager, metric, device, reading) if found is not None else None
    except Exception as e:
        logger.debug(f'alarms: slow control {metric}: {e}')
        return None
    if found is None:
        return None
    value, at = found
    if value is None:
        return Reading(None, None)
    if status in ('underrange', 'overrange'):
        settled = out_of_range_value(status, float(value), params or {})
        return Reading(settled, at) if settled is not None else Reading(None, None)
    return Reading(value, at)


def _slow_status(manager, metric: str, device: str, reading: str) -> Optional[str]:
    """The status the device gave with the reading (ok, underrange, ...)."""
    if not (device and reading):
        found = manager.reading_for(metric) or {}
        device, reading = found.get('device'), found.get('reading')
    if not (device and reading):
        return None
    with manager.lock:
        runtime = manager.runtime.get(device)
        values = getattr(runtime, 'values', {}) if runtime is not None else {}
        return (values.get(reading) or {}).get('status')


def out_of_range_value(status: str, limit: float, params: Dict[str, Any]) -> Optional[float]:
    """A value standing for a reading known only to lie below (underrange)
    or above (overrange) `limit`, when that settles the rule's condition;
    None when it does not ("do not know")."""
    condition = params.get('condition')
    # The gauge did answer: for "sends no data" that is data.
    if condition == 'no_data':
        return limit
    below = status == 'underrange'
    just_under, just_over = math.nextafter(limit, -math.inf), math.nextafter(limit, math.inf)
    try:
        if condition == 'above':
            threshold = float(params.get('threshold'))
            if below:
                return limit if limit <= threshold else None      # surely not above
            return just_over if limit >= threshold else None       # surely above
        if condition == 'below':
            threshold = float(params.get('threshold'))
            if below:
                return just_under if limit <= threshold else None  # surely below
            return limit if limit >= threshold else None           # surely not below
        if condition == 'outside':
            low, high = float(params.get('low')), float(params.get('high'))
            if below:
                return just_under if limit <= low else None        # surely outside, under it
            return just_over if limit >= high else None            # surely outside, over it
    except (TypeError, ValueError):
        return None
    return None


def current_monitor_reading(monitor_id: str, channel: Optional[int] = None) -> Optional[Reading]:
    """A labelled current monitor's reading (not the charge source); None
    while it does not answer (which is "do not know")."""
    try:
        from ..routes import current as current_routes
        found = current_routes.monitors.latest(monitor_id, channel)
    except Exception as e:
        logger.debug(f'alarms: current monitor {monitor_id}: {e}')
        return None
    return Reading(found[0], found[1]) if found is not None else None


def live_rates() -> List[Dict[str, Any]]:
    """The boards' rates as the acquisition reports them; [] outside a run."""
    try:
        from .. import boards as board_domain
        return board_domain.get_acquisition().stats() or []
    except Exception as e:
        logger.debug(f'alarms: no rates: {e}')
        return []


def live_run_started_at() -> Optional[float]:
    try:
        from datetime import datetime
        from .. import boards as board_domain
        daq = board_domain.get_manager()
        started = daq.get_start_time()
        if not daq.is_running() or not started:
            return None
        return datetime.fromisoformat(str(started)).timestamp()
    except Exception:
        return None


_run_type_cache: Dict[str, Any] = {'run': None, 'type': None}


def live_run_type() -> Optional[str]:
    """The type of the run that is going (asked of the database once per run)."""
    try:
        from .. import boards as board_domain
        daq = board_domain.get_manager()
        if not daq.is_running():
            return None
        run = daq.get_run_number()
        if _run_type_cache['run'] == run and _run_type_cache['type'] is not None:
            return _run_type_cache['type']
        app = daq.flask_app
        if app is None:
            return None
        with app.app_context():
            from ..models.run_metadata import RunMetadata
            record = RunMetadata.query.filter_by(run_number=run).first()
            kind = record.run_type if record is not None else None
        _run_type_cache.update({'run': run, 'type': kind})
        return kind
    except Exception as e:
        logger.debug(f'alarms: the run type could not be read: {e}')
        return None


def live_board_connectivity() -> Optional[Dict[str, Dict[str, Any]]]:
    try:
        from .. import boards as board_domain
        return board_domain.get_manager().check_board_connectivity()
    except Exception as e:
        logger.debug(f'alarms: board connectivity unknown: {e}')
        return None


def live_last_backup_at() -> Optional[float]:
    """When the newest backup was made; with none yet, when the experiment's
    settings were first written — "never backed up" is then as old as the
    experiment, which is what the rule should hear."""
    try:
        from datetime import datetime
        from . import backup
        archives = backup.list_backups('.')
        if archives:
            return datetime.fromisoformat(archives[0]['created']).timestamp()
        oldest = None
        for name in os.listdir('conf'):
            try:
                changed = os.path.getmtime(os.path.join('conf', name))
            except OSError:
                continue
            oldest = changed if oldest is None else min(oldest, changed)
        return oldest
    except Exception as e:
        logger.debug(f'alarms: the backups could not be listed: {e}')
        return None


def disk_free(path: str, measure: str) -> Optional[float]:
    try:
        usage = shutil.disk_usage(path or ('data' if os.path.isdir('data') else '.'))
    except (OSError, ValueError) as e:
        logger.debug(f'alarms: free space of {path!r} unknown: {e}')
        return None
    if measure == 'gigabytes':
        return round(usage.free / 1e9, 2)
    return round(100.0 * usage.free / usage.total, 2) if usage.total else None


# ── From the pieces to one reading ───────────────────────────────────────────

def _matches(board: Dict[str, Any], wanted: str) -> bool:
    return wanted in (str(board.get('webdaq_id', '')), str(board.get('board_id', '')))


def rate_of(boards: List[Dict[str, Any]], params: Dict[str, Any]) -> Optional[float]:
    """The rate a rule asks for, out of what the acquisition reports."""
    wanted, kind = params.get('board') or '', params.get('rate') or 'event_rate'
    chosen = [b for b in boards if not wanted or _matches(b, wanted)]
    if not chosen:
        return None
    total, found = 0.0, False
    for board in chosen:
        for channel in board.get('channels') or []:
            if params.get('source') == 'channel_rate' and channel.get('channel') != params.get('channel'):
                continue
            try:
                total += float(channel.get(kind) or 0.0)
                found = True
            except (TypeError, ValueError):
                continue
    return total if found else None


class EventClock:
    """Seconds since any board last read data: the watcher's own stopwatch,
    restarted whenever the boards' block counters move."""

    def __init__(self):
        self.total: Optional[float] = None
        self.moved_at: Optional[float] = None

    def read(self, diagnostics: Dict[str, Dict[str, Any]], running: bool, now: float) -> Optional[Reading]:
        if not running:
            self.total = self.moved_at = None
            return Reading(0.0, now)
        counters = [d.get('buffers_read') for d in (diagnostics or {}).values()
                    if d.get('buffers_read') is not None]
        if not counters:
            return None
        total = float(sum(counters))
        if self.total is None or total != self.total or self.moved_at is None:
            self.total, self.moved_at = total, now
        return Reading(round(now - self.moved_at, 1), now)


def read(params: Dict[str, Any], now: float, sources: Any) -> Optional[Reading]:
    """What the rule with these settings watches, now."""
    kind = params.get('source')
    if kind == 'metric':
        metric = params.get('metric') or ''
        # A slow-control reading named by its stored path: read it from slow
        # control, which knows when a gauge is out of its range (the stored
        # number is then only the range's end).
        if metric.startswith('slowcontrol.'):
            live = slow_control_reading(metric, '', '', params)
            if live is not None:
                return live
        return sources.metric_reading(metric)
    if kind == 'slow_control':
        return slow_control_reading(params.get('metric') or '', params.get('device') or '',
                                    params.get('reading') or '', params)
    if kind == 'current_monitor':
        return current_monitor_reading(params.get('monitor') or '', params.get('channel'))
    if kind == 'beam_current':
        value = sources.beam_current()
        return Reading(value, now) if value is not None else Reading(None, None)
    if kind == 'run_state':
        return Reading(1.0 if sources.is_running() else 0.0, now)
    if kind == 'run_duration':
        started = sources.run_started_at() if sources.is_running() else None
        return Reading(max(0.0, (now - started) / 60.0) if started else 0.0, now)
    if kind in ('board_rate', 'channel_rate'):
        value = rate_of(sources.rates() or [], params)
        return Reading(value, now) if value is not None else Reading(None, None)
    if kind == 'disk_free':
        value = sources.disk_free(params.get('path') or '', params.get('measure') or 'percent')
        return Reading(value, now) if value is not None else None
    if kind == 'since_last_event':
        return sources.event_clock.read(sources.board_diagnostics() or {}, bool(sources.is_running()), now)
    if kind == 'since_last_backup':
        last = sources.last_backup_at()
        return Reading(round(max(0.0, now - last) / 3600.0, 2), now) if last is not None else None
    if kind == 'board_link':
        connectivity = sources.board_connectivity()
        if connectivity is None:
            return None
        wanted = params.get('board') or ''
        if wanted and wanted not in connectivity:
            return None
        chosen = [state for board, state in connectivity.items() if not wanted or board == wanted]
        return Reading(float(sum(1 for state in chosen if not state.get('connected'))), now)
    return None


# ── The past, for the preview ────────────────────────────────────────────────

def history(params: Dict[str, Any], start: float, end: float) -> Optional[List[List[float]]]:
    """
    ``[[epoch seconds, value], ...]`` of what the rule watches, or None for
    the sources that are read off the list of runs. Raises NoHistory where
    there is no past to read.
    """
    kind = params.get('source')
    if kind in ('run_state', 'run_duration'):
        return None
    if kind in ('metric', 'slow_control'):
        metric = params['metric']
        if kind == 'slow_control' and params.get('device') and params.get('reading'):
            # Stored under its name as it is now (a rename starts a new series).
            try:
                from .slow_control import get_manager
                found = get_manager().reading_by_id(params['device'], params['reading'])
                metric = found['metric'] if found else metric
            except Exception:
                pass
        try:
            from . import metrics
            backend = metrics.get_backend()
            points = backend.get_data(metric, int(start), int(end), max_data_points=6000)
        except Exception as e:
            raise NoHistory(f'The stored values could not be read ({str(e)[:200]}).')
        return [[moment.timestamp(), float(value)] for moment, value in points or [] if value is not None]
    if kind == 'beam_current':
        try:
            from ..routes import current as current_routes
            controller = current_routes.controller
            samples = controller.get_history(since=start, max_points=6000) if controller is not None else []
        except Exception as e:
            raise NoHistory(f'The history of the beam current could not be read ({str(e)[:200]}).')
        return [[float(t), float(v)] for t, v in samples or [] if v is not None and t <= end]
    raise NoHistory('No history is kept for this, so the rule cannot be tried on the past. '
                    'It will be watched from the moment you save it.')


def runs_between(start: float, end: float) -> List[Dict[str, Any]]:
    """The runs that overlap a period, for rules that depend on the run.
    Needs an application context (it is called from a request)."""
    from datetime import datetime
    from ..models.run_metadata import RunMetadata
    try:
        records = RunMetadata.query.filter(RunMetadata.start_time <= datetime.fromtimestamp(end)).filter(
            (RunMetadata.end_time.is_(None)) | (RunMetadata.end_time >= datetime.fromtimestamp(start))
        ).order_by(RunMetadata.start_time).all()
    except Exception as e:
        logger.debug(f'alarms: the runs could not be listed: {e}')
        return []
    newest = records[-1].run_number if records else None
    runs = []
    for record in records:
        if record.start_time is None:
            continue
        finished = record.end_time.timestamp() if record.end_time else None
        if finished is None and record.run_number != newest:
            # A run with no end that is not the last one was never closed in
            # the record; it cannot have been going all this time.
            continue
        runs.append({'start': record.start_time.timestamp(), 'end': finished,
                     'run_number': record.run_number, 'run_type': record.run_type})
    return runs


__all__ = ['NoHistory', 'EventClock', 'Reading', 'STALE_AFTER_S', 'read', 'history', 'runs_between',
           'rate_of', 'disk_free']
