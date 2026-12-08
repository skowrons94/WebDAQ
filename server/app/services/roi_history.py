"""
How the ROI counts grew during a run, against the beam charge and the time.

Counts in a peak divided by the charge on target is the yield; while target
and beam are stable it stays constant, so the counts plotted against the
charge are a straight line through the origin. A bend in that line is the
first sign of a target degrading, a beam that moved, or a change in dead
time. The Overview shows the line and the yield; this module provides the
points.

During a run every SAMPLE_INTERVAL_S seconds it reads each ROI the Overview
shows (visible histogram, ROI switched on — the same integrals as its table,
with each view's pile-up and saturated choice) together with the run's
accumulated charge, keeps the samples in memory until the next run starts,
and, for a run that saves data, appends them to data/run<N>/roi_history.csv.

The file is plain CSV after a block of '#' lines that say what each column
is. A ROI added, switched off, or changed (window, pile-up or saturated
choice) during the run does not change the meaning of an existing column:
it gets a column of its own, with empty cells outside the times it was
recorded, and the header says when those were. Adding a column rewrites the
file (it is small: a twelve-hour run is about 4300 rows); every other sample
is one appended line.

A server restarted mid-run reads the file back and carries on appending.
"""

import csv
import io
import json
import logging
import os
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..utils import files
from .daq_manager import get_daq_manager

logger = logging.getLogger(__name__)

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

HISTORY_FILE = "roi_history.csv"
# Often enough to see a trend within minutes, rarely enough that a long run
# stays small and the spectra are not read more often than the Overview does.
SAMPLE_INTERVAL_S = 10.0
# What one request returns at most; a longer run is thinned evenly, the last
# sample always kept (it is the run's current yield).
MAX_RETURNED_POINTS = 5000

TIME_COLUMN = "time_s"
CHARGE_COLUMN = "charge_uC"
_COLUMN_PREFIX = "# column "


def _column_key(histogram_id: str, roi_id: str, low: float, high: float,
                pileup: bool, saturated: bool) -> str:
    # Everything that changes what the counts mean: a window moved mid-run is
    # a different quantity, and must not continue the old line.
    return json.dumps([histogram_id, roi_id, float(low), float(high), bool(pileup), bool(saturated)])


def _read_charge() -> Optional[float]:
    """The run's accumulated charge in µC, or None when nothing measures it."""
    try:
        from ..routes import current as current_routes
        from ..utils.no_current import NoCurrentController
        controller = current_routes.controller
        if controller is None or isinstance(controller, NoCurrentController):
            return None
        return float(controller.get_accumulated_charge())
    except Exception as e:
        logger.debug(f"ROI history: no charge ({e})")
        return None


def _targets() -> List[Dict[str, Any]]:
    """The ROIs the Overview shows, with their counts and how to name them."""
    from . import roi_analysis
    from .histogram_config import get_histogram_config

    counts = {(r["histogramId"], r["roiId"]): r["net"] for r in roi_analysis.compute_integrals()}
    out = []
    for entry in get_histogram_config().list_histograms():
        if not entry.get("visible", True):
            continue
        for roi in entry.get("rois", []):
            key = (entry["id"], roi["id"])
            if key not in counts:
                continue
            out.append({
                "key": _column_key(entry["id"], roi["id"], roi["low"], roi["high"],
                                   entry["includePileup"], entry["includeSaturated"]),
                "histogram": entry["id"],
                "roi": roi["id"],
                "label": f"{entry.get('customLabel') or entry.get('label') or entry['id']} / {roi.get('name') or roi['id']}",
                "low": float(roi["low"]),
                "high": float(roi["high"]),
                "pileup": bool(entry["includePileup"]),
                "saturated": bool(entry["includeSaturated"]),
                "color": roi.get("color"),
                "counts": float(counts[key]),
            })
    return out


def _start_epoch(start_time: Optional[str]) -> float:
    try:
        return datetime.fromisoformat(str(start_time)).timestamp()
    except (TypeError, ValueError):
        return time.time()


