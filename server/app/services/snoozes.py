"""
Warnings a person has put away for a while: "Hide for 1 hour / 8 hours / a
day / a week". Each person's own, for this experiment, on any computer they log
in from; the warning comes back when the time is up. Nothing is switched off
for anyone else, and nothing stops an alert being recorded or sent (that is the
Alerts page's mute, which is for everyone).

A key names what is hidden, as the pages build it:

    fault:<name>                 an Overview line from Troubleshoot (fault:stats)
    alarm:<rule id>              an active alarm in the page header
    channel:<board>:<ch>:<kind>  a Channel rates warning (kind: pileup, lost, ...)

Kept in conf/snoozes.json: {username: {key: until (Unix seconds)}}.
"""

import json
import os
import re
import threading
import time
from typing import Dict, Optional

from ..utils.files import replace as replace_file

PATH = os.path.join('conf', 'snoozes.json')
CHOICES_MIN = (60, 8 * 60, 24 * 60, 7 * 24 * 60)
MAX_MINUTES = 7 * 24 * 60
MAX_PER_PERSON = 500
KEY = re.compile(r'^(fault|alarm|channel):[A-Za-z0-9_.:\-]{1,120}$')

_lock = threading.Lock()


class SnoozeError(ValueError):
    pass


def _read() -> Dict[str, Dict[str, float]]:
    try:
        with open(PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data) -> None:
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1, sort_keys=True)
    replace_file(tmp, PATH)


def active(username: str, now: Optional[float] = None) -> Dict[str, float]:
    """What this person has hidden and until when; the expired ones are gone."""
    now = time.time() if now is None else now
    mine = _read().get(username) or {}
    return {k: float(v) for k, v in mine.items() if isinstance(v, (int, float)) and v > now}


def hide(username: str, key: str, minutes, now: Optional[float] = None) -> Dict[str, float]:
    if not isinstance(key, str) or not KEY.match(key):
        raise SnoozeError('Not something that can be hidden.')
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 1 <= minutes <= MAX_MINUTES:
        raise SnoozeError(f'Hide for 1 to {MAX_MINUTES} minutes.')
    now = time.time() if now is None else now
    with _lock:
        data = _read()
        mine = {k: v for k, v in (data.get(username) or {}).items()
                if isinstance(v, (int, float)) and v > now}
        if key not in mine and len(mine) >= MAX_PER_PERSON:
            raise SnoozeError('Too many hidden warnings: show some again first.')
        mine[key] = now + float(minutes) * 60
        data[username] = mine
        _write(data)
    return active(username, now)


def show(username: str, key: str) -> Dict[str, float]:
    with _lock:
        data = _read()
        mine = data.get(username) or {}
        if key in mine:
            del mine[key]
            data[username] = mine
            _write(data)
    return active(username)
