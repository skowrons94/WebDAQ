"""
The spectra and traces of the run as the pages draw them ("the spy").

The drivers keep a run's spectra and latest traces in memory (caendaq in C++,
the SIS3316 and list-mode drivers in numpy); this builds a ROOT histogram
from the current snapshot on demand, addressed by (board, channel), with the
board's energy calibration on its axis. Also here: switching a board's
waveform recording, which each driver does its own way.
"""

import logging
import os
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..utils.hist import ROOT, USING_ROOT
from .drivers import registry
from .drivers.base import DriverError

logger = logging.getLogger(__name__)

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

# Bin counts of a caendaq spectrum, for one that has no array yet.
_BINS = {"energy": 32768, "qshort": 32768, "qlong": 65536}

WaveformsBusy = DriverError


def calibrate_x_axis(histo: Any, offset: float, slope: float) -> None:
    """Map a histogram's x axis through energy = offset + slope * value.

    A bin from x to x + w holds the integer values x .. x + w - 1, so its
    centre sits half a channel above their mean: the limits move by that half
    channel too, and each bin lands at the energy its values have in the run
    files (E = offset + slope * Energy, as the calibration was fitted).

    Works on the axis limits, so it holds for any binning: the 1-D spectra
    (0..nbins) and the PSD TH2 (0..QLONG_MAX in fewer bins) alike.

    An SIS3316 is the exception: its spectrum is energy_max // histogram_divider,
    so its calibration is in those divided channels while the run files hold
    the undivided energy_max. Each board group of its HDF5 files carries the
    channels' energy_divider: E = offset + slope * (energy_max // divider).
    """
    ax = histo.GetXaxis()
    ax.SetLimits(offset + slope * (ax.GetXmin() - 0.5), offset + slope * (ax.GetXmax() - 0.5))


def empty(reason: str):
    """A histogram with nothing in it, whose title says why: there is always
    something to draw, and the title is what the canvas shows. Small: this is
    polled every couple of seconds per channel."""
    hist = ROOT.TH1F("no_data", reason, 100, 0, 100)
    hist.SetEntries(0)
    hist.SetStats(0)
    return hist


def build(name: str, arr, nbins: Optional[int] = None, empty_reason: str = "No data"):
    """A TH1F from a numpy array, or an explained empty one."""
    if arr is None or len(arr) == 0:
        return empty(empty_reason)
    n = nbins if nbins is not None else len(arr)
    hist = ROOT.TH1F(name, name, n, 0, n)
    buf = np.zeros(n + 2, dtype=np.float64)   # underflow + n bins + overflow
    m = min(len(arr), n)
    buf[1:1 + m] = arr[:m]
    hist.SetContent(np.ascontiguousarray(buf))
    hist.SetEntries(float(arr.sum()))
    # No statistics box: it covers the part of the spectrum people look at,
    # and the numbers in it (mean/RMS over raw bin indices) mean nothing for
    # an uncalibrated ADC axis.
    hist.SetStats(0)
    return hist


def _build_psd(name: str, arr2d, axes: Tuple[float, float], bins: Tuple[int, int]):
    """A TH2F (x = long charge, y = PSD ratio) from a 2-D PSD array."""
    nx, ny = arr2d.shape if arr2d is not None and getattr(arr2d, "size", 0) else bins
    hist = ROOT.TH2F(name, name, int(nx), 0, float(axes[0]), int(ny), 0, float(axes[1]))
    if arr2d is not None and getattr(arr2d, "size", 0):
        # ROOT global bin order is ix-fastest: content[(ny+2) rows × (nx+2) cols].
        content = np.zeros((ny + 2, nx + 2), dtype=np.float64)
        content[1:ny + 1, 1:nx + 1] = arr2d.T
        hist.SetContent(np.ascontiguousarray(content).ravel())
        hist.SetEntries(float(arr2d.sum()))
    hist.SetStats(0)
    return hist


def _build_interval(name: str, arr, per_decade: int):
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


def _acquisition():
    from .acquisition import get_acquisition
    return get_acquisition()


