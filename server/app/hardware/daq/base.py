"""
What a digitizer is, to the rest of the program: the driver interface.

The run buttons, the spectra, the rate page, the alerts and the run's record
all talk to "the acquisition" (services/acquisition.py), which talks to one
driver per kind of board in the run. This is what a driver is asked, collected
from the three that exist (CAEN through caendaq, the Struck SIS3316, the demo
source) and from what the pages actually read:

    identity      key  label  description  version  capabilities
    finding it    scan()                 what answers on the links, for the "add a board" form
                  probe(board)           is it there, and what is it (model, serial, channels)
    the list      board_added(board)     a board joins the experiment: create its files
                  board_removed(board)   and leaves it
                  connected(board)       between runs: does it answer
                  reconnect(board)       try to get it back
    a run         open(boards, run)      take the boards for a run (a RunContext says where to write)
                  configure(settings)    program them from the stored settings
                  arm()                  everything short of taking data
                  start()                take data
                  stop()                 stop, flush the files; safe to call twice, or without a start
                  close()                let go of the boards
    watching it   health()               per board: failed? how often? the last error
                  stats()                per board and channel: events, pile-up, lost, saturated per second
                  counters()             per board: what the Board health page lists
    the screen    spectrum(board, channel, kind)   counts per bin, a numpy array
                                                   (pileup=, saturated= when spectra_by_event_class)
                  waveform(board, channel, kind)   the latest trace
                  events(board, channel)           how many events so far
    the record    board_info(board)      identity and settings as the hardware reports them
                  software_versions()    what produced the data
                  data_formats           what it writes into the run directory, described
    settings      connection_schema      how a board is reached (address, port, file ...)
                  board_schema           one value per board
                  channel_schema         one value per channel
                  settings_changed(board, settings)   the operator saved new ones

Two classes are here. `DaqDriver` is the interface itself, with every method
answering "nothing" so that a driver states only what its hardware does.
`EventDriver` is what almost every new driver wants to derive from: it turns
a source of list-mode events into all of the above. Its author writes

    probe(board)        what is at this address (raise if nothing)
    connect(board)      open it for a run (raise if it cannot be opened)
    read(board)         the next events, waiting at most a moment
    disconnect(board)   let go of it

and inherits the reader threads, the spectra, the rates, the list-mode file
(hardware/daq/listmode.py), the failure flag that drives the alerts and the
auto-restart, and the reconnection after a fault.

Threads. probe(), scan(), connected(), reconnect(), settings_changed(),
spectrum(), waveform(), stats(), health() and counters() are called from web
requests: they must answer quickly (spectrum and friends from memory, never by
asking the device; probe and scan within `probe_timeout_s`). open(),
configure(), arm(), start(), stop() and close() are called with the run lock
held, one at a time, and may take as long as the hardware needs — within
`start_timeout_s` and `stop_timeout_s`, which the pages wait for. Reading the
device belongs in the driver's own threads (EventDriver's read() is called
there), never in a request.

The settings are described with the same SettingField as a current module's
(hardware/current/base.py), so there is one way to describe a setting and one
piece of the Settings page that draws it.
"""

import logging
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..current.base import (SettingError, SettingField, changed_settings,
                            default_settings, stored_settings)
from . import listmode

logger = logging.getLogger(__name__)

# The kinds of spectrum the pages know how to draw. 'energy' is the pulse
# height; 'qshort' and 'qlong' the two gated charges of a pulse-shape board and
# 'psd' their two-dimensional map (a (x, y) array); 'interval' the time
# between consecutive hits.
SPECTRUM_KINDS = ('energy', 'qshort', 'qlong', 'psd', 'interval')
WAVEFORM_KINDS = ('any', 'good', 'pileup', 'saturated')

MAX_CHANNELS = 256
# A device that failed during a run is tried again this often.
RECONNECT_EVERY_S = 5.0


class DriverError(Exception):
    """Something the operator has to know or fix; the message is shown as it is."""


