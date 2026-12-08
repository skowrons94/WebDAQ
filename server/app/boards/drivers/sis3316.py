"""
Struck SIS3316 boards, over Ethernet (UDP).

One ``sis3316daq.DAQ`` (server/native/sis3316daq, pure Python over UDP) holds
every SIS3316 of the board list. Unlike caendaq the DAQ object outlives the
run: an SIS3316 with VME FPGA firmware older than V3316-2008 answers only to
UDP port 0xE000, so one socket per PC can talk to it, and the same connection
serves the run, the settings page between runs (on-board histograms,
temperature, counters) and the board scan.

Board entry: {id, name: "SIS3316", chan: 16, dpp: "SIS3316", vendor: "sis3316",
link_type: "Ethernet", link_num: "<IP address>", vme: "0"}. Its settings file
(conf/<name>_<id>.json) is in sis3316daq's settings format, not CAEN registers.
"""

import json
import logging
import os
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ...core.fields import SettingField
from ...utils.board_files import BOARD_FILE_LOCK
from .base import (Capabilities, DaqDriver, DataFormat, DriverError, RunContext, read_settings_file,
                   settings_path, write_settings_file)

logger = logging.getLogger(__name__)

VENDOR = "sis3316"
DEFAULT_HOST = "192.168.1.100"
# Waveform length an SIS3316 gets when waveforms are switched on and it had
# none: the SIS3316 records raw samples per event or not at all.
DEFAULT_RAW_SAMPLES = 1000


def board_host(board: Dict[str, Any]) -> str:
    return str(board.get("link_num") or DEFAULT_HOST).strip()


