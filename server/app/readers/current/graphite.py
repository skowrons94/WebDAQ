"""
A beam-current "module" whose readings come from a monitored Graphite metric.

Not every setup has a picoammeter on the target. Some read the beam current from
the accelerator itself, which already publishes it to Graphite alongside the
other machine values. This controller makes that number look exactly like a
TetrAMM or an RBD 9103 to the rest of the server: the same readout, the same
per-run ``current.txt``, and — the point of it — the same accumulated charge, so
the analysis normalises to a real integrated charge rather than to nothing.

It is a CurrentModule that polls instead of reading an instrument, so nothing
downstream needs to know where the number came from.

Units: the metric is whatever the accelerator publishes, so ``scale`` converts
it into the µA everything else here works in (1 for a metric already in µA,
1e-3 for nA, 1e3 for mA).
"""

import logging
import time
from collections import deque
from typing import Any, Optional

import numpy as np

from .base import CurrentModule
from ...services import graphite_reader

logger = logging.getLogger(__name__)

# Polls remembered when measuring the metric's cadence and its publication lag.
# Long enough that one slow answer does not set the verdict, short enough that
# the measurement follows a metric whose rate is changed.
_CADENCE_SAMPLES = 20

# No metric is ever called stale sooner than this, however fast it is published.
# A monitored value that has just been written still has to survive a Graphite
# hiccup without the whole readout being declared dead.
_MIN_SAMPLE_AGE_S = 30.0