class RoiHistory:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.run_number: Optional[int] = None    # the file's run; None: kept in memory only
        self.start_time: Optional[str] = None
        self.start_epoch: Optional[float] = None
        self.running = False
        self.columns: List[Dict[str, Any]] = []  # in file order, never removed during a run
        self.rows: List[List[Optional[float]]] = []   # [t, charge, counts per column]

    # ── lifecycle ──────────────────────────────────────────────────────────
    def start(self, run_number: Optional[int], start_time: Optional[str],
              resume: bool = False, thread: bool = True) -> None:
        self.stop(final_sample=False)
        with self._lock:
            self.run_number = run_number
            self.start_time = start_time
            self.start_epoch = _start_epoch(start_time)
            self.columns, self.rows = [], []
            self.running = True
            if resume and run_number is not None:
                self._load(run_number)
        if thread:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="roi-history", daemon=True)
            self._thread.start()

    def stop(self, final_sample: bool = True) -> None:
        """At run stop: one last sample, so the record ends with the run."""
        self._stop.set()
        worker = self._thread
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=5)
        self._thread = None
        if final_sample and self.running:
            try:
                self.sample()
            except Exception as e:
                logger.error(f"ROI history: last sample failed: {e}")
        self.running = False

    def _loop(self) -> None:
        while not self._stop.wait(SAMPLE_INTERVAL_S):
            try:
                self.sample()
            except Exception as e:
                logger.debug(f"ROI history sample failed: {e}")

    # ── sampling ───────────────────────────────────────────────────────────
    def sample(self, now: Optional[float] = None) -> None:
        if self.start_epoch is None:
            return
        targets = _targets()
        charge = _read_charge()
        now = time.time() if now is None else float(now)
        with self._lock:
            t = round(max(0.0, now - self.start_epoch), 1)
            present = {target["key"]: target for target in targets}
            changed = False
            for column in self.columns:
                periods = column["recorded"]
                active = bool(periods) and periods[-1][1] is None
                if column["key"] in present and not active:
                    periods.append([t, None])          # switched on again
                    changed = True
                elif column["key"] not in present and active:
                    periods[-1][1] = t
                    changed = True
            known = {column["key"] for column in self.columns}
            for target in targets:
                if target["key"] in known:
                    continue
                self.columns.append({
                    "key": target["key"], "label": self._unique_label(target["label"]),
                    "histogram": target["histogram"], "roi": target["roi"],
                    "low": target["low"], "high": target["high"],
                    "pileup": target["pileup"], "saturated": target["saturated"],
                    "color": target["color"], "recorded": [[t, None]],
                })
                changed = True
            for column in self.columns:
                if column["key"] in present and present[column["key"]].get("color"):
                    column["color"] = present[column["key"]]["color"]
            row: List[Optional[float]] = [t, None if charge is None else round(charge, 6)]
            row += [present[c["key"]]["counts"] if c["key"] in present else None for c in self.columns]
            self.rows.append(row)
            if self.run_number is not None:
                if changed:
                    self._rewrite()
                else:
                    self._append(row)

    def _unique_label(self, label: str) -> str:
        taken = {c["label"] for c in self.columns}
        if label not in taken:
            return label
        n = 2
        while f"{label} ({n})" in taken:
            n += 1
        return f"{label} ({n})"

    # ── the file ───────────────────────────────────────────────────────────
    def path(self, run_number: Optional[int] = None) -> Optional[str]:
        from ..runs import files as run_files
        number = self.run_number if run_number is None else run_number
        return None if number is None else os.path.join(run_files.run_dir(number), HISTORY_FILE)

    def _header(self) -> str:
        lines = [
            f"# ROI history of run {self.run_number}, started {self.start_time or 'at an unknown time'}. "
            f"One row every {SAMPLE_INTERVAL_S:g} s.",
            f"# {TIME_COLUMN}: seconds since the run started.",
            f"# {CHARGE_COLUMN}: beam charge accumulated in the run, in microcoulomb; "
            "empty when no current module measured it.",
            "# Every other column: counts in one region of interest of the run's spectrum so far, "
            "described on its '# column' line:",
            "#   histogram, roi: their ids (histograms.json, roi.json); low, high: the window, in the "
            "spectrum's axis units; pileup, saturated: whether those events are counted;",
            "#   recorded: from and until when (s) the column has values; null: to the end. "
            "A ROI added, switched off or changed during the run gets a column of its own from then on.",
        ]
        for c in self.columns:
            about = {k: c[k] for k in ("histogram", "roi", "low", "high", "pileup", "saturated", "recorded")}
            lines.append(f"{_COLUMN_PREFIX}{json.dumps(c['label'], ensure_ascii=False)}: "
                         f"{json.dumps(about, ensure_ascii=False)}")
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerow(
            [TIME_COLUMN, CHARGE_COLUMN] + [c["label"] for c in self.columns])
        return "\n".join(lines) + "\n" + out.getvalue()

    @staticmethod
    def _line(row: List[Optional[float]]) -> str:
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerow(
            ["" if v is None else (int(v) if isinstance(v, float) and v.is_integer() else v)
             for v in row])
        return out.getvalue()

    def _rewrite(self) -> None:
        path = self.path()
        if path is None or not os.path.isdir(os.path.dirname(path)):
            return
        temporary = path + ".tmp"
        try:
            with open(temporary, "w", encoding="utf-8", newline="") as f:
                f.write(self._header())
                for row in self.rows:
                    f.write(self._line(row))
            files.replace(temporary, path)
        except OSError as e:
            logger.error(f"Could not write {path}: {e}")
            from . import run_records
            run_records.failed(self.run_number, HISTORY_FILE, e)

    def _append(self, row: List[Optional[float]]) -> None:
        path = self.path()
        if path is None or not os.path.isdir(os.path.dirname(path)):
            return
        if not os.path.isfile(path):
            self._rewrite()
            return
        try:
            with open(path, "a", encoding="utf-8", newline="") as f:
                f.write(self._line(row))
        except OSError as e:
            logger.error(f"Could not append to {path}: {e}")
            from . import run_records
            run_records.failed(self.run_number, HISTORY_FILE, e)

    def _load(self, run_number: int) -> None:
        """Carry on with the file of a run the server was restarted in."""
        parsed = read_file(self.path(run_number))
        if parsed is None:
            return
        self.columns = parsed["columns"]
        self.rows = parsed["rows"]

    # ── reading ────────────────────────────────────────────────────────────
    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return _shape(self.run_number, self.start_time, self.running,
                          [dict(c) for c in self.columns], list(self.rows))


