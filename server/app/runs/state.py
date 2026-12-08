"""
The run state: whether a run is going.

`running` is kept by the board manager in conf/settings.json (where the pages
and a restarted server read it), with the one run lock (run_lock) that a
start, a stop, a reset and every change that must not happen alongside one
take, and the guards for such changes (needs_idle, not_during_transition):
boards/settings.py. A start or stop under way is the run lock held.
"""
import os

from ..boards.settings import BUSY_MESSAGE, needs_idle, not_during_transition, run_lock  # noqa: F401

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')


def daq():
    from .. import boards
    return boards.get_manager()


def is_running() -> bool:
    return bool(daq().is_running())
