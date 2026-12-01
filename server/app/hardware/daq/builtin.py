"""
The built-in drivers: CAEN, the Struck SIS3316, and the demo source.

The demo source is a driver like a laboratory's own would be: it derives from
EventDriver, generates list-mode events from the model of services/
demo_source.py, and everything a demo run shows and saves comes from those
events.

CAEN and the SIS3316 predate the driver interface. Their acquisition code
(services/caen_acquisition.py, services/sis3316_acquisition.py) takes data at
running laboratories and was left where it is: the two classes here present it
through the interface — so that the registry lists them, the pages can ask
what they offer, and the conformance kit (hardware/daq/testing.py) runs
against them — while the core still calls that code directly for their
boards. doc/hardware-plugins.md says what remains to be moved.
"""

import math
import os
import threading
import time
from typing import Any, Dict, List, Optional

import numpy as np

from ..current.base import SettingField
from . import listmode
from .base import (Capabilities, DaqDriver, DataFormat, DriverError, EventDriver, RunContext)


# ── CAEN and SIS3316: the existing acquisition, seen through the interface ───

class _CoreDriver(DaqDriver):
    """A driver whose work is done by the acquisition code of the core."""

    def __init__(self) -> None:
        super().__init__()
        self._boards: List[Dict[str, Any]] = []
        self._run: Optional[RunContext] = None

    def _acq(self):
        from ...services import demo
        from ...services.caen_acquisition import get_caen_acquisition
        return get_caen_acquisition(demo.test_flag())

    def open(self, boards: List[Dict[str, Any]], run: RunContext) -> None:
        acq = self._acq()
        if acq.is_running():
            raise DriverError('A run is going.')
        self._boards, self._run = [dict(b) for b in boards], run
        if not acq.configure(self._boards, run.run, run.out_dir,
                             max_file_bytes=run.max_file_bytes, write=run.write):
            self._boards = []
            raise DriverError(f'{self.label}: the boards could not be configured (see the server log).')

    def start(self) -> None:
        if not self._boards:
            raise DriverError(f'{self.label}: start() before open()')
        if not self._acq().start():
            raise DriverError(f'{self.label}: the acquisition did not start (see the server log).')

    def stop(self) -> None:
        if self._boards:
            self._acq().stop()

    def close(self) -> None:
        self._boards = []

    def is_running(self) -> bool:
        return bool(self._boards) and self._acq().is_running()

    def _mine(self, board_id: Any, channel: int = 0) -> bool:
        return any(str(b['id']) == str(board_id) and 0 <= int(channel) < int(b.get('chan', 16))
                   for b in self._boards)

    def health(self) -> Dict[str, Dict[str, Any]]:
        return {bid: h for bid, h in self._acq().board_health().items() if self._mine(bid)}

    def stats(self) -> List[Dict[str, Any]]:
        out = []
        for entry in self._acq().stats():
            board_id = entry.get('webdaq_id', entry.get('board_id'))
            if self._mine(board_id):
                # For a CAEN board 'board_id' is the id in its register; the
                # interface speaks of the board as the list knows it.
                out.append(dict(entry, board_id=board_id))
        return out

    def counters(self) -> Dict[str, Dict[str, Any]]:
        return {bid: c for bid, c in self._acq().board_diagnostics().items() if self._mine(bid)}

    def spectrum(self, board_id: str, channel: int, kind: str = 'energy') -> Optional[np.ndarray]:
        acq = self._acq()
        daq, index = acq.get_daq(), acq.board_index(str(board_id))
        if daq is None or index is None or not self._mine(board_id, channel):
            return None
        getter = getattr(daq, kind, None)
        return getter(index, int(channel)) if getter is not None else None

    def waveform(self, board_id: str, channel: int, kind: str = 'any') -> Optional[np.ndarray]:
        acq = self._acq()
        daq, index = acq.get_daq(), acq.board_index(str(board_id))
        if daq is None or index is None or not self._mine(board_id, channel):
            return None
        if kind and kind != 'any' and hasattr(daq, 'waveform_of'):
            return daq.waveform_of(index, int(channel), kind)
        return daq.waveform(index, int(channel))

    def events(self, board_id: str, channel: int) -> int:
        acq = self._acq()
        daq, index = acq.get_daq(), acq.board_index(str(board_id))
        if daq is None or index is None or not self._mine(board_id, channel):
            return 0
        return int(daq.channel_events(index, int(channel)))

    def board_info(self, board_id: str) -> Optional[Dict[str, Any]]:
        return self._acq().board_info(str(board_id)) if self._mine(board_id) else None

    def waveforms_enabled(self, board: Dict[str, Any]) -> bool:
        from ...services.spy_manager import get_spy_manager
        return get_spy_manager().get_waveform_status_for_board(board)

    def set_waveforms(self, board: Dict[str, Any], enabled: bool) -> bool:
        from ...services.spy_manager import get_spy_manager
        return get_spy_manager().set_waveform_for_board(board, enabled)


