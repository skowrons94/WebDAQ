"""
What a simulated board shows in demo mode: a beam, two detectors, a spectrum.

The acquisition backend's own test source (caendaq's mock digitizer) keeps
everything behind the pages working without hardware — the data file, the
waveforms, the counters — but its events are one soft bump at a constant
rate, which teaches a newcomer nothing about what the pages are for. So for
a simulated board (services/demo.py) the *online* energy spectra and the
rates are drawn from the model here instead:

* a **beam** whose current drifts a little and trips now and then
  (`beam_current`), read by the simulated current module too, so the current
  plot, the accumulated charge and the count rates tell one story;
* **two detectors**: channel 0 with the resolution of a germanium detector,
  channel 1 with that of a scintillator. Each sees the lines of a proton
  beam on an aluminium backing with a little fluorine (rate proportional to
  the beam) on top of the room background (40K, the 238U and 232Th chains;
  constant), each with its continuum.

The event file of a simulated run still holds the backend's own test events,
not these: it is there so that saving, file sizes and conversion can be
tried, and the run is marked simulated wherever it is recorded.

Nothing here is used for a real board.
"""

import math
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# The beam current the rates below are quoted at, µA.
REFERENCE_CURRENT_UA = 10.0

# A beam that never changes shows nothing: this one trips for a few seconds
# every five minutes (counted from the start of the run, so a short first
# run is never spent waiting for the beam) and comes back over a few more.
TRIP_EVERY_S = 300.0
TRIP_AT_S = 240.0
TRIP_LASTS_S = 12.0
TRIP_RAMP_S = 8.0

_state_lock = threading.Lock()
_mean_current_ua = REFERENCE_CURRENT_UA
_epoch = time.time()


def set_mean_current(value_ua: float) -> None:
    """The simulated current module's "beam current" setting."""
    global _mean_current_ua
    with _state_lock:
        _mean_current_ua = max(0.0, float(value_ua))


def note_run_start(now: Optional[float] = None) -> None:
    """A run starts: the beam's clock starts with it."""
    global _epoch
    with _state_lock:
        _epoch = time.time() if now is None else float(now)


def beam_current(now: Optional[float] = None) -> float:
    """The simulated beam current at a time, in µA. A function of the time
    alone, so everything that asks agrees."""
    now = time.time() if now is None else float(now)
    with _state_lock:
        mean, epoch = _mean_current_ua, _epoch
    elapsed = max(0.0, now - epoch)
    drift = 1.0 + 0.04 * math.sin(2 * math.pi * elapsed / 47.0) \
                + 0.015 * math.sin(2 * math.pi * elapsed / 7.3)
    phase = elapsed % TRIP_EVERY_S
    if TRIP_AT_S <= phase < TRIP_AT_S + TRIP_LASTS_S:
        beam = 0.0
    elif TRIP_AT_S + TRIP_LASTS_S <= phase < TRIP_AT_S + TRIP_LASTS_S + TRIP_RAMP_S:
        beam = (phase - TRIP_AT_S - TRIP_LASTS_S) / TRIP_RAMP_S
    else:
        beam = 1.0
    return mean * drift * beam


# ── The spectra ──────────────────────────────────────────────────────────────

# (energy in keV, share of the peak counts)
BEAM_LINES = (
    (511.0, 0.16),     # annihilation
    (843.8, 0.20),     # 27Al(p,p'γ)
    (1014.4, 0.24),    # 27Al(p,p'γ)
    (1778.9, 0.22),    # 27Al(p,γ)28Si
    (6129.9, 0.10),    # 19F(p,αγ)16O
    (5618.9, 0.05),    #   its single escape
    (5107.9, 0.03),    #   its double escape
)
ROOM_LINES = (
    (238.6, 0.18),     # 212Pb
    (351.9, 0.16),     # 214Pb
    (609.3, 0.20),     # 214Bi
    (1460.8, 0.28),    # 40K
    (1764.5, 0.06),    # 214Bi
    (2614.5, 0.12),    # 208Tl
)
# Nothing below this: the trigger threshold.
THRESHOLD_KEV = 40.0
FULL_SCALE_KEV = 8000.0

# name, what it is, counts per second in the beam at the reference current,
# counts per second of room background, share of the counts in the peaks.
DETECTORS = (
    {'channel': 0, 'name': 'germanium', 'beam_rate': 600.0, 'room_rate': 25.0, 'peak_share': 0.30},
    {'channel': 1, 'name': 'scintillator', 'beam_rate': 900.0, 'room_rate': 60.0, 'peak_share': 0.40},
)


def _sigma_kev(detector: str, energy: float) -> float:
    if detector == 'germanium':
        # About 2 keV FWHM at 1.3 MeV.
        return math.sqrt(0.45 + 0.0005 * energy)
    # About 7 % FWHM at 662 keV, as the square root of the energy.
    return 0.07 * math.sqrt(662.0 * energy) / 2.355


def _distribution(detector: str, lines, continuum_kev: float, peak_share: float,
                  bins: int) -> np.ndarray:
    """Cumulative distribution over the bins of one detector's spectrum of
    one origin (beam or room): the lines, on an exponential continuum with a
    flat part under the highest line (its Compton events)."""
    energy = (np.arange(bins) + 0.5) * (FULL_SCALE_KEV / bins)
    top = max(e for e, _ in lines)
    continuum = np.exp(-energy / continuum_kev) + 0.02 * (energy < top)
    continuum[energy < THRESHOLD_KEV] = 0.0
    density = (1.0 - peak_share) * continuum / continuum.sum()
    total = sum(share for _, share in lines)
    for line, share in lines:
        sigma = _sigma_kev(detector, line)
        peak = np.exp(-0.5 * ((energy - line) / sigma) ** 2)
        if peak.sum() > 0:
            density += peak_share * (share / total) * peak / peak.sum()
    cumulative = np.cumsum(density)
    return cumulative / cumulative[-1]


