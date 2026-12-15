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
the integrated charge. The RUReader conversion is in runs/convert.py.
"""

import logging
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from .directories import run_dir

logger = logging.getLogger(__name__)

CURRENT_FILE = "current.txt"
STATS_FILE = "stats.csv"
ROI_HISTORY_FILE = "roi_history.csv"   # services/roi_history.py
METADATA_FILE = "metadata.json"
CRATE_FILE = "ro-crate-metadata.json"   # services/ro_crate.py


def converted_root(files: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The ROOT files of the run's own conversion: not run<N>_coinc.root,
    the coincidence file of a run that saved both."""
    return [f for f in files.get("root", []) if not f["name"].endswith("_coinc.root")]


# ─────────────────────────────────────────────────────── conversion settings

# Where conversions write and the timestamp unit, kept for everyone: the
# run page and the Analysis page convert with the same choice.
CONVERSION_FILE = "conf/conversion.json"
TIME_UNITS = ("ps", "ns", "us", "ms", "s", "raw")   # "raw": the board's counter, unconverted
_DEFAULTS = {"root_dir": "", "ts_unit": "ps"}


def conversion_settings() -> Dict[str, str]:
    """{root_dir, ts_unit}. root_dir "" means next to the data, in the run directory."""
    from ..utils import conf_files
    data = conf_files.load_json(CONVERSION_FILE, {}, what="the ROOT conversion settings")
    out = dict(_DEFAULTS)
    if isinstance(data, dict):
        if isinstance(data.get("root_dir"), str):
            out["root_dir"] = data["root_dir"].strip()
        if data.get("ts_unit") in TIME_UNITS:
            out["ts_unit"] = data["ts_unit"]
    return out


def save_conversion_settings(changes: Dict[str, Any]) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """Store the changed keys. Returns (settings, None) or (None, problem).
    A folder is created when missing and must be writable."""
    from ..utils import conf_files
    current = conversion_settings()
    if "ts_unit" in changes:
        if changes["ts_unit"] not in TIME_UNITS:
            return None, f"ts_unit is one of {', '.join(TIME_UNITS)}."
        current["ts_unit"] = changes["ts_unit"]
    if "root_dir" in changes:
        folder = changes["root_dir"]
        if not isinstance(folder, str):
            return None, "root_dir is a folder path."
        folder = os.path.expanduser(folder.strip())
        if folder:
            if not os.path.isabs(folder):
                return None, "Give the full path of the folder, from /."
            folder = os.path.normpath(folder)
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError as e:
                return None, f"Cannot create {folder}: {e.strerror or e}."
            if not os.access(folder, os.W_OK | os.X_OK):
                return None, f"The server cannot write to {folder}."
        current["root_dir"] = folder
    conf_files.save_json(CONVERSION_FILE, current)
    return current, None


def root_folder(run_number: int) -> str:
    """The folder a conversion of the run writes to."""
    return conversion_settings()["root_dir"] or run_dir(run_number)


def root_output(run_number: int, coincidences: bool = False) -> str:
    """The path of run<N>.root (or run<N>_coinc.root) for a new conversion."""
    name = f"run{run_number}_coinc.root" if coincidences else f"run{run_number}.root"
    return os.path.join(root_folder(run_number), name)


# ─────────────────────────────────────────────────────────── file inventory

def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


# The event files the built-in acquisition writes: CAEN aggregates, the
# SIS3316's HDF5, the list-mode file of a driver board (boards/drivers), and the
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
        from ..boards.drivers import registry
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
            out["root"].append(dict(entry, path=path))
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
    _add_root_elsewhere(run_number, out["root"])
    return out


def _add_root_elsewhere(run_number: int, found: List[Dict[str, Any]]) -> None:
    """The run's ROOT files in the chosen ROOT folder. A file there and one of
    the same name in the run directory: the newer counts, so a run converted
    again after the folder changed is not read twice."""
    folder = conversion_settings()["root_dir"]
    if not folder or os.path.normpath(folder) == os.path.normpath(run_dir(run_number)):
        return
    for name in (f"run{run_number}.root", f"run{run_number}_coinc.root"):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        same = next((f for f in found if f["name"] == name), None)
        if same is not None:
            if os.path.getmtime(same["path"]) >= os.path.getmtime(path):
                continue
            found.remove(same)
        found.append({"name": name, "bytes": _size(path), "path": path})


# ───────────────────────────────────────────────────────────── current data

def _parse_header(line: str) -> List[str]:
    """Column names from the '# Time(s)\tCh0(uA)...' header line."""
    return [c.strip() for c in line.lstrip("#").strip().split("\t") if c.strip()]


# Written at run start next to current.txt: {label, module_type} of the
# charge source (readers/current/monitors.py).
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
    (``current_<label>.txt``, readers/current/monitors.py), each read the same
    way and named by the label in its header.
    """
    folder = run_dir(run_number)
    result = _read_current_file(os.path.join(folder, CURRENT_FILE), run_number, max_points)
    result.pop("title", None)
    # Which monitor current.txt came from, as the run started with it.
    try:
        with open(os.path.join(folder, CURRENT_SOURCE_FILE), encoding='utf-8') as f:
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
        with open(path, "r", encoding='utf-8') as f:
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
        with open(path, "r", encoding='utf-8') as f:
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
# accumulator (readers/current/base.py) and RUReader.
MAX_GAP_S = 10.0


def charge_from_current_file(run_number: int, channel: int = 0,
                             run_window_only: bool = False) -> Optional[Tuple[float, float]]:
    """(charge in µC, seconds with no reading) of the run integrated from its
    current.txt, for a run whose live total was not stored (the server
    stopped, the database refused the write). None when the run has no
    usable current log."""
    try:
        result = read_current(run_number)
    except Exception:
        return None
    integration = (result or {}).get("integration") or {}
    channels = integration.get("channels") or []
    if not channels or (run_window_only and integration.get("span") != "run"):
        return None
    pick = channels[channel] if 0 <= channel < len(channels) else channels[0]
    value = pick.get("charge_uC")
    if not isinstance(value, (int, float)):
        return None
    return float(value), float(integration.get("uncovered_s") or 0.0)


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
    # (readers/current/base.py), so that both give the same charge.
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
        with open(os.path.join(run_dir(run_number), METADATA_FILE), encoding='utf-8') as f:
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
