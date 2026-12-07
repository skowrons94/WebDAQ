"""
Spy interface — online monitoring histograms.

Backed directly by the in-process ``caendaq.DAQ`` instance owned by
:mod:`app.services.caen_acquisition`. caendaq accumulates per-channel spectra and
waveforms continuously in C++; this module just builds a ROOT ``TH1F`` from the
current snapshot **on demand**, addressed by ``(board, channel)`` — no sockets,
no background collection thread, and no fragile global channel numbering.
"""

import os
import logging
from typing import Dict, Optional, Any

logger = logging.getLogger(__name__)

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

try:
    import numpy as np
except ImportError:
    np = None
    logger.error("numpy is required for the spy interface")

# PyROOT where it is installed, and otherwise a stand-in that builds the same
# JSON: the plots no longer depend on ROOT being there (utils/hist.py).
from .hist import ROOT, USING_ROOT
from . import platform_hints
ROOT_AVAILABLE = True

# Default bin counts (match the caendaq HistogramStore array sizes).
_BINS = {"energy": 32768, "qshort": 32768, "qlong": 65536}


class ReadoutUnitSpy:
    """Builds ROOT histograms on demand from the shared caendaq.DAQ."""

    def __init__(self, host: str = 'localhost', port: int = 6060):
        self.logger = logging.getLogger(__name__ + '.ReadoutUnitSpy')
        self.host = host
        self.port = port
        self.running = False

    def _empty(self, reason: str):
        """
        A histogram with nothing in it, whose title says why.

        There is always something to draw — the page would otherwise keep the
        previous plot or go blank — but an empty plot labelled "Default
        Histogram" tells the operator nothing. The title carries the reason
        instead, because that is what is drawn on the canvas.

        Deliberately small: a placeholder does not need 32768 empty bins, and
        this is polled every couple of seconds per channel.
        """
        if not ROOT_AVAILABLE:
            return None
        hist = ROOT.TH1F("no_data", reason, 100, 0, 100)
        hist.SetEntries(0)
        hist.SetStats(0)
        return hist

    # start()/stop() only track state now — acquisition itself lives in
    # caen_acquisition; there is nothing to spawn here.
    def start(self, daq_state: Optional[Dict[str, Any]] = None) -> None:
        self.running = True
        self.logger.info("Spy enabled (on-demand, caendaq backend)")

    def stop(self) -> None:
        self.running = False
        self.logger.info("Spy disabled")

    def _build(self, name: str, arr, nbins: Optional[int] = None,
               empty_reason: str = "No data"):
        """Build a fresh TH1F from a numpy array, or an explained empty one."""
        if not ROOT_AVAILABLE or np is None:
            return None
        if arr is None or len(arr) == 0:
            return self._empty(empty_reason)
        n = nbins if nbins is not None else len(arr)
        hist = ROOT.TH1F(name, name, n, 0, n)
        buf = np.zeros(n + 2, dtype=np.float64)   # underflow + n bins + overflow
        m = min(len(arr), n)
        buf[1:1 + m] = arr[:m]
        hist.SetContent(np.ascontiguousarray(buf))
        hist.SetEntries(float(arr.sum()))
        # No statistics box: it covers the part of the spectrum people look at,
        # and the numbers in it (mean/RMS over raw bin indices) mean nothing for
        # an uncalibrated ADC axis. Set here so every consumer gets it.
        hist.SetStats(0)
        return hist

    def _build_psd(self, name: str, arr2d, caendaq_mod):
        """Build a TH2F (x = qlong, y = PSD ratio) from a caendaq 2D PSD array."""
        nx = int(caendaq_mod.PSD_XBINS)
        ny = int(caendaq_mod.PSD_YBINS)
        xmax = float(caendaq_mod.QLONG_MAX)
        hist = ROOT.TH2F(name, name, nx, 0, xmax, ny, 0, 1)
        if arr2d is not None and getattr(arr2d, "size", 0):
            # ROOT global bin order is ix-fastest: content[(ny+2) rows × (nx+2) cols].
            content = np.zeros((ny + 2, nx + 2), dtype=np.float64)
            content[1:ny + 1, 1:nx + 1] = arr2d.T
            hist.SetContent(np.ascontiguousarray(content).ravel())
            hist.SetEntries(float(arr2d.sum()))
        hist.SetStats(0)
        return hist

    def _build_interval(self, name: str, arr, per_decade: int):
        """Time between hits on a true log axis: bin i spans
        10**(i/per_decade) to 10**((i+1)/per_decade) ns."""
        n = len(arr)
        edges = np.power(10.0, np.arange(n + 1) / float(per_decade))
        hist = ROOT.TH1F(name, "Time between consecutive hits", n, edges)
        buf = np.zeros(n + 2, dtype=np.float64)
        buf[1:1 + n] = arr
        hist.SetContent(np.ascontiguousarray(buf))
        hist.SetEntries(float(arr.sum()))
        hist.GetXaxis().SetTitle("time between hits [ns]")
        hist.SetStats(0)
        return hist

    def histogram(self, board_index: Optional[int], channel: int, htype: str,
                  wave_kind: str = "any", pileup: bool = True, saturated: bool = True):
        """Return a histogram for (board_index, channel) of the given type.

        htype: 'energy' | 'qshort' | 'qlong' | 'wave1' | 'wave2' (TH1F),
               or 'psd' (TH2F).
        wave_kind (waveforms only): 'any' (the latest), or the latest of a
        'good' (no pile-up, not saturated), 'pileup' or 'saturated' event.
        pileup / saturated (energy, charge, psd): False leaves the events with
        that flag out. Only for a board whose backend can (the caller asks
        CaenAcquisition.splits_event_classes); True, True is every event.
        """
        if not ROOT_AVAILABLE:
            return None

        from ..services.caen_acquisition import get_caen_acquisition
        acq = get_caen_acquisition()
        daq = acq.get_daq()
        # Ask "is there a run at all?" before "is this board in it?": with no run
        # configured, no board has an index, and reporting every board as absent
        # from a run that does not exist points the operator at the wrong thing.
        if daq is None:
            # caendaq builds its spectra during a run and keeps them afterwards,
            # so there is genuinely nothing to show until the first run starts.
            return self._empty("No data yet — start a run")
        # Board indices are handed out by caendaq when a run is configured, so a
        # board with no index is one this run does not include.
        if board_index is None:
            return self._empty("This board is not part of the current run")

        # Passed only when something is left out, so a backend that cannot
        # split its spectra is never called with arguments it does not take.
        classes = {} if pileup and saturated else {"pileup": bool(pileup), "saturated": bool(saturated)}
        try:
            name = f"{htype}_b{board_index}_ch{channel}"
            if htype == "psd":
                return self._build_psd(name, daq.psd(board_index, channel, **classes), acq._caendaq)
            if htype == "interval":
                if not hasattr(daq, "interval"):
                    return self._empty("This caendaq build has no time-between-hits "
                                       "histogram — reinstall it (" + platform_hints.reinstall_hint() + ")")
                arr = daq.interval(board_index, channel)
                if arr is None or len(arr) == 0:
                    return self._empty(f"No timed hits yet on channel {channel}")
                per_decade = int(getattr(acq._caendaq, "INTERVAL_BINS_PER_DECADE", 100) or 100)
                return self._build_interval(name, np.asarray(arr), per_decade)
            # Traces sampled at twice the period (dual trace in this run): the
            # name says so, for the page's time axis.
            if htype in ("wave1", "wave2", "probe1", "probe2") and acq.dual_trace(board_index):
                name += "_dual"
            if htype in ("wave2", "probe1", "probe2") and wave_kind not in (None, "", "any"):
                return self._empty("Trace 2 and the probes are of the latest event only: pick Latest")
            if htype in ("wave2", "probe1", "probe2"):
                # Trace 2 (dual trace) and the digital probes of the latest
                # event with a trace (CaenDAQ 1.4.1).
                if htype == "wave2":
                    if not hasattr(daq, "waveform2"):
                        return self._empty("This caendaq build has no trace 2 — reinstall it ("
                                           + platform_hints.reinstall_hint() + ")")
                    arr = daq.waveform2(board_index, channel)
                    reason = (f"No trace 2 on channel {channel} yet" if acq.dual_trace(board_index)
                              else "No trace 2: Dual trace was off when this run started")
                else:
                    if not hasattr(daq, "digital_probe"):
                        return self._empty("This caendaq build has no digital probes — reinstall it ("
                                           + platform_hints.reinstall_hint() + ")")
                    arr = daq.digital_probe(board_index, channel, 1 if htype == "probe1" else 2)
                    reason = f"No event with a waveform on channel {channel} yet"
                return self._build(name, arr, nbins=(len(arr) if arr is not None and len(arr) else 1),
                                   empty_reason=reason)
            if htype == "wave1":
                if wave_kind and wave_kind != "any":
                    if not hasattr(daq, "waveform_of"):
                        return self._empty("This caendaq build cannot pick waveforms by kind "
                                           "— reinstall it (" + platform_hints.reinstall_hint() + ")")
                    try:
                        arr = daq.waveform_of(board_index, channel, wave_kind)
                    except NotImplementedError:
                        return self._empty("This caendaq build cannot pick waveforms by kind "
                                           "— reinstall it (" + platform_hints.reinstall_hint() + ")")
                    kind_text = {"good": "clean", "pileup": "pile-up",
                                 "saturated": "saturated"}.get(wave_kind, wave_kind)
                    reason = f"No {kind_text} event with a waveform yet"
                else:
                    arr = daq.waveform(board_index, channel)
                    # The usual cause by far: waveform recording is a per-board
                    # switch, and it is off unless somebody turned it on. When
                    # it is on, the channel has simply had no event yet.
                    # Not "on the Overview": the Tuner and Waveforms pages have the switch too.
                    reason = ("No waveform. Switch waveforms on for this board while stopped: "
                              "they record from the next run.")
                    try:
                        from ..services.caen_acquisition import _waveforms_enabled
                        board = next((b for b in acq.get_boards()
                                      if acq.board_index(str(b.get('id'))) == board_index), None)
                        if board is not None and _waveforms_enabled(board):
                            reason = f"No event with a waveform on channel {channel} yet"
                    except Exception:
                        pass
                return self._build(
                    name, arr,
                    nbins=(len(arr) if arr is not None and len(arr) else 1),
                    empty_reason=reason)
            getter = getattr(daq, htype, None)   # daq.energy / qshort / qlong
            arr = getter(board_index, channel, **classes) if getter else None
            # caendaq's arrays are _BINS long; an SIS3316 spectrum has its own
            # configured length, so the array decides when it has one.
            nbins = len(arr) if arr is not None and len(arr) else _BINS.get(htype)
            reason = f"No counts yet on channel {channel}"
            if classes and arr is not None and len(arr) and not arr.sum():
                reason = f"No counts on channel {channel} with these events left out"
            elif htype in ("energy", "qlong") and (arr is None or not arr.sum()):
                # Events but an empty spectrum: every energy came out as 0.
                try:
                    events = int(daq.channel_events(board_index, channel))
                except Exception:
                    events = 0
                if events:
                    reason = (f"{events} events, all with energy 0 — check the trapezoid "
                              f"settings (rescaling, fine gain)")
            return self._build(name, arr, nbins=nbins, empty_reason=reason)
        except Exception as e:
            self.logger.warning(f"histogram({board_index},{channel},{htype}) failed: {e}")
            return self._empty("Could not read this histogram — see the server log")

    def get_connection_status(self) -> Dict[str, Any]:
        from ..services.caen_acquisition import get_caen_acquisition
        acq = get_caen_acquisition()
        return {
            'running': self.running or acq.is_running(),
            'backend': 'caendaq',
            'caendaq_available': acq.is_available(),
            'test_mode': TEST_FLAG,
            'root_available': USING_ROOT,
        }


class BuilderUnitSpy:
    """Placeholder for BuilderUnit (coincidence) monitoring — not produced by the
    single-process caendaq DAQ yet. Returns empty histograms for compatibility."""

    def __init__(self, host: str = 'localhost', port: int = 7070):
        self.host = host
        self.port = port
        self.running = False

    def histogram(self, board_index, channel, htype):
        if not ROOT_AVAILABLE:
            return None
        hist = ROOT.TH1F("no_data", "Coincidence histograms are not produced yet", 100, 0, 100)
        hist.SetEntries(0)
        hist.SetStats(0)
        return hist


# Backward-compatible aliases
ru_spy = ReadoutUnitSpy
bu_spy = BuilderUnitSpy
