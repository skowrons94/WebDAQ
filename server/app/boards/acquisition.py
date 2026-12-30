"""
The acquisition: every board of a run, through its driver.

configure() groups the run's boards by driver and opens each driver; start()
and stop() walk the drivers in one loop (a driver with a higher start_order,
a CAEN chain waiting for its start signal, starts last and stops first); the
rates, the board health, the counters, the record and the spectra are the
drivers' answers merged. Board indices (board_index()) are the positions in
the run's board list, whatever the driver.

Also here: the rule for mixing drivers in one run, where the rates are sent,
and the online coincidences and rate history that follow a run.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from ..core import hang_guard
from ..services import demo
from .drivers import registry
from .drivers.base import DaqDriver, DriverError, RunContext

logger = logging.getLogger(__name__)

_STATS_FILE = "conf/stats.json"
_DEFAULT_CARBON_PORT = 2003   # Graphite/Carbon plaintext ingestion port


def rate_target() -> Tuple[str, int, str]:
    """(host, carbon_port, prefix) the boards send their rates to, from
    conf/stats.json. Host '' or 'localhost' with nothing listening just means
    best-effort/no push.

    'graphite_prefix' is the root of the metric tree and belongs to the
    EXPERIMENT, not to a board: set it to e.g. 'daq.rates.12c12c' and that
    campaign owns the subtree, with boards below it as bo_<VME board id>.
    Which server that is (a Graphite's Carbon port, or WebDAQ's own listener)
    is decided in services/metrics.py; the drivers are given an address that
    speaks Carbon's line protocol."""
    from ..services import metrics
    try:
        cfg = metrics.read_config(_STATS_FILE)
        host, port = metrics.push_target(cfg)
        return host, port, metrics.rate_prefix(cfg)
    except Exception:
        return "", _DEFAULT_CARBON_PORT, metrics.DEFAULT_RATE_PREFIX


def sampling() -> Tuple[int, int]:
    """(interval_ms, first_interval_ms) of the rate sampling, from
    conf/stats.json. One tick samples, differences and pushes, so interval_ms
    is the refresh rate, the averaging window and the Graphite resolution at
    once; first_interval_ms only paces the opening tick, so a long window
    still shows numbers seconds after Start."""
    from ..services.stats_manager import (DEFAULT_STATS_INTERVAL_MS, DEFAULT_STATS_FIRST_INTERVAL_MS,
                                          MIN_STATS_INTERVAL_MS, MAX_STATS_INTERVAL_MS)
    from ..services.metrics import read_config

    def clamp(value: Any, fallback: int) -> int:
        try:
            return max(MIN_STATS_INTERVAL_MS, min(MAX_STATS_INTERVAL_MS, int(value)))
        except (TypeError, ValueError):
            return fallback

    cfg = read_config(_STATS_FILE)
    return (clamp(cfg.get("stats_interval_ms"), DEFAULT_STATS_INTERVAL_MS),
            clamp(cfg.get("stats_first_interval_ms"), DEFAULT_STATS_FIRST_INTERVAL_MS))


def webdaq_version() -> str:
    """WebDAQ's own version (server/webdaq_version.py says where it comes
    from), or 'unknown'. Recorded with every run."""
    try:
        import webdaq_version as version
        return version.version()
    except Exception:
        return "unknown"


# ── mixing drivers ───────────────────────────────────────────────────────────

def drivers_in(boards: List[Dict[str, Any]]) -> List[str]:
    """The driver keys of these boards, in order of first appearance."""
    keys: List[str] = []
    for board in boards:
        key = registry.board_kind(board)
        if key not in keys:
            keys.append(key)
    return keys


def run_refusal(boards: List[Dict[str, Any]]) -> Optional[str]:
    """Why a run cannot start with these boards as far as their drivers go, or None.

    A board whose driver is not installed cannot take data. Boards of
    different drivers have no common start and no common clock, so they may
    share a run only when each driver says its boards can free-run."""
    for board in boards:
        if registry.driver_for(board) is None:
            return registry.missing_reason(board)
    keys = drivers_in(boards)
    if len(keys) > 1:
        tied = [registry.get(key).label for key in keys
                if not registry.get(key).driver.capabilities.free_running]
        if tied:
            return (f'{", ".join(tied)} cannot take data together with boards of another kind: '
                    f'{"it needs" if len(tied) == 1 else "they need"} a common start that the '
                    f'other boards do not have. Remove one kind from the board list.')
    return None


