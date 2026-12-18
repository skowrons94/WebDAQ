"""
Calls into devices that may never return, given up after a time.

A device whose link hangs (a USB driver stuck in the kernel, a serial adapter
that stopped answering, a plug-in waiting on a socket without a timeout)
blocks the thread that called it for good. Such a call is therefore run in a
thread and waited for at most `timeout_s`; when it is given up, its key (the
device, the link) is marked hung and every later call on that key fails at
once, so a hung device costs one thread and never a lock, a page or the
start of the server. The mark goes when the stuck call returns.
"""

import logging
import threading
import time
from typing import Any, Callable, Dict, Hashable, Tuple

logger = logging.getLogger(__name__)

_hung: Dict[Hashable, Tuple[str, float]] = {}     # key -> (what hangs, since)
_lock = threading.Lock()


class Hung(RuntimeError):
    """A call was given up, or its device still hangs from an earlier one."""


def hung(key: Hashable):
    """(what hangs, since) for a key marked hung, else None."""
    with _lock:
        return _hung.get(key)


def hung_keys() -> Dict[Hashable, str]:
    with _lock:
        return {key: what for key, (what, _since) in _hung.items()}


def call(key: Hashable, what: str, fn: Callable[[], Any], timeout_s: float,
         message: Callable[[str], str] = None) -> Any:
    """fn(), waited for at most timeout_s. Raises Hung (with message(what)
    when given) when it does not return in time or when `key` still hangs."""
    describe = message or (lambda w: f"{key}: {w} does not answer.")
    with _lock:
        if key in _hung:
            raise Hung(describe(_hung[key][0]))
    done = threading.Event()
    box: Dict[str, Any] = {}

    def run():
        try:
            box['value'] = fn()
        except BaseException as e:          # noqa: BLE001 — handed to the caller
            box['error'] = e
        finally:
            with _lock:
                done.set()
                stuck = _hung.pop(key, None)
            if stuck is not None:
                logger.warning(f"{key}: {stuck[0]} returned after {time.monotonic() - stuck[1]:.0f} s.")

    threading.Thread(target=run, name=f'guarded-{what}', daemon=True).start()
    if not done.wait(max(0.01, float(timeout_s))):
        with _lock:
            if not done.is_set():
                _hung[key] = (what, time.monotonic())
                text = describe(what)
                logger.error(f"{text} (given up after {timeout_s:g} s)")
                raise Hung(text)
    if 'error' in box:
        raise box['error']
    return box.get('value')