def read_file(path: Optional[str]) -> Optional[Dict[str, Any]]:
    """A roi_history.csv back as columns and rows; None if there is none."""
    if not path or not os.path.isfile(path):
        return None
    columns: List[Dict[str, Any]] = []
    rows: List[List[Optional[float]]] = []
    start_time = None
    header: Optional[List[str]] = None
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            body = []
            for line in f:
                if line.startswith(_COLUMN_PREFIX):
                    label_part, _, about = line[len(_COLUMN_PREFIX):].partition(": {")
                    try:
                        label = json.loads(label_part)
                        info = json.loads("{" + about)
                    except ValueError:
                        continue
                    columns.append({
                        "label": label, "histogram": str(info.get("histogram")), "roi": str(info.get("roi")),
                        "low": info.get("low"), "high": info.get("high"),
                        "pileup": bool(info.get("pileup", True)), "saturated": bool(info.get("saturated", True)),
                        "recorded": info.get("recorded") or [], "color": None,
                    })
                elif line.startswith("# ROI history of run") and ", started " in line:
                    start_time = line.split(", started ", 1)[1].split(". One row", 1)[0]
                elif not line.startswith("#"):
                    body.append(line)
        for i, cells in enumerate(csv.reader(body)):
            if header is None:
                header = cells
                continue
            if not cells:
                continue
            values: List[Optional[float]] = []
            for cell in cells:
                try:
                    values.append(float(cell) if cell.strip() else None)
                except ValueError:
                    values.append(None)
            if not values or values[0] is None:
                continue                 # a line cut short by a crash
            rows.append(values)
    except OSError as e:
        logger.error(f"Could not read {path}: {e}")
        return None
    if header is None:
        return None
    by_label = {c["label"]: c for c in columns}
    ordered = []
    for name in header[2:]:
        column = by_label.get(name) or {"label": name, "histogram": None, "roi": None, "low": None, "high": None,
                                        "pileup": True, "saturated": True, "recorded": [], "color": None}
        column["key"] = _column_key(column["histogram"] or "", column["roi"] or name,
                                    column["low"] or 0, column["high"] or 0, column["pileup"], column["saturated"])
        ordered.append(column)
    width = 2 + len(ordered)
    rows = [(r + [None] * width)[:width] for r in rows]
    return {"columns": ordered, "rows": rows, "start_time": start_time}


