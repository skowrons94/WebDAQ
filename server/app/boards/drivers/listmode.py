"""
The WebDAQ list-mode file: one record per event, readable in three lines.

A driver built on EventDriver (boards/drivers/base.py) writes the events of a
saved run in this format, whatever the hardware: the demo boards, the example
driver, a laboratory's own digitizer. It is deliberately the simplest thing
that keeps the data usable without this program:

    line 1   the ASCII text  WDLM1
    line 2   one line of JSON (UTF-8): what the records mean (below)
    then     fixed 16-byte little-endian records until the end of the file:

             offset  type     field
             0       uint64   timestamp, in the header's "time_unit" (ns),
                              counted from the header's "time_origin"
             8       uint16   channel
             10      uint16   flags: bit 0 pile-up, bit 1 saturated
             12      uint32   energy, in ADC channels (0 .. energy_bins - 1)

The header says: "format" ("webdaq-listmode"), "version" (1), "run", "board"
(the board's id), "board_name", "driver", "driver_version", "channels",
"energy_bins", "time_unit" ("ns"), "time_origin" (ISO 8601 with the UTC
offset: when timestamp 0 was), "record" (the fields and their types, as
above), "part" (0, 1, ... when the size limit split the run into several
files; every part has the full header) and "simulated" (true when the events
were generated, not measured).

Reading it needs numpy and nothing of WebDAQ:

    import json, numpy as np
    with open(path, 'rb') as f:
        assert f.readline().strip() == b'WDLM1'
        header = json.loads(f.readline())
        events = np.fromfile(f, dtype=[('timestamp', '<u8'), ('channel', '<u2'),
                                       ('flags', '<u2'), ('energy', '<u4')])

`read_list_mode` below is the same, with the checks.
"""

import json
import os
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

MAGIC = b'WDLM1'
FORMAT_NAME = 'webdaq-listmode'
FORMAT_VERSION = 1
EXTENSION = '.wdlm'
MEDIA_TYPE = 'application/x-webdaq-listmode'

FLAG_PILEUP = 1
FLAG_SATURATED = 2

RECORD_DTYPE = np.dtype([('timestamp', '<u8'), ('channel', '<u2'),
                         ('flags', '<u2'), ('energy', '<u4')])
RECORD_FIELDS = [
    {'name': 'timestamp', 'type': 'uint64', 'unit': 'ns'},
    {'name': 'channel', 'type': 'uint16'},
    {'name': 'flags', 'type': 'uint16', 'bits': {'0': 'pile-up', '1': 'saturated'}},
    {'name': 'energy', 'type': 'uint32', 'unit': 'ADC channel'},
]

DESCRIPTION = (
    'WebDAQ list-mode events: the text line "WDLM1", one line of JSON describing the '
    'records, then 16-byte little-endian records (uint64 timestamp in ns, uint16 channel, '
    'uint16 flags, uint32 energy in ADC channels).')


def events_array(timestamps: Any, channels: Any, energies: Any, flags: Any = None) -> np.ndarray:
    """Events as the record array the rest works with, from one column each.
    A single channel number (or flag word) serves every event."""
    timestamps = np.atleast_1d(np.asarray(timestamps))
    out = np.zeros(len(timestamps), dtype=RECORD_DTYPE)
    out['timestamp'] = timestamps
    out['channel'] = channels
    out['energy'] = energies
    if flags is not None:
        out['flags'] = flags
    return out


def _columns(events: tuple) -> bool:
    """Whether a 3- or 4-tuple is (timestamps, channels, energies[, flags])
    columns rather than 3 or 4 event rows. Rows are tuples of numbers (or a
    tuple of short lists of differing meaning); columns are arrays or lists,
    all of one length."""
    if any(np.isscalar(column) for column in events):
        return False
    if any(isinstance(column, tuple) for column in events):
        return False                    # (t, ch, e) rows, as read() usually yields them
    try:
        lengths = {len(column) for column in events}
    except TypeError:
        return False
    return len(lengths) == 1


def as_events(events: Any) -> Optional[np.ndarray]:
    """Whatever a driver's read() returned, as a record array: such an array,
    a (timestamps, channels, energies[, flags]) tuple of columns, or a list of
    (timestamp, channel, energy[, flags]) rows. None or nothing gives None.
    ValueError says what was wrong, in words for the driver's author."""
    if events is None:
        return None
    if isinstance(events, np.ndarray) and events.dtype == RECORD_DTYPE:
        return events if len(events) else None
    if isinstance(events, tuple) and len(events) in (3, 4) and _columns(events):
        return events_array(*events) if len(events[0]) else None
    try:
        rows = list(events)
    except TypeError:
        raise ValueError(f'read() must return events, not {type(events).__name__}')
    if not rows:
        return None
    try:
        table = np.asarray(rows, dtype=np.int64)
    except (TypeError, ValueError):
        raise ValueError('read() returned rows that are not (timestamp, channel, energy[, flags])')
    if table.ndim != 2 or table.shape[1] not in (3, 4):
        raise ValueError('read() returned rows that are not (timestamp, channel, energy[, flags])')
    if (table < 0).any():
        raise ValueError('read() returned a negative timestamp, channel or energy')
    return events_array(table[:, 0], table[:, 1], table[:, 2],
                        table[:, 3] if table.shape[1] == 4 else None)