def mixed_notice(boards: List[Dict[str, Any]]) -> Optional[str]:
    """What the run page says when the boards are of different drivers."""
    keys = drivers_in(boards)
    if len(keys) < 2:
        return None
    labels = [(registry.get(key).label if registry.get(key) else key) for key in keys]
    return (f'These boards are read by different drivers ({", ".join(labels)}). Each kind runs on '
            f'its own clock: their time stamps are not synchronised with each other.')


def _by_driver(boards: List[Dict[str, Any]]) -> List[Tuple[DaqDriver, List[Dict[str, Any]]]]:
    """The boards grouped by driver, in start order (missing drivers left out)."""
    groups: Dict[str, Tuple[DaqDriver, List[Dict[str, Any]]]] = {}
    for board in boards:
        driver = registry.driver_for(board)
        if driver is not None:
            groups.setdefault(driver.key, (driver, []))[1].append(board)
    return sorted(groups.values(), key=lambda group: group[0].start_order)


def _timed(driver: DaqDriver, what: str, call, limit_s: float):
    """A driver's call, given up after its declared time (start_timeout_s,
    stop_timeout_s): a device that hangs must not keep the run lock for good.
    Once given up, the driver's next calls fail at once until it returns."""
    if isinstance(limit_s, bool) or not isinstance(limit_s, (int, float)) or limit_s <= 0:
        limit_s = DaqDriver.stop_timeout_s       # a driver that declares none usable
    return hang_guard.call(('driver', driver.key), what, call, limit_s,
                           lambda w: f"The {driver.label or driver.key} boards do not answer ({w} hangs). "
                                     f"Check their link; restart the computer if it lasts.")


def _starting(driver: DaqDriver, what: str, call):
    return _timed(driver, what, call, driver.start_timeout_s)


def _stopping(driver: DaqDriver, what: str, call):
    return _timed(driver, what, call, driver.stop_timeout_s)


def _quietly(call) -> bool:
    try:
        call()
        return True
    except Exception as e:
        logger.error(f'{getattr(call, "__qualname__", call)} failed: {e}')
        return False


