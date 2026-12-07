"""
The boards of a run that are reached through a driver (hardware/daq).

The acquisition (services/caen_acquisition.py) hands the boards that are
neither CAEN nor SIS3316 here, as it hands the SIS3316 boards to
sis3316_acquisition: this groups them by driver, walks each driver through its
lifecycle (open, configure, arm, start ... stop, close) and merges what the
drivers report, so that the acquisition — and through it every page — sees
one set of boards.

Also here: where a driver board's settings are kept (conf/<name>_<id>.json,
like every board's), and the rule for mixing drivers in one run.
"""

import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

from ..hardware.daq import registry
from ..hardware.daq.base import (DaqDriver, DriverError, RunContext, changed_board_settings,
                                 clean_board_settings, settings_path)
from ..utils.board_files import BOARD_FILE_LOCK, write_json_atomic

logger = logging.getLogger(__name__)


# ── calls made from a web request ────────────────────────────────────────────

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


# ── settings files ───────────────────────────────────────────────────────────

def load_settings(driver: DaqDriver, board: Dict[str, Any]) -> Dict[str, Any]:
    """A driver board's settings: its file, checked against the schemas."""
    try:
        with open(settings_path(board), 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        stored = {}
    return clean_board_settings(driver, board, stored)


def save_settings(driver: DaqDriver, board: Dict[str, Any], settings: Dict[str, Any]) -> None:
    os.makedirs('conf', exist_ok=True)
    document = {
        # Said in the file, so that a copy of it in a run directory explains itself.
        'driver': driver.key, 'driver_version': str(driver.version),
        'board': settings['board'], 'channels': settings['channels'],
    }
    with BOARD_FILE_LOCK:
        write_json_atomic(settings_path(board), document)


def ensure_settings_file(driver: DaqDriver, board: Dict[str, Any]) -> None:
    if not os.path.exists(settings_path(board)):
        save_settings(driver, board, load_settings(driver, board))


def apply_changes(driver: DaqDriver, board: Dict[str, Any], changes: Any, running: bool) -> Dict[str, Any]:
    """Check and store what a page sent, and tell the driver.

    Returns {'settings', 'applied', 'message'}: during a run a driver that
    cannot change settings online keeps taking data with the old ones, and the
    new ones wait in the file for the next start. SettingError refuses."""
    settings = changed_board_settings(driver, load_settings(driver, board), changes)
    save_settings(driver, board, settings)
    if running and not driver.capabilities.online_settings:
        return {'settings': settings, 'applied': False,
                'message': 'Saved. A run is going: the new settings apply from the next run.'}
    try:
        driver.settings_changed(board, settings)
    except DriverError as e:
        return {'settings': settings, 'applied': False, 'message': f'Saved, but not applied: {e}'}
    except Exception as e:
        logger.error(f'{driver.key}.settings_changed(board {board.get("id")}) failed: {e}', exc_info=True)
        return {'settings': settings, 'applied': False,
                'message': f'Saved, but the driver could not apply them: {e}'}
    return {'settings': settings, 'applied': True, 'message': ''}


# ── mixing drivers ───────────────────────────────────────────────────────────

def drivers_in(boards: List[Dict[str, Any]]) -> List[str]:
    """The driver keys of these boards, in order of first appearance."""
    keys: List[str] = []
    for board in boards:
        key = registry.driver_key(board)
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


# ── the run ──────────────────────────────────────────────────────────────────

class DriverRuns:
    """The driver boards of the configured run."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # [(driver, [board, ...])], in the order the drivers first appear.
        self._groups: List[Tuple[DaqDriver, List[Dict[str, Any]]]] = []
        self._by_board: Dict[str, DaqDriver] = {}
        self._running = False

    def boards(self) -> List[Dict[str, Any]]:
        return [board for _, boards in self._groups for board in boards]

    def driver_of(self, board_id: Any) -> Optional[DaqDriver]:
        return self._by_board.get(str(board_id))

    def is_running(self) -> bool:
        return self._running

    def configure(self, boards: List[Dict[str, Any]], context: RunContext) -> bool:
        """open → configure → arm, for every driver. On a refusal, whatever
        was opened is closed again and the reason is logged."""
        with self._lock:
            self._release()
            groups: Dict[str, Tuple[DaqDriver, List[Dict[str, Any]]]] = {}
            for board in boards:
                driver = registry.driver_for(board)
                if driver is None:
                    logger.error(registry.missing_reason(board))
                    return False
                groups.setdefault(driver.key, (driver, []))[1].append(board)
            opened: List[DaqDriver] = []
            try:
                for driver, mine in groups.values():
                    driver.open(mine, context)
                    opened.append(driver)
                    driver.configure({str(b['id']): load_settings(driver, b) for b in mine})
                    driver.arm()
            except Exception as e:
                logger.error(f'The driver boards could not be made ready: {e}',
                             exc_info=not isinstance(e, DriverError))
                for driver in opened:
                    self._quietly(driver.close)
                return False
            self._groups = list(groups.values())
            self._by_board = {str(b['id']): driver for driver, mine in self._groups for b in mine}
            return True

    def start(self) -> bool:
        with self._lock:
            started: List[DaqDriver] = []
            try:
                for driver, _ in self._groups:
                    driver.start()
                    started.append(driver)
            except Exception as e:
                logger.error(f'A driver did not start: {e}', exc_info=not isinstance(e, DriverError))
                for driver in started:
                    self._quietly(driver.stop)
                for driver, _ in self._groups:
                    self._quietly(driver.close)
                return False
            self._running = bool(self._groups)
            return True

    def stop(self) -> bool:
        """Stop and close every driver. The boards stay known (their spectra
        can still be looked at) until the next configure(). False when a
        driver did not stop; a close that fails after a stop is only logged
        (the boards did stop)."""
        with self._lock:
            self._running = False
            ok = True
            for driver, _ in self._groups:
                ok = self._quietly(driver.stop) and ok
                self._quietly(driver.close)
            return ok

    def _release(self) -> None:
        for driver, _ in self._groups:
            if driver.is_running():
                self._quietly(driver.stop)
            self._quietly(driver.close)
        self._groups, self._by_board, self._running = [], {}, False

    @staticmethod
    def _quietly(call) -> bool:
        try:
            call()
            return True
        except Exception as e:
            logger.error(f'{getattr(call, "__qualname__", call)} failed: {e}')
            return False

    # ── what the drivers report, merged ──────────────────────────────────────

    def stats(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not self._running:
            return out
        for driver, _ in self._groups:
            try:
                for board in driver.stats():
                    board = dict(board)
                    board['webdaq_id'] = str(board.get('board_id', ''))
                    board['driver'] = driver.key
                    out.append(board)
            except Exception as e:
                logger.debug(f'{driver.key}.stats() failed: {e}')
        return out

    def health(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        if not self._running:
            return out
        for driver, _ in self._groups:
            try:
                for board_id, entry in driver.health().items():
                    out[str(board_id)] = {'failed': bool(entry.get('failed')),
                                          'failures': int(entry.get('failures') or 0)}
            except Exception as e:
                logger.debug(f'{driver.key}.health() failed: {e}')
        return out

    def diagnostics(self) -> Dict[str, Dict[str, Any]]:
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

    def board_info(self, board_id: Any) -> Optional[Dict[str, Any]]:
        driver = self.driver_of(board_id)
        if driver is None:
            return None
        try:
            info = dict(driver.board_info(str(board_id)) or {})
        except Exception as e:
            logger.debug(f'{driver.key}.board_info({board_id}) failed: {e}')
            info = {}
        info['board_id'] = str(board_id)
        info.setdefault('model_name', info.get('model'))
        info['data_formats'] = [f.describe() for f in driver.data_formats]
        return info

    def software_versions(self) -> Dict[str, Any]:
        """{'drivers': {key: {'label', 'version', ...}}} for the run's record."""
        drivers: Dict[str, Any] = {}
        for driver, _ in self._groups:
            entry = {'label': driver.label, 'version': str(driver.version)}
            try:
                entry.update(driver.software_versions() or {})
            except Exception as e:
                logger.debug(f'{driver.key}.software_versions() failed: {e}')
            drivers[driver.key] = entry
        return drivers

    def set_stats_interval(self, interval_ms: int) -> None:
        # A driver reads it from its RunContext; one that can follow a change
        # mid-run says so by having this method.
        for driver, _ in self._groups:
            setter = getattr(driver, 'set_stats_interval', None)
            if callable(setter):
                self._quietly(lambda: setter(int(interval_ms)))

    # ── arrays for the spy ───────────────────────────────────────────────────

    def array(self, board_id: Any, kind: str, channel: int, wave_kind: str = 'any',
              pileup: bool = True, saturated: bool = True):
        driver = self.driver_of(board_id)
        if driver is None:
            return None
        if kind == 'waveform':
            return driver.waveform(str(board_id), int(channel), wave_kind or 'any')
        # Only a driver that says so is asked for part of its events: another
        # one's spectrum() does not take the two.
        if not (pileup and saturated) and getattr(driver, 'spectra_by_event_class', False):
            return driver.spectrum(str(board_id), int(channel), kind,
                                   pileup=pileup, saturated=saturated)
        return driver.spectrum(str(board_id), int(channel), kind)

    def events(self, board_id: Any, channel: int) -> int:
        driver = self.driver_of(board_id)
        return int(driver.events(str(board_id), int(channel))) if driver is not None else 0


_instance: Optional[DriverRuns] = None
_instance_lock = threading.Lock()


def get_driver_runs() -> DriverRuns:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = DriverRuns()
        return _instance