class SimulatedBoard:
    """The spectra and rates of one simulated board, filled as time passes.

    Lazy: counts are drawn when somebody asks (a page, the statistics, the
    stop of the run), for the time since the last question, in steps short
    enough to follow the beam.
    """

    STEP_S = 0.5
    # A page left closed for a long time: catch up at most this much per step
    # count, so one request never draws for minutes.
    MAX_STEPS = 2400

    def __init__(self, bins: int, seed: Optional[int] = None):
        self.bins = int(bins)
        self._lock = threading.Lock()
        self._rng = np.random.default_rng(seed)
        self._beam = {d['channel']: _distribution(d['name'], BEAM_LINES, 900.0, d['peak_share'], self.bins)
                      for d in DETECTORS}
        self._room = {d['channel']: _distribution(d['name'], ROOM_LINES, 400.0, d['peak_share'], self.bins)
                      for d in DETECTORS}
        self._counts = {d['channel']: np.zeros(self.bins, dtype=np.uint32) for d in DETECTORS}
        self._events = {d['channel']: 0 for d in DETECTORS}
        self._last: Optional[float] = None
        self._running = False

    def start(self, now: Optional[float] = None) -> None:
        with self._lock:
            self._last = time.time() if now is None else float(now)
            self._running = True

    def stop(self, now: Optional[float] = None) -> None:
        self.advance(now)
        with self._lock:
            self._running = False

    def channels(self) -> List[int]:
        return [d['channel'] for d in DETECTORS]

    def advance(self, now: Optional[float] = None) -> None:
        """Draw the counts of the time since the last call."""
        now = time.time() if now is None else float(now)
        with self._lock:
            if not self._running or self._last is None or now <= self._last:
                return
            steps = min(self.MAX_STEPS, max(1, int(math.ceil((now - self._last) / self.STEP_S))))
            width = (now - self._last) / steps
            for i in range(steps):
                middle = self._last + (i + 0.5) * width
                beam = beam_current(middle) / REFERENCE_CURRENT_UA
                for d in DETECTORS:
                    ch = d['channel']
                    for expected, cumulative in ((d['beam_rate'] * beam * width, self._beam[ch]),
                                                 (d['room_rate'] * width, self._room[ch])):
                        n = int(self._rng.poisson(expected)) if expected > 0 else 0
                        if not n:
                            continue
                        where = np.searchsorted(cumulative, self._rng.random(n))
                        np.add.at(self._counts[ch], np.minimum(where, self.bins - 1), 1)
                        self._events[ch] += n
            self._last = now

    def spectrum(self, channel: int) -> Optional[np.ndarray]:
        """The spectrum of a channel so far; None for one without events,
        as the acquisition backend answers."""
        self.advance()
        with self._lock:
            counts = self._counts.get(int(channel))
            if counts is None or not self._events.get(int(channel)):
                return None
            return counts.copy()

    def events(self, channel: int) -> int:
        self.advance()
        with self._lock:
            return int(self._events.get(int(channel), 0))

    def rates(self, now: Optional[float] = None) -> Dict[int, Tuple[float, float]]:
        """channel -> (events per second, pile-up per second) right now."""
        beam = beam_current(now) / REFERENCE_CURRENT_UA
        out: Dict[int, Tuple[float, float]] = {}
        for d in DETECTORS:
            rate = d['beam_rate'] * beam + d['room_rate']
            # Two events within about 2 µs of each other.
            out[d['channel']] = (rate, rate * rate * 2e-6)
        return out


class DemoDaq:
    """The acquisition of a run with simulated boards, as the rest of the
    server sees it: the backend's own object, except that the energy spectra,
    the event counts and the rates of the simulated boards come from the
    model. Everything else (files, waveforms, registers, counters) is the
    backend's, unchanged.
    """

    def __init__(self, daq: Any, boards: Dict[int, Tuple[SimulatedBoard, str]]):
        # {backend board index: (model, 'energy' or 'qlong')}: a DPP-PSD board
        # has its spectrum in the long-gate charge.
        self._daq = daq
        self._boards = boards

    def __getattr__(self, name: str) -> Any:
        # Only reached for what is not defined here.
        return getattr(self._daq, name)

    def start(self) -> bool:
        started = self._daq.start()
        if started:
            note_run_start()
            for model, _ in self._boards.values():
                model.start()
        return started

    def stop(self) -> Any:
        for model, _ in self._boards.values():
            model.stop()
        return self._daq.stop()

    def _modelled(self, board: int, kind: str) -> Optional[SimulatedBoard]:
        entry = self._boards.get(int(board))
        return entry[0] if entry is not None and entry[1] == kind else None

    def energy(self, board: int, channel: int):
        model = self._modelled(board, 'energy')
        return model.spectrum(channel) if model is not None else self._daq.energy(board, channel)

    def qlong(self, board: int, channel: int):
        model = self._modelled(board, 'qlong')
        return model.spectrum(channel) if model is not None else self._daq.qlong(board, channel)

    def channel_events(self, board: int, channel: int) -> int:
        entry = self._boards.get(int(board))
        if entry is None:
            return self._daq.channel_events(board, channel)
        return entry[0].events(channel)

    def stats(self) -> List[Dict[str, Any]]:
        boards = self._daq.stats()
        for index, board in enumerate(boards):
            entry = self._boards.get(index)
            if entry is None:
                continue
            rates = entry[0].rates()
            for channel in board.get('channels', []):
                rate = rates.get(int(channel.get('channel', -1)))
                if rate is not None:
                    channel['event_rate'], channel['pileup_rate'] = rate
        return boards
