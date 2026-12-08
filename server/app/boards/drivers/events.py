"""
EventDriver: what almost every new driver derives from (base.py says what a
driver is). It turns a source of list-mode events into the whole interface:
its author writes probe(), connect(), read() and disconnect(), and inherits
the reader threads, the spectra, the rates, the list-mode file (listmode.py),
the failure flag that drives the alerts and the auto-restart, and the
reconnection after a fault.
"""

import logging
import os
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from . import listmode
from .base import DaqDriver, DataFormat, DriverError, MAX_CHANNELS, RunContext

logger = logging.getLogger(__name__)

# A device that failed during a run is tried again this often.
RECONNECT_EVERY_S = 5.0


class _BoardRun:
    """One board of a run in progress: its thread, its numbers."""

    def __init__(self, board: Dict[str, Any], channels: int, bins: int):
        self.board = board
        self.id = str(board['id'])
        self.channels = channels
        self.lock = threading.Lock()
        self.bins = bins
        # The energy spectra by event class (flags & 3: clean, pile-up,
        # saturated, both), each made on the first event of its class, so a
        # page can leave pile-up or saturated events out of the whole run.
        self.spectra: Dict[int, np.ndarray] = {}
        self.events = np.zeros(channels, dtype=np.int64)
        self.pileup = np.zeros(channels, dtype=np.int64)
        self.saturated = np.zeros(channels, dtype=np.int64)
        self.waveforms: Dict[Tuple[int, str], np.ndarray] = {}
        self.thread: Optional[threading.Thread] = None
        self.writer: Optional[listmode.ListModeWriter] = None
        self.connected = False
        # Set when stop() gave up waiting for its reader: a read that returns
        # after that belongs to no run and is dropped.
        self.disowned = False
        self.failed = False
        self.failures = 0
        self.last_error = ''
        self.reads = 0
        self.dropped = 0
        # For the rates: the counters at the last sample, and the result.
        self.sampled_at = time.monotonic()
        self.sampled = (self.events.copy(), self.pileup.copy(), self.saturated.copy(), 0)
        self.rates: Optional[Dict[str, Any]] = None


