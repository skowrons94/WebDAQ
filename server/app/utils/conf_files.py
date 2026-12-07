"""
Settings files that survive a crash, a power cut or a full disk.

A power cut right after a settings file was replaced can leave it empty or
cut short; a full disk can leave half of it. Every conf/*.json is read and
written through here so that such a file is never silently lost:

* written whole or not at all (a temporary file moved over the old one), and
  each good save is also kept as <file>.bak — the last good copy;
* read: an unreadable file (cut short, empty, not JSON, not what its loader
  expects) is set aside as <file>.unreadable-<time>, never overwritten; the
  last good copy is restored from <file>.bak when it reads, else the loader's
  defaults are used;
* reported: every file set aside is listed (conf/set-aside.jsonl) and shown
  on the System status page as a problem until someone marks it seen, which
  moves the set-aside files to conf/set-aside/ (kept, not deleted).
"""

import copy
import json
import logging
import os
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from .files import replace as replace_file

logger = logging.getLogger(__name__)

SET_ASIDE_LOG = os.path.join('conf', 'set-aside.jsonl')
SEEN_DIR = os.path.join('conf', 'set-aside')
_lock = threading.Lock()


class Unreadable(ValueError):
    """The file is there but cannot be used."""


def _read(path: str, validate: Optional[Callable[[Any], Any]]) -> Any:
    with open(path, 'r', encoding='utf-8') as f:
        text = f.read()
    if not text.strip():
        raise Unreadable('the file is empty')
    try:
        data = json.loads(text)
    except (ValueError, UnicodeDecodeError) as e:
        raise Unreadable(f'not valid JSON ({e})')
    if validate is not None:
        problem = validate(data)
        if problem:
            raise Unreadable(problem if isinstance(problem, str) else 'not what was expected')
    return data


def _stamp() -> str:
    return datetime.now().strftime('%Y%m%d-%H%M%S')


def _write(path: str, data: Any, indent: Optional[int], mode: Optional[int]) -> None:
    folder = os.path.dirname(path) or '.'
    os.makedirs(folder, exist_ok=True)
    temp = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'
    try:
        with open(temp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=indent, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        if mode is not None:
            try:
                os.chmod(temp, mode)
            except OSError:
                pass
        replace_file(temp, path)
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def save_json(path: str, data: Any, indent: Optional[int] = 2, mode: Optional[int] = None) -> None:
    """Write `data` to `path` whole or not at all, and keep it as the last good
    copy (<path>.bak). Raises OSError when it could not be written."""
    _write(path, data, indent, mode)
    try:
        _write(path + '.bak', data, indent, mode)
    except OSError as e:
        logger.warning(f'{path}: the last good copy could not be kept: {e}')


def set_aside(path: str, reason: str, restored: bool = False, what: str = '') -> Optional[str]:
    """Move an unreadable file out of the way (never overwritten) and record it."""
    aside = f'{path}.unreadable-{_stamp()}'
    n = 1
    while os.path.exists(aside):
        n += 1
        aside = f'{path}.unreadable-{_stamp()}-{n}'
    try:
        os.replace(path, aside)
    except OSError as e:
        logger.error(f'{path} is unreadable ({reason}) and could not be set aside: {e}')
        aside = None
    entry = {'file': path, 'aside': aside, 'reason': reason, 'restored': restored,
             'what': what, 'at': time.time()}
    with _lock:
        try:
            os.makedirs(os.path.dirname(SET_ASIDE_LOG) or '.', exist_ok=True)
            with open(SET_ASIDE_LOG, 'a', encoding='utf-8') as f:
                f.write(json.dumps(entry) + '\n')
        except OSError as e:
            logger.error(f'Could not record that {path} was set aside: {e}')
    logger.error(f'{path} was unreadable ({reason}): kept as {aside}; '
                 + ('the last good copy was restored.' if restored else 'started from the defaults.'))
    return aside


def load_json(path: str, default: Any = None, validate: Optional[Callable[[Any], Any]] = None,
              what: str = '') -> Any:
    """The file's content; `default` (a copy) when it does not exist. An
    unreadable file is set aside and the last good copy restored, else the
    default is used. `validate(data)` returns a problem (str) or None."""
    if not os.path.exists(path):
        return copy.deepcopy(default)
    try:
        return _read(path, validate)
    except Unreadable as e:
        reason = str(e)
    except OSError as e:
        # Permissions, a disk error: not damage to set aside. Say so and go on.
        logger.error(f'{path} could not be read: {e}')
        return copy.deepcopy(default)
    restored = None
    bak = path + '.bak'
    if os.path.exists(bak):
        try:
            restored = _read(bak, validate)
        except (Unreadable, OSError):
            restored = None
    set_aside(path, reason, restored=restored is not None, what=what)
    if restored is not None:
        try:
            _write(path, restored, 2, None)
        except OSError as e:
            logger.error(f'{path}: the last good copy could not be put back: {e}')
        return restored
    return copy.deepcopy(default)


def problems() -> List[Dict[str, Any]]:
    """The files set aside and not yet marked seen (their set-aside copy is
    still beside them in conf/)."""
    out = []
    try:
        with open(SET_ASIDE_LOG, 'r', encoding='utf-8') as f:
            lines = f.readlines()
    except OSError:
        return out
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        aside = entry.get('aside')
        if aside and not os.path.exists(aside):
            continue          # marked seen (moved) or removed by hand
        if not aside and entry.get('seen'):
            continue
        out.append(entry)
    # Set aside by other code before this module (settings.json, alerts.json):
    # the same signal, so they are shown too.
    listed = {e.get('aside') for e in out}
    try:
        names = os.listdir('conf')
    except OSError:
        names = []
    for name in sorted(names):
        full = os.path.join('conf', name)
        if '.unreadable-' in name and full not in listed and os.path.isfile(full):
            out.append({'file': os.path.join('conf', name.split('.unreadable-')[0]), 'aside': full,
                        'reason': 'unreadable', 'restored': False, 'what': '', 'at': os.path.getmtime(full)})
    return out


def acknowledge() -> int:
    """Mark every set-aside file seen: moved to conf/set-aside/, kept."""
    moved = 0
    os.makedirs(SEEN_DIR, exist_ok=True)
    for entry in problems():
        aside = entry.get('aside')
        if aside and os.path.exists(aside):
            try:
                os.replace(aside, os.path.join(SEEN_DIR, os.path.basename(aside)))
                moved += 1
            except OSError as e:
                logger.error(f'{aside} could not be moved to {SEEN_DIR}: {e}')
    return moved
