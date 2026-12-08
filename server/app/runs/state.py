"""
The run state: idle, starting, running or stopping.

`running` is kept by the board manager in conf/settings.json (where the pages
and a restarted server read it), with the one run lock (run_lock) that a
start, a stop, a reset and every change that must not happen alongside one
take, and the guards for such changes (needs_idle, not_during_transition):
boards/settings.py. Starting and stopping are held here by the controller
while it holds the run lock.
"""
import os
from contextlib import contextmanager

from ..boards.settings import BUSY_MESSAGE, needs_idle, not_during_transition, run_lock  # noqa: F401

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

_transition = None      # 'starting' or 'stopping', while the controller works


def daq():
    from .. import boards
    return boards.get_manager()


def is_running() -> bool:
    return bool(daq().is_running())


def in_transition() -> bool:
    return _transition is not None


def current() -> str:
    return _transition or ('running' if is_running() else 'idle')


@contextmanager
def changing(kind: str):
    """Held by the controller (which holds the run lock) for a start or stop."""
    global _transition
    _transition = kind
    try:
        yield
    finally:
        _transition = None
