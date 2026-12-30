"""
What a digitizer is, to the rest of the program: the driver interface.

The run buttons, the spectra, the rate page, the alerts and the run's record
all talk to "the acquisition" (boards/acquisition.py), which talks to one
driver per kind of board in the run. This is what a driver is asked, collected
from the three built in (CAEN through caendaq, the Struck SIS3316, the demo
source) and from what the pages actually read:

    identity      key  label  description  version  capabilities
    finding it    scan()                 what answers on the links, for the "add a board" form
                  probe(board)           is it there, and what is it (model, serial, channels)
    the list      new_board(request, boards)   the entry of a board being added
                  board_added(board)     a board joins the experiment: create its files
                  board_removed(board)   and leaves it
                  attach(board)          a board of the list, at start: what is kept open between runs
                  connected(board)       between runs: does it answer
                  reconnect(board)       try to get it back
                  reset_board(board)     reconnect and reset it (Reset board)
                  still_acquiring(board) after a stop: does it still acquire
                  release() / reacquire()   let go of what attach() keeps, for a run, and take it back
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
                  ensure_settings(board) a board's settings file, made when missing
                  settings_changed(board, settings)   the operator saved new ones

Some of the hardware does more (a CAEN board: registers written during a run,
a hit stream for the coincidences, two traces): those are methods here too,
answering "nothing" by default, so the core never asks what kind a board is.

`DaqDriver` here is the interface itself, with every method answering
"nothing" so that a driver states only what its hardware does. `EventDriver`
(events.py) is what almost every new driver wants to derive from: it turns a
source of list-mode events into all of the above. Its author writes

    probe(board)        what is at this address (raise if nothing)
    connect(board)      open it for a run (raise if it cannot be opened)
    read(board)         the next events, waiting at most a moment
    disconnect(board)   let go of it

and inherits the reader threads, the spectra, the rates, the list-mode file
(boards/drivers/listmode.py), the failure flag that drives the alerts and the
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
(core/fields.py), so there is one way to describe a setting and one
piece of the Settings page that draws it.
"""

import logging
import os
import threading
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ...core.fields import (SettingError, SettingField, changed_settings,
                            default_settings, stored_settings)
from ...utils import conf_files
from ...utils.board_files import BOARD_FILE_LOCK, write_json_atomic

logger = logging.getLogger(__name__)

# The kinds of spectrum the pages know how to draw. 'energy' is the pulse
# height; 'qshort' and 'qlong' the two gated charges of a pulse-shape board and
# 'psd' their two-dimensional map (a (x, y) array); 'interval' the time
# between consecutive hits.
SPECTRUM_KINDS = ('energy', 'qshort', 'qlong', 'psd', 'interval')
WAVEFORM_KINDS = ('any', 'good', 'pileup', 'saturated')

MAX_CHANNELS = 256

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
    # False: a saved run that keeps only the coincidence file: a driver that
    # hands its hits over (hit_source) writes no raw files of its own.
    raw: bool = True
    max_file_bytes: int = 0     # start a new file beyond this; 0 for no limit
    stats_interval_ms: int = 1000
    stats_first_interval_ms: int = 1000
    # (host, port, prefix) of the Carbon line-protocol server the rates may be
    # pushed to; host '' for none.
    graphite: Tuple[str, int, str] = ('', 2003, '')
    software: str = ''          # WebDAQ's own version, for file headers
    test_mode: bool = False     # TEST_FLAG: no hardware may be touched

def settings_path(board: Dict[str, Any]) -> str:
    """Where a board's settings live, whatever the driver: conf/<name>_<id>.json.
    The file is copied into every saved run and is part of every backup."""
    return f"conf/{board.get('name')}_{board.get('id')}.json"

def read_settings_file(board: Dict[str, Any], default: Any = None) -> Any:
    """A board's settings file; damage is set aside and the last good copy
    restored (utils/conf_files.py)."""
    return conf_files.load_json(settings_path(board), default,
                                what=f"the settings of board {board.get('id')}")

def write_settings_file(board: Dict[str, Any], data: Any) -> None:
    """Write a board's settings file whole, keeping it as the last good copy."""
    os.makedirs('conf', exist_ok=True)
    with BOARD_FILE_LOCK:
        write_json_atomic(settings_path(board), data, backup=True)