class Sis3316Driver(DaqDriver):
    key = 'sis3316'
    label = 'Struck SIS3316'
    description = 'Struck SIS3316 16-channel digitizer over Ethernet (UDP)'
    default_channels = 16
    capabilities = Capabilities(time_between_hits=True, waveforms=True, waveform_switch=True,
                                online_settings=True)
    pages = ('sis3316',)
    # Started before a CAEN chain, which may wait for its start signal.
    start_order = 1
    publishes_rates = True
    connection_schema = (
        SettingField('link_num', 'IP address', 'text', DEFAULT_HOST),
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
        self._lock = threading.RLock()
        self._daq = None
        self._boards: List[Dict[str, Any]] = []      # in DAQ order (== local index)
        self._key: Tuple = ()
        self._running = False
        self._known: Dict[str, Dict[str, Any]] = {}  # the SIS3316 boards of the list
        self._run_ids: List[str] = []                # the boards of the last run
        self._notes: List[str] = []
        self._import_error = ""
        try:
            import sis3316daq
            self._mod = sis3316daq
            self.version = str(getattr(sis3316daq, '__version__', 'unknown'))
        except Exception as e:
            self._mod = None
            self.version = 'not installed'
            self._import_error = f"{type(e).__name__}: {e}"
            logger.error(f"sis3316daq could not be imported ({self._import_error}); "
                         "install it with: pip install -e server/native/sis3316daq")

    def _test_flag(self) -> bool:
        from ...services import demo
        return demo.test_flag()

    # ── settings files ───────────────────────────────────────────────────────

    def load_settings(self, board: Dict[str, Any]) -> Dict[str, Any]:
        data = read_settings_file(board, {})
        if not isinstance(data, dict):
            data = {}
        return data if self._mod is None else self._mod.apply_defaults(data)

    def save_settings(self, board: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
        """Validate (raises ValueError) and store a board's settings."""
        if self._mod is None:
            raise RuntimeError(f"sis3316daq is not available: {self._import_error}")
        clean = self._mod.validate(settings)
        write_settings_file(board, clean)
        return clean

    def ensure_settings(self, board: Dict[str, Any]) -> None:
        if not os.path.exists(settings_path(board)) and self._mod is not None:
            self.save_settings(board, self._mod.default_settings())

    # ── the board list ───────────────────────────────────────────────────────

    def new_board(self, request, boards) -> Dict[str, Any]:
        """Identified over the network before it is added (the mock stands in
        for it in test mode), so a wrong address is refused here."""
        board = dict(request)
        board.update({
            "name": "SIS3316", "chan": 16, "dpp": "SIS3316", "vendor": VENDOR,
            "link_type": "Ethernet", "vme": "0", "link_num": board_host(board),
        })
        try:
            info = self.identify(board)
        except Exception as e:
            self.forget(board['id'])
            logger.error(f"SIS3316 at {board['link_num']} did not answer: {e}")
            raise
        board["serial"] = info.get("serial")
        self._known[str(board['id'])] = board
        logger.info(f"SIS3316 serial {info.get('serial')} at {board['link_num']}")
        return board

    def attach(self, board) -> None:
        self._known[str(board['id'])] = board

    def board_removed(self, board) -> None:
        self._known.pop(str(board['id']), None)
        self.forget(board['id'])

    def probe(self, board) -> Dict[str, Any]:
        info = self.identify(board)
        return {'model': 'SIS3316', 'serial': info.get('serial'), 'channels': 16,
                'firmware': info.get('firmware')}

    def connected(self, board) -> bool:
        """It answers over UDP."""
        try:
            self.identify(board)
            return True
        except Exception as e:
            logger.debug(f"SIS3316 {board.get('id')} not reachable: {e}")
            return False

    # ── the one DAQ object ───────────────────────────────────────────────────

    def _sync(self, boards: List[Dict[str, Any]]) -> None:
        """(Re)build the DAQ when the SIS3316 board set changed. Stopped only."""
        if self._mod is None:
            raise RuntimeError(f"sis3316daq is not available: {self._import_error}")
        boards = sorted(boards, key=lambda b: int(b["id"]))
        key = tuple((int(b["id"]), board_host(b), str(b.get("name"))) for b in boards)
        if key == self._key and self._daq is not None:
            self._boards = boards
            return
        if self._running:
            raise RuntimeError("the SIS3316 board set cannot change while a run is running")
        if self._daq is not None:
            self._daq.close()
        daq = self._mod.DAQ(out_dir="data", run=0, write=False)
        for b in boards:
            daq.add_board(str(b.get("name", "SIS3316")), int(b["id"]), board_host(b),
                          self.load_settings(b), mock=self._test_flag())
        self._daq = daq
        self._boards = boards
        self._key = key

    def local_index(self, board_id: Any) -> Optional[int]:
        for i, b in enumerate(self._boards):
            if str(b["id"]) == str(board_id):
                return i
        return None

    def forget(self, board_id: Any) -> None:
        """Drop a board (closes the socket when it was the last one)."""
        with self._lock:
            if self._running:
                return
            rest = [b for b in self._boards if str(b["id"]) != str(board_id)]
            if len(rest) != len(self._boards):
                self._key = ()
                if rest:
                    self._sync(rest)
                elif self._daq is not None:
                    self._daq.close()
                    self._daq = None
                    self._boards = []

    def _index_for(self, board: Dict[str, Any]) -> int:
        with self._lock:
            if not self._running:
                boards = [b for bid, b in self._known.items() if bid != str(board["id"])]
                self._sync(boards + [board])
            idx = self.local_index(board["id"])
            if idx is None:
                raise RuntimeError(f"SIS3316 {board['id']} is not part of the running acquisition")
            return idx

    # ── idle / any-time access (the SIS3316 page) ────────────────────────────

    def identify(self, board: Dict[str, Any]) -> Dict[str, Any]:
        """Open the board if needed and return its identity and temperature."""
        idx = self._index_for(board)
        self._daq.connect(idx)
        return self._daq.board_info(idx)

    def onboard_histogram(self, board, channel: int, nbins: int):
        idx = self._index_for(board)
        return self._daq.onboard_histogram(idx, int(channel), int(nbins))

    def clear_onboard_histograms(self, board, channels=None) -> None:
        idx = self._index_for(board)
        self._daq.clear_onboard_histograms(idx, channels)

    def statistic_counters(self, board):
        idx = self._index_for(board)
        return self._daq.statistic_counters(idx)

    def scalers(self, board) -> Optional[Dict[str, Any]]:
        """Live time, run totals, temperature and counter inputs of the run
        going on (or the last one), or None before any run since the start."""
        idx = self._index_for(board)
        data = self._daq.scalers(idx) if hasattr(self._daq, "scalers") else None
        return data if data and data.get("started") else None

    def maw(self, board_id: Any, channel: int):
        """The last MAW (trapezoid) test trace of a channel, or None."""
        idx = self.local_index(board_id)
        if idx is None or self._daq is None:
            return None
        return self._daq.maw(idx, channel)

    def apply_settings(self, board: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
        """Validate, save and hand new settings to the DAQ. While running they
        take effect at the next bank swap; settings that would change the run
        file's layout raise ValueError instead."""
        if self._mod is None:
            raise RuntimeError(f"sis3316daq is not available: {self._import_error}")
        clean = self._mod.validate(settings)
        with self._lock:
            idx = self._index_for(board)
            self._daq.update_settings(idx, clean)
        self.save_settings(board, clean)
        if self._running:
            self._log_settings_change(board, clean)
        return clean

    SETTINGS_HISTORY_FILE = "settings_history.jsonl"

    def _log_settings_change(self, board: Dict[str, Any], settings: Dict[str, Any]) -> None:
        """Settings changed during a saved run go into its directory, with
        their time: the copy taken at the start no longer describes all of
        the data (register_history.jsonl does the same for CAEN boards)."""
        out_dir, write = getattr(self._daq, "out_dir", ""), getattr(self._daq, "write", False)
        if not write or not out_dir or not os.path.isdir(out_dir):
            return
        entry = {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "board": str(board.get("id")), "board_name": str(board.get("name")),
                 "settings": settings}
        try:
            with open(os.path.join(out_dir, self.SETTINGS_HISTORY_FILE), "a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            logger.warning(f"Could not log the SIS3316 settings change in {out_dir}: {e}")

    def waveforms_enabled(self, board) -> bool:
        return int(self.load_settings(board).get("board", {}).get("raw_samples", 0)) > 0

    def set_waveforms(self, board, enabled: bool) -> bool:
        """Its raw sample length, remembered while off. The length is fixed
        for a run (its files' waveform arrays have a fixed width)."""
        if self.is_running():
            raise DriverError('Waveforms of an SIS3316 are switched while stopped: '
                              'they record from the next run.')
        # Read and written under one lock: a settings save in between is not lost.
        with BOARD_FILE_LOCK:
            settings = self.load_settings(board)
            b = settings.setdefault("board", {})
            if enabled:
                if not int(b.get("raw_samples", 0)):
                    b["raw_samples"] = int(b.get("raw_samples_when_on", 0)) or DEFAULT_RAW_SAMPLES
            else:
                if int(b.get("raw_samples", 0)):
                    b["raw_samples_when_on"] = int(b["raw_samples"])
                b["raw_samples"] = 0
            self.save_settings(board, settings)
        return True

    # ── a run ────────────────────────────────────────────────────────────────

    def open(self, boards: List[Dict[str, Any]], run: RunContext) -> None:
        from ..acquisition import rate_target
        self._notes = []
        try:
            with self._lock:
                self._sync(boards)
                d = self._daq
                d.out_dir = run.out_dir
                d.run = int(run.run)
                d.write = bool(run.write and run.raw)
                d.max_file_bytes = int(run.max_file_bytes or 0)
                d.stats_interval_ms = max(100, int(run.stats_interval_ms))
                d.software = run.software
                d.set_graphite(*rate_target())
                for i, b in enumerate(self._boards):
                    d.update_settings(i, self.load_settings(b))
            self._run_ids = [str(b["id"]) for b in boards]
        except Exception as e:
            logger.error(f"SIS3316 configure failed: {e}")
            raise DriverError(f'The SIS3316 boards could not be configured: {e}')

    def start(self) -> None:
        if self._daq is None or not self._run_ids:
            raise DriverError(f'{self.label}: start() before open()')
        try:
            with self._lock:
                self._daq.start()
                self._running = True
        except Exception as e:
            logger.error(f"SIS3316 start failed: {e}")
            try:
                self._daq.stop()
            except Exception:
                pass
            raise DriverError(f'SIS3316 acquisition failed to start: {e}')

    def stop(self) -> None:
        """Stop the boards. Raises when they could not be stopped: that is an
        incomplete stop, and _running stays set, so _sync never rebuilds or
        closes a DAQ that may still be acquiring."""
        with self._lock:
            if self._daq is not None:
                try:
                    self._daq.stop()
                except Exception as e:
                    logger.error(f"SIS3316 stop failed: {e}")
                    # Running only if the boards really still are: a stop that
                    # disarmed them and then failed to close a file must not
                    # leave them marked running until the next start.
                    try:
                        self._running = bool(self._daq.is_running())
                    except Exception:
                        pass
                    raise RuntimeError(f"SIS3316 boards did not stop: {e}") from e
            self._running = False
        self._note_integrity()

    def _note_integrity(self) -> None:
        """When a board counted more (or fewer) hits than events were read,
        the saved run's notes say so: the files may be missing events, and the
        operator reading the run later will not look in the server log."""
        summary = getattr(self._daq, "run_summary", None) if self._daq is not None else None
        if not summary or not summary.get("write") or self._mod is None:
            return
        try:
            from sis3316daq.scalers import integrity_note
            note = integrity_note(summary)
        except Exception as e:
            logger.error(f"SIS3316 integrity check failed: {e}")
            return
        if note:
            logger.warning(f"Run {summary.get('run', 0)}: {note}")
            self._notes.append(note)

    def close(self) -> None:
        """Only a Force reset closes boards whose stop failed: the DAQ is let
        go of (rebuilt at the next run); otherwise it stays open between runs."""
        with self._lock:
            if not self._running:
                return
            self._running = False
            daq, self._daq, self._key = self._daq, None, ()
        if daq is not None:
            try:
                daq.close()
            except Exception as e:
                logger.error(f"SIS3316: letting go of boards that did not stop: {e}")

    def notes(self) -> List[str]:
        notes, self._notes = self._notes, []
        return notes

    def is_running(self) -> bool:
        return self._running

    def set_graphite(self, host: str, port: int, prefix: str) -> None:
        if self._daq is not None and prefix:
            self._daq.set_graphite(host, port, prefix)

    def set_stats_interval(self, interval_ms: int) -> None:
        if self._daq is not None:
            self._daq.stats_interval_ms = max(100, int(interval_ms))

    # ── watching it ──────────────────────────────────────────────────────────

    def stats(self) -> List[Dict[str, Any]]:
        if self._daq is None or not self._running:
            return []
        return self._daq.stats()

    def counters(self) -> Dict[str, Dict[str, Any]]:
        if self._daq is None or not self._running:
            return {}
        return {str(k): v for k, v in self._daq.diagnostics().items()}

    def health(self) -> Dict[str, Dict[str, Any]]:
        return {bid: {"failed": bool(d["failed"]), "failures": int(d["board_failures"])}
                for bid, d in self.counters().items()}

    # ── the screen ───────────────────────────────────────────────────────────

    def _run_index(self, board_id: Any, channel: int) -> Optional[int]:
        if str(board_id) not in self._run_ids or not 0 <= int(channel) < self.default_channels:
            return None
        return self.local_index(board_id)

    def spectrum(self, board_id: str, channel: int, kind: str = 'energy', **classes) -> Optional[np.ndarray]:
        """Filled in one piece: no event classes."""
        idx = self._run_index(board_id, channel)
        if self._daq is None or idx is None:
            return None
        if kind == "energy":
            return self._daq.energy(idx, int(channel))
        if kind == "interval" and hasattr(self._daq, "interval"):
            return self._daq.interval(idx, int(channel))
        return None

    def waveform(self, board_id: str, channel: int, kind: str = 'any') -> Optional[np.ndarray]:
        idx = self._run_index(board_id, channel)
        if self._daq is None or idx is None:
            return None
        return self._daq.waveform(idx, int(channel), kind or 'any')

    def events(self, board_id: str, channel: int) -> int:
        # The SIS3316 keeps no count apart from its spectra.
        spectrum = self.spectrum(board_id, channel, 'energy')
        return int(spectrum.sum()) if spectrum is not None and len(spectrum) else 0

    # ── the coincidences ─────────────────────────────────────────────────────

    def hit_source(self, board_id: str) -> Optional[Dict[str, Any]]:
        idx = self.local_index(board_id)
        daq = self._daq
        if str(board_id) not in self._run_ids or idx is None or daq is None or not hasattr(daq, "take_hits"):
            return None
        stalls = hasattr(daq, "hits_stalled")
        return dict(
            take=lambda: daq.take_hits(idx),
            dropped=lambda: daq.hits_dropped(idx),
            enable=lambda on: daq.enable_hits(idx, on),
            energy_bins=int(daq.boards[idx].spectra.shape[1]),
            lossless=(lambda on: daq.enable_hits(idx, True, lossless=bool(on))) if stalls else None,
            stalled=(lambda: daq.hits_stalled(idx)) if stalls else None,
            untimed=(lambda: daq.hits_untimed(idx)) if hasattr(daq, "hits_untimed") else None)

    def lossless_hits_missing(self) -> Optional[str]:
        try:
            from sis3316daq import DAQ as SisDAQ
            return None if hasattr(SisDAQ, "hits_stalled") else "a newer SisDAQ"
        except Exception:
            return "SisDAQ"

    # ── the record ───────────────────────────────────────────────────────────

    def board_info(self, board_id: Any) -> Optional[Dict[str, Any]]:
        idx = self.local_index(board_id)
        if str(board_id) not in self._run_ids or idx is None or self._daq is None:
            return None
        try:
            info = self._daq.board_info(idx)
        except Exception as e:
            logger.debug(f"SIS3316 board_info({board_id}) failed: {e}")
            return None
        info["vendor"] = VENDOR
        info["board_id"] = str(board_id)
        info["settings"] = self._daq.boards[idx].settings
        return info

    def library_versions(self) -> Dict[str, Any]:
        version = getattr(self._mod, "__version__", None) if self._mod is not None else None
        return {"sis3316daq": version} if version else {}
