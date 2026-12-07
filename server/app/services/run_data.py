"""
Read-side access to completed runs.

Everything a finished run left on disk lives under ``data/run<N>/``:

    run_<N>_0000.caendat    the raw CAEN data (one unified file per board set)
    <board>_<id>.json       the register dump each board ran with
    current.txt             the beam current logged during the run
    stats.csv               the monitored metrics sampled during the run
    roi_history.csv         the ROI counts against the charge (services/roi_history.py)
    metadata.json           the run record written at stop

This module turns that directory into something the Data dashboard can show:
the file inventory, the current as a time series, the integrated charge, and
the RUReader conversion to ROOT. It only reads (and writes ROOT output); the
acquisition path is untouched.
"""

import logging
import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from ..utils import platform_hints

logger = logging.getLogger(__name__)

DATA_DIR = "data"
CURRENT_FILE = "current.txt"
STATS_FILE = "stats.csv"
ROI_HISTORY_FILE = "roi_history.csv"   # services/roi_history.py
METADATA_FILE = "metadata.json"
CRATE_FILE = "ro-crate-metadata.json"   # services/ro_crate.py

# The converter installed by install.sh. Overridable for unusual setups.
RUREADER_BIN = os.getenv("RUREADER_BIN", "RUReader")

# Optional environment prefix (e.g. a conda env) whose bin/ is prepended to the
# converter's PATH. Needed when RUReader was built against a ROOT living in a
# different environment from the one the server runs in — see _annotate_log.
RUREADER_ENV_PREFIX = os.getenv("RUREADER_ENV_PREFIX", "")

# ROOT's interpreter probes the compiler it was built with to find the C++
# standard headers. When that compiler is not on PATH it prints this and carries
# on; RUReader only uses compiled ROOT I/O, so the conversion still completes.
_CLING_SIGNATURE = "cannot extract standard library include paths"


def run_dir(run_number: int) -> str:
    return os.path.join(DATA_DIR, f"run{int(run_number)}")


