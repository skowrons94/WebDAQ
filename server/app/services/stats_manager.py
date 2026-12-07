"""
Stats Manager Module

This module provides centralized management of Graphite statistics collection
for real-time monitoring. It manages Graphite client connections, metric path
configuration, and background data collection threads.

Key Features:
- Single Graphite client for efficient connection management
- Configurable metric paths saved to conf/stats.json
- Background data collection thread similar to current.py
- Real-time data streaming to a per-run stats.csv
- Last non-null value fetching from Graphite
- Thread-safe operations

Author: WebDAQ Team
Purpose: Centralized statistics collection from Graphite
"""

import os
import re
import json
import logging
import time
import threading
from typing import Dict, List, Optional, Any, Tuple
from datetime import datetime

from ..utils.graphite import GraphiteClient, GraphiteUnavailable
from . import metrics, pinned_metrics

logger = logging.getLogger(__name__)

# Read timeout for the stats poll path. Well under the old 30s default: these
# queries run on waitress worker threads serving the dashboard, so a query that
# outlives the poll interval it was issued for is only holding a worker hostage.
STATS_READ_TIMEOUT_S = 5

# Root of the metric tree caendaq publishes rates under. It names the
# EXPERIMENT, not a board — set it to 'daq.rates.12c12c' and that campaign
# owns the subtree, with boards below it as bo_<VME board id>. Kept here (and in
# conf/stats.json) so switching experiment is a settings change, not a rebuild.
# Experiments from before this default keep the prefix they have been
# publishing under: see metrics.rate_prefix.
DEFAULT_GRAPHITE_PREFIX = metrics.DEFAULT_RATE_PREFIX
LEGACY_GRAPHITE_PREFIX = metrics.LEGACY_RATE_PREFIX

# Rate sampling cadence, in milliseconds. One caendaq tick samples the counters,
# differences them and pushes to Graphite, so this single number is the refresh
# rate, the averaging window AND the Graphite resolution — see StatsCollector.
DEFAULT_STATS_INTERVAL_MS = 1000
# How long the FIRST evaluation of a run waits. Kept short on purpose: a long
# interval otherwise leaves the rate page blank for that long after Start.
DEFAULT_STATS_FIRST_INTERVAL_MS = 2000
# Must match StatsCollector::kMinIntervalMs / kMaxIntervalMs, otherwise the UI
# would accept a value caendaq silently clamps and report back something the
# collector never uses.
MIN_STATS_INTERVAL_MS = 100
MAX_STATS_INTERVAL_MS = 600000



# A monitored path: a metric name, or a Graphite pattern (*, ?, [..], {a,b}).
MAX_PATH_LENGTH = 300
_PATH = re.compile(r'^[A-Za-z0-9_\-+%#@:=~*?\[\]{},]+(?:\.[A-Za-z0-9_\-+%#@:=~*?\[\]{},]+)*$')


def path_problem(path) -> Optional[str]:
    """Why `path` cannot be monitored, or None."""
    if not isinstance(path, str):
        return 'The path is text, a metric name such as lab.vacuum.'
    path = path.strip()
    if not path:
        return 'The path cannot be empty.'
    if len(path) > MAX_PATH_LENGTH:
        return f'The path is at most {MAX_PATH_LENGTH} characters.'
    # Graphite functions (scale(a.b, 1e6), movingAverage(...)) and tagged
    # series (name;tag=value) are allowed: only what would break the query or
    # the stats.csv header is refused.
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        return 'The path cannot hold line breaks or control characters.'
    return None


def _clean_paths(entries, logger=None) -> list:
    """The stored paths that can be used; the others are dropped with a warning
    (a path stored before paths were checked must not stop every run's stats)."""
    kept = []
    for entry in entries if isinstance(entries, list) else []:
        problem = path_problem(entry.get('path')) if isinstance(entry, dict) else 'not an entry'
        if problem:
            if logger:
                logger.warning(f"Stats path dropped from conf/stats.json ({problem}): {str(entry)[:120]}")
            continue
        entry = dict(entry)
        entry['path'] = entry['path'].strip()
        if not isinstance(entry.get('alias'), str) or not entry['alias'].strip():
            entry['alias'] = entry['path']
        if not isinstance(entry.get('unit'), str):
            entry['unit'] = ''
        if not isinstance(entry.get('enabled'), bool):
            entry['enabled'] = True
        if any(k['path'] == entry['path'] for k in kept):
            continue
        kept.append(entry)
    return kept

