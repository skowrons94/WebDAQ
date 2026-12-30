"""
CAEN digitizers: one in-process ``caendaq.DAQ`` (the pybind11 module built
from server/native/caendaq) reads the boards of a run, writes the .caendat
files and decodes the events into the online spectra. Between runs the boards
are held open by the probe connections (caen_probe.py) for the pages.

The register configuration of a board is its conf/<name>_<id>.json dump,
which CaenDigitizer applies as it is (caen_registers.py reads it).
"""

import logging
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ...core.fields import SettingField
from ...utils import platform_hints
from ...utils.board_files import BOARD_FILE_LOCK
from . import caen_registers as regs
from .base import (Capabilities, DaqDriver, DataFormat, DriverError, RunContext, read_settings_file,
                   settings_path, write_settings_file)
from .caen_probe import DigitizerContainer, board_node

logger = logging.getLogger(__name__)

# CAEN connection-type codes understood by caendaq/CaenDigitizer.
_CONN_TYPE = {"USB": 0, "Optical": 1, "A4818": 5}

# Keywords that newer caendaq builds accept and older ones do not, newest first.
# WebDAQ and caendaq are updated independently — caendaq is a submodule compiled
# into the env — so a server that knows about a keyword the installed module does
# not must degrade, never fail the run.
_OPTIONAL_DAQ_KWARGS = ("stats_first_interval_ms", "stats_interval_ms", "graphite_prefix")


def _construct_daq(module: Any, out_dir: str, **kwargs: Any) -> Any:
    """Build caendaq.DAQ, dropping keywords the installed module does not know.

    pybind11 reports an unknown keyword as TypeError, so each rejection retires
    the newest optional keyword and retries. Without this, updating WebDAQ
    without rebuilding caendaq makes configure() fail and no run can start at
    all — a much worse outcome than losing one setting.
    """
    attempt = dict(kwargs)
    while True:
        try:
            return module.DAQ(out_dir, **attempt)
        except TypeError:
            stale = next((k for k in _OPTIONAL_DAQ_KWARGS if k in attempt), None)
            if stale is None:
                raise           # a real signature problem, not version skew
            attempt.pop(stale)
            logger.warning(
                f"Installed caendaq does not accept '{stale}' — ignoring it and "
                "retrying. Rebuild/reinstall the caendaq module to get this "
                f"setting ({platform_hints.native_module_hint()}).")


# A channel needs this many events before its energies are judged.
ENERGY_CHECK_MIN_EVENTS = 100


def energy_warning(events: int, spectrum, psd: bool = False) -> Optional[str]:
    """Why a channel's energies are unusable, or None.

    The online spectrum has no bin for energy 0 (a 0 is not filled), so the
    events missing from it are the ones the board gave energy 0; the last bin
    is the top of the 15-bit (PHA) or 16-bit (PSD charge) scale.
    """
    if events < ENERGY_CHECK_MIN_EVENTS:
        return None
    # A channel that never had a non-zero energy has no spectrum at all.
    empty = spectrum is None or len(spectrum) == 0
    filled = 0 if empty else int(spectrum.sum())
    zero = max(0, events - filled) / events
    top = 0.0 if empty else int(spectrum[-1]) / events
    what = "charge" if psd else "energy"
    if zero >= 0.5:
        fix = ("check the gates and the charge sensitivity" if psd else
               "the trapezoid output is out of range: check Trapezoid Rescaling "
               "(DPP Algorithm Control bits 5:0) and Fine Gain, and the decay time")
        return f"{zero:.0%} of the events have {what} 0 — {fix}."
    if top >= 0.5:
        fix = ("lower the charge sensitivity" if psd else
               "raise Trapezoid Rescaling or lower Fine Gain")
        return f"{top:.0%} of the events are at the top of the {what} scale — {fix}."
    return None


def _reinstall(what: str) -> DriverError:
    return DriverError(f"This caendaq build {what} — reinstall it ({platform_hints.reinstall_hint()})")


def _test_flag() -> bool:
    from ...services import demo
    return demo.test_flag()