def pulse_shape(board: Optional[Dict[str, Any]]) -> bool:
    """Whether a board runs a pulse-shape firmware: its spectra are the two
    charges and their PSD map, the long charge standing for the energy."""
    driver = registry.driver_for(board) if board is not None else None
    return driver is not None and driver.capabilities.psd and board.get('dpp') == 'DPP-PSD'


def histogram(board_index: Optional[int], channel: int, htype: str,
              wave_kind: str = "any", pileup: bool = True, saturated: bool = True):
    """A histogram of (board_index, channel) of the given type.

    htype: 'energy' | 'qshort' | 'qlong' | 'interval' (TH1F), 'psd' (TH2F),
           'wave1' | 'wave2' | 'probe1' | 'probe2' (the traces).
    wave_kind (wave1): 'any' (the latest), or the latest of a 'good' (no
    pile-up, not saturated), 'pileup' or 'saturated' event.
    pileup / saturated: False leaves the events with that flag out, for a
    board whose driver keeps them apart; True, True is every event.
    """
    acq = _acquisition()
    driver = acq.driver_at(board_index)
    # Ask "is there a run at all?" before "is this board in it?": with no run
    # configured, no board has an index, and reporting every board as absent
    # from a run that does not exist points the operator at the wrong thing.
    if not acq.get_boards():
        # The spectra are built during a run and kept afterwards, so there is
        # nothing to show until the first run starts.
        return empty("No data yet — start a run")
    if driver is None:
        return empty("This board is not part of the current run")
    classes = {} if pileup and saturated else {"pileup": bool(pileup), "saturated": bool(saturated)}
    name = f"{htype}_b{board_index}_ch{channel}"
    try:
        if htype == "psd":
            if not driver.capabilities.psd:
                return empty("This board has no PSD histogram")
            return _build_psd(name, acq.spectrum(board_index, channel, "psd", **classes),
                              driver.psd_axes(), driver.psd_bins())
        if htype == "interval":
            arr = acq.spectrum(board_index, channel, "interval")
            if arr is None or len(arr) == 0:
                return empty(f"No timed hits yet on channel {channel}")
            return _build_interval(name, np.asarray(arr), driver.interval_bins_per_decade())
        # Traces sampled at twice the period (dual trace in this run): the
        # name says so, for the page's time axis.
        if htype in ("wave1", "wave2", "probe1", "probe2") and acq.dual_trace(board_index):
            name += "_dual"
        if htype in ("wave2", "probe1", "probe2"):
            if wave_kind not in (None, "", "any"):
                return empty("Trace 2 and the probes are of the latest event only: pick Latest")
            arr = acq.trace(board_index, channel, "trace2" if htype == "wave2" else htype)
            if htype != "wave2":
                reason = f"No event with a waveform on channel {channel} yet"
            elif acq.dual_trace(board_index):
                reason = f"No trace 2 on channel {channel} yet"
            else:
                reason = "No trace 2: Dual trace was off when this run started"
            return build(name, arr, nbins=(len(arr) if arr is not None and len(arr) else 1), empty_reason=reason)
        if htype == "wave1":
            arr = acq.waveform(board_index, channel, wave_kind or "any")
            if wave_kind and wave_kind != "any":
                kind_text = {"good": "clean", "pileup": "pile-up", "saturated": "saturated"}.get(wave_kind, wave_kind)
                reason = f"No {kind_text} event with a waveform yet"
            else:
                # The usual cause by far: waveform recording is a per-board
                # switch, and it is off unless somebody turned it on. When it
                # is on, the channel has simply had no event yet.
                reason = ("No waveform. Switch waveforms on for this board while stopped: "
                          "they record from the next run.")
                board = acq.get_boards()[board_index]
                if waveforms_on(board):
                    reason = f"No event with a waveform on channel {channel} yet"
            return build(name, arr, nbins=(len(arr) if arr is not None and len(arr) else 1), empty_reason=reason)
        arr = acq.spectrum(board_index, channel, htype, **classes)
        # A caendaq spectrum is _BINS long; an SIS3316 spectrum has its own
        # configured length, so the array decides when it has one.
        nbins = len(arr) if arr is not None and len(arr) else _BINS.get(htype)
        reason = f"No counts yet on channel {channel}"
        if classes and arr is not None and len(arr) and not arr.sum():
            reason = f"No counts on channel {channel} with these events left out"
        elif htype in ("energy", "qlong") and (arr is None or not arr.sum()):
            # Events but an empty spectrum: every energy came out as 0.
            try:
                events = acq.events(board_index, channel)
            except Exception:
                events = 0
            if events:
                reason = (f"{events} events, all with energy 0 — check the trapezoid "
                          f"settings (rescaling, fine gain)")
        return build(name, arr, nbins=nbins, empty_reason=reason)
    except DriverError as e:
        return empty(str(e))
    except Exception as e:
        logger.warning(f"histogram({board_index},{channel},{htype}) failed: {e}")
        return empty("Could not read this histogram — see the server log")