class Acquisition:
    """The boards of the configured run, each through its driver."""

    def __init__(self, test_flag: bool = False):
        self.test_flag = bool(test_flag)
        # [(driver, [board, ...])] in start order; kept after a stop (the
        # spectra can still be looked at) until the next configure().
        self._groups: List[Tuple[DaqDriver, List[Dict[str, Any]]]] = []
        self._boards: List[Dict[str, Any]] = []     # the run's boards: index i is board index i
        self._by_board: Dict[str, DaqDriver] = {}
        self._running = False
        # Where the configured run's files go, and which (see configure()).
        self.run_files: Optional[Dict[str, Any]] = None
        # Why the last stop() did not stop everything ("" when it did).
        self.last_stop_error = ""
        self.last_start_error = ""     # why the last configure() or start() failed
        # Lines the drivers asked for in the notes of the run that just stopped.
        self.stop_notes: List[str] = []

    # ── status ───────────────────────────────────────────────────────────────

    def is_running(self) -> bool:
        return self._running

    def get_boards(self) -> List[Dict[str, Any]]:
        """The run's boards: index i here is board index i."""
        return self._boards

    def board_index(self, board_id: Any) -> Optional[int]:
        for i, b in enumerate(self._boards):
            if str(b["id"]) == str(board_id):
                return i
        return None

    def driver_of(self, board_id: Any) -> Optional[DaqDriver]:
        return self._by_board.get(str(board_id))

    def simulated(self) -> bool:
        """Whether the configured run is simulated data (test or demo mode)."""
        return demo.run_is_simulated(self._boards)

    def _stop_order(self):
        return sorted(self._groups, key=lambda group: -group[0].start_order)

    # ── the run ──────────────────────────────────────────────────────────────

    def configure(self, boards: List[Dict[str, Any]], run: int, out_dir: str,
                  max_file_bytes: int = 0, write: bool = True) -> bool:
        """Open every driver for the run (open, configure, arm). Call before
        start(). write=False runs without files (tuning, Save off)."""
        self._release()
        self.last_start_error = ""
        # A saved run whose coincidence settings say "coincidences only"
        # writes no raw files for the boards that hand their hits over: the
        # coincidence file is then its record (services/coincidences.py).
        raw = bool(write) and not self._coincidences_only(boards)
        simulated = bool(self.test_flag or demo.run_is_simulated(boards))
        self.run_files = {"run": int(run), "out_dir": out_dir, "save": bool(write), "raw": raw,
                          "max_file_bytes": int(max_file_bytes or 0), "software": webdaq_version(),
                          "simulated": simulated}
        for board in boards:
            if registry.driver_for(board) is None:
                logger.error(registry.missing_reason(board))
                return False
        interval_ms, first_ms = sampling()
        graphite = rate_target()
        if simulated:
            # Rates that were never measured are not sent to the laboratory's
            # monitoring server.
            graphite = ("", graphite[1], graphite[2])
        context = RunContext(run=int(run), out_dir=out_dir, write=bool(write), raw=raw,
                             max_file_bytes=int(max_file_bytes or 0),
                             stats_interval_ms=interval_ms, stats_first_interval_ms=first_ms,
                             graphite=graphite, software=webdaq_version(), test_mode=self.test_flag)
        groups = _by_driver(boards)
        opened: List[DaqDriver] = []
        try:
            for driver, mine in groups:
                _starting(driver, 'open()', lambda: driver.open(mine, context))
                opened.append(driver)
                settings = {str(b['id']): driver.load_settings(b) for b in mine}
                _starting(driver, 'configure()', lambda: driver.configure(settings))
                _starting(driver, 'arm()', driver.arm)
        except Exception as e:
            self.last_start_error = str(e)
            logger.error(f'The boards could not be made ready: {e}',
                         exc_info=not isinstance(e, (DriverError, hang_guard.Hung)))
            for driver in opened:
                _quietly(lambda: _stopping(driver, 'close()', driver.close))
            return False
        self._groups = groups
        self._boards = list(boards)
        self._by_board = {str(b['id']): driver for driver, mine in groups for b in mine}
        logger.info(f"Acquisition configured with {len(boards)} board(s), run {run}")
        return True

    def _release(self) -> None:
        """Whatever the last run left open."""
        for driver, _ in self._groups:
            if driver.is_running():
                _quietly(lambda: _stopping(driver, 'stop()', driver.stop))
            _quietly(lambda: _stopping(driver, 'close()', driver.close))
        self._groups, self._boards, self._by_board, self._running = [], [], {}, False

    def start(self) -> bool:
        if not self._groups:
            logger.error("start() called before configure()")
            return False
        # What has started so far: on any failure exactly these are stopped
        # again, so no board is left acquiring for a run that never began.
        started: List[DaqDriver] = []
        try:
            # The hit export is switched on before any board starts: a
            # coincidence file must begin with the run's first hit.
            self._start_coincidences()
            files = self.run_files or {}
            if files.get("save") and not files.get("raw", True) and not self._coincidence_file_open():
                # The file is this run's only record: no run without it.
                logger.error("This run keeps only the coincidence file, and it could not be "
                             "opened: the run is not started")
                return self._undo_start(started)
            for driver, _ in self._groups:
                _starting(driver, 'start()', driver.start)
                started.append(driver)
            self._running = True
            logger.info("Acquisition started")
            self._start_rate_history()
            return True
        except Exception as e:
            self.last_start_error = str(e)
            logger.error(f"Error starting acquisition: {e}")
            return self._undo_start(started)

    def _undo_start(self, started: List[DaqDriver]) -> bool:
        """Stop what a failed start had started, each on its own, let go of
        the boards and close the coincidence file. Always False."""
        self.last_stop_error = "; ".join(self._stop_each([g for g in reversed(self._groups) if g[0] in started]))
        for driver, _ in self._groups:
            if driver not in started:
                _quietly(lambda: _stopping(driver, 'close()', driver.close))
        self._finish_coincidences()
        return False

    def stop(self) -> bool:
        """Stop every driver, each on its own: one that fails must not leave
        the others acquiring. The coincidence file is closed whatever happens
        (in coincidences-only mode it is the run's only record). The
        acquisition is idle afterwards. False when a driver's stop failed;
        last_stop_error says which (whether its boards still acquire is read
        from them: BoardManager.still_acquiring)."""
        self._running = False
        failed = self._stop_each(self._stop_order())
        try:
            self._finish_coincidences()
        except Exception as e:
            logger.error(f"Error closing the coincidence file: {e}")
            failed.append(f"the coincidence file was not closed ({e})")
        try:
            from ..services.rate_history import get_rate_history
            get_rate_history().stop()
        except Exception:
            pass
        self.stop_notes = [note for driver, _ in self._groups for note in driver.notes()]
        self.last_stop_error = "; ".join(failed)
        if not failed:
            logger.info("Acquisition stopped")
        return not failed

    def _stop_each(self, groups) -> List[str]:
        """Stop and close each driver of these (driver, boards): what did not
        stop, in words ("V1730 0 did not stop (why)")."""
        failed = []
        for driver, mine in groups:
            try:
                _stopping(driver, 'stop()', driver.stop)
            except Exception as e:
                logger.error(f"Error stopping the {driver.label} boards: {e}")
                names = ', '.join(f"{b.get('name', 'board')} {b.get('id')}" for b in mine)
                failed.append(f"{names or driver.label} did not stop ({str(e).strip() or 'no reason given'})")
            _quietly(lambda: _stopping(driver, 'close()', driver.close))
        return failed

    # ── coincidences and the rate history ───────────────────────────────────

    def _start_rate_history(self) -> None:
        try:
            from ..services.rate_history import get_rate_history
            get_rate_history().start(self, (self.stats_interval() or 1000) / 1000.0)
        except Exception as e:
            logger.error(f"The run's rate history could not start: {e}")

    def _start_coincidences(self) -> None:
        # Never allowed to fail a run: coincidences are a view on the data.
        try:
            from ..services.coincidences import get_coincidence_builder
            get_coincidence_builder().start(self)
        except Exception as e:
            logger.error(f"Online coincidences could not start: {e}")

    def _coincidence_file_open(self) -> bool:
        try:
            from ..services.coincidences import get_coincidence_builder
            return get_coincidence_builder().writing()
        except Exception:
            return False

    def _finish_coincidences(self) -> None:
        try:
            from ..services.coincidences import get_coincidence_builder
            get_coincidence_builder().finish()
        except Exception as e:
            logger.error(f"Online coincidences did not finish cleanly: {e}")

    def coincidences_only_refusal(self, boards) -> Optional[str]:
        """Why a saved run with "coincidences only" cannot start with these
        boards, or None. The run is refused rather than written another way:
        writing the raw data instead fills a disk nobody planned for, and
        writing the coincidence file without a working gate loses the run."""
        try:
            from ..services.coincidences import get_coincidence_builder
            builder = get_coincidence_builder()
            if not builder.raw_data_off():
                return None
            why = builder.cannot_replace_raw(boards)
        except Exception as e:
            return f"the coincidence settings cannot be read ({e})"
        if why:
            return why
        missing = [driver.lossless_hits_missing() for driver, _ in
                   sorted(_by_driver(boards), key=lambda group: -group[0].start_order)]
        missing = [m for m in missing if m]
        return ("it needs " + " and ".join(missing)) if missing else None

    def _coincidences_only(self, boards) -> bool:
        """Whether this run leaves out the raw files (the start has already
        refused a run that asks for it and cannot)."""
        try:
            from ..services.coincidences import get_coincidence_builder
            if not get_coincidence_builder().raw_data_off():
                return False
        except Exception:
            return False
        why = self.coincidences_only_refusal(boards)
        if why:
            logger.warning(f"Coincidences only was asked for, but {why}: the raw data files "
                           f"are written as usual")
            return False
        logger.info("Coincidences only: this run writes no raw data files")
        return True

    def hit_sources(self) -> Dict[str, Dict[str, Any]]:
        """The hits of the run's boards for the coincidences, by board id:
        the driver's callables and the board's clock domain."""
        domains = self.clock_domains(self._boards)
        out: Dict[str, Dict[str, Any]] = {}
        for board in self._boards:
            board_id = str(board["id"])
            driver = self.driver_of(board_id)
            source = driver.hit_source(board_id) if driver is not None else None
            if source:
                out[board_id] = dict(source, domain=domains.get(board_id, f"board-{board_id}"))
        return out

    @staticmethod
    def clock_domains(boards: List[Dict[str, Any]]) -> Dict[str, str]:
        """board id -> clock domain: boards with one name share a time base."""
        out: Dict[str, str] = {str(b["id"]): f"board-{b['id']}" for b in boards}
        for driver, mine in _by_driver(boards):
            out.update(driver.clock_domains(mine))
        return out

    @staticmethod
    def sync_mode(boards: List[Dict[str, Any]]) -> str:
        """'daisy-chain' when any board waits for an external start, else
        'independent'. Read from the boards' own settings, so it cannot drift
        out of step with what the hardware does."""
        for driver, mine in _by_driver(boards):
            if any(driver.synchronised(b) for b in mine):
                return "daisy-chain"
        return "independent"

    # ── what the drivers report, merged ──────────────────────────────────────

    def stats(self) -> List[Dict[str, Any]]:
        """Per board and channel: the rates (event, pile-up, lost, saturated per
        second), the file write rate, 'failed'. Empty between runs."""
        out: List[Dict[str, Any]] = []
        if not self._running:
            return out
        for driver, _ in self._stop_order():
            try:
                for entry in driver.stats():
                    # webdaq_id: the board as the pages know it.
                    entry.setdefault("webdaq_id", str(entry.get("board_id", "")))
                    entry["driver"] = driver.key
                    out.append(entry)
            except Exception as e:
                logger.debug(f"{driver.key}.stats() failed: {e}")
        return out

    def board_health(self) -> Dict[str, Dict[str, Any]]:
        """{board id: {'failed': bool, 'failures': int, 'not_answering': bool}}
        during a run."""
        out: Dict[str, Dict[str, Any]] = {}
        if not self._running:
            return out
        for driver, _ in self._groups:
            try:
                for board_id, entry in driver.health().items():
                    out[str(board_id)] = {'failed': bool(entry.get('failed')),
                                          'failures': int(entry.get('failures') or 0),
                                          'not_answering': bool(entry.get('not_answering'))}
            except Exception as e:
                logger.debug(f'{driver.key}.health() failed: {e}')
        return out

    def board_diagnostics(self) -> Dict[str, Dict[str, Any]]:
        """Every readout counter of each board this run, for the Board Health
        page and the stall watch. Empty between runs."""
        out: Dict[str, Dict[str, Any]] = {}
        if not self._running:
            return out
        for driver, _ in self._groups:
            try:
                for board_id, counters in driver.counters().items():
                    out[str(board_id)] = dict(counters)
            except Exception as e:
                logger.debug(f'{driver.key}.counters() failed: {e}')
        return out

    def board_fail_meaning(self) -> str:
        """What 'failed' means for the run's boards, for the page."""
        meanings = []
        for driver, _ in self._groups:
            text = driver.fail_meaning()
            if text and text not in meanings:
                meanings.append(text)
        return " ".join(meanings)

    def writer_failure(self) -> Optional[float]:
        """When the run's data file stopped being written, or None."""
        for driver, _ in self._groups:
            at = driver.writer_failure()
            if at:
                return at
        return None

    def connected_in_run(self, board_id: Any) -> bool:
        driver = self.driver_of(board_id)
        return self._running and driver is not None and driver.connected_in_run(str(board_id))

    def set_graphite(self, host: str = "", port: Optional[int] = None, prefix: Optional[str] = None) -> None:
        """Where the running boards send their rates (when the stats settings
        change; conf/stats.json for anything not given). A live run continues
        its series under the new path from its next interval."""
        if host == "" and port is None and prefix is None:
            host, port, prefix = rate_target()
        else:
            if port is None:
                port = _DEFAULT_CARBON_PORT
            if prefix is None:
                prefix = ""      # empty = leave the collector's prefix alone
        for driver, _ in self._groups:
            driver.set_graphite(str(host), int(port), str(prefix))

    def set_stats_interval(self, interval_ms: Optional[int] = None) -> Optional[int]:
        """Change the rate sampling of a live run, in ms (conf/stats.json when
        not given). The interval now applied, or None when no run is going;
        the stored value is used by the next run either way."""
        if interval_ms is None:
            interval_ms, _ = sampling()
        for driver, _ in self._groups:
            driver.set_stats_interval(int(interval_ms))
        applied = self.stats_interval()
        if applied is not None:
            return applied
        return int(interval_ms) if self._running else None

    def stats_interval(self) -> Optional[int]:
        """The live run's sampling interval in ms, or None."""
        for driver, _ in self._groups:
            interval = driver.stats_interval()
            if interval is not None:
                return interval
        return None

    # ── the spectra of the run, by board index ───────────────────────────────

    def _at(self, board_index: Optional[int]):
        try:
            board_id = str(self._boards[board_index]["id"])
        except (IndexError, KeyError, TypeError):
            return None, None
        return self.driver_of(board_id), board_id

    def splits_event_classes(self, board: Dict[str, Any]) -> bool:
        """Whether this board's spectra can be read without its pile-up or its
        saturated events, for the whole run so far."""
        driver = registry.driver_for(board)
        return bool(driver.spectra_by_event_class) if driver is not None else False

    def spectrum(self, board_index: Optional[int], channel: int, kind: str, **classes):
        """classes: pileup= / saturated=, for a board whose spectra split them."""
        driver, board_id = self._at(board_index)
        if driver is None:
            return None
        if classes and not driver.spectra_by_event_class:
            classes = {}
        return driver.spectrum(board_id, int(channel), kind, **classes)

    def waveform(self, board_index: Optional[int], channel: int, kind: str = 'any'):
        driver, board_id = self._at(board_index)
        return driver.waveform(board_id, int(channel), kind or 'any') if driver is not None else None

    def trace(self, board_index: Optional[int], channel: int, which: str):
        driver, board_id = self._at(board_index)
        return driver.trace(board_id, int(channel), which) if driver is not None else None

    def events(self, board_index: Optional[int], channel: int) -> int:
        driver, board_id = self._at(board_index)
        return int(driver.events(board_id, int(channel))) if driver is not None else 0

    def dual_trace(self, board_index: Optional[int]) -> bool:
        driver, board_id = self._at(board_index)
        return bool(driver.dual_trace(board_id)) if driver is not None else False

    def driver_at(self, board_index: Optional[int]) -> Optional[DaqDriver]:
        return self._at(board_index)[0]

    # ── the record ───────────────────────────────────────────────────────────

    def software_versions(self, boards: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Versions of everything in the acquisition chain, for run metadata:
        which build of each driver produced the data, and whether it was real
        hardware or simulated. `boards`: the run's by default."""
        import platform
        import sys
        boards = self._boards if boards is None else boards
        simulated = demo.run_is_simulated(boards)
        info: Dict[str, Any] = {
            "webdaq": webdaq_version(),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "acquisition_mode": "mock" if simulated else "hardware",
        }
        if simulated:
            # Said in so many words, for whoever reads the record later.
            info["simulated"] = True
        # Which driver read which kind of board, and its version: with the
        # hardware open to plug-ins, "WebDAQ x.y" no longer says what took the data.
        drivers: Dict[str, Any] = {}
        for driver, _ in _by_driver(boards):
            info.update(driver.library_versions())
            entry = {"label": driver.label, "version": str(driver.version)}
            try:
                entry.update(driver.software_versions() or {})
            except Exception as e:
                logger.debug(f'{driver.key}.software_versions() failed: {e}')
            drivers[driver.key] = entry
        if drivers:
            info["drivers"] = drivers
        return info

    def board_info(self, board_id: Any) -> Optional[Dict[str, Any]]:
        """A board of the run as its hardware reports it; None outside a run."""
        driver = self.driver_of(board_id)
        if driver is None:
            return None
        try:
            info = driver.board_info(str(board_id))
        except Exception as e:
            logger.debug(f'{driver.key}.board_info({board_id}) failed: {e}')
            info = None
        if info is None:
            return None
        info = dict(info)
        info['board_id'] = str(board_id)
        if 'model' in info:
            info.setdefault('model_name', info.get('model'))
        info['data_formats'] = [f.describe() for f in driver.data_formats]
        return info

    def board_info_all(self) -> List[Dict[str, Any]]:
        """board_info() for every board, in acquisition (chain) order. Empty
        when no run is configured."""
        out: List[Dict[str, Any]] = []
        for b in self._boards:
            info = self.board_info(str(b["id"]))
            if info is not None:
                # Carry the WebDAQ-side identity too, so the record is complete
                # even for fields the hardware does not report.
                info["configured_name"] = b.get("name")
                info["configured_dpp"] = b.get("dpp")
                info["link_type"] = b.get("link_type")
                # And which driver read it: the data are only as readable as
                # the record of what produced them.
                described = registry.describe_board(b)
                info["driver"] = described["driver"]
                info["driver_label"] = described["driver_label"]
                info["driver_version"] = described["driver_version"]
                out.append(info)
        return out


_acquisition: Optional[Acquisition] = None


def get_acquisition(test_flag: bool = False) -> Acquisition:
    global _acquisition
    if _acquisition is None:
        _acquisition = Acquisition(test_flag=test_flag)
    return _acquisition