class CaenDriver(DaqDriver):
    key = 'caen'
    # caendaq opens every board and writes its whole register file at start;
    # a stop joins the readers and closes the files.
    start_timeout_s = 120.0
    stop_timeout_s = 120.0
    label = 'CAEN digitizer'
    description = 'CAEN digitizers with DPP-PHA or DPP-PSD firmware (USB, optical link, A4818)'
    default_channels = 16
    max_board_id = 31       # the board id is 5 bits in every data aggregate
    capabilities = Capabilities(
        psd=True, time_between_hits=True, waveforms=True, waveform_switch=True,
        online_settings=True, scan=True, synchronisation=True,
        variants=('DPP-PHA', 'DPP-PSD'))
    pages = ('caen-registers', 'tuner')
    # Its boards may wait for a chain's start signal: started after the others.
    start_order = 2
    publishes_rates = True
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

    # Per-board readout counters caendaq keeps for the run, in the order the
    # Board Health page shows them. A build without one of these (the module is
    # versioned separately from the server) simply reports None for it.
    _DIAGNOSTIC_COUNTERS = (
        "buffers_read",       # data blocks read from the board
        "bytes_read",         # bytes read from the board
        "bytes_written",      # bytes accepted by the write queue
        "blocks_dropped",     # blocks the write queue refused (full) — lost data
        "comm_errors",        # CAEN read errors
        "events_decoded",     # events decoded out of those buffers
        "decode_dropped",     # blocks the online decoder skipped while behind (file has them)
        "incomplete_events",  # events sent without a time stamp or energy (0x8000 bits 18/19 off)
        "board_failures",     # aggregates carrying the board's FAIL flag
    )

    # A board that gives only read errors for this long does not answer.
    # caendaq counts one about every half second while it is gone.
    _SILENT_AFTER_S = 5.0

    def __init__(self) -> None:
        super().__init__()
        self._silence: Dict[int, Tuple[int, int, Optional[float], float]] = {}  # see _not_answering
        self.daq = None                         # caendaq.DAQ of the run (kept after it, for the spectra)
        self._boards: List[Dict[str, Any]] = []  # the run's CAEN boards, in caendaq index order
        self._dual: Dict[str, bool] = {}
        self._running = False
        # The DAQ of a run that took data is kept past its stop (its spectra);
        # any other is dropped at close(), which closes the boards it opened.
        self._keep_daq = False
        self._probes: Optional[DigitizerContainer] = None
        self._import_error = ""
        try:
            import caendaq  # the pybind11 module
            self._caendaq = caendaq
            self.version = str(getattr(caendaq, '__version__', 'unknown'))
            logger.info(f"caendaq module loaded from {getattr(caendaq, '__file__', '?')}")
        except Exception as e:  # ImportError, or a failed dlopen of libCAENDigitizer
            import sys
            self._caendaq = None
            self.version = 'not installed'
            self._import_error = f"{type(e).__name__}: {e}"
            logger.error(
                f"caendaq module could not be imported ({self._import_error}). "
                f"Python: {sys.executable}. Build/install it into this environment "
                f"({platform_hints.native_module_hint()}) — until then, start a run fails.")

    @property
    def probes(self) -> DigitizerContainer:
        """The connections that keep the boards open between runs."""
        if self._probes is None:
            self._probes = DigitizerContainer(test_flag=_test_flag())
        return self._probes

    @property
    def spectra_by_event_class(self) -> bool:
        """caendaq 1.3 and later keep the spectra by event class."""
        return bool(getattr(self._caendaq, "HISTOGRAM_CLASSES", False))

    def _index(self, board_id: Any, channel: int = 0) -> Optional[int]:
        """caendaq's index of a board of this run (and a channel it has), or None."""
        for i, b in enumerate(self._boards):
            if str(b["id"]) == str(board_id):
                return i if 0 <= int(channel) < int(b.get("chan", 16)) else None
        return None

    # ── the board list ───────────────────────────────────────────────────────

    def check_new_board(self, request, boards, simulated) -> None:
        """A board's node on its optical chain is its own field (the id is
        WebDAQ's name for it): 0-7, 0 on USB and behind a VME bridge. Two
        entries for one board would open it twice."""
        raw_node = request.get('node')
        if raw_node is not None and str(raw_node).strip() != '':
            try:
                node = int(str(raw_node).strip())
            except (TypeError, ValueError):
                raise ValueError(f"The node must be a whole number from 0 to 7 (got '{raw_node}').")
            if not 0 <= node <= 7:
                raise ValueError(f"The node must be from 0 to 7 (got {node}).")
            request['node'] = node
        else:
            request['node'] = board_node(request)
        # Simulated boards (test and demo mode) have no link to share.
        from .registry import driver_for
        here = _link_key(request)
        for other in ([] if simulated else boards):
            if driver_for(other) is self and _link_key(other) == here:
                raise ValueError(f"'{other.get('name', 'Another board')}' (ID {other.get('id')}) is already at "
                                 f"that link, node and VME address.")

    def new_board(self, request, boards) -> Dict[str, Any]:
        """Open the board, read what it is and its registers into its file.
        In test mode nothing is opened: ensure_settings() writes the defaults."""
        board = dict(request)
        if _test_flag():
            board.setdefault("name", "V1730")   # decodable default (PHA & PSD)
            board["chan"] = int(board.get("chan", 16))
            return board
        board_id = str(board['id'])
        # Create persistent digitizer connection
        if not self.probes.add_board(board):
            logger.error(f"Failed to create persistent connection for board {board['id']}")
            # Why, for the page (no CAEN library, a CAEN error code).
            raise DriverError(self.probes.last_error or '')
        try:
            dgtz = self.probes.get_digitizer(board_id)
            if dgtz is None:
                logger.error(f"Failed to get digitizer instance for board {board_id}")
                raise DriverError('')
            refused = None
            with self.probes.get_connection_lock(board_id):
                if dgtz.get_connected():
                    board_info = dgtz.get_info()
                    board["name"] = board_info["ModelName"]
                    board["chan"] = int(board_info["Channels"])
                    # Which register manual applies (utils/caen_families.py):
                    # the x724 legacy and current DPP-PHA differ.
                    board["amc_firmware"] = str(board_info.get("AMC_FirmwareRel", ""))
                    board["roc_firmware"] = str(board_info.get("ROC_FirmwareRel", ""))
                    from ...services.board_scanner import firmware_note
                    note = firmware_note(board["amc_firmware"])
                    if note:
                        logger.error(f"Board {board_id}: {note}")
                        refused = note
                    elif os.path.exists(settings_path(board)):
                        # Added again (moved to another link): its tuned file is kept;
                        # the board may hold defaults after a power cycle or a reset.
                        logger.info(f"Board {board_id}: keeping {settings_path(board)}")
                    elif board["dpp"] == "DPP-PHA":
                        dgtz.read_pha(settings_path(board))
                    elif board["dpp"] == "DPP-PSD":
                        dgtz.read_psd(settings_path(board))
                else:
                    logger.error(f"Board {board_id} not connected after creation")
                    refused = ''
            # Raised after the board's lock is let go: closing takes the same
            # (not re-entrant) lock, and inside it the request would hang for good.
            if refused is not None:
                raise DriverError(refused)
            # The board id goes into the board's own register (0xEF08).
            with BOARD_FILE_LOCK:
                config = read_settings_file(board, None)
                if "reg_EF08" in config["registers"]:
                    config["registers"]["reg_EF08"]["value"] = f"0x{int(board['id']):X}"
                write_settings_file(board, config)
            return board
        except Exception:
            self.probes.remove_board(board_id)
            raise

    def board_removed(self, board) -> None:
        self.probes.remove_board(str(board['id']))

    def attach(self, board) -> None:
        if not self.probes.add_board(board):
            logger.warning(f"Failed to create persistent connection for board {board['id']}")

    def ensure_settings(self, board) -> None:
        """A register file that is missing or empty is rebuilt: the defaults
        for a simulated board, else read from the board. A damaged one is set
        aside and its last good copy put back (utils/conf_files.py)."""
        from ...services import demo
        from ...utils.board_defaults import default_board_config
        if regs.has_registers(board):
            self._complete_settings(board)
            # Time stamps and energies recorded, whatever the file was given.
            regs.ensure_recording_bits(board)
            return
        board_id = str(board['id'])
        path = settings_path(board)
        logger.warning(f"Board {board_id} has no register configuration at {path}")
        try:
            if _test_flag() or demo.is_simulated(board):
                config = default_board_config(
                    name=board.get('name', 'V1730'), board_id=int(board['id']),
                    dpp=board.get('dpp', 'DPP-PSD'), channels=int(board.get('chan', 16)),
                    amc_firmware=board.get('amc_firmware'))
                write_settings_file(board, config)
                logger.info(f"Built the default {board.get('dpp', 'DPP-PSD')} configuration of simulated "
                            f"board {board_id} ({len(config['registers'])} registers)")
            elif self._read_registers_from_board(board):
                logger.info(f"Re-read register configuration for board {board_id} from the board")
                # Written by the board's library: its last good copy follows.
                data = read_settings_file(board, None)
                if data:
                    write_settings_file(board, data)
            else:
                logger.error(
                    f"Board {board_id} is configured but its registers could not be read — "
                    "the tuner and the CAEN dashboard will have nothing to show. "
                    "Check the connection, then remove and re-add the board.")
        except Exception as e:
            logger.error(f"Could not rebuild configuration for board {board_id}: {e}")

    def _complete_settings(self, board) -> None:
        """A file written by an older WebDAQ lacks registers the current list
        keeps (6.1's x724 file had no Pre Trigger): only those are read from
        the board and added; what the file has is never changed. Nothing
        missing: the board is not asked."""
        from ...services import demo
        missing = regs.missing_registers(board)
        if not missing or _test_flag() or demo.is_simulated(board):
            return
        board_id = str(board['id'])
        found = {}
        for address, name, channel in missing:
            value = self.probes.read_register(board_id, address)
            if value is not None and value != 0xFFFFFFFF:
                found[address] = (name, channel, value)
        added = regs.add_registers(board, found) if found else 0
        if added:
            logger.warning(f"Board {board_id}: its settings file lacked {len(missing)} registers of the "
                           f"current list; {added} read from the board and added "
                           f"({', '.join(f'0x{a:04X}' for a in sorted(found)[:8])}"
                           f"{', …' if len(found) > 8 else ''}). The others were left as they were.")
        if added < len(missing):
            logger.warning(f"Board {board_id}: {len(missing) - added} missing registers could not be read; "
                           f"tried again at the next start.")

    def _read_registers_from_board(self, board) -> bool:
        """Dump a connected board's registers to its file. False if unreachable."""
        board_id = str(board['id'])
        dgtz = self.probes.get_digitizer(board_id)
        if dgtz is None:
            return False
        lock = self.probes.get_connection_lock(board_id)
        try:
            if lock:
                lock.acquire()
            if not dgtz.get_connected():
                return False
            if board.get('dpp') == 'DPP-PHA':
                dgtz.read_pha(settings_path(board))
            else:
                dgtz.read_psd(settings_path(board))
        except Exception as e:
            logger.error(f"Reading registers from board {board_id} failed: {e}")
            return False
        finally:
            if lock:
                lock.release()
        # The dump says which firmware the board runs: keep it with the board,
        # the pages choose the register set from it.
        data = read_settings_file(board, None)
        amc = (data.get('dgtzs') or {}).get('AMCFirmware') if isinstance(data, dict) else None
        if amc and not board.get('amc_firmware'):
            board['amc_firmware'] = str(amc)
        return regs.has_registers(board)

    def probe(self, board) -> Dict[str, Any]:
        if _test_flag():
            return {'model': board.get('name', 'V1730'), 'channels': int(board.get('chan', 16))}
        board_id = str(board.get('id'))
        if not self.probes.is_connected(board_id):
            raise DriverError('The board does not answer.')
        # What it says of itself through the open probe connection (the scan
        # shows it for a board already added).
        info: Dict[str, Any] = {}
        dgtz, lock = self.probes.get_digitizer(board_id), self.probes.get_connection_lock(board_id)
        try:
            if dgtz is not None and lock is not None:
                with lock:
                    info = dgtz.get_info() or {} if dgtz.get_connected() else {}
        except Exception as e:
            logger.debug(f"Board {board_id}: no board info: {e}")
        return {'model': info.get('ModelName') or board.get('name'),
                'channels': int(info.get('Channels') or board.get('chan') or 0),
                'serial': str(info.get('SerialNumber', '') or ''),
                'adc_bits': int(info.get('ADC_NBits') or 0),
                'roc_firmware': str(info.get('ROC_FirmwareRel', '') or board.get('roc_firmware', '') or ''),
                'amc_firmware': str(info.get('AMC_FirmwareRel', '') or board.get('amc_firmware', '') or '')}

    def connected(self, board) -> bool:
        return self.probes.is_connected(str(board['id']))

    def reconnect(self, board) -> bool:
        return self.probes.refresh_board_connection(str(board['id']), board)

    def still_acquiring(self, board) -> Optional[bool]:
        """Bit 2 (Run) of the Acquisition Status register 0x8104, read through
        the probe connection: 1 = acquisition running, the front-panel RUN LED
        (UM5678 x725/x730 DPP-PHA p. 45, UM4380 x725/x730 DPP-PSD p. 48,
        UM6769 x724 DPP-PHA p. 50). None: the board does not answer."""
        if _test_flag():
            return False
        value = self.probes.read_register(str(board['id']), 0x8104)
        return None if value is None else bool(value & 0x4)

    def reset_board(self, board) -> bool:
        """Its connection closed and reopened, then a software reset
        (CAEN_DGTZ_Reset): the registers go back to their defaults until the
        next run start writes the board's settings file (caendaq's
        applyRegisterDump)."""
        return _test_flag() or (self.reconnect(board) and self.probes.reset(str(board['id'])))

    def release(self) -> None:
        """Close the probe connections so caendaq can open the boards for a
        run. Best-effort; a no-op when nothing is connected."""
        for board_id in self.probes.get_all_board_ids():
            dgtz = self.probes.get_digitizer(board_id)
            lock = self.probes.get_connection_lock(board_id)
            if dgtz is None:
                continue
            try:
                if lock:
                    with lock:
                        if dgtz.get_connected():
                            dgtz.close()
                elif dgtz.get_connected():
                    dgtz.close()
            except Exception as e:
                logger.warning(f"release_digitizers: board {board_id}: {e}")

    def reacquire(self, attempts: int = 3, delay: float = 1.0) -> Dict[str, bool]:
        """Reopen the probe connections after a run.

        Retries, because the first attempt right after a run routinely fails: the
        boards are closed by caendaq microseconds earlier and a CAEN link — an
        optical chain especially — is not always ready to be reopened that fast.
        Without the retry a single transient CommError left every board reading
        "Disconnected" on the dashboard for the rest of the session, since nothing
        else reopens them until the next run.

        Best-effort: a board that stays shut is logged, not raised. Returns
        {board_id: connected} so callers can say which ones came back.
        """
        results: Dict[str, bool] = {}
        for board_id in self.probes.get_all_board_ids():
            dgtz = self.probes.get_digitizer(board_id)
            lock = self.probes.get_connection_lock(board_id)
            if dgtz is None:
                continue
            tries = max(1, attempts)
            last_error: Optional[Exception] = None
            connected = False
            for attempt in range(tries):
                try:
                    if lock:
                        with lock:
                            if not dgtz.get_connected():
                                dgtz.open()
                            connected = dgtz.get_connected()
                    else:
                        if not dgtz.get_connected():
                            dgtz.open()
                        connected = dgtz.get_connected()
                    last_error = None
                except Exception as e:
                    last_error = e
                    connected = False
                # The retry hangs off the connection actually being back, not off
                # open() having raised: a board that comes back closed without an
                # error deserves the same second chance.
                if connected:
                    if attempt:
                        logger.info(f"reacquire_digitizers: board {board_id} reopened on attempt {attempt + 1}")
                    break
                logger.debug(f"reacquire_digitizers: board {board_id} attempt {attempt + 1}"
                             f"/{tries}: {last_error or 'still closed'}")
                if attempt < tries - 1:
                    time.sleep(delay)
            results[board_id] = connected
            if not connected:
                logger.warning(
                    f"reacquire_digitizers: board {board_id} did not reopen after {tries} attempts"
                    + (f": {last_error}" if last_error else "")
                    + " — it will show as disconnected until it is refreshed or a new run is started.")
        return results

    def cleanup(self) -> None:
        if self._probes is not None:
            self._probes.cleanup()

    # ── a run ────────────────────────────────────────────────────────────────

    def open(self, boards: List[Dict[str, Any]], run: RunContext) -> None:
        """Build a fresh DAQ and register every board.

        Synchronisation is NOT set here. It comes from each board's own
        Acquisition Control register (0x8100) in conf/<name>_<id>.json, as
        programmed from the CAEN dashboard: a board whose start mode is not
        "SW controlled" gets armed instead of started, and caendaq fires the
        software trigger on the master once every board is armed.
        """
        self.daq = None
        self._boards = []
        self._dual = {}
        self._keep_daq = False
        if self._caendaq is None:
            logger.error(
                "caendaq module not available — cannot configure acquisition. "
                f"Import failed with: {self._import_error or 'unknown'}. "
                "Build + install it into the env running the server "
                "(cmake -DCAENDAQ_BUILD_PYTHON=ON ...; see server/native/README.md).")
            raise DriverError('The caendaq module is not available (see the server log).')
        # caendaq would hang on it too, and a run start with it.
        from ...utils import dgtz as dgtz_module
        hung = dgtz_module.hung_links()
        for board in ([] if run.test_mode else boards):
            link = (_CONN_TYPE.get(board.get("link_type", "USB"), 0), int(board.get("link_num", 0)))
            if link in hung:
                raise DriverError(dgtz_module.hung_message(link, hung[link]))
        # The rates go where conf/stats.json says, in test mode too: the
        # simulated source's rates fill the rate trends of a test set-up.
        from ..acquisition import rate_target
        write = bool(run.write and run.raw)
        try:
            graphite_host, graphite_port, graphite_prefix = rate_target()
            self.daq = _construct_daq(self._caendaq, run.out_dir,
                                      run=int(run.run),
                                      max_file_bytes=int(run.max_file_bytes),
                                      write_header=True,
                                      graphite_host=graphite_host,
                                      graphite_port=graphite_port,
                                      graphite_prefix=graphite_prefix,
                                      stats_interval_ms=run.stats_interval_ms,
                                      stats_first_interval_ms=run.stats_first_interval_ms)
            # The board list is sorted by id, so add order == board index.
            for board in boards:
                regs.ensure_recording_bits(board)
                spec = dict(
                    name=str(board["name"]),
                    conn_type=_CONN_TYPE.get(board.get("link_type", "USB"), 0),
                    link=int(board.get("link_num", 0)),
                    # The board's node on its optical chain (0 behind a VME
                    # bridge or on USB): the same the probe opens.
                    node=board_node(board),
                    base=int(str(board.get("vme", "0")), 16),
                    config=settings_path(board),
                    mock=bool(run.test_mode),           # hardware-free source
                    decode=True,
                    write=write,
                    mock_waveforms=regs.waveforms_on(board),       # mock mirrors the real board
                    mock_dpp=str(board.get("dpp", "DPP-PSD")),     # mock emulates the board's firmware
                    mock_start_mode=regs.start_mode_of(board),     # mock reproduces the configured chain
                )
                dual = regs.dual_trace_on(board)
                if run.test_mode:
                    spec["mock_dual_trace"] = dual
                try:
                    idx = self.daq.add_board(**spec)
                except TypeError:
                    # A caendaq before 1.4.1 has no simulated dual trace.
                    spec.pop("mock_dual_trace", None)
                    idx = self.daq.add_board(**spec)
                if idx < 0:
                    logger.error(f"Failed to add board {board.get('id')} to caendaq")
                    # The boards added before it are let go with the DAQ.
                    self.daq = None
                    raise DriverError(f"Board {board.get('id')} could not be added to caendaq.")
                self._dual[str(board.get('id'))] = dual
            self._boards = list(boards)
        except DriverError:
            raise
        except Exception as e:
            logger.error(f"Error configuring acquisition: {e}")
            self.daq = None
            raise DriverError(f'The CAEN boards could not be configured: {e}')

    def start(self) -> None:
        if self.daq is None:
            raise DriverError(f'{self.label}: start() before open()')
        if not self.daq.start():
            logger.error("caendaq DAQ failed to start")
            raise DriverError('caendaq did not start.')
        self._silence = {}
        self._running = True
        self._keep_daq = True

    def stop(self) -> None:
        self._running = False
        if self.daq is not None and self.daq.stop() is False:
            raise DriverError('caendaq did not stop')

    def close(self) -> None:
        """The first close after a run that took data keeps its DAQ, whose
        spectra stay to be seen (caendaq closed the boards at its stop); any
        other drops it: after a failed start, before the probe connections
        reopen the boards, and at the next configure of any run."""
        if self._keep_daq:
            self._keep_daq = False
            return
        self.daq = None

    def is_running(self) -> bool:
        return self._running

    def connected_in_run(self, board_id: str) -> bool:
        # The FAIL flag says the board's buffer was full, not that it is gone;
        # read errors and nothing else do.
        return not any(self._not_answering(i) for i, b in enumerate(self._boards)
                       if self._running and str(b['id']) == str(board_id))

    # ── watching it ──────────────────────────────────────────────────────────

    def _not_answering(self, i: int) -> bool:
        """Read errors and no data, for _SILENT_AFTER_S. The FAIL flag cannot
        say it: it comes with the data. A board that is only quiet has no
        errors, and one error it got over is forgotten after as long."""
        try:
            buffers, errors = int(self.daq.buffers_read(i)), int(self.daq.comm_errors(i))
        except Exception:       # a caendaq without these counters
            return False
        now = time.monotonic()
        # (data blocks, errors, when the errors began, the last one)
        seen_buffers, seen_errors, since, last = self._silence.get(i, (buffers, errors, None, now))
        if buffers != seen_buffers:
            since = None
        elif errors != seen_errors:
            since, last = since or now, now
        elif since is not None and now - last >= self._SILENT_AFTER_S:
            since = None
        self._silence[i] = (buffers, errors, since, last)
        return since is not None and now - since >= self._SILENT_AFTER_S

    def health(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        if not self._running or self.daq is None:
            return out
        for i, b in enumerate(self._boards):
            try:
                n = int(self.daq.board_failures(i))
                out[str(b["id"])] = {"failed": n > 0, "failures": n,
                                     "not_answering": self._not_answering(i)}
            except Exception as e:
                logger.debug(f"board_health board {i}: {e}")
        return out

    def stats(self) -> List[Dict[str, Any]]:
        """Per board and channel: event/pileup/lost/satu rates per second and
        the file write rate. Empty when no run is going."""
        if not self._running or self.daq is None:
            return []
        try:
            boards = self.daq.stats()
        except Exception as e:
            logger.debug(f"stats() failed: {e}")
            return []
        for index, entry in enumerate(boards):
            # caendaq names a board by the id in its register (the 'bo_' of
            # the metric paths); the pages know it by its id in the list.
            if index < len(self._boards):
                entry["board_id"] = str(self._boards[index]["id"])
            self._scale_lost_rates(index, entry)
            self._add_energy_warnings(index, entry)
        return boards

    def _scale_lost_rates(self, index: int, entry: Dict[str, Any]) -> None:
        """The PHA "lost" flag is a scaler: the board raises it once every N lost
        triggers, N set per channel by DPP Algorithm Control 2 (0x1nA0)
        bits[17:16]. Rates of flags read as lost events would be N times low,
        so they are scaled here; the flag rate itself stays as lost_flag_rate.
        (Graphite receives caendaq's own, unscaled, figure.)"""
        cfg = self._boards[index] if index < len(self._boards) else {}
        if str(cfg.get("dpp", "")).upper() != "DPP-PHA":
            return
        per_channel = regs.lost_trigger_steps(cfg)
        for ch in entry.get("channels", []):
            # A channel missing from the dump runs with the power-on step.
            n = per_channel.get(int(ch.get("channel", -1)), regs.LOST_STEP[0])
            if n:
                ch["lost_flag_rate"] = ch.get("lost_rate", 0.0)
                ch["lost_rate"] = float(ch.get("lost_rate") or 0.0) * n
                ch["lost_per_flag"] = n

    def _add_energy_warnings(self, index: int, entry: Dict[str, Any]) -> None:
        """Flag channels whose energies are not usable, in their stats entry.

        Judged on the data, not on the registers: whatever combination of
        trapezoid rescaling, fine gain or gates causes it, a channel whose
        events come out with energy 0, or pinned at the top of the scale, has
        a spectrum that means nothing. The counts are over the whole run.
        """
        cfg = self._boards[index] if index < len(self._boards) else {}
        psd = str(cfg.get("dpp", "")).upper().endswith("PSD")
        for ch in entry.get("channels", []):
            try:
                n = int(self.daq.channel_events(index, int(ch["channel"])))
                spectrum = (self.daq.qlong if psd else self.daq.energy)(index, int(ch["channel"]))
            except Exception:
                continue
            warning = energy_warning(n, spectrum, psd)
            if warning:
                ch["energy_warning"] = warning

    def counters(self) -> Dict[str, Dict[str, Any]]:
        """Every readout counter caendaq keeps for each board this run,
        cumulative (a fresh caendaq.DAQ is built at every start). A counter
        missing from the installed build reads None."""
        out: Dict[str, Dict[str, Any]] = {}
        if not self._running or self.daq is None:
            return out
        for i, b in enumerate(self._boards):
            counters: Dict[str, Any] = {}
            for name in self._DIAGNOSTIC_COUNTERS:
                reader = getattr(self.daq, name, None)
                if reader is None:
                    counters[name] = None
                    continue
                try:
                    counters[name] = int(reader(i))
                except Exception as e:
                    logger.debug(f"board_diagnostics {name} board {i}: {e}")
                    counters[name] = None
            counters["failed"] = bool(counters.get("board_failures") or 0)
            counters["not_answering"] = self._not_answering(i)
            out[str(b["id"])] = counters
        return out

    def fail_meaning(self) -> str:
        """caendaq's own explanation of the board-FAIL flag, or ''."""
        try:
            return str(self._caendaq.board_fail_meaning())
        except Exception:
            return ""

    def writer_failure(self) -> Optional[float]:
        """When the run's data file stopped being written (a full disk, a file
        size limit, an I/O error); None when it did not, or when this caendaq
        cannot say (before 1.4.3). The run then takes no more data: caendaq
        stops every reader with the writer."""
        daq = self.daq
        failed = getattr(daq, 'writer_failed', None) if daq is not None else None
        if failed is None:
            return None
        try:
            if not failed():
                return None
            at = int(daq.writer_failed_at_ms()) if hasattr(daq, 'writer_failed_at_ms') else 0
        except Exception:
            return None
        return at / 1000.0 if at else time.time()

    def write_register(self, board_id: str, address: int, value: int) -> bool:
        """Between runs through the probe connection; during a run caendaq owns
        the board handles, so it is the only way to reach a register: it
        serialises the access against the board's reader thread. Whether a
        register may be moved mid-run is decided by the caller
        (utils/safe_registers.py)."""
        if not self._running:
            return self.probes.write_register(str(board_id), int(address), int(value))
        if self.daq is None:
            return False
        index = self._index(board_id)
        if index is None:
            logger.error(f"write_register: CAEN board {board_id} is not part of this run")
            return False
        try:
            return bool(self.daq.write_register(index, int(address), int(value)))
        except AttributeError:
            logger.error("The installed caendaq has no write_register(); rebuild it "
                         "from server/native/caendaq to write registers during a run.")
            return False
        except Exception as e:
            logger.error(f"write_register failed for board {board_id}: {e}")
            return False

    def set_graphite(self, host: str, port: int, prefix: str) -> None:
        if self.daq is not None:
            try:
                self.daq.set_graphite(str(host), int(port), str(prefix))
            except Exception as e:
                logger.warning(f"set_graphite failed: {e}")

    def set_stats_interval(self, interval_ms: int) -> None:
        if self.daq is None:
            return
        if not hasattr(self.daq, "set_stats_interval"):
            logger.warning("Installed caendaq has no set_stats_interval() — the setting is "
                           "saved and will apply to the next run once caendaq is rebuilt.")
            return
        try:
            self.daq.set_stats_interval(int(interval_ms))
        except Exception as e:
            logger.warning(f"set_stats_interval failed: {e}")

    def stats_interval(self) -> Optional[int]:
        if self.daq is None or not hasattr(self.daq, "stats_interval"):
            return None
        try:
            return int(self.daq.stats_interval())
        except Exception:
            return None

    # ── the coincidences ─────────────────────────────────────────────────────

    def hit_source(self, board_id: str) -> Optional[Dict[str, Any]]:
        daq, idx = self.daq, self._index(board_id)
        if idx is None or daq is None or not hasattr(daq, "take_hits"):
            return None
        board = self._boards[idx]
        lossless = _caen_lossless(daq)
        stalls = hasattr(daq, "hits_stalled")
        return dict(
            take=lambda: daq.take_hits(idx),
            dropped=lambda: daq.hits_dropped(idx),
            enable=lambda on: daq.enable_hits(idx, on),
            energy_bins=65536 if str(board.get("dpp", "")).upper().endswith("PSD") else 32768,
            skipped=lambda: daq.decode_dropped(idx),
            lossless=(lambda on: lossless(on, idx)) if lossless else None,
            stalled=(lambda: daq.hits_stalled(idx)) if stalls else None,
            untimed=(lambda: daq.hits_untimed(idx)) if hasattr(daq, "hits_untimed") else None)

    def lossless_hits_missing(self) -> Optional[str]:
        if self._caendaq is not None and hasattr(self._caendaq.DAQ, "hits_stalled"):
            return None
        return "CaenDAQ 1.4"

    def synchronised(self, board) -> bool:
        return regs.is_synchronised(board)

    def clock_domains(self, boards) -> Dict[str, str]:
        return regs.clock_domains(boards)

    # ── the screen ───────────────────────────────────────────────────────────

    def spectrum(self, board_id: str, channel: int, kind: str = 'energy', **classes) -> Optional[np.ndarray]:
        """classes: pileup= / saturated=, passed only to leave events out
        (spectra_by_event_class)."""
        idx = self._index(board_id, channel)
        if self.daq is None or idx is None:
            return None
        if kind == 'interval' and not hasattr(self.daq, 'interval'):
            raise _reinstall("has no time-between-hits histogram")
        getter = getattr(self.daq, kind, None)
        return getter(idx, int(channel), **classes) if getter is not None else None

    def waveform(self, board_id: str, channel: int, kind: str = 'any') -> Optional[np.ndarray]:
        idx = self._index(board_id, channel)
        if self.daq is None or idx is None:
            return None
        if kind and kind != 'any':
            if not hasattr(self.daq, 'waveform_of'):
                raise _reinstall("cannot pick waveforms by kind")
            return self.daq.waveform_of(idx, int(channel), kind)
        return self.daq.waveform(idx, int(channel))

    def trace(self, board_id: str, channel: int, which: str) -> Optional[np.ndarray]:
        """Trace 2 (dual trace) and the digital probes of the latest event
        with a trace (CaenDAQ 1.4.1)."""
        idx = self._index(board_id, channel)
        if self.daq is None or idx is None:
            return None
        if which == 'trace2':
            if not hasattr(self.daq, 'waveform2'):
                raise _reinstall("has no trace 2")
            return self.daq.waveform2(idx, int(channel))
        if not hasattr(self.daq, 'digital_probe'):
            raise _reinstall("has no digital probes")
        return self.daq.digital_probe(idx, int(channel), 1 if which == 'probe1' else 2)

    def events(self, board_id: str, channel: int) -> int:
        idx = self._index(board_id, channel)
        if self.daq is None or idx is None:
            return 0
        return int(self.daq.channel_events(idx, int(channel)))

    def dual_trace(self, board_id: str) -> bool:
        return bool(self._dual.get(str(board_id)))

    def psd_axes(self) -> Tuple[float, float]:
        return (float(self._caendaq.QLONG_MAX), 1.0)

    def psd_bins(self) -> Tuple[int, int]:
        return (int(self._caendaq.PSD_XBINS), int(self._caendaq.PSD_YBINS))

    def interval_bins_per_decade(self) -> int:
        return int(getattr(self._caendaq, "INTERVAL_BINS_PER_DECADE", 100) or 100)

    def waveforms_enabled(self, board) -> bool:
        return regs.waveforms_on(board)

    def set_waveforms(self, board, enabled: bool) -> bool:
        return regs.set_waveforms(board, enabled)

    # ── the record ───────────────────────────────────────────────────────────

    def board_info(self, board_id: str) -> Optional[Dict[str, Any]]:
        """Everything the CAEN API reports for a board of the run (model,
        serial, firmware, licence, the acquisition registers as read back)."""
        idx = self._index(board_id)
        if idx is None or self.daq is None:
            return None
        try:
            info = dict(self.daq.board_info(idx))
            info["board_id"] = str(board_id)
            info["board_index"] = idx
            return info
        except Exception as e:
            logger.debug(f"board_info({board_id}) failed: {e}")
            return None

    def library_versions(self) -> Dict[str, Any]:
        if self._caendaq is None:
            return {"caendaq": None, "caendaq_has_caen": None, "caendaq_import_error": self._import_error}
        # Older builds of the module predate HAS_CAEN.
        return {"caendaq": getattr(self._caendaq, "__version__", "unknown"),
                "caendaq_has_caen": bool(getattr(self._caendaq, "HAS_CAEN", False))}


def _caen_lossless(daq):
    """enable_hits(..., lossless=True) where the installed caendaq has it."""
    if not hasattr(daq, "hits_stalled"):
        return None
    return lambda on, i: daq.enable_hits(i, True, 0, bool(on))


def _link_key(board: Dict[str, Any]):
    try:
        vme = int(str(board.get('vme', '0') or '0'), 16)
    except ValueError:
        vme = 0
    return (board.get('link_type', 'USB'), str(board.get('link_num', 0)), board_node(board), vme)