class EventDriver(DaqDriver):
    """
    A driver for anything that delivers list-mode events: implement probe(),
    connect(), read() and disconnect(); everything else is inherited.

    Events are (timestamp in ns, channel, energy in ADC channels[, flags]):
    read() returns them as a list of such rows, as a tuple of columns
    (timestamps, channels, energies[, flags]), or as a record array made with
    `listmode.events_array`. Flags: listmode.FLAG_PILEUP, FLAG_SATURATED.
    """

    energy_bins = 16384         # the range of the energy axis; larger values land in the last bin
    spectra_by_event_class = True
    data_formats = (DataFormat(
        name='WebDAQ list mode', pattern='*' + listmode.EXTENSION,
        media_type=listmode.MEDIA_TYPE, description=listmode.DESCRIPTION,
        documentation='doc/hardware-plugins.md, "The list-mode file"',
        reader='numpy (three lines, in the documentation); app.boards.drivers.listmode.read_list_mode'),)

    def __init__(self) -> None:
        super().__init__()
        self._runs: Dict[str, _BoardRun] = {}
        self._order: List[str] = []
        self._context: Optional[RunContext] = None
        self._settings: Dict[str, Dict[str, Any]] = {}
        self._stop = threading.Event()
        self._running = False
        self._life = threading.RLock()

    # ── what the author writes ───────────────────────────────────────────────

    def connect(self, board: Dict[str, Any]) -> None:
        """Open the device for a run. Raise if it cannot be opened."""

    def read(self, board: Dict[str, Any]) -> Any:
        """The next events of this board, or None when there are none yet.
        Called over and over in the board's own thread: wait for data here,
        but for a second at most, so that a stop is not held up. Raising
        means the device failed: the board is flagged, closed and connected
        again every few seconds."""
        raise NotImplementedError

    def disconnect(self, board: Dict[str, Any]) -> None:
        """Let go of the device. Also called after a fault, possibly twice."""

    # ── for the author's code ────────────────────────────────────────────────

    def stopping(self) -> bool:
        """True once the run is being stopped (for a read() that loops)."""
        return self._stop.is_set()

    def wait(self, seconds: float) -> bool:
        """Sleep, but wake at once on a stop. True when it is time to end."""
        return self._stop.wait(max(0.0, float(seconds)))

    def settings_of(self, board: Dict[str, Any]) -> Dict[str, Any]:
        """The board's stored settings: {'board': {...}, 'channels': [...]}."""
        found = self._settings.get(str(board['id']))
        return found if found is not None else self.default_board_settings(board)

    def add_waveform(self, board: Dict[str, Any], channel: int, samples: Any, kind: str = 'good') -> None:
        """Hand over a trace for the Waveforms page (capabilities.waveforms)."""
        run = self._runs.get(str(board['id']))
        if run is None:
            return
        trace = np.asarray(samples)
        with run.lock:
            run.waveforms[(int(channel), 'any')] = trace
            run.waveforms[(int(channel), kind)] = trace

    def run_elapsed_ns(self) -> int:
        """Nanoseconds since this run started: a timestamp for hardware that
        has no clock of its own."""
        return int((time.monotonic() - self._started_monotonic) * 1e9)

    # ── the run (inherited) ──────────────────────────────────────────────────

    def open(self, boards: List[Dict[str, Any]], run: RunContext) -> None:
        with self._life:
            if self._running:
                raise DriverError(f'{self.label} is already taking data.')
            self._abandon()
            self._context = run
            self.test_mode = bool(run.test_mode)
            self._stop = threading.Event()
            self._runs, self._order = {}, []
            for board in boards:
                channels = max(1, min(MAX_CHANNELS, int(board.get('chan') or self.default_channels)))
                self._runs[str(board['id'])] = _BoardRun(dict(board), channels, int(self.energy_bins))
                self._order.append(str(board['id']))
            opened = []
            try:
                for board_id in self._order:
                    state = self._runs[board_id]
                    self.connect(state.board)
                    state.connected = True
                    opened.append(state)
            except Exception as e:
                for state in opened:
                    self._disconnect(state)
                self._runs, self._order = {}, []
                self.last_error = str(e) or type(e).__name__
                raise DriverError(f'{self.label}: board {board_id} could not be opened: {self.last_error}')

    def configure(self, settings: Dict[str, Dict[str, Any]]) -> None:
        self._settings = {str(board_id): values for board_id, values in settings.items()}

    def start(self) -> None:
        with self._life:
            if not self._runs:
                raise DriverError(f'{self.label}: start() before open()')
            run = self._context
            self._started_monotonic = time.monotonic()
            origin = datetime.now().astimezone().isoformat()
            try:
                for board_id in self._order:
                    state = self._runs[board_id]
                    if run is not None and run.write and self.capabilities.list_mode_files:
                        state.writer = listmode.ListModeWriter(run.out_dir, {
                            'run': run.run, 'board': state.board.get('id'),
                            'board_name': state.board.get('name'), 'driver': self.key,
                            'driver_version': str(self.version), 'channels': state.channels,
                            'energy_bins': int(self.energy_bins), 'time_origin': origin,
                            'simulated': bool(self.capabilities.simulated or self.test_mode),
                            'software': run.software,
                        }, run.max_file_bytes)
                    state.sampled_at = time.monotonic()
                    state.thread = threading.Thread(target=self._reader, args=(state,),
                                                    name=f'daq-{self.key}-{board_id}', daemon=True)
            except Exception:
                # A later board's file could not be made: the ones made for the
                # boards before it are closed, nothing is left open or running.
                for state in self._runs.values():
                    if state.writer is not None:
                        try:
                            state.writer.close()
                        except Exception as e:
                            self.logger.debug(f'closing the file of board {state.id}: {e}')
                        state.writer = None
                    state.thread = None
                raise
            self._running = True
            for board_id in self._order:
                self._runs[board_id].thread.start()

    def stop(self) -> None:
        with self._life:
            self._running = False
            self._stop.set()
            deadline = time.monotonic() + max(1.0, float(self.stop_timeout_s) - 1.0)
            for state in self._runs.values():
                thread = state.thread
                if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                    thread.join(max(0.05, deadline - time.monotonic()))
                    if thread.is_alive():
                        # Its read() is blocked. It is disowned: what that read
                        # returns is dropped and the reader ends.
                        state.disowned = True
                        self.logger.warning(f'The reader of board {state.id} did not stop in time; '
                                            f'it is left to end by itself')
                state.thread = None
                if state.writer is not None:
                    state.writer.close()

    def close(self) -> None:
        with self._life:
            for state in self._runs.values():
                if state.connected:
                    self._disconnect(state)

    def is_running(self) -> bool:
        return self._running

    # ── the machinery ────────────────────────────────────────────────────────

    def _abandon(self) -> None:
        """Before a new run: whatever the last one left open."""
        self._stop.set()
        for state in self._runs.values():
            if state.writer is not None:
                state.writer.close()
            if state.connected:
                self._disconnect(state)

    def _disconnect(self, state: _BoardRun) -> None:
        state.connected = False
        try:
            self.disconnect(state.board)
        except Exception as e:
            self.logger.debug(f'disconnect(board {state.id}): {e}')

    def _reader(self, state: _BoardRun) -> None:
        stop = self._stop          # this run's: a later run has another
        retry_at = 0.0
        while not stop.is_set():
            if not state.connected:
                if time.monotonic() < retry_at:
                    stop.wait(0.2)
                    continue
                try:
                    self.connect(state.board)
                    state.connected = True
                    self.logger.info(f'Board {state.id} is answering again')
                except Exception as e:
                    state.last_error = str(e) or type(e).__name__
                    retry_at = time.monotonic() + RECONNECT_EVERY_S
                    continue
            try:
                events = listmode.as_events(self.read(state.board))
                state.reads += 1
            except Exception as e:
                if stop.is_set():
                    break
                self._fault(state, e)
                retry_at = time.monotonic() + RECONNECT_EVERY_S
                continue
            # The read in flight at a normal stop is kept (stop() waits for
            # it, and the file is closed only after). Only a reader stop()
            # gave up on drops what it read: that belongs to no run.
            if state.disowned:
                break
            if events is None:
                continue
            try:
                self._take(state, events)
            except Exception as e:        # a full disk, say: the run goes on, the page says so
                state.last_error = str(e) or type(e).__name__
                state.dropped += 1
                self.logger.error(f'Board {state.id}: events could not be kept: {state.last_error}')

    def _fault(self, state: _BoardRun, error: Exception) -> None:
        state.last_error = str(error) or type(error).__name__
        self.last_error = state.last_error
        state.failures += 1
        if not state.failed:
            state.failed = True
            self.logger.warning(f'{self.label}: board {state.id} failed: {state.last_error}')
        self._disconnect(state)

    def _take(self, state: _BoardRun, events: np.ndarray) -> None:
        channels = events['channel'].astype(np.int64)
        inside = channels < state.channels
        if not inside.all():
            state.dropped += int((~inside).sum())
            events, channels = events[inside], channels[inside]
            if not len(events):
                return
        bins = state.bins
        energies = np.minimum(events['energy'].astype(np.int64), bins - 1)
        flags = events['flags']
        classes = flags.astype(np.int64) & (listmode.FLAG_PILEUP | listmode.FLAG_SATURATED)
        with state.lock:
            # A zero energy is an event without a pulse height: counted, not
            # filled (the spectra have no bin for it, as with the other drivers).
            filled = energies > 0
            for cls in np.unique(classes[filled]):
                take = filled & (classes == cls)
                spectra = state.spectra.get(int(cls))
                if spectra is None:
                    spectra = state.spectra[int(cls)] = np.zeros((state.channels, bins), dtype=np.uint32)
                np.add.at(spectra, (channels[take], energies[take]), 1)
            state.events += np.bincount(channels, minlength=state.channels)
            state.pileup += np.bincount(channels[(flags & listmode.FLAG_PILEUP) != 0],
                                        minlength=state.channels)
            state.saturated += np.bincount(channels[(flags & listmode.FLAG_SATURATED) != 0],
                                           minlength=state.channels)
        if state.writer is not None:
            state.writer.write(events)

    # ── watching it (inherited) ──────────────────────────────────────────────

    def health(self) -> Dict[str, Dict[str, Any]]:
        if not self._running:
            return {}
        return {state.id: {'failed': state.failed, 'failures': state.failures,
                           'last_error': state.last_error}
                for state in self._runs.values()}

    def fail_meaning(self) -> str:
        return ('The driver could not read the board (its read failed). It is closed and '
                'connected again every few seconds; the events in between are missing.')

    def stats(self) -> List[Dict[str, Any]]:
        if not self._running:
            return []
        interval = max(0.1, (self._context.stats_interval_ms if self._context else 1000) / 1000.0)
        out = []
        for board_id in self._order:
            state = self._runs[board_id]
            now = time.monotonic()
            with state.lock:
                elapsed = now - state.sampled_at
                # A fresh figure once per interval (and at once the first
                # time); in between, every page sees the same one.
                if state.rates is None or elapsed >= interval:
                    written = state.writer.bytes_written if state.writer is not None else 0
                    events, pileup, saturated, bytes_before = state.sampled
                    span = max(elapsed, 1e-3)
                    state.rates = {
                        'name': state.board.get('name'), 'board_id': state.board.get('id'),
                        'write_rate': (written - bytes_before) / span,
                        'channels': [{
                            'board': state.board.get('id'), 'channel': ch,
                            'event_rate': float(state.events[ch] - events[ch]) / span,
                            'pileup_rate': float(state.pileup[ch] - pileup[ch]) / span,
                            'lost_rate': 0.0,
                            'satu_rate': float(state.saturated[ch] - saturated[ch]) / span,
                        } for ch in range(state.channels)],
                    }
                    state.sampled = (state.events.copy(), state.pileup.copy(), state.saturated.copy(), written)
                    state.sampled_at = now
                entry = dict(state.rates)
            entry['failed'] = state.failed
            entry['board_failures'] = state.failures
            out.append(entry)
        return out

    def counters(self) -> Dict[str, Dict[str, Any]]:
        if not self._running:
            return {}
        out = {}
        for state in self._runs.values():
            with state.lock:
                decoded = int(state.events.sum())
            written = state.writer.bytes_written if state.writer is not None else 0
            out[state.id] = {
                'buffers_read': state.reads, 'bytes_read': decoded * listmode.RECORD_DTYPE.itemsize,
                'bytes_written': written, 'blocks_dropped': state.dropped,
                'comm_errors': state.failures, 'events_decoded': decoded,
                'board_failures': state.failures, 'failed': state.failed,
                'last_error': state.last_error,
            }
        return out

    # ── the screen (inherited) ───────────────────────────────────────────────

    def spectrum(self, board_id: str, channel: int, kind: str = 'energy',
                 pileup: bool = True, saturated: bool = True) -> Optional[np.ndarray]:
        state = self._runs.get(str(board_id))
        if state is None or kind != 'energy' or not 0 <= int(channel) < state.channels:
            return None
        with state.lock:
            if not state.events[int(channel)]:
                return None
            out = np.zeros(state.bins, dtype=np.uint32)
            for cls, spectra in state.spectra.items():
                if (cls & listmode.FLAG_PILEUP and not pileup) or \
                        (cls & listmode.FLAG_SATURATED and not saturated):
                    continue
                out += spectra[int(channel)]
            return out

    def waveform(self, board_id: str, channel: int, kind: str = 'any') -> Optional[np.ndarray]:
        state = self._runs.get(str(board_id))
        if state is None:
            return None
        with state.lock:
            trace = state.waveforms.get((int(channel), kind or 'any'))
            return None if trace is None else trace.copy()

    def events(self, board_id: str, channel: int) -> int:
        state = self._runs.get(str(board_id))
        if state is None or not 0 <= int(channel) < state.channels:
            return 0
        with state.lock:
            return int(state.events[int(channel)])

    # ── the record (inherited) ───────────────────────────────────────────────

    def board_info(self, board_id: str) -> Optional[Dict[str, Any]]:
        state = self._runs.get(str(board_id))
        if state is None:
            return None
        board = state.board
        info: Dict[str, Any] = {
            'model': board.get('name'), 'serial': board.get('serial'),
            'firmware': board.get('firmware'), 'channels': state.channels,
            'connection': dict(board.get('connection') or {}),
            'settings': self._settings.get(state.id),
            'energy_bins': int(self.energy_bins),
        }
        if state.writer is not None:
            info['files'] = [os.path.basename(path) for path in state.writer.paths]
        return info