class StatsManager:
    """
    Centralized manager for Graphite statistics collection.

    Manages metric paths, Graphite client connections, and background
    data collection threads for real-time statistics monitoring.
    """

    def __init__(self, graphite_host: str = 'localhost', graphite_port: int = 80):
        """
        Initialize Stats Manager.

        Args:
            graphite_host: Graphite server hostname (default: 'localhost')
            graphite_port: Graphite server port (default: 80)
        """
        self.logger = logging.getLogger(__name__ + '.StatsManager')

        # Initialize Graphite client
        self.graphite_client = GraphiteClient(graphite_host, graphite_port,
                                              timeout=STATS_READ_TIMEOUT_S)
        self.logger.info(f"Stats manager initialized with Graphite at {graphite_host}:{graphite_port}")

        # Load configuration
        self.config_path = "conf/stats.json"
        self.stats_config = self._load_config()

        # Thread management
        self.collection_thread = None
        self.collecting = False
        self._generation = 0
        self.current_run_number = None
        self.run_start_time = None
        self.stats_file = None
        # Column layout frozen at start_run so the data rows always line up with
        # the header even if paths are added/removed mid-run.
        self.stats_paths: List[Dict[str, Any]] = []
        self.stats_columns: List[str] = []
        self.collection_lock = threading.Lock()

    def _load_config(self) -> Dict[str, Any]:
        """
        Load stats configuration from conf/stats.json.

        Creates default config if file doesn't exist.

        Returns:
            Dictionary with configuration including paths list
        """
        os.makedirs("conf", exist_ok=True)

        if os.path.exists(self.config_path):
            try:
                # Cut short by a crash: set aside, the last good copy restored
                # (utils/conf_files.py), and reported on the System page.
                from ..utils import conf_files
                config = conf_files.load_json(
                    self.config_path, None, what='the monitored values (stats.csv)',
                    validate=lambda d: None if isinstance(d, dict) else 'not an object')
                if config is None:
                    raise ValueError('set aside, no good copy')
                # Update graphite client settings if they exist in config
                if 'graphite_host' in config:
                    self.graphite_client.host = config['graphite_host']
                if 'graphite_port' in config:
                    self.graphite_client.port = config['graphite_port']
                if 'graphite_host' in config or 'graphite_port' in config:
                    self.graphite_client.base_url = f"http://{self.graphite_client.host}:{self.graphite_client.port}"
                self.logger.info(f"Loaded stats config with {len(config.get('paths', []))} paths")
                # Settings from before metrics could be pinned: decide once
                # what the Stats page opens with and write it down, so that
                # adding a metric later does not pin it behind the user's back.
                changed = False
                if not isinstance(config, dict):
                    raise ValueError('conf/stats.json is not an object')
                cleaned = _clean_paths(config.get('paths', []), self.logger)
                if cleaned != config.get('paths'):
                    config['paths'] = cleaned
                    changed = True
                if isinstance(config, dict) and 'pinned' not in config:
                    config['pinned'] = pinned_metrics.seed(config.get('paths'))
                    changed = True
                # And from before the series could be kept by WebDAQ itself: an
                # experiment that names a Graphite server goes on using it.
                # Written down once, so that the choice is in the file (and in
                # the template made from it) and not a rule about old files.
                if isinstance(config, dict) and config.get('metric_backend') not in metrics.BACKENDS:
                    config['metric_backend'] = metrics.backend_kind(config)
                    changed = True
                # And from before the rate prefix could be chosen (or with it
                # emptied by hand): the series have been written under the old
                # fixed prefix, and stay there. Written down so that the
                # settings page shows what is really used.
                if isinstance(config, dict) and not str(config.get('graphite_prefix') or '').strip():
                    config['graphite_prefix'] = LEGACY_GRAPHITE_PREFIX
                    changed = True
                if changed:
                    self._save_config(config)
                return config
            except Exception as e:
                self.logger.error(f"Error loading stats config: {e}")

        # Create default config
        default_config = {
            # A new experiment keeps its rates and trends itself: there is
            # nothing to install. The Graphite address below is only where
            # Settings → Monitoring starts from if a server is chosen instead.
            "metric_backend": metrics.BUILTIN,
            "graphite_host": self.graphite_client.host,
            "graphite_port": self.graphite_client.port,
            "graphite_prefix": DEFAULT_GRAPHITE_PREFIX,
            "stats_interval_ms": DEFAULT_STATS_INTERVAL_MS,
            "stats_first_interval_ms": DEFAULT_STATS_FIRST_INTERVAL_MS,
            "paths": [],
            # Nothing is pinned until the experiment says what matters to it.
            "pinned": []
        }

        self._save_config(default_config)
        return default_config

    def _save_config(self, config: Dict[str, Any]) -> bool:
        """
        Save stats configuration to conf/stats.json.

        Args:
            config: Configuration dictionary to save

        Returns:
            True if save successful, False otherwise
        """
        try:
            os.makedirs("conf", exist_ok=True)
            # Whole or not at all: the acquisition, the current module and
            # the alert watcher read this file while it is being saved.
            # And kept as the last good copy (.bak, utils/conf_files.py).
            from ..utils import conf_files
            conf_files.save_json(self.config_path, config, indent=2)
            self.logger.info("Stats config saved successfully")
            return True
        except Exception as e:
            self.logger.error(f"Error saving stats config: {e}")
            return False

    def add_path(self, path: str, alias: Optional[str] = None, unit: Optional[str] = None) -> bool:
        """
        Add a new metric path to the configuration.

        Args:
            path: Graphite metric path (e.g., 'accelerator.terminal_voltage')
            alias: Optional friendly name for the metric
            unit: Optional unit ('kV', 'uA', 'counts/s'), recorded in the run's
                stats file so a column can be read without guessing its scale

        Returns:
            True if added successfully, False otherwise
        """
        if path_problem(path):
            return False
        path = path.strip()
        try:
            # Check if path already exists
            existing_paths = [p['path'] for p in self.stats_config.get('paths', [])]
            if path in existing_paths:
                self.logger.warning(f"Path already exists: {path}")
                return False

            # Add new path
            new_path_entry = {
                "path": path,
                "alias": alias or path,
                "unit": unit or "",
                "enabled": True
            }

            if 'paths' not in self.stats_config:
                self.stats_config['paths'] = []

            self.stats_config['paths'].append(new_path_entry)
            self._save_config(self.stats_config)

            self.logger.info(f"Added path: {path} (alias: {alias or path})")
            return True

        except Exception as e:
            self.logger.error(f"Error adding path: {e}")
            return False

    def remove_path(self, path: str) -> bool:
        """
        Remove a metric path from the configuration.

        Args:
            path: Graphite metric path to remove

        Returns:
            True if removed successfully, False otherwise
        """
        try:
            if 'paths' not in self.stats_config:
                return False

            initial_count = len(self.stats_config['paths'])
            self.stats_config['paths'] = [
                p for p in self.stats_config['paths']
                if p['path'] != path
            ]

            if len(self.stats_config['paths']) < initial_count:
                # A pin is a reference to a monitored metric; it goes with it.
                if isinstance(self.stats_config.get('pinned'), list):
                    self.stats_config['pinned'] = pinned_metrics.tolerant(
                        self.stats_config['pinned'], self.stats_config['paths'])
                self._save_config(self.stats_config)
                self.logger.info(f"Removed path: {path}")
                return True
            else:
                self.logger.warning(f"Path not found: {path}")
                return False

        except Exception as e:
            self.logger.error(f"Error removing path: {e}")
            return False

    def update_path(self, path: str, alias: Optional[str] = None, enabled: Optional[bool] = None,
                    unit: Optional[str] = None) -> bool:
        """
        Update a metric path configuration.

        Args:
            path: Graphite metric path to update
            alias: New alias (if provided)
            enabled: Enable/disable the path (if provided)
            unit: New unit (if provided; pass '' to clear it)

        Returns:
            True if updated successfully, False otherwise
        """
        try:
            if 'paths' not in self.stats_config:
                return False

            for path_entry in self.stats_config['paths']:
                if path_entry['path'] == path:
                    if alias is not None:
                        path_entry['alias'] = alias
                    if enabled is not None:
                        path_entry['enabled'] = enabled
                    if unit is not None:
                        path_entry['unit'] = unit

                    self._save_config(self.stats_config)
                    self.logger.info(f"Updated path: {path}")
                    return True

            self.logger.warning(f"Path not found: {path}")
            return False

        except Exception as e:
            self.logger.error(f"Error updating path: {e}")
            return False

    @property
    def metric_client(self):
        """
        What the series are read from: the built-in store, or this manager's
        Graphite client (services/metrics.py decides, from the settings).
        """
        return metrics.get_backend(self.graphite_client, self.stats_config)

    def get_backend_kind(self) -> str:
        return metrics.backend_kind(self.stats_config)

    def get_paths(self) -> List[Dict[str, Any]]:
        """
        Get all configured metric paths.

        Returns:
            List of path configuration dictionaries
        """
        return self.stats_config.get('paths', [])

    def get_enabled_paths(self) -> List[Dict[str, Any]]:
        """
        Get all enabled metric paths.

        Returns:
            List of enabled path configuration dictionaries
        """
        return [p for p in self.stats_config.get('paths', []) if p.get('enabled', True)]

    # ---------------------------------------------------------- pinned metrics
    def get_pinned(self) -> List[Dict[str, Any]]:
        """The cards at the top of the Stats page: path, label, unit, decimals."""
        return pinned_metrics.resolve(self.stats_config.get('pinned'), self.get_paths())

    def set_pinned(self, raw: Any) -> List[Dict[str, Any]]:
        """Replace the pinned list (its order is the order of the cards).

        Raises pinned_metrics.PinnedMetricError, with nothing changed, for a
        list that cannot be used, and OSError if it could not be written.
        """
        cleaned = pinned_metrics.clean(raw, self.get_paths())
        previous = self.stats_config.get('pinned')
        self.stats_config['pinned'] = cleaned
        if not self._save_config(self.stats_config):
            self.stats_config['pinned'] = previous
            raise OSError('The pinned metrics could not be saved to conf/stats.json.')
        return self.get_pinned()

    def get_graphite_prefix(self) -> str:
        """The experiment's metric subtree, e.g. 'daq.rates.12c12c'."""
        return metrics.rate_prefix(self.stats_config)

    def set_graphite_prefix(self, prefix: str) -> str:
        """Set the experiment's metric subtree and persist it.

        Returns the prefix actually stored — the same normalisation caendaq
        applies, so what the operator sees back is what the paths will use.
        Raises ValueError if nothing usable is left after normalising.
        """
        cleaned = self.normalize_prefix(prefix)
        self.stats_config['graphite_prefix'] = cleaned
        self._save_config(self.stats_config)
        self.logger.info(f"Graphite metric prefix set to '{cleaned}'")
        return cleaned

    # ----------------------------------------------------- rate sampling rate
    def get_sampling(self) -> Dict[str, int]:
        """The rate sampling cadence, in ms.

        'stats_interval_ms' is one knob for three things because caendaq does
        them in one tick: how often rates are recomputed, the window they are
        averaged over, and how often they reach Graphite. 'first' only paces the
        opening tick of a run.
        """
        return {
            "stats_interval_ms": int(self.stats_config.get(
                "stats_interval_ms", DEFAULT_STATS_INTERVAL_MS)),
            "stats_first_interval_ms": int(self.stats_config.get(
                "stats_first_interval_ms", DEFAULT_STATS_FIRST_INTERVAL_MS)),
            "min_ms": MIN_STATS_INTERVAL_MS,
            "max_ms": MAX_STATS_INTERVAL_MS,
        }

    def set_sampling(self, interval_ms: Optional[int] = None,
                     first_interval_ms: Optional[int] = None) -> Dict[str, int]:
        """Persist the sampling cadence and return what was actually stored.

        Clamped to the same range caendaq enforces, so the value echoed back to
        the UI is the value the collector will really use rather than what was
        typed. Either field may be sent alone.
        """
        if interval_ms is not None:
            self.stats_config['stats_interval_ms'] = self.clamp_interval(interval_ms)
        if first_interval_ms is not None:
            self.stats_config['stats_first_interval_ms'] = self.clamp_interval(first_interval_ms)
        self._save_config(self.stats_config)
        current = self.get_sampling()
        self.logger.info(
            f"Stats sampling set to {current['stats_interval_ms']} ms "
            f"(first {current['stats_first_interval_ms']} ms)")
        return current

    @staticmethod
    def clamp_interval(ms: Any) -> int:
        """Clamp to caendaq's accepted range. Raises ValueError on non-numbers,
        so a bad payload is a 400 rather than a silently ignored setting."""
        try:
            value = int(ms)
        except (TypeError, ValueError):
            raise ValueError(f"interval must be an integer number of milliseconds, got {ms!r}")
        return max(MIN_STATS_INTERVAL_MS, min(MAX_STATS_INTERVAL_MS, value))

    @staticmethod
    def normalize_prefix(prefix: str) -> str:
        """Normalise a metric prefix the way caendaq's StatsCollector does.

        A prefix is a dotted path, so dots survive; anything else Graphite would
        choke on becomes '_', and leading/trailing dots are trimmed because they
        would produce empty path segments.
        """
        if not isinstance(prefix, str) or len(prefix) > 200:
            raise ValueError("The metric prefix is a text of at most 200 characters, such as lunadaq.")
        raw = prefix.strip()
        cleaned = ''.join(
            c if (c.isalnum() and c.isascii()) or c in '.-' else '_' for c in raw
        ).strip('.')
        if not cleaned:
            raise ValueError("The metric prefix must contain at least one usable character.")
        return cleaned

    def get_last_value(self, path: str, from_time: str = '-10s') -> Tuple[Optional[float], Optional[datetime]]:
        """
        Fetch the last non-null value of a metric from the experiment's
        back-end (the built-in store or Graphite).

        Args:
            path: Graphite metric path
            from_time: Time range to query (default: '-10s')

        Returns:
            Tuple of (value, timestamp) or (None, None) if no data found
        """
        # Graphite occasionally returns empty/null tails (ingestion lag, brief
        # render hiccups). Walk through progressively wider windows so a
        # transient gap doesn't leave the caller with no value.
        windows = [from_time]
        for fallback in ('-1min', '-5min', '-30min'):
            if fallback not in windows:
                windows.append(fallback)

        for window in windows:
            for attempt in range(2):
                try:
                    data = self.metric_client.get_data(path, window, 'now')
                    for timestamp, value in reversed(data):
                        if value is not None:
                            return (value, timestamp)
                    break  # got a response, just no non-null points — widen window
                except GraphiteUnavailable:
                    # The server is known to be down. Widening the window or
                    # retrying cannot help, and this loop is an amplifier: four
                    # windows times two attempts is eight stalled queries for
                    # one caller. Give up on the whole path at once.
                    return (None, None)
                except Exception as e:
                    if attempt == 0:
                        self.logger.debug(
                            f"Graphite query failed for {path} (window {window}), retrying: {e}"
                        )
                        continue
                    self.logger.warning(
                        f"Graphite query failed for {path} (window {window}): {e}"
                    )
                    break  # try next window

        return (None, None)

    # A sample older than this many of its series' own steps (and at least
    # STALE_MIN_S) is not a value of now: a device switched off, renamed or
    # removed during the run leaves its column at 0, not frozen at its last value.
    STALE_STEPS = 3
    STALE_MIN_S = 30.0

    def get_fresh_value(self, path: str) -> Optional[float]:
        """The metric's last value when it is recent, else None (written as 0)."""
        try:
            data = self.metric_client.get_data(path, '-5min', 'now')
        except GraphiteUnavailable:
            return None
        except Exception as e:
            self.logger.debug(f"Query failed for {path}: {e}")
            return None
        points = [(t, v) for t, v in data if v is not None]
        if not points:
            return None
        last_time, last_value = points[-1]
        step = 0.0
        if len(points) > 1:
            step = _seconds(last_time) - _seconds(points[-2][0])
        age = time.time() - _seconds(last_time)
        if age > max(self.STALE_MIN_S, self.STALE_STEPS * max(step, 0.0)):
            return None
        return last_value

    @staticmethod
    def _format_row(fields: List[str]) -> str:
        """One CSV record. Fields that contain a comma or a quote are quoted."""
        cells = []
        for field in fields:
            if any(ch in field for ch in ',"\n'):
                cells.append('"' + field.replace('"', '""') + '"')
            else:
                cells.append(field)
        return ",".join(cells)

    @staticmethod
    def _column_title(path_entry: Dict[str, Any]) -> str:
        """A column heading: the metric's name, with its unit when it has one."""
        name = path_entry.get('alias') or path_entry['path']
        unit = (path_entry.get('unit') or '').strip()
        return f"{name} [{unit}]" if unit else name

    @staticmethod
    def _format_value(value: Any) -> str:
        """Format a metric value; missing/invalid samples become '0'."""
        if value is None:
            return "0"
        try:
            return f"{float(value):.6g}"
        except (TypeError, ValueError):
            return "0"

    def start_run(self, run_number: int) -> bool:
        """
        Start statistics collection for a new run.

        Creates stats.csv with its header and starts background collection thread.

        Args:
            run_number: Run number for data organization

        Returns:
            True if start successful, False otherwise
        """
        if self.collecting:
            if self.current_run_number == run_number:
                # Started (by the server, at the run's start) before any value
                # was chosen, and values chosen since: begin it again with
                # them. The file held only times. Otherwise it goes on.
                if self.stats_paths or not self.get_enabled_paths():
                    return True
                self.stop_run()
                return self.start_run(run_number)
            # Left over from a run stopped without closing it: it would go on
            # writing into that run's stats.csv for the whole new run.
            self.logger.warning(f"stats.csv of run {self.current_run_number} was still open; "
                                f"closing it to start run {run_number}")
            self.stop_run()
        with self.collection_lock:
            try:
                if self.collecting:
                    self.logger.warning("Already collecting stats")
                    return False

                # Create run directory; the first writer of a start claims it
                # (an old run's files are moved aside: claim_run_directory).
                run_dir = f"./data/run{run_number}"
                try:
                    from .daq_manager import get_daq_manager
                    get_daq_manager().claim_run_directory(int(run_number))
                except Exception as e:
                    self.logger.warning(f"Could not claim {run_dir}: {e}")
                os.makedirs(run_dir, exist_ok=True)

                self.stats_file = os.path.join(run_dir, "stats.csv")
                self.current_run_number = run_number
                self.run_start_time = time.time()

                # Freeze the set of columns for the whole run so data rows always
                # line up with the header.
                self.stats_paths = self.get_enabled_paths()
                self.stats_columns = ["Time [s]"] + [
                    self._column_title(p) for p in self.stats_paths
                ]

                # CSV, because this file is read by analysis code far more often
                # than by eye: the metadata stays in '#' comment lines that every
                # CSV reader can skip (pandas: read_csv(..., comment='#')), and
                # the column row carries the operator's own name and unit for
                # each metric, with its Graphite path recorded above so a column
                # can always be traced back to its source.
                # Local time with its offset from UTC: the file is read elsewhere too.
                start_iso = datetime.fromtimestamp(self.run_start_time).astimezone().isoformat(timespec='seconds')
                header_lines = [
                    "# WebDAQ run statistics",
                    f"# Run number: {run_number}",
                    f"# Start time: {start_iso}",
                    "# Format: CSV. The first column is the elapsed acquisition time in seconds;",
                    "# the rest are the metrics below, in this order. Missing samples are 0.",
                    "#",
                ]
                for entry in self.stats_paths:
                    unit = (entry.get('unit') or '').strip() or '-'
                    header_lines.append(
                        f"# Metric: {entry.get('alias') or entry['path']} | unit: {unit} "
                        f"| source: {entry['path']}")
                header_lines.append("#")
                header_lines.append(self._format_row(self.stats_columns))
                with open(self.stats_file, 'w') as f:
                    f.write("\n".join(header_lines) + "\n")

                # Start collection thread. Each run's thread carries its own
                # generation: a thread of an earlier run still stuck in a slow
                # query when this one starts sees it is not current and ends,
                # instead of writing rows into this run's file.
                self.collecting = True
                self._generation += 1
                self.collection_thread = threading.Thread(
                    target=self._collection_loop, args=(self._generation,),
                    daemon=True
                )
                self.collection_thread.start()

                self.logger.info(f"Stats collection started for run {run_number}")
                return True

            except Exception as e:
                self.logger.error(f"Error starting stats run: {e}")
                return False

    def stop_run(self) -> bool:
        """
        Stop statistics collection for current run.

        Returns:
            True if stop successful, False otherwise
        """
        # Signal the loop BEFORE taking the lock. Stopping a run must not wait
        # for a Graphite query that is still in flight: an unreachable server
        # can hold one for a long time, and the operator pressing Stop cannot be
        # made to wait for it.
        if not self.collecting:
            self.logger.warning("Not currently collecting stats")
            return False
        self.collecting = False
        self._generation += 1

        with self.collection_lock:
            try:
                # Wait for thread to finish (with timeout)
                if self.collection_thread and self.collection_thread.is_alive():
                    self.collection_thread.join(timeout=5)

                self.stats_file = None
                self.current_run_number = None
                self.run_start_time = None
                self.stats_paths = []
                self.stats_columns = []

                self.logger.info("Stats collection stopped")
                return True

            except Exception as e:
                self.logger.error(f"Error stopping stats run: {e}")
                return False

    def is_collecting(self) -> bool:
        """
        Check if stats collection is currently running.

        Returns:
            True if collecting, False otherwise
        """
        return self.collecting

    def _current(self, generation) -> bool:
        return self.collecting and (generation is None or generation == self._generation)

    def _collection_loop(self, generation=None):
        """
        Background thread loop for collecting statistics.

        Periodically fetches latest values from Graphite and writes to stats.csv.
        Similar pattern to current.py's acquisition thread.
        """
        collection_interval = 1.0  # seconds

        while self._current(generation):
            try:
                # Read the run's frozen state under the lock, then let it go: the
                # Graphite queries below can take seconds against a sick server,
                # and holding the lock across them would block stop_run().
                with self.collection_lock:
                    if not self._current(generation):
                        break
                    stats_file = self.stats_file
                    run_start_time = self.run_start_time
                    path_entries = list(self.stats_paths)

                if not stats_file or not run_start_time:
                    break

                elapsed_time = time.time() - run_start_time

                # One value per column, in the order frozen at start_run so each
                # lands under its header; missing samples become 0.
                fields = [f"{elapsed_time:.3f}"]
                for path_entry in path_entries:
                    if not self._current(generation):
                        break          # Stop was pressed mid-sample: drop this row
                    fields.append(self._format_value(self.get_fresh_value(path_entry['path'])))

                # A short row would put values under the wrong headings.
                if self._current(generation) and len(fields) == len(path_entries) + 1:
                    if os.path.exists(os.path.dirname(stats_file)):
                        try:
                            with open(stats_file, 'a') as f:
                                f.write(self._format_row(fields) + "\n")
                        except OSError as e:
                            from . import run_records
                            run_records.failed(self.current_run_number, 'stats.csv', e)
                            raise

                # Sleep before next collection
                time.sleep(collection_interval)

            except Exception as e:
                self.logger.error(f"Error in collection loop: {e}")
                time.sleep(collection_interval)

    def get_config_info(self) -> Dict[str, Any]:
        """
        Get current configuration information.

        Returns:
            Dictionary with config details
        """
        return {
            "metric_backend": self.get_backend_kind(),
            "graphite_host": self.graphite_client.host,
            "graphite_port": self.graphite_client.port,
            "graphite_prefix": self.get_graphite_prefix(),
            "paths_count": len(self.stats_config.get('paths', [])),
            "enabled_paths_count": len(self.get_enabled_paths()),
            "collecting": self.collecting,
            "current_run": self.current_run_number
        }


def _seconds(stamp) -> float:
    """A point's time as seconds since the epoch (a datetime is local time)."""
    if isinstance(stamp, datetime):
        return stamp.timestamp()
    return float(stamp)
