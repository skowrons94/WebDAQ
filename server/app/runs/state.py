"""
The run state: idle, starting, running or stopping.

`running` is kept by the DAQ manager (conf/settings.json, where the pages and
a restarted server read it); starting and stopping are held here by the
controller while it holds the run lock. One lock, the DAQ manager's run_lock:
a start, a stop, a reset and every change that must not happen alongside one
take it.
"""
import functools
import os
from contextlib import contextmanager

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

BUSY_MESSAGE = 'A run is starting or stopping: try again once it has.'

_transition = None      # 'starting' or 'stopping', while the controller works
_changing = None        # what a needs_idle change holding the lock is changing


def daq():
    from ..services.daq_manager import get_daq_manager
    return get_daq_manager(test_flag=TEST_FLAG)


def run_lock():
    return daq().run_lock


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


def _answer(message, code):
    from flask import jsonify
    return jsonify({'message': message, 'code': code}), 409


def _run_going(what):
    return _answer(f'A run is going: {what} can be changed once it has stopped.', 'run_going')


def needs_idle(what: str):
    """For a route that changes what the next run is (its number, saving, the
    boards): refused while a run is going (run_going) and while a start, stop
    or another such change is under way (busy). The view runs holding the run
    lock, so no start begins under it."""
    def wrap(view):
        @functools.wraps(view)
        def guarded(*args, **kwargs):
            global _changing
            lock = run_lock()
            if not lock.acquire(blocking=False):
                if is_running():
                    return _run_going(what)
                if _changing:
                    return _answer(f'Another change ({_changing}) is being made: try again in a moment.', 'busy')
                return _answer(BUSY_MESSAGE, 'busy')
            try:
                if is_running():
                    return _run_going(what)
                _changing = what
                return view(*args, **kwargs)
            finally:
                _changing = None
                lock.release()
        return guarded
    return wrap


def not_during_transition(view=None, *, busy=None):
    """For a call that touches the boards: it runs holding the run lock, so
    no start, stop or restart runs alongside it; busy() (a 409 'busy' by
    default) is answered while one is under way."""
    def wrap(fn):
        @functools.wraps(fn)
        def guarded(*args, **kwargs):
            lock = run_lock()
            if not lock.acquire(blocking=False):
                return busy() if busy else _answer(BUSY_MESSAGE, 'busy')
            try:
                return fn(*args, **kwargs)
            finally:
                lock.release()
        return guarded
    return wrap(view) if view is not None else wrap
