"""
What a slow-control device's settings may be: its setup checked by its
driver (leniently for a setup an older version stored), and its watchdog
against its read interval. Used by the manager (service.py) and setup files.
"""

from typing import Any, Dict, List, Optional


def _config(cls, raw, stored: bool = False, notes: Optional[List[str]] = None, who: str = '',
            before: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The device's setup, checked by its driver."""
    if cls.configured and not raw:
        raise _error()(f'{cls.label} needs a setup: load a setup file (Slow control, Load setup).')
    try:
        # A stored setup (an older version's) is read as leniently as safety allows.
        said: List[str] = []
        out = cls.check_config(raw if raw is not None else {}, stored=stored, notes=said, before=before)
        if notes is not None:
            notes.extend(f'{who}: {n}' for n in said)
        return out
    except ValueError as e:
        raise _error()(f'Setup of {cls.label}: {e}')
    except (TypeError, AttributeError, KeyError) as e:
        raise _error()(f'Setup of {cls.label}: not as described in doc/slow-control.md ({e}).')


def _watchdog_fits(device: Dict[str, Any]) -> None:
    """A watchdog is fed by the reads: at least two reads within its time."""
    wd = (device.get('config') or {}).get('watchdog_s') or 0
    if wd and device['poll_s'] * 2 > wd:
        raise _error()(f'The watchdog ({wd:g} s) needs the chassis read at least every {wd / 2:g} s '
                       f'(now every {device["poll_s"]:g} s).')


def _error():
    from .service import SlowControlError
    return SlowControlError