# ── waveform recording ───────────────────────────────────────────────────────

def set_waveforms(board: Dict[str, Any], enabled: bool) -> bool:
    """Switch waveform recording for a board, from the next run. Raises
    DriverError (WaveformsBusy) when the board cannot switch now."""
    driver = registry.driver_for(board)
    if driver is None or not driver.capabilities.waveform_switch:
        # Nothing to switch: it records them always, or never.
        return driver is not None and driver.capabilities.waveforms == bool(enabled)
    try:
        return bool(driver.set_waveforms(board, bool(enabled)))
    except DriverError:
        raise
    except Exception as e:
        logger.error(f"Error setting waveform state for board {board.get('id')}: {e}")
        return False


def waveforms_on(board: Dict[str, Any]) -> bool:
    """Whether a board is set to record waveforms."""
    try:
        driver = registry.driver_for(board)
        return bool(driver is not None and driver.waveforms_enabled(board))
    except Exception as e:
        logger.error(f"Error checking waveform status for board {board.get('id')}: {e}")
        return False


class SpyManager:
    """The histograms of the run for the pages: type, calibration, rebinning."""

    def __init__(self, test_flag: bool = False):
        self.test_flag = test_flag
        self.rebin_factor = 1
        # Calibration cache: path -> (mtime, ndarray). Re-parsed only when the
        # .cal file changes (e.g. edited from the frontend), not on every poll.
        self._calib_cache: Dict[str, Any] = {}

    def set_rebin_factor(self, factor: int):
        if factor > 0:
            self.rebin_factor = factor
            logger.info(f"Rebin factor set to {self.rebin_factor}")
        else:
            logger.warning("Invalid rebin factor, must be greater than 0")

    def get_histogram(self, board_id: str, channel: int, boards: List[Dict[str, Any]],
                      histogram_type: Optional[str] = None, rebin: int = 16,
                      calibrate: bool = True, display_rebin: bool = True,
                      pileup: bool = True, saturated: bool = True) -> Any:
        """
        A board's histogram; the type from the board's firmware when not given.

        pileup, saturated: False leaves those events out of the spectrum,
        where the board's driver keeps them apart; elsewhere the spectrum of
        every event is returned.
        """
        try:
            acq = _acquisition()
            board_index = acq.board_index(board_id)
            board = next((b for b in boards if str(b.get('id')) == str(board_id)), None)
            if not (pileup and saturated) and (board is None or not acq.splits_event_classes(board)):
                pileup = saturated = True
            if histogram_type is None:
                histogram_type = "qlong" if pulse_shape(board) else "energy"
            histo = histogram(board_index, int(channel), histogram_type, pileup=pileup, saturated=saturated)
            # The time-between-hits histogram has its own (time) axis: neither
            # the energy calibration nor the energy rebinning applies to it.
            if histo and histogram_type != "interval":
                # The linear calibration (energy = offset + slope*x) maps the
                # axis's own range in raw units, before rebinning (Rebin keeps
                # the axis limits). raw: the axis in channels, for picking peaks.
                if board is not None and calibrate:
                    offset, slope = self._read_calibration(str(board['name']), str(board_id), int(channel))
                    if (offset, slope) != (0.0, 1.0):
                        calibrate_x_axis(histo, offset, slope)
                # Rebin only applies to 1D spectra (TH2 PSD is rebinned by the route).
                # Not for counting (ROI integrals): their edges would snap to
                # the display's wide bins.
                if display_rebin and self.rebin_factor > 1 and histo.GetDimension() == 1:
                    histo.Rebin(self.rebin_factor)
            return histo
        except Exception as e:
            logger.error(f"Error getting histogram for board {board_id}, channel {channel}: {e}")
            return None

    def _read_calibration(self, board_name: str, board_id: str, channel: int) -> Tuple[float, float]:
        """(offset, slope) of a channel from calib/<name>_<id>.cal, else (0, 1).
        Read again only when the file changed."""
        try:
            path = f"calib/{board_name}_{board_id}.cal"
            if not os.path.exists(path):
                self._calib_cache.pop(path, None)
                return (0.0, 1.0)
            mtime = os.path.getmtime(path)
            cached = self._calib_cache.get(path)
            if cached is None or cached[0] != mtime:
                data = np.loadtxt(path, dtype=float)
                if data.ndim == 1:
                    data = data.reshape(1, -1)
                self._calib_cache[path] = (mtime, data)
            else:
                data = cached[1]
            if 0 <= channel < len(data) and len(data[channel]) >= 2:
                return float(data[channel][0]), float(data[channel][1])
        except Exception as e:
            logger.debug(f"calibration read failed for {board_name}_{board_id} ch{channel}: {e}")
        return (0.0, 1.0)

    def get_waveform(self, board_id: str, channel: int, boards: List[Dict[str, Any]],
                     waveform_type: str = "wave1", kind: str = "any") -> Any:
        """A trace of the run: 'wave1', 'wave2', 'probe1' or 'probe2'."""
        try:
            return histogram(_acquisition().board_index(board_id), int(channel), waveform_type, kind)
        except Exception as e:
            logger.error(f"Error getting waveform {waveform_type} for board {board_id}, channel {channel}: {e}")
            return None

    def get_roi_histogram(self, board_id: str, channel: int, boards: List[Dict[str, Any]],
                          roi_min: int, roi_max: int, rebin: int = 16) -> Any:
        return self.get_histogram(board_id, channel, boards, rebin=rebin)

    def set_waveform_for_board(self, board: Dict[str, Any], enabled: bool) -> bool:
        return set_waveforms(board, enabled)

    def get_waveform_status_for_board(self, board: Dict[str, Any]) -> bool:
        return waveforms_on(board)

    def activate_waveforms(self, boards: List[Dict[str, Any]]) -> bool:
        """True when every board switched."""
        return all([set_waveforms(board, True) for board in boards])

    def deactivate_waveforms(self, boards: List[Dict[str, Any]]) -> bool:
        return all([set_waveforms(board, False) for board in boards])

    def get_waveform_status(self, boards: List[Dict[str, Any]]) -> bool:
        """Whether every board records waveforms."""
        return all(waveforms_on(board) for board in boards)

    def get_waveform_status_per_board(self, boards: List[Dict[str, Any]]) -> Dict[str, bool]:
        return {str(board['id']): waveforms_on(board) for board in boards}

    @staticmethod
    def convert_histogram_to_json(histogram_object) -> Optional[str]:
        """Works with PyROOT and without it (utils/hist.py)."""
        try:
            from ..utils.hist import to_json
            return to_json(histogram_object) if histogram_object is not None else None
        except Exception as e:
            logger.error(f"Error converting histogram to JSON: {e}")
            return None

    def get_spy_status(self) -> Dict[str, Any]:
        return {'running': _acquisition().is_running(), 'test_mode': TEST_FLAG,
                'root_available': USING_ROOT}


spy_manager = None


def get_spy_manager(test_flag: bool = False) -> SpyManager:
    global spy_manager
    if spy_manager is None:
        spy_manager = SpyManager(test_flag=test_flag)
    return spy_manager