def converted_root(files: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The ROOT files of the run's own conversion: not run<N>_coinc.root,
    the coincidence file of a run that saved both."""
    return [f for f in files.get("root", []) if not f["name"].endswith("_coinc.root")]


# What a start copies into data/run<N> before anything is acquired: the
# board settings and calibrations, the gates and the histogram setup.
_COPIED_AT_START = re.compile(r'^(?:[A-Za-z0-9.+-]+_\d+\.(?:json|cal)|coincidences\.json|histograms\.json)$')


def holds_run_files(directory: str) -> bool:
    """Whether a run directory holds anything besides what a start copies into
    it (a start that failed before acquiring leaves only those)."""
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    return any(not _COPIED_AT_START.match(name) for name in names)


# A run's labels the next run continues with (the run parameters aside).
CARRIED_OVER_FIELDS = ('target_name', 'run_type')


def reset_record(row, user_id=None, username=None) -> None:
    """A record whose number now holds other data (an overwrite): nothing
    written about the old run (notes, flag, charge, labels, parameters, who
    started it, provenance, identifier, DOI) may describe the new data. The
    start and end times are the caller's. Shared by the start of an
    overwriting run and by the crash recovery of one."""
    from . import experiment_info, run_fields
    row.end_time = None
    row.stopped_by = None
    row.notes = None
    row.flag = 'unknown'
    row.accumulated_charge = None
    for field in CARRIED_OVER_FIELDS:
        setattr(row, field, None)
    run_fields.clear(row)
    # Whoever cited the old run by its identifier or DOI must not be led here.
    row.identifier = experiment_info.mint()
    row.doi = None
    row.user_id = user_id
    row.username = username
    row.set_board_info(None)
    row.set_software_versions(None)
    row.sync_mode = None


def run_exists(run_number: int) -> bool:
    return os.path.isdir(run_dir(run_number))


# ─────────────────────────────────────────────────────────── file inventory

def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


# The event files the built-in acquisition writes: CAEN aggregates, the
# SIS3316's HDF5, the list-mode file of a driver board (hardware/daq), and the
# coincidence file (services/coincidence_file.py).
RAW_DATA_SUFFIXES = (".caendat", ".h5", ".wdlm", ".wdqc")


def is_raw_data(name: str) -> bool:
    """Whether a file of a run directory is event data as the acquisition
    wrote it: one of the built-in formats, or a file an installed driver
    says it writes (its data_formats)."""
    lower = name.lower()
    if lower.endswith(RAW_DATA_SUFFIXES):
        return True
    if lower.endswith((".json", ".jsonl", ".cal", ".txt", ".csv", ".root")):
        return False                # never taken for data, whatever a driver claims
    try:
        import fnmatch
        from ..hardware.daq import registry
        return any(fnmatch.fnmatch(name, pattern)
                   for info in registry.drivers() if info.driver is not None
                   for pattern in info.driver.run_file_patterns()
                   if pattern not in ("*", "*.*"))
    except Exception:
        return False


def list_files(run_number: int) -> Dict[str, Any]:
    """What the run directory holds, split by role."""
    directory = run_dir(run_number)
    out: Dict[str, Any] = {
        "data": [], "board_config": [], "root": [], "current": None,
        "metadata": None, "roi_history": None, "total_bytes": 0,
    }
    if not os.path.isdir(directory):
        return out

    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        size = _size(path)
        out["total_bytes"] += size
        entry = {"name": name, "bytes": size}
        if is_raw_data(name):
            out["data"].append(entry)
        elif name.endswith(".root"):
            out["root"].append(entry)
        elif name == CURRENT_FILE:
            out["current"] = entry
        elif name == METADATA_FILE:
            out["metadata"] = entry
        elif name == ROI_HISTORY_FILE:
            out["roi_history"] = entry
        elif name == CRATE_FILE:
            pass                      # the run's description, not a board's registers
        elif name.endswith(".json"):
            out["board_config"].append(entry)
    return out


# ───────────────────────────────────────────────────────────── current data

def _parse_header(line: str) -> List[str]:
    """Column names from the '# Time(s)\tCh0(uA)...' header line."""
    return [c.strip() for c in line.lstrip("#").strip().split("\t") if c.strip()]


# Written at run start next to current.txt: {label, module_type} of the
# charge source (hardware/current/monitors.py).
CURRENT_SOURCE_FILE = 'current_source.json'


def read_current(run_number: int, max_points: int = 2000, with_monitors: bool = False) -> Dict[str, Any]:
    """
    The beam current logged during a run, ready to plot.

    Handles both writers: the TetrAMM logs four channels, the RBD 9103 one, and
    both start the file with a '### Start time ... ###' line followed by a '#'
    header naming the columns. Column names are taken from that header rather
    than assumed, so either module renders correctly.

    Long runs are downsampled to ``max_points`` by striding, since a plot cannot
    show more than a few thousand points anyway. ``integration`` is always
    computed on the FULL series, never the downsampled one.

    With ``with_monitors``, ``monitors`` lists the other current monitors' logs of the run
    (``current_<label>.txt``, hardware/current/monitors.py), each read the same
    way and named by the label in its header.
    """
    folder = run_dir(run_number)
    result = _read_current_file(os.path.join(folder, CURRENT_FILE), run_number, max_points)
    result.pop("title", None)
    # Which monitor current.txt came from, as the run started with it.
    try:
        with open(os.path.join(folder, CURRENT_SOURCE_FILE)) as f:
            label = json.load(f).get("label")
        if isinstance(label, str) and label.strip():
            result["label"] = label.strip()
    except (OSError, ValueError, AttributeError):
        pass
    if not with_monitors:
        return result
    monitors: List[Dict[str, Any]] = []
    try:
        names = sorted(n for n in os.listdir(folder)
                       if n.startswith('current_') and n.endswith('.txt'))
    except OSError:
        names = []
    for name in names[:16]:
        log = _read_current_file(os.path.join(folder, name), run_number, max_points)
        if log["available"]:
            log["file"] = name
            log["label"] = log.pop("title", None) or name[len('current_'):-len('.txt')]
            monitors.append(log)
    result["monitors"] = monitors
    return result


def _read_current_file(path: str, run_number: int, max_points: int) -> Dict[str, Any]:
    """One current log (current.txt or a monitor's), as read_current gives it."""
    result: Dict[str, Any] = {
        "available": False, "start_time": None, "columns": [], "samples": [],
        "n_samples": 0, "downsampled": False, "integration": None,
    }
    if not os.path.isfile(path):
        return result

    columns: List[str] = []
    times: List[float] = []
    values: List[List[float]] = []

    try:
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                if line.startswith("###"):
                    # '### Start time: 2026-07-27 15:23:28.761641 ###'
                    if "Start time:" in line:
                        result["start_time"] = line.split("Start time:")[1].strip(" #").strip()
                    continue
                if line.startswith("#"):
                    # A monitor's log names itself on a line of its own
                    # ('# Collimator left') before the column header.
                    if "Time" not in line and "title" not in result:
                        result["title"] = line.lstrip("#").strip()
                        continue
                    columns = _parse_header(line)
                    continue
                parts = line.split()
                if len(parts) < 2:
                    continue
                try:
                    row = [float(p) for p in parts]
                except ValueError:
                    continue           # a partially written last line
                times.append(row[0])
                values.append(row[1:])
    except OSError as e:
        logger.error(f"Could not read {path}: {e}")
        return result

    if not times:
        return result

    n_channels = min(len(v) for v in values)
    # Fall back to generic names if the header was missing or short.
    if len(columns) != n_channels + 1:
        columns = ["Time(s)"] + [f"Ch{i}(uA)" for i in range(n_channels)]

    result["available"] = True
    result["columns"] = columns
    result["n_samples"] = len(times)
    # current.txt is the run's charge: from its start to its stop. Another
    # monitor's log counts from its own first reading to its last (one added
    # during the run was not there before).
    monitor = os.path.basename(path) != 'current.txt'
    window = None if monitor else run_window(run_number, result["start_time"])
    result["integration"] = integrate_current(times, values, columns[1:], window=window)

    step = max(1, len(times) // max_points)
    result["downsampled"] = step > 1
    result["samples"] = [
        [times[i]] + list(values[i][:n_channels]) for i in range(0, len(times), step)
    ]
    return result


def read_stats(run_number: int, max_points: int = 2000) -> Dict[str, Any]:
    """
    The monitored metrics sampled during a run, ready to plot.

    ``stats.csv`` is what the Stats page recorded while the run was going: one
    column per metric the operator had selected, sampled from Graphite. It is
    the record of the machine the data was taken on — terminal voltage, beam
    current, collimator currents — and until now it could only be read by
    opening the file.

    The header carries more than the column names, and all of it is kept:

        # Metric: Terminal Voltage | unit: kV | source: accelerator.terminal_voltage

    so a plot can be labelled with the operator's own alias and unit rather than
    with a Graphite path. Rows are ``[elapsed_seconds, *values]``, downsampled
    by striding to ``max_points`` — a run of a few days writes a few hundred
    thousand of them, which no plot can draw and no browser should parse.
    """
    path = os.path.join(run_dir(run_number), STATS_FILE)
    result: Dict[str, Any] = {
        "available": False, "start_time": None, "columns": [], "metrics": [],
        "samples": [], "n_samples": 0, "downsampled": False,
    }
    if not os.path.isfile(path):
        return result

    metrics: List[Dict[str, str]] = []
    columns: List[str] = []
    rows: List[List[float]] = []

    try:
        with open(path, "r") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line.strip():
                    continue
                if line.startswith("#"):
                    body = line.lstrip("#").strip()
                    if body.startswith("Start time:"):
                        result["start_time"] = body.split("Start time:")[1].strip()
                    elif body.startswith("Metric:"):
                        metrics.append(_parse_metric_header(body))
                    continue
                parts = [p.strip() for p in line.split(",")]
                if not columns:
                    # The first non-comment line names the columns.
                    columns = parts
                    continue
                try:
                    rows.append([float(p) for p in parts])
                except ValueError:
                    continue           # a partially written last line
    except OSError as e:
        logger.error(f"Could not read {path}: {e}")
        return result

    if not rows or len(columns) < 2:
        # The file is there: say what it holds (no metric column, or no
        # sample yet), not that nothing was recorded.
        result["available"] = True
        result["columns"] = columns or ["time"]
        return result

    # Every row is full width by construction — the writer pads a metric it
    # could not sample with 0 — so a short row is the last line of a file caught
    # mid-write. It cannot be used: "4.4,12" is not a sample of 12, it is the
    # first two characters of 129.5, and plotting it would draw a cliff that
    # never happened. Longer rows (a metric added to a file already open) keep
    # what the header names.
    width = len(columns)
    rows = [row[:width] for row in rows if len(row) >= width]

    result["available"] = True
    result["columns"] = columns
    result["metrics"] = metrics if len(metrics) == width - 1 else []
    result["n_samples"] = len(rows)

    step = max(1, len(rows) // max_points)
    result["downsampled"] = step > 1
    result["samples"] = [rows[i] for i in range(0, len(rows), step)]
    return result


def _parse_metric_header(body: str) -> Dict[str, str]:
    """'Metric: Terminal Voltage | unit: kV | source: accelerator...' → a dict."""
    fields = {"name": "", "unit": "", "source": ""}
    for index, part in enumerate(body.split("|")):
        part = part.strip()
        key, _, value = part.partition(":")
        key = key.strip().lower()
        if index == 0 and key == "metric":
            fields["name"] = value.strip()
        elif key in ("unit", "source"):
            fields[key] = value.strip()
    # The writer puts '-' in for a metric with no unit; an empty string says the
    # same thing without the axis label claiming the unit is called "-".
    if fields["unit"] == "-":
        fields["unit"] = ""
    return fields


# The longest a current reading is taken to hold for (s), as in the live
# accumulators (utils/rbd9103.py, tetramm.py) and RUReader.
MAX_GAP_S = 10.0


def charge_from_current_file(run_number: int, channel: int = 0) -> Optional[float]:
    """The run's charge in µC integrated from its current.txt, for a run whose
    live total was not stored (the server stopped, the database refused the
    write). None when the run has no usable current log."""
    try:
        result = read_current(run_number)
    except Exception:
        return None
    channels = ((result or {}).get("integration") or {}).get("channels") or []
    if not channels:
        return None
    pick = channels[channel] if 0 <= channel < len(channels) else channels[0]
    value = pick.get("charge_uC")
    return float(value) if isinstance(value, (int, float)) else None


def integrate_current(
    times: List[float], values: List[List[float]], channel_names: List[str],
    window: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    """
    Integrated charge per channel over the run.

    The readings are joined by straight lines (the trapezoidal rule). The
    charge belongs to the run from its start to its stop, ``window`` in the
    file's own time: before the first reading the first one is held, after the
    last the last one is, and readings outside the window count only inside
    it. This is the rule the current modules apply live and RUReader applies
    to the ROOT file, so the Data page, the run record and the ROOT file agree.
    Without a window (a run still going, or one with no metadata) the charge
    spans the first to the last reading.

    Current is logged in µA against time in seconds, so the integral is in µC;
    nC and mC are offered too so the number is readable at any beam intensity.
    Also reports mean current and the elapsed time actually covered.
    """
    if not times or (window is None and len(times) < 2):
        return {"channels": [], "duration_s": 0.0, "note": "not enough samples to integrate"}

    lo, hi = (times[0], times[-1]) if window is None else window
    if hi <= lo:
        return {"channels": [], "duration_s": 0.0, "note": "the run has no duration"}

    n_channels = min(len(v) for v in values)
    charges = [0.0] * n_channels
    # How long a silence is a gap. Ten seconds for the instruments that read
    # several times a second; for one that is read once a minute (a plug-in may
    # be), five of its own intervals — the rule the live integration uses
    # (hardware/current/base.py), so that both give the same charge.
    steps = sorted(times[i] - times[i - 1] for i in range(1, len(times)) if times[i] > times[i - 1])
    typical = steps[len(steps) // 2] if steps else 0.0
    max_gap = max(MAX_GAP_S, 5.0 * typical)
    # Time inside the window with no reading within MAX_GAP_S: the monitor was
    # silent, and that time is left out of the charge rather than filled.
    uncovered = 0.0

    for i in range(1, len(times)):
        t0, t1 = times[i - 1], times[i]
        dt = t1 - t0
        # Guard against a clock jump or a duplicated timestamp.
        if dt <= 0:
            continue
        s0, s1 = max(t0, lo), min(t1, hi)
        if s1 <= s0:
            continue
        if dt > max_gap:
            uncovered += s1 - s0
            continue
        for c in range(n_channels):
            v0, v1 = values[i - 1][c], values[i][c]
            slope = (v1 - v0) / dt
            charges[c] += 0.5 * ((v0 + slope * (s0 - t0)) + (v0 + slope * (s1 - t0))) * (s1 - s0)

    # Held readings: from the start to the first, from the last to the stop,
    # each for at most MAX_GAP_S.
    head = min(times[0], hi) - lo if lo < times[0] else 0.0
    tail = hi - max(times[-1], lo) if hi > times[-1] else 0.0
    for edge, gap in (("head", head), ("tail", tail)):
        if gap <= 0:
            continue
        if gap > max_gap:
            uncovered += gap
            continue
        for c in range(n_channels):
            charges[c] += (values[0][c] if edge == "head" else values[-1][c]) * gap

    duration = hi - lo
    channels = []
    for c in range(n_channels):
        name = channel_names[c] if c < len(channel_names) else f"Ch{c}(uA)"
        channels.append({
            "name": name,
            "charge_uC": charges[c],
            "charge_nC": charges[c] * 1e3,
            "charge_mC": charges[c] * 1e-3,
            # Over the time with readings: the silent stretches carry no charge.
            "mean_current_uA": (charges[c] / (duration - uncovered)) if duration > uncovered else 0.0,
        })

    return {"channels": channels, "duration_s": duration, "method": "trapezoidal",
            "span": "run" if window is not None else "readings",
            "uncovered_s": uncovered}


def run_window(run_number: int, file_start: Optional[str]) -> Optional[Tuple[float, float]]:
    """The run's start and stop in the time of its current.txt (seconds from
    the file's 'Start time'), from metadata.json; None while the run has no
    stop time or either time is unreadable."""
    from datetime import datetime
    import json
    try:
        with open(os.path.join(run_dir(run_number), METADATA_FILE)) as f:
            meta = json.load(f)
        # All three are local wall-clock times; one may carry its UTC offset
        # and another not, so the offsets are dropped rather than compared.
        start = datetime.fromisoformat(str(meta["Start Time"])).replace(tzinfo=None)
        stop = datetime.fromisoformat(str(meta["Stop Time"])).replace(tzinfo=None)
        origin = datetime.fromisoformat(str(file_start).strip()).replace(tzinfo=None)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    lo = (start - origin).total_seconds()
    hi = (stop - origin).total_seconds()
    return (lo, hi) if hi > lo else None


# ─────────────────────────────────────────────────────── RUReader conversion

# The ROOT compression algorithms RUReader accepts after -a.
COMPRESSION_ALGOS = ("zlib", "lzma", "lz4", "zstd")
# Units the Timestamp branch can be written in, after -t.
TIME_UNITS = ("ps", "ns", "us", "ms", "s", "raw")
# The board id in a CAEN board aggregate header is five bits wide, matching
# RUReader::kMaxBoards.
MAX_BOARD_ID = 31


def _whole(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def check_options(options: Dict[str, Any]) -> Optional[str]:
    """What is wrong with conversion options a user sent, or None.

    Unset (None or "") means RUReader's own default. A value outside what
    RUReader takes is refused rather than changed quietly.
    """
    def unset(key: str) -> bool:
        return options.get(key) in (None, "")

    if not unset("source") and options["source"] not in ("raw", "coincidences"):
        return "source is raw or coincidences."
    if not unset("ts_unit") and options["ts_unit"] not in TIME_UNITS:
        return f"ts_unit is one of {', '.join(TIME_UNITS)}."
    if not unset("algo") and options["algo"] not in COMPRESSION_ALGOS:
        return f"algo is one of {', '.join(COMPRESSION_ALGOS)}."
    if not unset("compression") and not _whole(options["compression"], 0, 9):
        return "compression is a whole number from 0 to 9."
    if not unset("buffer_mb") and not _whole(options["buffer_mb"], 1, 1024):
        return "buffer_mb is a whole number from 1 to 1024."
    waves = options.get("wave_select")
    if waves not in (None, "", {}):
        if not isinstance(waves, dict):
            return "wave_select maps a board id to trace 1 or 2."
        for board_id, wave in waves.items():
            if not (str(board_id).isdigit() and int(board_id) <= MAX_BOARD_ID) or wave not in (1, 2) \
                    or isinstance(wave, bool):
                return f"wave_select maps a board id (0 to {MAX_BOARD_ID}) to trace 1 or 2."
    return None


def _clamp_int(value: Any, low: int, high: int) -> int:
    """Coerce an option to an int inside [low, high]. Never raises."""
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return low


def _wave_selection(options: Dict[str, Any]) -> Dict[int, int]:
    """
    Parse the per-board trace choice for -w, dropping anything unusable.

    Accepts ``{"wave_select": {"<board id>": 1|2}}``. RUReader only knows waves
    1 and 2 and board ids 0..31, and a bad pair makes it exit rather than
    convert, so anything else is silently left out instead of being passed on.
    """
    raw = options.get("wave_select") or {}
    if not isinstance(raw, dict):
        return {}

    selection: Dict[int, int] = {}
    for board_id, wave in raw.items():
        try:
            board_id, wave = int(board_id), int(wave)
        except (TypeError, ValueError):
            continue
        if 0 <= board_id <= MAX_BOARD_ID and wave in (1, 2):
            selection[board_id] = wave
    return selection


_BOARD_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$')


def _board_argument(board) -> Tuple[str, str]:
    """A board of the run's record as RUReader's "-d name id": a model name
    and a number, nothing that could read as another option."""
    if not isinstance(board, dict):
        raise ValueError("a board of the run record is not an object")
    name, bid = str(board.get("name", "")), board.get("id")
    if isinstance(bid, bool) or not _BOARD_NAME.match(name):
        raise ValueError(f"the board name {name[:40]!r} is not a model name")
    try:
        number = int(str(bid))
    except (TypeError, ValueError):
        raise ValueError(f"the board id {str(bid)[:20]!r} is not a number")
    if not 0 <= number <= MAX_BOARD_ID:
        raise ValueError(f"the board id {number} is out of range")
    return name, str(number)


def _converter_env() -> Optional[Dict[str, str]]:
    """Environment for the converter, or None to inherit the server's.

    RUReader must find the ROOT it was linked against. When that ROOT lives in a
    different environment from the one running the server, point at it with
    RUREADER_ENV_PREFIX and its bin/ goes to the front of PATH.
    """
    if not RUREADER_ENV_PREFIX:
        return None
    bin_dir = os.path.join(RUREADER_ENV_PREFIX, "bin")
    if not os.path.isdir(bin_dir):
        logger.warning(f"RUREADER_ENV_PREFIX={RUREADER_ENV_PREFIX} has no bin/ — ignoring")
        return None
    env = os.environ.copy()
    env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
    return env


def _annotate_log(lines: List[str], produced_output: bool) -> List[str]:
    """Explain converter output that looks alarming but is not.

    The cling message is the common one: ROOT prints a multi-line ERROR when it
    cannot locate the C++ standard headers, which happens whenever the compiler
    ROOT was built with is absent from the environment. RUReader does not use
    the interpreter, so the ROOT file is written correctly regardless — but an
    operator reading "ERROR" at the end of a log has no way to know that.
    """
    if not any(_CLING_SIGNATURE in line for line in lines):
        return lines

    if produced_output:
        note = (
            "NOTE: the 'cling ... cannot extract standard library include paths' error "
            "above is harmless — the ROOT file was written correctly. It means RUReader "
            "was built against a ROOT installation whose compiler is not on PATH here "
            "(typically RUReader built in one conda environment, server running in "
            "another). To silence it, rebuild RUReader in the environment the server "
            "runs in with ./install.sh, or set RUREADER_ENV_PREFIX to the environment "
            "that provides its ROOT.")
    else:
        note = (
            "NOTE: ROOT could not locate the C++ standard headers (the 'cling' error "
            "above). RUReader was built against a ROOT whose compiler is not on PATH "
            "here. Rebuild RUReader in the environment the server runs in with "
            "./install.sh, or set RUREADER_ENV_PREFIX to the environment providing "
            "its ROOT.")
    return [note] + lines



def _recording(run_number: int) -> bool:
    """Whether this run is the one being written now."""
    try:
        from .daq_manager import get_daq_manager
        daq = get_daq_manager()
        return bool(daq.is_running() and daq.get_save_data() and int(daq.get_run_number()) == int(run_number))
    except Exception:
        return False

class ConversionManager:
    """
    Runs RUReader in the background, one conversion per run at a time.

    Conversions take minutes on a large run, so the request only starts the job
    and the dashboard polls ``status``. Output goes to ``run<N>.root`` inside the
    run directory, next to the data it was made from.
    """

    def __init__(self) -> None:
        self._jobs: Dict[int, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._capabilities: Optional[Dict[str, bool]] = None

    def available(self) -> Optional[str]:
        """Path to the RUReader binary, or None when it is not installed."""
        return shutil.which(RUREADER_BIN)

    def capabilities(self) -> Dict[str, bool]:
        """
        Which optional flags the *installed* binary understands.

        The binary on PATH is not necessarily built from the pinned submodule —
        an older RUReader has no --ts-unit or --compression, and passing them
        makes it exit with "Unknown option" instead of converting. So ask it
        once (via --help) and only send flags it advertises.
        """
        if self._capabilities is not None:
            return self._capabilities

        caps = {"ts_unit": False, "compression": False, "ignore_fail": False,
                "header_boards": False, "algo": False, "buffer": False,
                "wave": False, "force_dual_trace": False,
                "ignore_psd_boards": False, "verbose": False, "wdqc": False}
        binary = self.available()
        if binary:
            help_text = ""
            for flag in ("--help", "-h"):
                try:
                    proc = subprocess.run([binary, flag], capture_output=True,
                                          text=True, timeout=15)
                    help_text = (proc.stdout or "") + (proc.stderr or "")
                    if help_text.strip():
                        break
                except Exception as e:      # binary missing, not executable, hangs
                    logger.warning(f"Could not query {binary} {flag}: {e}")
            caps["ts_unit"] = "--ts-unit" in help_text
            caps["compression"] = "--compression" in help_text
            caps["ignore_fail"] = "--ignore-fail" in help_text
            caps["algo"] = "--algo" in help_text
            caps["buffer"] = "--buffer" in help_text
            caps["wave"] = "--wave" in help_text
            caps["force_dual_trace"] = "--force-dual-trace" in help_text
            caps["ignore_psd_boards"] = "--ignore-psd-boards" in help_text
            caps["verbose"] = "--verbose" in help_text
            # Converts WebDAQ coincidence files: a coincidence-only run gets
            # the same tree and run record as any other.
            caps["wdqc"] = ".wdqc" in help_text
            # Newer builds read the board list from the .caendat header and only
            # accept -d as an override; older ones REQUIRE it and abort with
            # "No digitizer specified" without it.
            caps["header_boards"] = "Override the board type" in help_text
            if not any(caps.values()):
                logger.warning(
                    f"{binary} advertised no known options — treating it as a "
                    "minimal build and passing only -i/-o.")

        self._capabilities = caps
        return caps

    def status(self, run_number: int) -> Dict[str, Any]:
        run_number = int(run_number)
        with self._lock:
            job = self._jobs.get(run_number)
            state = dict(job) if job else {"state": "idle"}
        # An earlier conversion (or one from a previous server run) shows up as
        # a .root file even with no job in memory.
        outputs = [f["name"] for f in list_files(run_number)["root"]]
        state["outputs"] = outputs
        state["converted"] = any(not o.endswith("_coinc.root") for o in outputs)
        state["coincidences_converted"] = any(o.endswith("_coinc.root") for o in outputs)
        state["binary"] = self.available()
        # Lets the UI offer only the options this build actually accepts.
        state["capabilities"] = self.capabilities()
        return state

    def converting(self, run_number: int) -> bool:
        """Whether a conversion of this run is writing its ROOT file now."""
        with self._lock:
            job = self._jobs.get(int(run_number))
            return bool(job and job.get("state") == "running")

    def start(self, run_number: int, options: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        """Kick off a conversion. Returns (started, message)."""
        run_number = int(run_number)
        # Keys with "_" are set here only (the input and output paths).
        options = {k: v for k, v in (options or {}).items() if not str(k).startswith("_")}

        if not run_exists(run_number):
            return False, f"Run {run_number} has no data directory."
        if _recording(run_number):
            return False, f"Run {run_number} is still recording. Convert it after Stop."
        names = [f["name"] for f in list_files(run_number)["data"]]
        # A run saved as coincidences only: RUReader converts its coincidence
        # file when it can (same tree and run record as any run); otherwise
        # uproot does, with the same branches but no run record. With a
        # .caendat next to it, the .caendat is what is converted (every hit).
        coincidences_only = not any(n.endswith(".caendat") for n in names) \
            and any(n.endswith(".wdqc") for n in names)
        # A plug-in driver's run (the demo boards, hardware/daq): its list-mode
        # files go to ROOT with uproot, in the same tree layout.
        listmode_only = not any(n.endswith((".caendat", ".wdqc", ".h5")) for n in names) \
            and any(n.endswith(".wdlm") for n in names)
        if listmode_only:
            with self._lock:
                job = self._jobs.get(run_number)
                if job and job.get("state") == "running":
                    return False, f"Run {run_number} is already being converted."
                self._jobs[run_number] = {"state": "running", "started_at": time.time(),
                                          "output": None, "log": [], "returncode": None}
            threading.Thread(target=self._convert_listmode, args=(run_number,),
                             name=f"listmode-run{run_number}", daemon=True).start()
            return True, f"Converting run {run_number}…"
        # A run with both files: options source="coincidences" converts the
        # coincidence file, to run<N>_coinc.root beside run<N>.root.
        if options.get("source") == "coincidences" and not coincidences_only:
            from .coincidence_file import run_parts
            parts = run_parts(run_dir(run_number), run_number)
            if not parts:
                return False, f"Run {run_number} has no coincidence file."
            if len(parts) > 1:
                return False, f"Run {run_number}'s coincidence file is split in {len(parts)} parts; convert them with RUReader by hand."
            binary = self.available()
            if not (binary and self.capabilities().get("wdqc")):
                return False, "The installed RUReader cannot read coincidence files. " + platform_hints.rureader_rebuild_hint()
            options = dict(options, _input=parts[0],
                           _output=os.path.join(run_dir(run_number), f"run{run_number}_coinc.root"))
        binary = None if "_input" not in options else binary
        if coincidences_only and self.available() and self.capabilities().get("wdqc"):
            coincidences_only, binary = False, self.available()
        elif not coincidences_only and "_input" not in options:
            binary = self.available()
            if not binary:
                return False, platform_hints.rureader_missing_hint(RUREADER_BIN)
            if not any(n.endswith(".caendat") for n in names):
                return False, f"Run {run_number} contains no .caendat files to convert."

        with self._lock:
            job = self._jobs.get(run_number)
            if job and job.get("state") == "running":
                return False, f"Run {run_number} is already being converted."
            self._jobs[run_number] = {
                "state": "running", "started_at": time.time(),
                "output": None, "log": [], "returncode": None,
            }

        thread = threading.Thread(
            target=self._convert_coincidences if coincidences_only else self._convert,
            args=(run_number,) if coincidences_only else (run_number, binary, options),
            name=f"rureader-run{run_number}", daemon=True)
        thread.start()
        return True, f"Converting run {run_number}…"

    def _convert(self, run_number: int, binary: str, options: Dict[str, Any]) -> None:
        # Anything that goes wrong, also while the command is put together,
        # ends the job as failed: a job left "running" refuses every new
        # conversion of the run until the server restarts.
        try:
            self._convert_job(run_number, binary, options)
        except Exception as e:
            self._fail(run_number, [f"Conversion failed: {e}"])

    def _convert_job(self, run_number: int, binary: str, options: Dict[str, Any]) -> None:
        directory = run_dir(run_number)
        output = options.get("_output") or os.path.join(directory, f"run{run_number}.root")
        # RUReader accepts a directory and converts every .caendat inside it in
        # name order, which is how a run split across files keeps its time order.
        cmd = [binary, "-i", options.get("_input") or directory, "-o", output]

        # Only send options this build understands (see capabilities()).
        caps = self.capabilities()
        skipped = []

        ts_unit = options.get("ts_unit")
        if ts_unit in TIME_UNITS:
            if caps["ts_unit"]:
                cmd += ["-t", str(ts_unit)]
            else:
                skipped.append(f"timestamp unit '{ts_unit}'")

        level = options.get("compression")
        if level is not None:
            if caps["compression"]:
                cmd += ["-c", str(_clamp_int(level, 0, 9))]
            else:
                skipped.append("ROOT compression level")

        algo = options.get("algo")
        if algo in COMPRESSION_ALGOS:
            if caps["algo"]:
                cmd += ["-a", str(algo)]
            else:
                skipped.append(f"compression algorithm '{algo}'")

        buffer_mb = options.get("buffer_mb")
        if buffer_mb is not None:
            if caps["buffer"]:
                cmd += ["-b", str(_clamp_int(buffer_mb, 1, 1024))]
            else:
                skipped.append("read buffer size")

        # Traces. --force-dual-trace keeps both analog traces; without it a board
        # that records two of them keeps one, and --wave says which. The two are
        # mutually exclusive in effect, so sending the selection alongside the
        # force flag would only be noise.
        if options.get("force_dual_trace"):
            if caps["force_dual_trace"]:
                cmd.append("--force-dual-trace")
            else:
                skipped.append("dual trace")
        else:
            for board_id, wave in sorted(_wave_selection(options).items()):
                if caps["wave"]:
                    cmd += ["-w", str(wave), str(board_id)]
                else:
                    skipped.append("trace selection")
                    break

        if options.get("ignore_psd_boards"):
            if caps["ignore_psd_boards"]:
                cmd.append("--ignore-psd-boards")
            else:
                skipped.append("skipping PSD boards")

        # One -v prints more about the run, two prints a line per event, which
        # on a real run is millions of lines. The tail we keep is 60 lines, so
        # the second level would bury everything useful: cap it at one.
        if options.get("verbose"):
            if caps["verbose"]:
                cmd.append("-v")
            else:
                skipped.append("verbose output")

        # The boards from the run's own record, always: the file header does
        # not tell every model apart (an 8-channel 4 ns PSD board reads as a
        # V1720, whose data layout differs from a DT5725's), and an older
        # RUReader aborts with "No digitizer specified" without them.
        boards = options.get("boards") or []
        for board in boards:
            name, bid = _board_argument(board)
            cmd += ["-d", name, bid]
        if not caps["header_boards"]:
            if not boards:
                skipped.append(
                    "board list (this RUReader cannot read it from the file header, "
                    "and the run has no board record to supply it from)")

        # A board-failure flag makes RUReader stop and ask; the dashboard has no
        # console to answer on, so always pass through and report it in the log.
        if caps["ignore_fail"]:
            cmd.append("--ignore-fail")

        logger.info(f"Run {run_number}: {' '.join(cmd)}")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3 * 3600,
                                  env=_converter_env())
            log = (proc.stdout or "") + (proc.stderr or "")
            # Keep the tail: enough to diagnose, small enough to ship as JSON.
            lines = [l for l in log.splitlines() if l.strip()][-60:]
            lines = _annotate_log(lines, produced_output=os.path.isfile(output))
            if skipped:
                lines.insert(0, (
                    "NOTE: the installed RUReader does not support "
                    + ", ".join(skipped)
                    + " — converted without it. " + platform_hints.rureader_rebuild_hint()))
            ok = proc.returncode == 0 and os.path.isfile(output)
            with self._lock:
                self._jobs[run_number] = {
                    "state": "done" if ok else "failed",
                    "started_at": self._jobs[run_number].get("started_at"),
                    "finished_at": time.time(),
                    "output": os.path.basename(output) if ok else None,
                    "returncode": proc.returncode,
                    "log": lines,
                }
            logger.info(f"Run {run_number}: conversion {'succeeded' if ok else 'failed'}")
        except subprocess.TimeoutExpired:
            self._fail(run_number, ["Conversion timed out after 3 hours."])
        except Exception as e:
            self._fail(run_number, [f"Conversion failed: {e}"])

    def _convert_coincidences(self, run_number: int) -> None:
        """A run whose events are in its coincidence file only: the file to
        ROOT, in the tree layout the Analysis page reads."""
        from . import coincidence_file
        directory = run_dir(run_number)
        output = os.path.join(directory, f"run{run_number}.root")
        try:
            parts = coincidence_file.run_parts(directory, run_number)
            done = coincidence_file.to_root(parts, output)
            with self._lock:
                self._jobs[run_number] = {
                    "state": "done",
                    "started_at": self._jobs[run_number].get("started_at"),
                    "finished_at": time.time(),
                    "output": os.path.basename(output),
                    "returncode": 0,
                    "log": [f"Converted the coincidence file ({len(parts)} part(s)): "
                            f"{done['events']} events, {done['hits']} hits, tree Data."],
                }
            logger.info(f"Run {run_number}: coincidence file converted")
        except Exception as e:
            self._fail(run_number, [f"Conversion of the coincidence file failed: {e}"])

    def _convert_listmode(self, run_number: int) -> None:
        """A plug-in driver's run: its list-mode files (.wdlm) to ROOT."""
        from ..hardware.daq import listmode
        directory = run_dir(run_number)
        output = os.path.join(directory, f"run{run_number}.root")
        try:
            paths = sorted(os.path.join(directory, n) for n in os.listdir(directory) if n.endswith(".wdlm"))
            done = listmode.to_root(paths, output)
            with self._lock:
                self._jobs[run_number] = {
                    "state": "done",
                    "started_at": self._jobs[run_number].get("started_at"),
                    "finished_at": time.time(),
                    "output": os.path.basename(output),
                    "returncode": 0,
                    "log": [f"Converted {done['files']} list-mode file(s): {done['events']} events, tree Data."],
                }
            logger.info(f"Run {run_number}: list-mode files converted")
        except Exception as e:
            self._fail(run_number, [f"Conversion of the list-mode files failed: {e}"])

    def _fail(self, run_number: int, log: List[str]) -> None:
        logger.error(f"Run {run_number}: {log[0] if log else 'conversion failed'}")
        with self._lock:
            self._jobs[run_number] = {
                "state": "failed", "finished_at": time.time(),
                "output": None, "returncode": None, "log": log,
            }


_conversion_manager: Optional[ConversionManager] = None


def get_conversion_manager() -> ConversionManager:
    global _conversion_manager
    if _conversion_manager is None:
        _conversion_manager = ConversionManager()
    return _conversion_manager