class GraphiteCurrentController(CurrentModule):
    """A current source backed by a Graphite metric rather than by hardware."""

    key = 'graphite'
    label = 'Monitored value'
    single_channel = True

    def __init__(self, metric: str = '', scale: float = 1.0,
                 poll_interval_s: float = 1.0):
        super().__init__()
        self.metric = str(metric or '')
        self.scale = self._sane_scale(scale)
        # Polling faster than the metric is published gains nothing but load;
        # 1 s matches how often the accelerator values are typically archived.
        self.sample_interval_s = max(0.2, float(poll_interval_s or 1.0))
        self._describe()

        # The integration follows the metric's OWN timestamps (add_sample is
        # given them), so a poll that returns three archived points contributes
        # the charge of those three points, not of one polling interval.
        # '_last_seen' is the newest timestamp examined, so a rejected sample is
        # not re-examined on every poll.
        self._last_seen = 0.0
        self._last_sample_wall = 0.0

        # How far behind the clock this metric runs, measured rather than
        # assumed. A published value does not become readable the instant it is
        # measured: the accelerator writes every few seconds, Carbon flushes on
        # its own schedule, and the render API will not serve the bucket it is
        # still filling. The newest readable point is therefore always some
        # seconds old, and anything that calls a reading "recent" has to know
        # how many — see max_sample_age().
        self._gaps = deque(maxlen=_CADENCE_SAMPLES)   # spacing between points
        self._lags = deque(maxlen=_CADENCE_SAMPLES)   # age of a point when read

        logger.info(
            f"Graphite current module configured on '{self.metric or '(unset)'}' "
            f"(x{self.scale} -> µA, every {self.acquisition_interval}s)")

    # ───────────────────────────────────────────────────────────── configuration

    @staticmethod
    def _sane_scale(scale: Any) -> float:
        try:
            value = float(scale)
        except (TypeError, ValueError):
            return 1.0
        # A zero scale would silently report no beam and integrate no charge,
        # which looks like a dead beam rather than a misconfiguration.
        return value if value != 0 and np.isfinite(value) else 1.0

    @staticmethod
    def _is_usable(value: float) -> bool:
        """Whether a reading is a beam current at all.

        A monitored value is not a dedicated picoammeter: it goes NaN when its
        source is down or the archive has a hole, and negative when the readout
        is unplugged or reading its own offset backwards. Neither is a
        measurement of beam, and integrating either corrupts the run's charge —
        a NaN poisons the total irrecoverably, a negative silently eats charge
        that really was delivered. Both are dropped, and the trapezoid simply
        bridges the gap they leave (up to _max_gap).
        """
        try:
            return bool(np.isfinite(value)) and value >= 0
        except (TypeError, ValueError):
            return False

    def _describe(self) -> None:
        """Reported by /current/status, in the shape the other modules use."""
        self.settings = {"metric": self.metric, "scale": self.scale,
                         "poll_interval_s": self.acquisition_interval}

    def configure(self, metric: Optional[str] = None, scale: Optional[float] = None,
                  poll_interval_s: Optional[float] = None) -> None:
        """Retarget the module. Charge already integrated is kept."""
        with self._lock:
            if metric is not None and str(metric) != self.metric:
                self.metric = str(metric)
                # A different metric is a different signal: integrating across
                # the change with the old timestamp would invent a gap-sized
                # slab of charge at the new value.
                self._last_time = None
                self._last_seen = 0.0
                self._history_times.clear()
                for values in self._history_values:
                    values.clear()
            if scale is not None:
                self.scale = self._sane_scale(scale)
            if poll_interval_s is not None:
                self.sample_interval_s = max(0.2, float(poll_interval_s or 1.0))
            self._describe()

    # ─────────────────────────────────────────────────────────────── acquisition

    def _integrate(self, now: float, value: float) -> None:
        """
        Charge between two of the metric's points (lock held): a trapezoid, so
        a ramping beam is integrated as a ramp. Graphite being unreachable for
        ten minutes must not add ten minutes' worth of charge the moment it
        comes back: past max_gap_s the gap counts as unmeasured. The first
        poll brings back a window of archived points; there is no measured
        interval before the first of them to integrate. A run takes the
        charge of the points that arrive while it goes.
        """
        if self._last_time is not None:
            dt = now - self._last_time
            if 0 < dt <= self.max_gap_s:
                delta = 0.5 * (self._last_value + value) * dt      # µA × s = µC
                self._total_accumulated += delta
                if self._accumulating:
                    self._accumulated_charge += delta
        self._last_time, self._last_value = now, value

    def set_accumulating(self, accumulating: bool) -> None:
        with self._lock:
            self._accumulating = bool(accumulating)

    def _poll_once(self) -> None:
        with self._lock:
            metric, scale = self.metric, self.scale
            interval = self.acquisition_interval
            last_seen = self._last_seen

        if not metric:
            return

        # Ask for a window rather than a point so a stalled poll, a slow archive
        # or a metric published in bursts does not drop samples on the floor.
        window = int(max(60.0, 10.0 * interval))
        series = graphite_reader.fetch_series(
            metric, f'-{window}s', 'now', scale=scale)
        if not series:
            return

        fresh = [point for point in series if point[0] > last_seen]
        if not fresh:
            # Still connected — Graphite answered, the metric just has not
            # advanced yet.
            with self._lock:
                self._last_sample_wall = self.last_sample_time = time.time()
            return

        accepted = None
        for timestamp, value in fresh:
            with self._lock:
                self._last_seen = max(self._last_seen, timestamp)
                if not self._is_usable(value):
                    logger.debug(f"Ignoring unusable reading from '{metric}': {value}")
                    continue
                if self._history_times:
                    gap = timestamp - self._history_times[-1]
                    if gap > 0:
                        self._gaps.append(gap)
            self.add_sample(value, timestamp)
            accepted = timestamp

        if accepted is not None:
            # A poll that brought back nothing but NaNs has not established
            # that the metric works, so it must not refresh the connected state.
            with self._lock:
                # When it last answered, not the metric's own (lagging) time:
                # what the monitors and the alert rules call recent.
                self._last_sample_wall = self.last_sample_time = time.time()
                # How old the newest point was by the time it could be read.
                # Measured between the same two clocks every time, so a Graphite
                # server whose clock differs from this one is accounted for too.
                self._lags.append(max(0.0, self._last_sample_wall - accepted))

    def acquire(self) -> None:
        while not self.stopping():
            try:
                self._poll_once()
            except Exception as e:
                logger.error(f"Graphite current poll failed: {e}")
            if self.wait(self.acquisition_interval):
                break

    # ───────────────────────────────────────────────────────────────── lifecycle

    def reset(self) -> None:
        self.disconnect()
        with self._lock:
            self._last_time = None
        self.initialize()

    def is_connected(self) -> bool:
        """Connected means the metric is actually arriving.

        A reachable Graphite that has not seen this metric for a minute is not
        a working current readout, and reporting it as one would let a run start
        against a dead number.
        """
        if not self.metric:
            return False
        with self._lock:
            last = self._last_sample_wall
            stale_after = max(60.0, 10.0 * self.acquisition_interval)
        return bool(last) and (time.time() - last) <= stale_after

    def max_sample_age(self) -> float:
        """How old the newest sample may be and still count as a reading.

        A picoammeter on the target answers in milliseconds, so anything a few
        seconds old means it has stopped. A monitored metric is different: it is
        published on its own cadence and served with a lag, so its newest
        readable point is permanently some tens of seconds behind the clock —
        at LUNA, a value written every 10 s reads back around 40 s old. Judging
        it against a picoammeter's idea of "recent" reported a healthy readout
        as dead, every time, and offered a reconnect for a monitor that was
        working perfectly.

        Both numbers are measured rather than configured, because neither is
        ours to choose: the cadence comes from whoever publishes the metric and
        the lag from the archive. Three cadences past the worst lag seen
        recently is late enough never to cry wolf, and early enough that a
        metric which really has stopped is still reported within about a minute.
        """
        with self._lock:
            gaps = sorted(gap for gap in self._gaps if gap > 0)
            lag = max(self._lags) if self._lags else 0.0
            interval = self.acquisition_interval
        cadence = gaps[len(gaps) // 2] if gaps else interval
        return max(_MIN_SAMPLE_AGE_S, lag + 3.0 * cadence)

    def port_exists(self) -> bool:
        return bool(self.metric)

    def history_metric(self, channel: int = 0) -> str:
        return self.metric

    # ─────────────────────────────────────────────── settings (accepted, inert)
    # There is no device to program. The routes push hardware settings through
    # these; remember nothing and report nothing rather than failing.

    def set_setting(self, setting: str, value: Any) -> None:
        pass

    def get_setting(self, setting: str) -> Any:
        return 0

    def __getattr__(self, name: str):
        """Accept the remaining hardware setters (set_ip, set_range, …) as no-ops.

        Only reached for attributes not defined above, so it cannot mask a real
        method; it keeps this module from breaking when a route configures the
        device it thinks it has.
        """
        if name.startswith("set_") or name.startswith("get_"):
            def _noop(*args, **kwargs):
                logger.debug(f"Graphite current module: ignoring {name}{args}")
                return 0
            return _noop
        raise AttributeError(name)