def file_name(run: int, board_name: str, board_id: Any, part: int = 0) -> str:
    """run_<N>_<board name>_<board id>[_<part>].wdlm"""
    tail = f'_{part:04d}' if part else ''
    return f'run_{int(run)}_{board_name}_{board_id}{tail}{EXTENSION}'


class ListModeWriter:
    """Writes one board's events of one run; a new part when a file reaches
    the size limit. Thread-safe: the reader thread writes, a stop closes."""

    def __init__(self, directory: str, header: Dict[str, Any], max_file_bytes: int = 0):
        self.directory = directory
        self._header = dict(header)
        self._header.update({'format': FORMAT_NAME, 'version': FORMAT_VERSION,
                             'time_unit': 'ns', 'record': RECORD_FIELDS})
        self._header.setdefault('time_origin', datetime.now().astimezone().isoformat())
        self._max = max(0, int(max_file_bytes or 0))
        self._lock = threading.Lock()
        self._file = None
        self._part = 0
        self._written = 0
        self.bytes_written = 0
        self.paths: List[str] = []
        self._open()

    def _open(self) -> None:
        os.makedirs(self.directory, exist_ok=True)
        header = dict(self._header, part=self._part)
        path = os.path.join(self.directory, file_name(
            header.get('run', 0), header.get('board_name', 'board'), header.get('board', 0), self._part))
        self._file = open(path, 'wb')
        start = MAGIC + b'\n' + json.dumps(header, ensure_ascii=False).encode('utf-8') + b'\n'
        self._file.write(start)
        self._written = len(start)
        self.bytes_written += len(start)
        self.paths.append(path)

    def write(self, events: np.ndarray) -> None:
        if events is None or not len(events):
            return
        data = np.ascontiguousarray(events, dtype=RECORD_DTYPE).tobytes()
        with self._lock:
            if self._file is None:
                return
            if self._max and self._written + len(data) > self._max and self._written > 4096:
                self._file.close()
                self._part += 1
                self._open()
            self._file.write(data)
            self._written += len(data)
            self.bytes_written += len(data)

    def flush(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.flush()

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                try:
                    self._file.close()
                finally:
                    self._file = None


def read_list_mode(path: str) -> Tuple[Dict[str, Any], np.ndarray]:
    """(header, events) of one list-mode file. A file cut short in the middle
    of a record (a run that was killed) gives the whole records before it."""
    with open(path, 'rb') as f:
        if f.readline().strip() != MAGIC:
            raise ValueError(f'{path} is not a WebDAQ list-mode file (it does not start with WDLM1)')
        try:
            header = json.loads(f.readline().decode('utf-8'))
        except ValueError:
            raise ValueError(f'{path}: the header line is not JSON')
        data = f.read()
    whole = len(data) - len(data) % RECORD_DTYPE.itemsize
    return header, np.frombuffer(data[:whole], dtype=RECORD_DTYPE).copy()


_CHUNK = 1_000_000


def to_root(paths: List[str], output: str) -> Dict[str, Any]:
    """Convert a run's list-mode files to a ROOT file with uproot, in the
    layout the Analysis page reads (tree Data with Board, Channel, Timestamp
    in ps and Energy; TimestampUnit "ps"), plus Flags. Written to output.part
    and renamed when complete. Returns a summary."""
    import uproot

    if not paths:
        raise ValueError('No list-mode file to convert')
    tmp = output + '.part'
    events = 0
    boards = set()
    try:
        with uproot.recreate(tmp) as out:
            out['TimestampUnit'] = 'ps'
            tree = out.mktree('Data', {'Board': np.int32, 'Channel': np.int32, 'Timestamp': np.int64,
                                       'Energy': np.uint32, 'Flags': np.uint16},
                              title='WebDAQ list-mode events')
            for path in sorted(paths):
                header, records = read_list_mode(path)
                if header.get('time_unit', 'ns') != 'ns':
                    raise ValueError(f'{os.path.basename(path)}: time unit {header.get("time_unit")!r} is not ns')
                board = int(header.get('board', 0) or 0)
                boards.add(board)
                for i in range(0, records.size, _CHUNK):
                    r = records[i:i + _CHUNK]
                    tree.extend({'Board': np.full(r.size, board, np.int32),
                                 'Channel': r['channel'].astype(np.int32),
                                 'Timestamp': (r['timestamp'].astype(np.int64) * 1000),
                                 'Energy': r['energy'], 'Flags': r['flags']})
                events += int(records.size)
        os.replace(tmp, output)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return {'events': events, 'files': len(paths), 'boards': sorted(boards)}
