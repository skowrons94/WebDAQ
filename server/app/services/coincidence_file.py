"""
The coincidence file: the hits that made the run's coincidences, grouped into
events, readable in three lines.

The Coincidences page writes it when a gate has "Write to file" on (see
services/coincidences.py for what passes a gate). It sits next to the raw
data, or replaces it when the run files are set to coincidences only:

    run_<N>_coinc.wdqc            (_0001, _0002 ... when a new part starts)

    line 1   the ASCII text  WDQC1
    line 2   one line of JSON (UTF-8): boards, gates, calibrations (below)
    then     fixed 32-byte little-endian records, one per hit, until the end:

             offset  type      field
             0       uint64    event        the same for every hit of one event;
                                            events follow each other in time
             8       int64     time_ps      the board's time stamp, as recorded
             16      float32   energy_kev   calibrated energy, NaN if the
                                            channel had no calibration
             20      uint16    energy       ADC channel (PSD: the long charge)
             22      uint16    energy_short PSD short charge, 0 otherwise
             24      uint16    gates        bit i: the hit passed header gates[i]
             26      uint8     board        index into header "boards"
             27      uint8     channel
             28      uint8     flags        bit 0 pile-up, bit 1 saturated,
                                            bit 2 the board lost triggers
             29      3 bytes   (zero)

An event is the hits of every accepted coincidence of the written gates;
coincidences that overlap in time are one event, and each hit is written once
with the bits of all the gates it took part in. Within an event the hits are
in time order after the time offsets of the header (time_ps + offsets_ns).

The header has: "format" ("webdaq-coincidences"), "version" (1), "run",
"part", "created", "software", "boards" (index, id, name, dpp), "gates" (bit,
the gate as configured), "offsets_ns" ('board:channel' -> ns, already applied
to the event order, not to time_ps), "calibrations" ('board:channel' ->
[offset, slope] keV), "raw_data" (whether the full raw files were written as
well), "simulated", and "record" (the fields above). A change of the gates,
the time offsets or a calibration during the run starts a new part, whose
header describes it.

Reading it needs numpy and nothing of WebDAQ:

    import json, numpy as np
    with open(path, 'rb') as f:
        assert f.readline().strip() == b'WDQC1'
        header = json.loads(f.readline())
        hits = np.fromfile(f, dtype=RECORD_DTYPE)     # the dtype below

`read_coincidence_file` below is the same, with the checks.
"""

import glob
import json
import os
import re
import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

MAGIC = b"WDQC1"
FORMAT_NAME = "webdaq-coincidences"
FORMAT_VERSION = 1
EXTENSION = ".wdqc"
MEDIA_TYPE = "application/x-webdaq-coincidences"

RECORD_DTYPE = np.dtype([
    ("event", "<u8"),
    ("time_ps", "<i8"),
    ("energy_kev", "<f4"),
    ("energy", "<u2"),
    ("energy_short", "<u2"),
    ("gates", "<u2"),
    ("board", "u1"),
    ("channel", "u1"),
    ("flags", "u1"),
    ("reserved", "u1", (3,)),
])
assert RECORD_DTYPE.itemsize == 32

RECORD_FIELDS = [
    {"name": "event", "type": "uint64"},
    {"name": "time_ps", "type": "int64", "unit": "ps"},
    {"name": "energy_kev", "type": "float32", "unit": "keV"},
    {"name": "energy", "type": "uint16", "unit": "ADC channel"},
    {"name": "energy_short", "type": "uint16", "unit": "ADC channel"},
    {"name": "gates", "type": "uint16", "bits": "header gates[i].bit"},
    {"name": "board", "type": "uint8", "meaning": "index into header boards"},
    {"name": "channel", "type": "uint8"},
    {"name": "flags", "type": "uint8", "bits": {"0": "pile-up", "1": "saturated", "2": "lost triggers"}},
    {"name": "reserved", "type": "uint8[3]"},
]

DESCRIPTION = (
    "WebDAQ coincidences: the text line \"WDQC1\", one line of JSON describing boards, gates "
    "and calibrations, then 32-byte little-endian hit records grouped by event number.")


# How often a flush also forces the data onto the disk.
SYNC_EVERY_S = 10.0


def file_name(run: int, part: int = 0) -> str:
    """run_<N>_coinc[_<part>].wdqc"""
    tail = f"_{part:04d}" if part else ""
    return f"run_{int(run)}_coinc{tail}{EXTENSION}"


def is_coincidence_file(name: str) -> bool:
    return name.lower().endswith(EXTENSION)


