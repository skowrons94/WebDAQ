"""
Demo mode: trying the whole program without any hardware.

A property of the experiment (conf/demo.json in its working directory), so a
demo experiment and a real one live side by side under one installation. It
is switched on from the pages (the setup guide, Settings → Demo mode), or
from the command line (`main.py --demo`, `standalone.py serve <dir> --demo`).

What it changes:

* a **simulated board** can be added like a real one. It is an entry of the
  board list marked ``"simulated": true``, read by the demo driver
  (hardware/daq/builtin.py) instead of a digitizer: its events are drawn
  from services/demo_source.py (peaks on a background, following a
  simulated beam), and the spectra, the rates and the saved event file all
  come from those same events;
* the **simulated current module** (hardware/current/simulated.py) can be
  chosen, and is chosen when demo mode is switched on in an experiment that
  measures no current.

What keeps simulated data from being taken for a measurement:

* real and simulated boards never take data together: a simulated board is
  only added in demo mode and to a list without real boards, a real board
  only outside demo mode and to a list without simulated ones, and a run
  does not start where the list and the mode disagree (`run_refusal`);
* every run taken this way says ``simulated`` in its record (the run
  database, metadata.json, the RO-Crate, the run list), for good: switching
  demo mode off deletes nothing and un-marks nothing.

The TEST_FLAG environment variable is the developers' switch and stays what
it was: every board simulated, whatever the list says. Its runs are marked
simulated as well.
"""

import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional

from ..utils.board_files import write_json_atomic

logger = logging.getLogger(__name__)

DEMO_FILE = os.path.join('conf', 'demo.json')
# What the board list shows as the link of a simulated board.
SIMULATED_LINK = 'Simulated'
# The simulated current module (hardware/current/simulated.py).
CURRENT_MODULE = 'simulated'

_lock = threading.Lock()
# (mtime, enabled): the file is asked about on every listing of the current
# modules and every board check, and read again only when it changed — by
# this server, or by somebody copying a conf/ directory under it.
_cached: Optional[tuple] = None


class DemoError(ValueError):
    """A refusal with a message meant for the person at the screen."""


def test_flag() -> bool:
    """The developers' all-or-nothing switch (see the module comment)."""
    return str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')


def enabled() -> bool:
    """Whether this experiment is in demo mode."""
    global _cached
    try:
        mtime = os.stat(DEMO_FILE).st_mtime_ns
    except OSError:
        _cached = None
        return False
    cached = _cached
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        # utf-8-sig: a person may have edited it on Windows.
        with open(DEMO_FILE, 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
        value = isinstance(stored, dict) and stored.get('enabled') is True
    except (OSError, ValueError) as e:
        logger.error(f'{DEMO_FILE} could not be read ({e}); demo mode is off')
        value = False
    _cached = (mtime, value)
    return value


def set_enabled(value: bool) -> bool:
    """Switch demo mode on or off for this experiment. Deletes nothing."""
    global _cached
    with _lock:
        os.makedirs(os.path.dirname(DEMO_FILE), exist_ok=True)
        write_json_atomic(DEMO_FILE, {'enabled': bool(value)})
        _cached = None
    logger.warning('Demo mode switched %s for this experiment', 'on' if value else 'off')
    return bool(value)


def is_simulated(board: Optional[Dict[str, Any]]) -> bool:
    """Whether an entry of the board list is a simulated board."""
    return bool(board) and board.get('simulated') is True


def wants_simulated(board_config: Dict[str, Any]) -> bool:
    """Whether a board being added is asked for as a simulated one: the flag,
    or the link the board form offers for it."""
    return (board_config.get('simulated') is True
            or str(board_config.get('link_type', '')).strip().lower() == SIMULATED_LINK.lower())


def check_new_board(board_config: Dict[str, Any], boards: List[Dict[str, Any]]) -> None:
    """Refuse a board that would put real and simulated data side by side.

    Raises DemoError with what to do instead. Under TEST_FLAG every board is
    simulated whatever it is called, so nothing can be mixed and nothing is
    refused for a board that is not asked for as simulated.
    """
    if wants_simulated(board_config):
        if not enabled():
            raise DemoError('A simulated board can only be added in demo mode. Switch it on '
                            'under Settings, Demo mode.')
        if any(not is_simulated(b) for b in boards):
            raise DemoError('This experiment has real boards. Real and simulated boards cannot '
                            'take data together: remove the real boards first, or try demo mode '
                            'in a new, empty experiment directory.')
        return
    if any(is_simulated(b) for b in boards):
        raise DemoError('This experiment has a simulated board. Real and simulated boards cannot '
                        'take data together: remove the simulated board first.')
    if enabled() and not test_flag():
        raise DemoError('This experiment is in demo mode, where only simulated boards are used. '
                        'Switch demo mode off under Settings to add a real board.')


def run_refusal(boards: List[Dict[str, Any]]) -> Optional[str]:
    """Why a run cannot start with these boards in this mode, or None."""
    simulated = [b for b in boards if is_simulated(b)]
    real = [b for b in boards if not is_simulated(b)]
    if simulated and real:
        return ('Real and simulated boards cannot take data together. Remove one kind '
                'from the board list.')
    if simulated and not enabled():
        return ('Demo mode is off, and this experiment still has a simulated board. Remove it '
                'from the board list to take real data, or switch demo mode back on under Settings.')
    if real and enabled() and not test_flag():
        return ('This experiment is in demo mode, but its boards are real. Switch demo mode off '
                'under Settings to take data with them.')
    return None


def run_is_simulated(boards: List[Dict[str, Any]]) -> bool:
    """Whether a run with these boards is simulated data."""
    return test_flag() or any(is_simulated(b) for b in boards)


def record_is_simulated(software_versions: Any) -> bool:
    """Whether a run's stored record (its software versions, kept in the run
    database since the run started) says it was simulated. Runs of earlier
    versions in test mode said it as acquisition_mode "mock" only."""
    versions = software_versions if isinstance(software_versions, dict) else {}
    return versions.get('simulated') is True or versions.get('acquisition_mode') == 'mock'


def describe(boards: List[Dict[str, Any]]) -> Dict[str, Any]:
    """For the pages: the mode, and what stands in its way."""
    simulated = sum(1 for b in boards if is_simulated(b))
    return {
        'enabled': enabled(),
        # Simulated by the developers' switch: nothing here can turn it off.
        'test_mode': test_flag(),
        'simulated_boards': simulated,
        'real_boards': len(boards) - simulated,
        'problem': run_refusal(boards) if boards else None,
    }
