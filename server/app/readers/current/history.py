"""
The beam current's past, for the plots: the charge source's own buffer, then
Graphite, then the run's current.txt, reduced to a fixed number of bins.
"""
import os
import time
from datetime import datetime

import numpy as np

from . import service
from ...runs import files as run_files
from ...services import graphite_reader

# What the current plot may ask for in one request. `bins` is what the chart
# actually draws (a plot cannot show more points than it has pixels); the raw
# limit only bounds how much of the controller's buffer is reduced into them.
MAX_HISTORY_BINS = 5000
MAX_RAW_HISTORY_POINTS = 200000


def _first_logged_current(run_number: int, column: int):
    """The first reading of a run's current log (data/run<N>/current.txt), or None."""
    path = os.path.join(run_files.run_dir(run_number), run_files.CURRENT_FILE)
    try:
        with open(path, "r", encoding='utf-8') as f:
            for n, line in enumerate(f):
                if n > 50:
                    break
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                try:
                    # The charge channel's own column, or nothing: another
                    # channel's current would be a wrong reference.
                    return float(parts[1 + column]) if len(parts) > 1 + column else None
                except (ValueError, IndexError):
                    continue
    except OSError:
        return None
    return None

def run_start() -> dict:
    """
    The beam current at the start of the running run, for "± µA since start".

    It used to be the first reading the browser saw, so a reload or another
    device moved the reference. A run that saves data has it in its current
    log; otherwise the reading taken when the run started. None when
    neither is known (no run, or the server restarted during an unsaved run).
    """
    daq_mgr = service.daq_mgr
    if not daq_mgr.is_running():
        return {"current": None, "source": None}
    if daq_mgr.get_save_data():
        value = _first_logged_current(daq_mgr.get_run_number(), service._charge_channel_index())
        if value is not None:
            return {"current": value, "source": "log"}
    if service._run_start_current is not None:
        return {"current": service._run_start_current, "source": "start"}
    return {"current": None, "source": None}


def _history_metric(channel: int) -> str:
    """The Graphite metric the active module publishes its current under.

    Every module pushes to Carbon as it samples, so Graphite is a complete
    record of a run even when it is far longer than the in-memory buffer.
    """
    module = service.settings.get("module_type", "tetramm")
    if service.module_error or service.current_modules.is_plugin(module):
        # A plug-in says where it publishes, if it does ('' when it does not).
        name = getattr(service.controller, "history_metric", None)
        return str(name(channel) or "") if callable(name) else ""
    if module == "graphite":
        return str(service.settings.get("graphite_metric", "") or "")
    if module == "rbd9103":
        return "rbd9103.current"
    return f"tetram.ch{int(channel)}"


def _bin_samples(samples, start, end, bins):
    """
    Reduce timestamped samples to at most ``bins`` fixed-width bins.

    Returns ``([[time, mean, min, max], ...], bin_width_s)`` with empty bins
    dropped, so a window that outruns the data does not produce a line full of
    holes.

    Striding — keeping every Nth sample — is cheaper, but on a three-day run it
    reduces a 200 ms beam trip to a 4% chance of being drawn at all. Carrying
    the min and max alongside the mean means a trip stays visible however far
    the plot is zoomed out, at four numbers per bin instead of one.
    """
    if not samples:
        return [], None

    times = np.fromiter((s[0] for s in samples), dtype=float, count=len(samples))
    values = np.fromiter((s[1] for s in samples), dtype=float, count=len(samples))

    # One NaN would take its whole bin's mean, min and max with it, so a single
    # hole in the archive would draw as a gap several minutes wide.
    usable = np.isfinite(times) & np.isfinite(values)
    if not usable.all():
        times, values = times[usable], values[usable]
        if times.size == 0:
            return [], None

    span = float(end) - float(start)
    if span <= 0 or bins <= 0:
        return [[float(t), float(v), float(v), float(v)]
                for t, v in zip(times, values)], None

    width = span / bins
    index = np.clip(((times - float(start)) / width).astype(np.int64), 0, bins - 1)

    counts = np.bincount(index, minlength=bins)
    value_sums = np.bincount(index, weights=values, minlength=bins)
    time_sums = np.bincount(index, weights=times, minlength=bins)
    minima = np.full(bins, np.inf)
    maxima = np.full(bins, -np.inf)
    np.minimum.at(minima, index, values)
    np.maximum.at(maxima, index, values)

    filled = counts > 0
    if not filled.any():
        return [], width

    counts = counts[filled]
    rows = np.column_stack((
        time_sums[filled] / counts,     # the bin's own mean time, not its centre
        value_sums[filled] / counts,
        minima[filled],
        maxima[filled],
    ))
    return rows.tolist(), width