@dataclass(frozen=True)
class Capabilities:
    """What a driver can deliver and what it can be asked. The pages show
    only what is offered: no waveform tab for a board without waveforms."""
    energy_spectra: bool = True       # spectrum(.., 'energy')
    psd: bool = False                 # 'qshort', 'qlong' and the 2-D 'psd'
    time_between_hits: bool = False   # 'interval'
    waveforms: bool = False           # waveform()
    waveform_switch: bool = False     # recording them can be switched on and off (set_waveforms)
    list_mode_files: bool = True      # a saved run gets event files
    rates: bool = True                # stats()
    timestamps: bool = True           # events carry a time
    online_settings: bool = False     # settings may be changed during a run
    scan: bool = False                # scan() finds boards by itself
    # Boards of this driver can take data next to boards of other drivers,
    # each on its own clock. A run that mixes drivers is allowed only when all
    # of them say so, and is marked as not time-synchronised.
    free_running: bool = True
    # Its own boards can share one time origin (a CAEN daisy chain).
    synchronisation: bool = False
    # The events are generated, not measured: its runs are marked simulated.
    simulated: bool = False
    # Firmware or DPP variants a board of this driver can be ("DPP-PHA", ...).
    variants: Tuple[str, ...] = ()

    def describe(self) -> Dict[str, Any]:
        described = asdict(self)
        described['variants'] = list(self.variants)
        return described