def _shape(run_number, start_time, running, columns, rows) -> Dict[str, Any]:
    """What the route sends: the columns described, the rows thinned if long."""
    if len(rows) > MAX_RETURNED_POINTS:
        step = -(-len(rows) // MAX_RETURNED_POINTS)
        thinned = rows[::step]
        if thinned[-1] is not rows[-1]:
            thinned.append(rows[-1])
        rows = thinned
    return {
        "run_number": run_number,
        "start_time": start_time,
        "running": running,
        "interval_s": SAMPLE_INTERVAL_S,
        # A run is either measured with a current module or not; one reading
        # missing (the module reconnecting) does not make it unmeasured.
        "charge_known": any(r[1] is not None for r in rows),
        "columns": [{
            "label": c["label"], "histogramId": c["histogram"], "roiId": c["roi"],
            "low": c["low"], "high": c["high"],
            "includePileup": c["pileup"], "includeSaturated": c["saturated"],
            "active": bool(c["recorded"]) and c["recorded"][-1][1] is None and running,
            "recorded": c["recorded"], "color": c.get("color"),
        } for c in columns],
        "points": rows,
    }


def run_series(run_number: int) -> Optional[Dict[str, Any]]:
    """A run's history: from memory while it is the one being (or last) sampled,
    otherwise from its file."""
    history = get_roi_history()
    if history.run_number == int(run_number) and history.start_epoch is not None:
        return history.snapshot()
    parsed = read_file(history.path(int(run_number)))
    if parsed is None:
        return None
    colours = _snapshot_colours(int(run_number))
    for column in parsed["columns"]:
        column["color"] = colours.get((column["histogram"], column["roi"]))
    return _shape(int(run_number), parsed["start_time"], False, parsed["columns"], parsed["rows"])


def _snapshot_colours(run_number: int) -> Dict[Any, str]:
    """The ROI colours of a finished run, from its roi.json."""
    from ..runs import files as run_files
    from .roi_analysis import ROI_FILE
    try:
        with open(os.path.join(run_files.run_dir(run_number), ROI_FILE), encoding="utf-8") as f:
            snapshot = json.load(f)
        return {(h.get("id"), r.get("id")): r.get("color")
                for h in snapshot.get("histograms", []) for r in h.get("rois", []) if r.get("color")}
    except (OSError, ValueError, AttributeError):
        return {}


_history = RoiHistory()


def get_roi_history() -> RoiHistory:
    return _history


def _on_run_state_changed(running: bool) -> None:
    daq_mgr = get_daq_manager(test_flag=TEST_FLAG)
    try:
        if running:
            # Only a saved run has a directory to write to; an unsaved one
            # shares its number with the saved run before it (as roi.json).
            number = int(daq_mgr.get_run_number()) if daq_mgr.get_save_data() else None
            _history.start(number, daq_mgr.get_start_time())
        else:
            _history.stop()
    except Exception as e:
        # Never in the way of starting or stopping a run.
        logger.error(f"ROI history: {e}")


_registered = False


def register_run_hook() -> None:
    global _registered
    if _registered:
        return
    daq_mgr = get_daq_manager(test_flag=TEST_FLAG)
    daq_mgr.add_run_state_listener(_on_run_state_changed)
    _registered = True
    # A server restarted mid-run picks the run's file up where it ended.
    if daq_mgr.is_running():
        try:
            number = int(daq_mgr.get_run_number()) if daq_mgr.get_save_data() else None
            _history.start(number, daq_mgr.get_start_time(), resume=True)
        except Exception as e:
            logger.error(f"ROI history: could not carry on with the run: {e}")
