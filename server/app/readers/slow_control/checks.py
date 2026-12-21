"""
What a slow-control device's settings may be: its setup checked by its
driver (leniently for a setup an older version stored), and its watchdog
against its read interval. Used by the manager (service.py) and setup files.
"""

from typing import Any, Dict, List, Optional


def _config(cls, raw, stored: bool = False, notes: Optional[List[str]] = None, who: str = '',
            kept: Optional[set] = None) -> Dict[str, Any]:
    """The device's setup, checked by its driver."""
    if cls.configured and not raw:
        raise _error()(f'{cls.label} needs a setup: load a setup file (Slow control, Load setup).')
    try:
        # A stored setup (an older version's) is read as leniently as safety allows.
        said: List[str] = []
        out = cls.check_config(raw if raw is not None else {}, stored=stored, notes=said, kept=kept)
        if notes is not None:
            notes.extend(f'{who}: {n}' for n in said)
        return out
    except ValueError as e:
        said = str(e)
        raise _error()(f'{who}: {said}' if who else said[:1].upper() + said[1:])
    except (TypeError, AttributeError, KeyError) as e:
        raise _error()(f'{who + ": " if who else ""}the setup is not as described in doc/slow-control.md ({e}).')


def _watchdog_fits(device: Dict[str, Any]) -> None:
    """A watchdog is fed by the reads: at least two reads within its time."""
    wd = (device.get('config') or {}).get('watchdog_s') or 0
    if wd and device['poll_s'] * 2 > wd:
        raise _error()(f'The watchdog ({wd:g} s) needs the chassis read at least every {wd / 2:g} s '
                       f'(now every {device["poll_s"]:g} s).')


def _error():
    from .service import SlowControlError
    return SlowControlError


def _serial_settings(cls, given) -> Dict[str, Any]:
    """The device's serial settings with what was given, each one checked:
    a value the port cannot take is refused, not quietly left out."""
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise _error()('serial is an object: baudrate, bytesize, parity, stopbits.')
    allowed = {'baudrate': (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200), 'bytesize': (7, 8),
               'parity': ('N', 'E', 'O'), 'stopbits': (1, 2)}
    for key, v in given.items():
        if key not in allowed:
            raise _error()(f'No serial setting "{str(key)[:20]}": baudrate, bytesize, parity, stopbits.')
        if isinstance(v, bool):
            raise _error()(f'{key} is one of {", ".join(map(str, allowed[key]))}.')
        candidate = str(v).upper() if key == 'parity' else v
        if key != 'parity':
            try:
                number = float(v)
            except (TypeError, ValueError):
                number = None
            candidate = int(number) if number is not None and number == int(number) else None
        if candidate not in allowed[key]:
            raise _error()(f'{key} is one of {", ".join(map(str, allowed[key]))}.')
    return cls.serial.merged(given).as_dict()


def _check_label(manager, label: str, own: Optional[str] = None) -> None:
    if not label:
        raise _error()('Give the device a name.')
    # A stored device not loaded keeps its name (and its port, below).
    for d in manager.unloaded:
        if isinstance(d, dict) and _slug(str(d.get('label') or '')) == _slug(label):
            raise _error()(f'The name "{d.get("label")}" is taken by a stored device that is not loaded.', 409)
    for d in manager.devices:
        if d['id'] != own and _slug(d['label']) == _slug(label):
            raise _error()(f'The name "{d["label"]}" is taken.', 409)


def _slug(text):
    from .service import slug
    return slug(text)
