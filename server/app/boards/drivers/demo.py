"""
The demo source: a driver like a laboratory's own would be. It derives from
EventDriver, generates list-mode events from the model of
services/demo_source.py, and everything a demo run shows and saves comes from
those events.
"""

import threading
from typing import Any, Dict, Optional

import numpy as np

from ...hardware.current.base import SettingField
from . import listmode
from .base import Capabilities
from .events import EventDriver


class DemoDriver(EventDriver):
    """
    The simulated board of demo mode: two detectors in a beam that drifts and
    trips (services/demo_source.py has the physics). Its events are generated
    here, one by one, and are what the spectra show, what the rates count and
    what a saved run holds — in the list-mode file every EventDriver writes.
    """

    key = 'demo'
    label = 'Simulated board'
    description = 'Simulated board (demo mode): two detectors in a simulated beam'
    version = '2'
    default_channels = 2
    # The axis the simulated boards always had (15 bits over 8 MeV): energy
    # calibrations saved in a demo experiment stay right.
    energy_bins = 32768
    capabilities = Capabilities(waveforms=True, simulated=True)

    board_schema = (
        SettingField('rate_scale', 'Count rate', 'number', 1.0, minimum=0.01, maximum=20,
                     help='1 is about 600 and 900 events/s.'),
    )
    channel_schema = (
        SettingField('threshold_kev', 'Threshold', 'number', 40.0, unit='keV', minimum=0, maximum=2000,
                     help='Events below this energy are not recorded.'),
    )

    # The longest stretch one read() generates for: a reader that was held up
    # catches up in pieces instead of drawing minutes of events at once.
    MAX_STEP_S = 2.0
    TRACE_SAMPLES = 400

    def __init__(self) -> None:
        super().__init__()
        self._models: Dict[str, Dict[str, Any]] = {}
        self._models_lock = threading.Lock()

    def probe(self, board: Dict[str, Any]) -> Dict[str, Any]:
        return {'model': 'Demo', 'channels': 2, 'serial': f'demo-{board.get("id")}'}

    def connect(self, board: Dict[str, Any]) -> None:
        from ...services import demo_source
        rng = np.random.default_rng()
        model = {'rng': rng, 'last_ns': None, 'beam': {}, 'room': {}}
        for detector in demo_source.DETECTORS:
            ch = detector['channel']
            model['beam'][ch] = demo_source._distribution(
                detector['name'], demo_source.BEAM_LINES, 900.0, detector['peak_share'], self.energy_bins)
            model['room'][ch] = demo_source._distribution(
                detector['name'], demo_source.ROOM_LINES, 400.0, detector['peak_share'], self.energy_bins)
        with self._models_lock:
            self._models[str(board['id'])] = model

    def disconnect(self, board: Dict[str, Any]) -> None:
        with self._models_lock:
            self._models.pop(str(board['id']), None)

    def start(self) -> None:
        from ...services import demo_source
        demo_source.note_run_start()        # the beam's clock starts with the run
        super().start()

    def read(self, board: Dict[str, Any]) -> Any:
        from ...services import demo_source
        if self.wait(0.2):
            return None
        model = self._models.get(str(board['id']))
        if model is None:
            raise ConnectionError('the simulated board is not open')
        now_ns = self.run_elapsed_ns()
        last_ns = model['last_ns'] if model['last_ns'] is not None else 0
        span_ns = min(now_ns - last_ns, int(self.MAX_STEP_S * 1e9))
        if span_ns <= 0:
            return None
        model['last_ns'] = last_ns + span_ns
        span_s = span_ns / 1e9
        settings = self.settings_of(board)
        scale = float(settings['board'].get('rate_scale', 1.0))
        beam = demo_source.beam_current() / demo_source.REFERENCE_CURRENT_UA
        rng = model['rng']
        kev_per_bin = demo_source.FULL_SCALE_KEV / self.energy_bins
        parts = []
        for detector in demo_source.DETECTORS:
            ch = detector['channel']
            if ch >= len(settings['channels']):
                continue
            threshold_bin = float(settings['channels'][ch].get('threshold_kev', 0.0)) / kev_per_bin
            total_rate = scale * (detector['beam_rate'] * beam + detector['room_rate'])
            for expected, cumulative in ((scale * detector['beam_rate'] * beam * span_s, model['beam'][ch]),
                                         (scale * detector['room_rate'] * span_s, model['room'][ch])):
                n = int(rng.poisson(expected)) if expected > 0 else 0
                if not n:
                    continue
                energies = np.minimum(np.searchsorted(cumulative, rng.random(n)), self.energy_bins - 1)
                energies = energies[energies >= threshold_bin]
                if not len(energies):
                    continue
                stamps = last_ns + (rng.random(len(energies)) * span_ns).astype(np.uint64)
                energies, flags = self._pileup_and_saturation(energies, total_rate, cumulative, rng)
                parts.append(listmode.events_array(stamps, ch, energies, flags))
        if not parts:
            return None
        events = np.concatenate(parts)
        events.sort(order='timestamp')
        for ch in np.unique(events['channel']):
            last = events[events['channel'] == ch][-1]
            self.add_waveform(board, int(ch), self._trace(int(last['energy']), rng),
                              'pileup' if last['flags'] & listmode.FLAG_PILEUP else
                              'saturated' if last['flags'] & listmode.FLAG_SATURATED else 'good')
        return events

    # Two pulses closer than this pile up: a slow amplifier with a long
    # pile-up window, so that a demo run has enough pile-up (some 6 to 9 %)
    # to see the difference when the Histograms page leaves it out.
    PILEUP_RESOLVING_S = 100e-6
    # Events beyond the ADC range anyway (cosmic muons, mostly).
    SATURATED_SHARE = 0.004

    def _pileup_and_saturation(self, energies: np.ndarray, rate: float, cumulative: np.ndarray,
                               rng: Any):
        """Flags for a batch of events, and the energies they end up with: a
        piled-up pulse rides on the tail of the one before, so its height is
        its own plus part of another's (a continuum above the lines); a
        saturated one is at the top of the range."""
        energies = energies.astype(np.int64)
        flags = np.zeros(len(energies), dtype=np.uint16)
        pile = rng.random(len(energies)) < min(0.3, rate * self.PILEUP_RESOLVING_S)
        if pile.any():
            other = np.searchsorted(cumulative, rng.random(int(pile.sum())))
            energies[pile] += (other * rng.random(int(pile.sum()))).astype(np.int64)
            flags[pile] |= listmode.FLAG_PILEUP
        satu = (energies >= self.energy_bins - 1) | (rng.random(len(energies)) < self.SATURATED_SHARE)
        energies[satu] = self.energy_bins - 1
        flags[satu] |= listmode.FLAG_SATURATED
        return energies, flags

    def _trace(self, energy: int, rng: Any) -> np.ndarray:
        """What a preamplifier pulse of this height looks like on a 14-bit ADC."""
        t = np.arange(self.TRACE_SAMPLES, dtype=float)
        height = 200.0 + 12000.0 * energy / self.energy_bins
        pulse = np.where(t < 100, 0.0, height * (1.0 - np.exp(-(t - 100) / 4.0)) * np.exp(-(t - 100) / 600.0))
        return np.clip(1000.0 + pulse + rng.normal(0.0, 4.0, len(t)), 0, 16383).astype(np.int32)

    def board_info(self, board_id: str) -> Optional[Dict[str, Any]]:
        info = super().board_info(board_id)
        if info is not None:
            from ...services import demo_source
            info['simulated'] = True
            info['energy_scale_kev_per_channel'] = demo_source.FULL_SCALE_KEV / self.energy_bins
        return info