class CoincidenceFileWriter:
    """Writes one run's coincidence events. Events are only ever written
    whole: a new part (size limit, or new settings) starts between two
    batches, never inside an event."""

    def __init__(self, directory: str, run: int, header: Dict[str, Any], max_file_bytes: int = 0):
        self.directory = directory
        self.run = int(run)
        self._max = max(0, int(max_file_bytes or 0))
        self._lock = threading.Lock()
        self._file = None
        self._part = -1
        self._written = 0
        self.bytes_written = 0
        self.events_written = 0
        self.hits_written = 0
        self.paths: List[str] = []
        self._header: Dict[str, Any] = {}
        self._synced = time.monotonic()
        self._new_part(header)

    def _new_part(self, header: Dict[str, Any]) -> None:
        # The new part is opened (and its header written) before the old one
        # is closed: if it cannot be, the run goes on writing the old part
        # rather than losing everything after this point.
        part = self._part + 1
        os.makedirs(self.directory, exist_ok=True)
        full = dict(header)
        full.update({"format": FORMAT_NAME, "version": FORMAT_VERSION, "run": self.run,
                     "part": part, "time_unit": "ps", "record": RECORD_FIELDS})
        full.setdefault("created", datetime.now().astimezone().isoformat(timespec="seconds"))
        path = os.path.join(self.directory, file_name(self.run, part))
        start = MAGIC + b"\n" + json.dumps(full, ensure_ascii=False).encode("utf-8") + b"\n"
        new_file = open(path, "wb")
        try:
            new_file.write(start)
        except Exception:
            new_file.close()
            raise
        if self._file is not None:
            try:
                self._sync(self._file)
                self._file.close()
            except Exception as e:
                logger.warning(f"Coincidence file: closing part {self._part} failed: {e}")
        self._file = new_file
        self._part = part
        self._header = dict(header)
        self._written = len(start)
        self.bytes_written += len(start)
        self.paths.append(path)

    @staticmethod
    def _sync(f) -> None:
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass

    @property
    def header(self) -> Dict[str, Any]:
        return dict(self._header)

    def new_settings(self, header: Dict[str, Any]) -> None:
        """The gates, offsets or calibrations changed: what follows goes to a
        new part with a header that describes it (nothing if unchanged)."""
        with self._lock:
            if self._file is None or header == self._header:
                return
            created = dict(header)
            created["created"] = datetime.now().astimezone().isoformat(timespec="seconds")
            self._new_part(created)
            self._header = dict(header)

    def write(self, records: np.ndarray) -> None:
        """Append whole events (records sorted by event number)."""
        if records is None or not len(records):
            return
        data = np.ascontiguousarray(records, dtype=RECORD_DTYPE).tobytes()
        with self._lock:
            if self._file is None:
                return
            if self._max and self._written + len(data) > self._max and self._written > 4096:
                try:
                    self._new_part(self._header)
                except Exception as e:
                    # Keep writing the part that is open: a full part beats a
                    # lost run.
                    logger.error(f"Coincidence file: a new part could not be opened: {e}")
            start = self._file.tell()
            try:
                self._file.write(data)
                self._file.flush()
            except Exception:
                # A write cut short (disk full) would leave half a record, and
                # everything after it read misaligned: go back to the last
                # whole batch.
                try:
                    self._file.seek(start)
                    self._file.truncate(start)
                except Exception as e:
                    logger.error(f"Coincidence file: could not cut back to the last whole batch: {e}")
                raise
            self._written += len(data)
            self.bytes_written += len(data)
            self.hits_written += len(records)
            self.events_written += int(np.count_nonzero(np.diff(records["event"].astype(np.int64)))) + 1

    def flush(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.flush()
                # On the disk now and then, not only in the system's cache:
                # a power cut then loses seconds, not the run.
                now = time.monotonic()
                if now - self._synced >= SYNC_EVERY_S:
                    self._synced = now
                    self._sync(self._file)

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                try:
                    self._sync(self._file)
                    self._file.close()
                finally:
                    self._file = None


def read_coincidence_file(path: str, complete: bool = True) -> Tuple[Dict[str, Any], np.ndarray]:
    """(header, hits) of one coincidence file. A file cut short in the middle
    of a record (a run that was killed) gives the whole records before it;
    the last event may then miss hits, and is dropped when it might.
    `complete=False`: the run did not end properly (no summary was written),
    so the last event may be incomplete even when the file ends on a record
    boundary: it is dropped too."""
    with open(path, "rb") as f:
        if f.readline().strip() != MAGIC:
            raise ValueError(f"{path} is not a WebDAQ coincidence file (it does not start with WDQC1)")
        try:
            header = json.loads(f.readline().decode("utf-8"))
        except ValueError:
            raise ValueError(f"{path}: the header line is not JSON")
        data = f.read()
    cut = len(data) % RECORD_DTYPE.itemsize
    hits = np.frombuffer(data[:len(data) - cut], dtype=RECORD_DTYPE).copy()
    if (cut or not complete) and hits.size:
        # The record that was being written belonged to the last event, or
        # started the next one: either way the last event may be incomplete.
        last = hits["event"][-1]
        hits = hits[hits["event"] != last]
    return header, hits


def run_parts(directory: str, run: int) -> List[str]:
    """The coincidence files of a run, in part order."""
    def part(p: str) -> int:
        m = re.search(r"_coinc(?:_(\d+))?\.wdqc$", p)
        return int(m.group(1) or 0) if m else 0
    return sorted(glob.glob(os.path.join(directory, f"run_{int(run)}_coinc*{EXTENSION}")), key=part)


def corrected_times(header: Dict[str, Any], hits: np.ndarray) -> np.ndarray:
    """time_ps with the header's time offsets applied: the times the gates used."""
    t = hits["time_ps"].astype(np.int64).copy()
    boards = {int(b["index"]): str(b["id"]) for b in header.get("boards", [])}
    for k, ns in (header.get("offsets_ns") or {}).items():
        bid, _, ch = k.rpartition(":")
        idx = [i for i, b in boards.items() if b == bid]
        if not idx:
            continue
        sel = (hits["board"] == idx[0]) & (hits["channel"] == int(ch))
        t[sel] += int(round(float(ns) * 1000))
    return t


def events(hits: np.ndarray) -> Iterator[np.ndarray]:
    """The hits of each event in turn."""
    if hits.size == 0:
        return
    cuts = np.flatnonzero(np.diff(hits["event"].astype(np.int64))) + 1
    for chunk in np.split(hits, cuts):
        yield chunk


def describe(header: Dict[str, Any]) -> str:
    """One line per gate, for a log or a listing."""
    out = []
    for g in header.get("gates", []):
        out.append(f"bit {g.get('bit')}: {g.get('name') or g.get('id')}")
    return "; ".join(out)


# ───────────────────────────────────────────────────────────── to ROOT

ROOT_TREE = "Data"
_CHUNK_HITS = 1_000_000


def _board_number(board: Dict[str, Any]) -> int:
    """The Board branch holds the board id, as RUReader's trees do: the
    Analysis page finds each board's calibration file by it."""
    try:
        return int(str(board["id"]))
    except (KeyError, ValueError):
        return int(board.get("index", 0))


def to_root(paths: List[str], output: str) -> Dict[str, Any]:
    """Convert a run's coincidence files to a ROOT file with uproot, in the
    layout the Analysis page reads (tree Data with Board, Channel, Timestamp
    in ps and Energy; TimestampUnit "ps"), plus the columns only this file
    has: Event, EnergyShort, EnergyKeV, Gates, Flags. Returns a summary."""
    import uproot

    if not paths:
        raise ValueError("No coincidence file to convert")
    branches = {"Event": np.uint64, "Board": np.int32, "Channel": np.int32, "Timestamp": np.int64,
                "Energy": np.uint16, "EnergyShort": np.uint16, "EnergyKeV": np.float32,
                "Gates": np.uint16, "Flags": np.uint8}
    tmp = output + ".part"
    try:
        return _to_root(paths, output, tmp, branches, uproot)
    except BaseException:
        # Nothing half-written is left behind for the next conversion to trip on.
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _to_root(paths, output, tmp, branches, uproot) -> Dict[str, Any]:
    hits = events = 0
    gates: Dict[str, Any] = {}
    boards_desc: Dict[int, str] = {}
    with uproot.recreate(tmp) as out:
        out["TimestampUnit"] = "ps"
        tree = out.mktree(ROOT_TREE, branches, title="WebDAQ coincidence events")
        for path in paths:
            header, recs = read_coincidence_file(path)
            numbers = np.zeros(256, np.int32)
            for b in header.get("boards", []):
                numbers[int(b["index"])] = _board_number(b)
                boards_desc[_board_number(b)] = f"{_board_number(b)}:{b.get('name', '')}:{b.get('dpp', '')}"
            for g in header.get("gates", []):
                gates[str(g.get("bit"))] = g.get("name") or g.get("id")
            for i in range(0, recs.size, _CHUNK_HITS):
                r = recs[i:i + _CHUNK_HITS]
                tree.extend({"Event": r["event"], "Board": numbers[r["board"]],
                             "Channel": r["channel"].astype(np.int32), "Timestamp": r["time_ps"],
                             "Energy": r["energy"], "EnergyShort": r["energy_short"],
                             "EnergyKeV": r["energy_kev"], "Gates": r["gates"], "Flags": r["flags"]})
            hits += int(recs.size)
            if recs.size:
                events += int(np.count_nonzero(np.diff(recs["event"].astype(np.int64)))) + 1
        out["Boards"] = ";".join(boards_desc[k] for k in sorted(boards_desc))
        out["Gates"] = json.dumps(gates)
        out["Source"] = "WebDAQ coincidence file (" + ", ".join(os.path.basename(p) for p in paths) + ")"
    os.replace(tmp, output)
    return {"hits": hits, "events": events, "output": output}