def history(args) -> tuple:
    """
    Timestamped beam-current history for the rolling and run-start plots:
    (body, status) for the request's arguments.

    Pass ``bins`` to have the window reduced here rather than in the browser.
    That is what makes a three-day run viable: the response is a fixed number of
    points whatever the run's length, so the payload, the parse and the chart
    render all stop growing with it. Rows become ``[time, mean, min, max]``.

    Without ``bins`` the old ``[time, value]`` rows are returned unchanged, so
    existing clients (the mobile app) keep working.
    """
    try:
        max_points = max(100, min(20000, int(args.get('max_points', 20000))))
        bins_arg = args.get('bins')
        bins = (max(10, min(MAX_HISTORY_BINS, int(bins_arg)))
                if bins_arg is not None else None)
        since_arg = args.get('since')
        seconds = None
        if since_arg is not None:
            since = float(since_arg)
        else:
            seconds = max(5.0, min(3600.0, float(args.get('seconds', 30))))
            since = time.time() - seconds
    except (TypeError, ValueError):
        return {"message": "Invalid history range"}, 400

    now = time.time()
    controller, settings, daq_mgr = service.controller, service.settings, service.daq_mgr

    if controller is None:
        return {
            "samples": [],
            "sampled_at": now,
            "sample_interval_s": None,
            "channel": 0,
            "binned": bool(bins),
            "bin_width_s": None,
            "source": "none",
        }, 200

    try:
        channel = int(controller.get_charge_channel())
    except (AttributeError, TypeError, ValueError):
        channel = 0

    # With binning the reduction happens below, so take the buffer whole rather
    # than letting get_history() stride it first and throw away the extremes.
    try:
        samples = controller.get_history(
            since=since,
            max_points=MAX_RAW_HISTORY_POINTS if bins else max_points)
    except Exception as e:
        print(f"Warning: could not read timestamped current history: {e}")
        return {"message": "Could not read current history"}, 500

    source = "controller-buffer"
    interval = getattr(controller, 'acquisition_interval', None)

    if not samples and seconds is not None:
        # A relative window — "the last 30 seconds" — is measured against this
        # clock, but a source that publishes through an archive is permanently
        # behind it: a metric written every 10 s reads back around 40 s old, so
        # the whole window falls into that gap and the plot is empty while the
        # readout is perfectly healthy. (Asking for a longer window appeared to
        # fix it, which is how this was found.)
        #
        # Keep the width that was asked for and anchor it on the newest sample
        # instead. Only within the source's own freshness horizon: past that the
        # readout really has stopped, and a 30-second window drawn from an hour
        # ago would be a plot of history labelled as now.
        from ...services.alerting import max_sample_age

        try:
            widened = controller.get_history(
                since=now - seconds - max_sample_age(controller),
                max_points=MAX_RAW_HISTORY_POINTS if bins else max_points)
        except Exception as e:
            print(f"Warning: could not widen the current history window: {e}")
            widened = []
        if widened:
            newest = widened[-1][0]
            samples = [point for point in widened if point[0] >= newest - seconds]

    # The controller's buffer is large but finite — around 14 hours at the
    # TetrAMM's sampling rate. A dashboard opened deep into a long run needs the
    # missing prefix from somewhere else.
    tolerance = max(5.0, 3.0 * (interval or 1.0))
    buffer_misses_start = (
        since_arg is not None
        and daq_mgr.is_running()
        and (not samples or samples[0][0] - since > tolerance)
    )

    if buffer_misses_start:
        # Graphite first: it holds the whole run, it consolidates server-side,
        # and asking it for three days costs the same as asking for three
        # minutes. Reading current.txt instead means parsing every line of a
        # half-million-line file on a dashboard poll.
        metric = _history_metric(channel)
        scale = (float(settings.get("graphite_metric_scale", 1.0) or 1.0)
                 if settings.get("module_type") == "graphite" else 1.0)
        from_graphite = graphite_reader.fetch_series(
            metric,
            from_time=f'-{max(1, int(now - since))}s',
            until_time='now',
            max_points=bins or max_points,
            scale=scale)
        if from_graphite:
            samples = [point for point in from_graphite if point[0] >= since]
            source = "graphite"

    if buffer_misses_start and source != "graphite":
        # No Graphite (unreachable, or the metric is not archived): fall back to
        # the run's own log. Correct, just expensive.
        recorded = run_files.read_current(
            daq_mgr.get_run_number(), max_points=MAX_RAW_HISTORY_POINTS if bins else max_points)
        if recorded.get("available") and recorded.get("start_time"):
            try:
                recorded_start = datetime.fromisoformat(
                    recorded["start_time"]).timestamp()
                from_file = []
                for row in recorded.get("samples", []):
                    if len(row) < 2:
                        continue
                    timestamp = recorded_start + float(row[0])
                    if timestamp < since:
                        continue
                    value_index = min(channel + 1, len(row) - 1)
                    from_file.append([timestamp, float(row[value_index])])
                if from_file:
                    samples = from_file
                    source = "run-log"
            except (TypeError, ValueError):
                pass

    bin_width = None
    if bins and samples:
        # Bin across the data's own extent, not the requested window. A window
        # that reaches back further than the data — a run whose log starts late,
        # a buffer that has only just filled — would otherwise put every sample
        # in the first bin and draw a single point.
        samples, bin_width = _bin_samples(samples, samples[0][0], samples[-1][0], bins)

    return {
        "samples": samples,
        "sampled_at": now,
        "sample_interval_s": interval,
        "channel": channel,
        "binned": bool(bins),
        "bin_width_s": bin_width,
        "source": source,
    }, 200