class CaenDriver(_CoreDriver):
    key = 'caen'
    label = 'CAEN digitizer'
    description = 'CAEN digitizers with DPP-PHA or DPP-PSD firmware (USB, optical link, A4818)'
    default_channels = 16
    max_board_id = 31       # the board id is 5 bits in every data aggregate
    capabilities = Capabilities(
        psd=True, time_between_hits=True, waveforms=True, waveform_switch=True,
        online_settings=True, scan=True, synchronisation=True,
        variants=('DPP-PHA', 'DPP-PSD'))
    pages = ('caen-registers', 'tuner')
    connection_schema = (
        SettingField('link_type', 'Link type', 'choice', 'Optical', choices=('Optical', 'USB', 'A4818')),
        SettingField('link_num', 'Link number', 'text', '0',
                     help='The link number, or the PID of an A4818 adapter.'),
        SettingField('vme', 'VME address', 'text', '0', help='Hexadecimal; 0 for a desktop board.'),
        SettingField('dpp', 'DPP firmware', 'choice', 'DPP-PHA', choices=('DPP-PHA', 'DPP-PSD')),
    )
    data_formats = (
        DataFormat('CAEN raw data', '*.caendat',
                   description='A header describing the boards, then the board aggregates exactly '
                               'as the digitizers sent them (CAEN DPP-PHA / DPP-PSD list mode, '
                               'with waveforms when they were recorded).',
                   documentation='server/native/caendaq/README.md; CAEN UM5678 (DPP-PHA) and UM4380 (DPP-PSD)',
                   reader='RUReader (server/native/rureader), which converts to ROOT'),
    )

    def __init__(self) -> None:
        super().__init__()
        try:
            import caendaq
            self.version = str(getattr(caendaq, '__version__', 'unknown'))
        except Exception:
            self.version = 'not installed'

    def software_versions(self) -> Dict[str, Any]:
        return {'caendaq': self.version}

    def fail_meaning(self) -> str:
        return self._acq().board_fail_meaning()

    def probe(self, board: Dict[str, Any]) -> Dict[str, Any]:
        from ...services import demo
        from ...services.daq_manager import get_daq_manager
        manager = get_daq_manager(demo.test_flag())
        if manager.test_flag:
            return {'model': board.get('name', 'V1730'), 'channels': int(board.get('chan', 16))}
        if not manager.digitizer_container.is_connected(str(board.get('id'))):
            raise DriverError('The board does not answer.')
        return {'model': board.get('name'), 'channels': board.get('chan')}


class Sis3316Driver(_CoreDriver):
    key = 'sis3316'
    label = 'Struck SIS3316'
    description = 'Struck SIS3316 16-channel digitizer over Ethernet (UDP)'
    default_channels = 16
    capabilities = Capabilities(time_between_hits=True, waveforms=True, waveform_switch=True,
                                online_settings=True)
    pages = ('sis3316',)
    connection_schema = (
        SettingField('link_num', 'IP address', 'text', '192.168.1.100'),
    )
    data_formats = (
        DataFormat('SIS3316 events (HDF5)', '*.h5', media_type='application/x-hdf5',
                   description='One HDF5 file per run part with the events of every SIS3316 board '
                               '(time stamp, energy, flags and, when recorded, raw samples), and '
                               'the settings they were taken with.',
                   documentation='server/native/sis3316daq/README.md', reader='h5py, or any HDF5 reader'),
    )

    def __init__(self) -> None:
        super().__init__()
        try:
            import sis3316daq
            self.version = str(getattr(sis3316daq, '__version__', 'unknown'))
        except Exception:
            self.version = 'not installed'

    def _sis(self):
        from ...services.sis3316_acquisition import get_sis3316_acquisition
        from ...services import demo
        return get_sis3316_acquisition(demo.test_flag())

    def software_versions(self) -> Dict[str, Any]:
        return {'sis3316daq': self.version}

    def events(self, board_id: str, channel: int) -> int:
        # The SIS3316 backend keeps no count apart from its spectra.
        spectrum = self.spectrum(board_id, channel, 'energy')
        return int(spectrum.sum()) if spectrum is not None and len(spectrum) else 0

    def probe(self, board: Dict[str, Any]) -> Dict[str, Any]:
        info = self._sis().identify(board)
        return {'model': 'SIS3316', 'serial': info.get('serial'), 'channels': 16,
                'firmware': info.get('firmware')}


# ── the demo source ──────────────────────────────────────────────────────────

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
                     help='Multiplies the count rates of both detectors (1 is about 600 and 900 '
                          'events per second in the beam).'),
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


DRIVERS = (CaenDriver, Sis3316Driver, DemoDriver)