def remove_settings_file(board: Dict[str, Any]) -> None:
    """A board's settings file and its last good copy, when the board goes."""
    for path in (settings_path(board), settings_path(board) + '.bak'):
        if os.path.exists(path):
            os.remove(path)


class DriverTimeout(DriverError):
    """A driver did not answer within the time it states."""

def guarded(call, timeout_s: float, what: str):
    """Run a driver call that a request waits for (probe, scan, connected) in
    a thread, for at most `timeout_s`. A driver that blocks beyond the time it
    states costs one abandoned thread, not a page that never answers."""
    result: List[Any] = []
    failure: List[BaseException] = []

    def run():
        try:
            result.append(call())
        except BaseException as e:           # noqa: BLE001 — handed to the caller
            failure.append(e)

    worker = threading.Thread(target=run, name=f'driver-{what}', daemon=True)
    worker.start()
    worker.join(max(0.1, float(timeout_s)))
    if worker.is_alive():
        raise DriverTimeout(f'The driver did not answer within {timeout_s:g} s ({what}).')
    if failure:
        raise failure[0]
    return result[0] if result else None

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
    # In a run with boards of several drivers, a higher start_order starts
    # later and stops sooner: boards that wait for a common start signal (a
    # CAEN chain) start last.
    start_order = 0
    # Its boards send their rates to the monitoring store themselves.
    publishes_rates = False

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

    def check_new_board(self, request: Dict[str, Any], boards: List[Dict[str, Any]], simulated: bool) -> None:
        """Refuse a board that cannot join this list (raise ValueError with why)."""

    def new_board(self, request: Dict[str, Any], boards: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The board-list entry of a board being added. This one checks how it
        is reached against connection_schema and asks probe() what is there,
        so a wrong address is refused here rather than at the first run.
        SettingError: a value the operator must change; anything else: the
        board does not answer."""
        from ...services.demo import SIMULATED_LINK
        connection = changed_settings(self.connection_schema, default_settings(self.connection_schema),
                                      request.get('connection') or {})
        board: Dict[str, Any] = {
            'id': request['id'], 'driver': self.key, 'driver_version': str(self.version or ''),
            'connection': connection, 'vme': '0',
            # What the older pages show in their columns for any board.
            'link_type': SIMULATED_LINK if self.capabilities.simulated else self.label,
            'link_num': ', '.join(str(v) for v in connection.values() if str(v) != '')[:80] or '0',
        }
        if self.capabilities.simulated:
            board['simulated'] = True
        found = guarded(lambda: self.probe(dict(board)), self.probe_timeout_s, 'probe') or {}
        name = ''.join(c if c.isalnum() or c == '-' else '-' for c in str(found.get('model') or self.label))
        name = name.strip('-')[:40] or 'Board'
        board['name'] = name if name[0].isalpha() else f'B{name}'
        try:
            board['chan'] = max(1, min(256, int(found.get('channels') or self.default_channels)))
        except (TypeError, ValueError):
            board['chan'] = self.default_channels
        variant = str(request.get('dpp') or found.get('variant') or '')
        board['dpp'] = variant if variant in self.capabilities.variants else self.label
        for extra in ('serial', 'firmware'):
            if found.get(extra) is not None:
                board[extra] = str(found[extra])
        return board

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

    def reset_board(self, board: Dict[str, Any]) -> bool:
        """"Reset board", between runs: reconnect, and whatever reset the
        hardware has (CAEN: a software reset)."""
        return self.reconnect(board)

    def still_acquiring(self, board: Dict[str, Any]) -> Optional[bool]:
        """Between runs: whether the board still acquires (a stop that did
        not reach it); None when it does not answer. CAEN reads it from the
        board; by default the driver's own is_running()."""
        return self.is_running()

    def attach(self, board: Dict[str, Any]) -> None:
        """A board of the list, when the server starts: open what the driver
        keeps open between runs (nothing, here)."""

    def release(self) -> None:
        """Let go of what attach() keeps open, before a run takes the boards."""

    def reacquire(self, attempts: int = 3, delay: float = 1.0) -> Dict[str, bool]:
        """Take it back after a run: {board id: reopened}."""
        return {}

    def cleanup(self) -> None:
        """The server stops: close what attach() opened."""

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

    def connected_in_run(self, board_id: str) -> bool:
        """During a run, whether a board of it is reached: not when it failed."""
        return not self.health().get(str(board_id), {}).get('failed', False)

    def write_register(self, board_id: str, address: int, value: int) -> bool:
        """Write a register straight to a board (CAEN boards)."""
        return False

    def writer_failure(self) -> Optional[float]:
        """When the run's data file stopped being written (seconds since the
        epoch), or None."""
        return None

    def hit_source(self, board_id: str) -> Optional[Dict[str, Any]]:
        """The hits of a board of the run for the online coincidences, as
        callables (services/coincidences.py HitSource), or None."""
        return None

    def lossless_hits_missing(self) -> Optional[str]:
        """What is missing for a run that keeps only the coincidence file, or None."""
        return None

    def synchronised(self, board: Dict[str, Any]) -> bool:
        """Whether the board waits for a common start (part of a chain)."""
        return False

    def clock_domains(self, boards: List[Dict[str, Any]]) -> Dict[str, str]:
        """board id -> clock: boards with one name share a time base."""
        return {str(b['id']): f"board-{b['id']}" for b in boards}

    def set_graphite(self, host: str, port: int, prefix: str) -> None:
        """Where the running boards send their rates, changed during a run."""

    def set_stats_interval(self, interval_ms: int) -> None:
        """The rate sampling interval, changed during a run."""

    def stats_interval(self) -> Optional[int]:
        """The running boards' rate sampling interval in ms, or None."""
        return None

    # ── watching it ──────────────────────────────────────────────────────────

    def health(self) -> Dict[str, Dict[str, Any]]:
        """{board id: {'failed': bool, 'failures': int, 'last_error': str}}
        during a run. A board that goes 'failed' raises the board-failure
        alert and, when enabled, the automatic restart of the run. A driver
        that knows its board is gone, where a restart cannot help, says
        'not_answering': True instead: the alert, without the restart."""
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

    def trace(self, board_id: str, channel: int, which: str) -> Optional[np.ndarray]:
        """A second trace ('trace2') or a digital probe ('probe1', 'probe2')
        of the latest event, or None. Raise DriverError to say why there is none."""
        return None

    def dual_trace(self, board_id: str) -> bool:
        """Whether the board records two traces in this run (sampled at twice the period)."""
        return False

    def psd_bins(self) -> Tuple[int, int]:
        """The (x, y) bins of 'psd'."""
        return (0, 0)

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

    def library_versions(self) -> Dict[str, Any]:
        """A built-in driver's native library, named at the top of a run's
        software record (the pages show it)."""
        return {}

    def notes(self) -> List[str]:
        """Lines for the notes of the saved run that just stopped (what its
        files may be missing), each given once."""
        return []

    def run_file_patterns(self) -> List[str]:
        return [f.pattern for f in self.data_formats]

    # ── settings ─────────────────────────────────────────────────────────────

    def default_board_settings(self, board: Dict[str, Any]) -> Dict[str, Any]:
        channels = max(1, int(board.get('chan') or self.default_channels))
        return {'board': default_settings(self.board_schema),
                'channels': [default_settings(self.channel_schema) for _ in range(channels)]}

    def load_settings(self, board: Dict[str, Any]) -> Dict[str, Any]:
        """A board's settings: its file, checked against the schemas."""
        return clean_board_settings(self, board, read_settings_file(board, {}))

    def save_settings(self, board: Dict[str, Any], settings: Dict[str, Any]) -> None:
        write_settings_file(board, {
            # Said in the file, so that a copy of it in a run directory explains itself.
            'driver': self.key, 'driver_version': str(self.version),
            'board': settings['board'], 'channels': settings['channels'],
        })

    def ensure_settings(self, board: Dict[str, Any]) -> None:
        """Make the board's settings file when it is missing (or repair it)."""
        if not os.path.exists(settings_path(board)):
            self.save_settings(board, self.load_settings(board))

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

__all__ = ['Capabilities', 'DaqDriver', 'DataFormat', 'DriverError', 'RunContext',
           'SettingError', 'SettingField', 'SPECTRUM_KINDS', 'WAVEFORM_KINDS']