@dataclass(frozen=True)
class DataFormat:
    """One kind of file a driver writes into a run directory, described for
    whoever opens the data without this program (the run's metadata and its
    RO-Crate carry this)."""
    name: str                   # "CAEN raw aggregates"
    pattern: str                # which files, as a glob in the run directory: "*.caendat"
    media_type: str = 'application/octet-stream'
    description: str = ''       # what is in it, in a sentence or two
    documentation: str = ''     # where the format is specified (a URL or a document)
    reader: str = ''            # what reads it

    def describe(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RunContext:
    """What a driver is told about the run it opens its boards for."""
    run: int
    out_dir: str                # data/run<N>: where files go when `write`
    write: bool = True          # False: the run is not saved (tuning)
    max_file_bytes: int = 0     # start a new file beyond this; 0 for no limit
    stats_interval_ms: int = 1000
    stats_first_interval_ms: int = 1000
    # (host, port, prefix) of the Carbon line-protocol server the rates may be
    # pushed to; host '' for none.
    graphite: Tuple[str, int, str] = ('', 2003, '')
    software: str = ''          # WebDAQ's own version, for file headers
    test_mode: bool = False     # TEST_FLAG: no hardware may be touched


def board_file_stem(board: Dict[str, Any]) -> str:
    return f"{board.get('name')}_{board.get('id')}"


def settings_path(board: Dict[str, Any]) -> str:
    """Where a board's settings live, whatever the driver: conf/<name>_<id>.json.
    The file is copied into every saved run and is part of every backup."""
    return os.path.join('conf', f'{board_file_stem(board)}.json')


def safe_name(text: Any, fallback: str = 'board') -> str:
    """A model name as it can stand in a file name."""
    cleaned = re.sub(r'[^0-9A-Za-z.\-]+', '-', str(text or '')).strip('-.')
    return cleaned[:40] or fallback


class DaqDriver:
    """The interface. See the module text; doc/hardware-plugins.md is the
    guide and doc/examples/daq_driver_example.py a complete small driver."""

    # ── what a driver declares ───────────────────────────────────────────────
    key = ''                  # what conf/settings.json calls it: lower case, never changed
    label = ''                # what the pages call it
    description = ''          # one line for the list of drivers
    version = '1'             # recorded with every run taken through it
    capabilities = Capabilities()
    connection_schema: Sequence[SettingField] = ()
    board_schema: Sequence[SettingField] = ()
    channel_schema: Sequence[SettingField] = ()
    data_formats: Sequence[DataFormat] = ()
    # How many channels a board has when probe() does not say.
    default_channels = 1
    # Board ids this driver can use (the id is part of file names and, for
    # some hardware, of the data itself).
    max_board_id = 9999
    # How long the pages wait: probe()/scan() in a request, start and stop.
    probe_timeout_s = 5.0
    start_timeout_s = 15.0
    stop_timeout_s = 15.0
    # Hand-written pages a built-in driver brings (the CAEN register editor,
    # the tuner, the SIS3316 page). A plug-in has none: its board gets the
    # settings page drawn from the schemas.
    pages: Tuple[str, ...] = ()
    # spectrum() takes pileup= and saturated= (whether events with that flag
    # are counted) and answers for the whole run so far: the Histograms page
    # then offers to leave them out. EventDriver does; a DaqDriver of your own
    # says so only if its spectrum() accepts the two.
    spectra_by_event_class = False

    def __init__(self) -> None:
        self.logger = logging.getLogger(f'{__name__}.{self.key or type(self).__name__}')
        self.last_error: Optional[str] = None
        self.test_mode = False

    # ── finding boards ───────────────────────────────────────────────────────

    def scan(self) -> List[Dict[str, Any]]:
        """What can be found without being told where: a list of
        {'label': ..., 'connection': {...}, 'model': ..., 'serial': ..., 'channels': N}.
        `connection` is filled into the form. Only called when
        capabilities.scan; must return within probe_timeout_s."""
        return []

    def probe(self, board: Dict[str, Any]) -> Dict[str, Any]:
        """Is the board there, and what is it: {'model', 'serial', 'firmware',
        'channels'} (any of them may be missing). `board['connection']` holds
        the values of connection_schema, already checked. Raise (anything,
        with a message for the operator) when nothing answers."""
        return {}

    # ── the board list ───────────────────────────────────────────────────────

    def board_added(self, board: Dict[str, Any]) -> None:
        """A board was added to the experiment (after probe() succeeded)."""

    def board_removed(self, board: Dict[str, Any]) -> None:
        """A board was removed from the experiment."""

    def connected(self, board: Dict[str, Any]) -> bool:
        """Between runs: does the board answer. The default asks probe()."""
        try:
            self.probe(board)
            return True
        except Exception as e:
            self.last_error = str(e) or type(e).__name__
            return False

    def reconnect(self, board: Dict[str, Any]) -> bool:
        """Try to get a board back between runs ("Refresh connections")."""
        return self.connected(board)

    # ── a run ────────────────────────────────────────────────────────────────

    def open(self, boards: List[Dict[str, Any]], run: RunContext) -> None:
        """Take these boards (all of this driver's in the run, in id order)
        for a run. Raise DriverError to refuse."""
        raise NotImplementedError

    def configure(self, settings: Dict[str, Dict[str, Any]]) -> None:
        """Program the boards: `settings[board id]` is {'board': {...},
        'channels': [{...}, ...]} as stored, already checked against the
        schemas."""

    def arm(self) -> None:
        """Everything short of taking data."""

    def start(self) -> None:
        """Take data. Raise when it cannot."""
        raise NotImplementedError

    def stop(self) -> None:
        """Stop taking data and close the files. Must not mind being called
        twice, before start(), or after the device disappeared."""
        raise NotImplementedError

    def close(self) -> None:
        """Let go of the boards of the run. As forgiving as stop()."""

    def is_running(self) -> bool:
        return False

    # ── watching it ──────────────────────────────────────────────────────────

    def health(self) -> Dict[str, Dict[str, Any]]:
        """{board id: {'failed': bool, 'failures': int, 'last_error': str}}
        during a run. A board that goes 'failed' raises the board-failure
        alert and, when enabled, the automatic restart of the run."""
        return {}

    def stats(self) -> List[Dict[str, Any]]:
        """One entry per board during a run:
        {'board_id': id, 'name': model, 'write_rate': bytes per second,
         'failed': bool, 'board_failures': int,
         'channels': [{'channel': n, 'event_rate': per second, 'pileup_rate',
                       'lost_rate', 'satu_rate'}, ...]}"""
        return []

    def counters(self) -> Dict[str, Dict[str, Any]]:
        """{board id: {'buffers_read', 'bytes_read', 'bytes_written',
        'blocks_dropped', 'comm_errors', 'events_decoded', 'board_failures',
        'failed', 'last_error'}} for the Board health page; a counter the
        hardware does not have is left out or None."""
        return {}

    def fail_meaning(self) -> str:
        """What 'failed' means for this hardware, for the page to show."""
        return ''

    # ── the screen ───────────────────────────────────────────────────────────

    def spectrum(self, board_id: str, channel: int, kind: str = 'energy') -> Optional[np.ndarray]:
        """Counts per bin of a channel, bin i holding the value i (so the
        array's length is the spectrum's range), or None when there is
        nothing yet. For 'psd' a two-dimensional array [x bin][y bin], with
        `psd_axes()` saying what the bins span. From memory: never ask the
        device here. With spectra_by_event_class it is also called with
        pileup=False and/or saturated=False: the spectrum without the events
        carrying that flag (an event with both only when both are True)."""
        return None

    def psd_axes(self) -> Tuple[float, float]:
        """(the x value at the right edge, the y value at the top) of 'psd'."""
        return (65536.0, 1.0)

    def interval_bins_per_decade(self) -> int:
        """'interval' is on a logarithmic axis in ns: bins per factor of ten."""
        return 100

    def waveform(self, board_id: str, channel: int, kind: str = 'any') -> Optional[np.ndarray]:
        """The latest trace of a channel (samples), or None."""
        return None

    def waveforms_enabled(self, board: Dict[str, Any]) -> bool:
        """Whether the board is set to record waveforms."""
        return bool(self.capabilities.waveforms)

    def set_waveforms(self, board: Dict[str, Any], enabled: bool) -> bool:
        """Switch waveform recording (capabilities.waveform_switch)."""
        return False

    def events(self, board_id: str, channel: int) -> int:
        """Events seen on a channel this run, including those outside the spectrum."""
        return 0

    # ── the record ───────────────────────────────────────────────────────────

    def board_info(self, board_id: str) -> Optional[Dict[str, Any]]:
        """Identity and settings of a board of the run as the hardware reports
        them, for the run's metadata. Anything JSON can hold."""
        return None

    def software_versions(self) -> Dict[str, Any]:
        """Versions of what this driver uses (its library, its firmware API)."""
        return {}

    def run_file_patterns(self) -> List[str]:
        return [f.pattern for f in self.data_formats]

    # ── settings ─────────────────────────────────────────────────────────────

    def default_board_settings(self, board: Dict[str, Any]) -> Dict[str, Any]:
        channels = max(1, int(board.get('chan') or self.default_channels))
        return {'board': default_settings(self.board_schema),
                'channels': [default_settings(self.channel_schema) for _ in range(channels)]}

    def settings_changed(self, board: Dict[str, Any], settings: Dict[str, Any]) -> None:
        """The operator saved settings ({'board': ..., 'channels': [...]},
        checked). Called between runs, and during one only when
        capabilities.online_settings. Raise DriverError to say why a value
        cannot be applied; the file keeps what was saved."""


def clean_board_settings(driver: DaqDriver, board: Dict[str, Any], stored: Any) -> Dict[str, Any]:
    """A board's settings as read from its file: the defaults, with every
    stored value that still fits on top (see stored_settings)."""
    channels = max(1, min(MAX_CHANNELS, int(board.get('chan') or driver.default_channels)))
    stored = stored if isinstance(stored, dict) else {}
    per_channel = stored.get('channels') if isinstance(stored.get('channels'), list) else []
    return {
        'board': stored_settings(driver.board_schema, stored.get('board')),
        'channels': [stored_settings(driver.channel_schema, per_channel[i] if i < len(per_channel) else None)
                     for i in range(channels)],
    }


def changed_board_settings(driver: DaqDriver, current: Dict[str, Any], changes: Any) -> Dict[str, Any]:
    """`current` after what a page sent: {'board': {key: value}, 'channels':
    {"<n>": {key: value}} or [{...}, ...]}. All or nothing; SettingError says
    which value was refused."""
    if not isinstance(changes, dict):
        raise SettingError('The settings must be given as names and values.')
    unknown = sorted(str(k) for k in changes if k not in ('board', 'channels'))
    if unknown:
        raise SettingError(f'Settings are given under "board" and "channels", not {", ".join(unknown[:5])}.')
    result = {'board': dict(current['board']), 'channels': [dict(c) for c in current['channels']]}
    if 'board' in changes:
        result['board'] = changed_settings(driver.board_schema, result['board'], changes['board'])
    per_channel = changes.get('channels')
    if per_channel is None:
        return result
    if isinstance(per_channel, list):
        per_channel = {str(i): values for i, values in enumerate(per_channel)}
    if not isinstance(per_channel, dict):
        raise SettingError('Channel settings are given per channel number.')
    for number, values in per_channel.items():
        try:
            index = int(number)
        except (TypeError, ValueError):
            raise SettingError(f'{number!r} is not a channel number.')
        if not 0 <= index < len(result['channels']):
            raise SettingError(f'This board has no channel {index}.')
        try:
            result['channels'][index] = changed_settings(driver.channel_schema, result['channels'][index], values)
        except SettingError as e:
            raise SettingError(f'Channel {index}: {e}')
    return result


# ── EventDriver ──────────────────────────────────────────────────────────────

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
        reader='numpy (three lines, in the documentation); app.hardware.daq.listmode.read_list_mode'),)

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


__all__ = ['Capabilities', 'DaqDriver', 'DataFormat', 'DriverError', 'EventDriver', 'RunContext',
           'SettingError', 'SettingField', 'SPECTRUM_KINDS', 'WAVEFORM_KINDS']
