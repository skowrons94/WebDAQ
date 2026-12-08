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
    # utf-8-sig: a file saved with a byte-order mark (Windows Notepad) is valid.
    # Bytes that are not UTF-8 (a file saved as Latin-1, "µA" as 0xB5) are
    # damage like any other: set aside and restored, never an exception that
    # stops the server or a page.
    with open(path, 'rb') as f:
        raw = f.read()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError as e:
        raise Unreadable(f'not UTF-8 text ({e})')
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
    _record({'file': path, 'aside': aside, 'reason': reason, 'restored': restored,
             'what': what, 'at': time.time()})
    logger.error(f'{path} was unreadable ({reason}): kept as {aside}; '
                 + ('the last good copy was restored.' if restored else 'started from the defaults.'))
    return aside


def _record(entry: Dict[str, Any]) -> None:
    with _lock:
        try:
            os.makedirs(os.path.dirname(SET_ASIDE_LOG) or '.', exist_ok=True)
            with open(SET_ASIDE_LOG, 'a', encoding='utf-8') as f:
                f.write(json.dumps(entry) + '\n')
        except OSError as e:
            logger.error(f'Could not record {entry.get("file")}: {e}')


def _bak_mode(path: str) -> Optional[int]:
    """The permissions of the last good copy: a restored file is as private
    as it was (a file holding a password stays 0600)."""
    try:
        return os.stat(path + '.bak').st_mode & 0o777
    except OSError:
        return None


def _read_bak(path: str, validate: Optional[Callable[[Any], Any]]) -> Any:
    bak = path + '.bak'
    if not os.path.exists(bak):
        return None
    try:
        return _read(bak, validate)
    except (Unreadable, OSError):
        return None


# One repair at a time: two requests reading a damaged file at once must not
# both set it aside (the second would take the copy the first just restored).
_repair_lock = threading.RLock()


def load_json(path: str, default: Any = None, validate: Optional[Callable[[Any], Any]] = None,
              what: str = '') -> Any:
    """The file's content; `default` (a copy) when neither it nor its last good
    copy exists. An unreadable file is set aside and the last good copy
    restored, else the default is used. `validate(data)` returns a problem
    (str) or None."""
    # The common case, a readable file, without the lock.
    try:
        return _read(path, validate)
    except (Unreadable, OSError):
        pass
    with _repair_lock:
        # Read again inside: another request may have repaired it meanwhile.
        return _load_json(path, default, validate, what)


def _load_json(path: str, default: Any = None, validate: Optional[Callable[[Any], Any]] = None,
               what: str = '') -> Any:
    # Called with _repair_lock held.
    if not os.path.exists(path):
        # Gone (set aside by an earlier start whose restore could not be
        # written, or removed): the last good copy comes back rather than the
        # defaults, which a first save would then write over the .bak too.
        restored = _read_bak(path, validate)
        if restored is None:
            return copy.deepcopy(default)
        try:
            _write(path, restored, 2, _bak_mode(path))
        except OSError as e:
            logger.error(f'{path}: the last good copy could not be put back: {e}')
        _record({'file': path, 'aside': None, 'reason': 'the file was missing', 'restored': True,
                 'what': what, 'at': time.time()})
        logger.error(f'{path} was missing: the last good copy was restored.')
        return restored
    try:
        return _read(path, validate)
    except Unreadable as e:
        reason = str(e)
    except OSError as e:
        # Permissions, a disk error: not damage to set aside. Say so and go on.
        logger.error(f'{path} could not be read: {e}')
        return copy.deepcopy(default)
    restored = _read_bak(path, validate)
    # The restored copy is written first, beside the file: only once it is on
    # disk is the damaged file moved aside and the copy moved in. On a full
    # disk the damaged file stays where it is (and the .bak with it), so the
    # next start tries again; nothing is left missing.
    staged = None
    if restored is not None:
        staged = f'{path}.restoring'
        try:
            _write(staged, restored, 2, _bak_mode(path))
        except OSError as e:
            logger.error(f'{path}: the last good copy could not be put back: {e}')
            staged = None
    if restored is not None and staged is None:
        logger.error(f'{path} is unreadable ({reason}); the last good copy is used for now and the '
                     f'file is left in place until it can be replaced.')
        return restored
    set_aside(path, reason, restored=restored is not None, what=what)
    if staged is not None:
        try:
            replace_file(staged, path)
        except OSError as e:
            logger.error(f'{path}: the last good copy could not be put back: {e}')
        return restored
    return copy.deepcopy(default)


def peek(path: str, default: Any = None, validate: Optional[Callable[[Any], Any]] = None) -> Any:
    """The file's content, else its last good copy, else `default`, without
    repairing anything. For readers that are not the file's owner (another
    process, a tool, a restored archive): the owner repairs at its own start."""
    for candidate in (path, path + '.bak'):
        try:
            return _read(candidate, validate)
        except (Unreadable, OSError):
            continue
    return copy.deepcopy(default)


def load_object(path: str, what: str = '') -> Dict[str, Any]:
    """A settings object for loaders that handle their own defaults: through
    load_json (damage set aside, last good copy restored, reported); raises
    ValueError when there is nothing usable."""
    data = load_json(path, None, validate=lambda d: None if isinstance(d, dict) else 'not an object', what=what)
    if data is None:
        raise ValueError(f'{path}: nothing usable (damaged, no good copy)')
    return data


def exists(path: str) -> bool:
    """The file, or its last good copy."""
    return os.path.exists(path) or os.path.exists(path + '.bak')


def problems() -> List[Dict[str, Any]]:
    """The files set aside and not yet marked seen (their set-aside copy is
    still beside them in conf/)."""
    out = []
    try:
        with open(SET_ASIDE_LOG, 'r', encoding='utf-8') as f:
            lines = f.readlines()
    except OSError:
        lines = []          # no log yet: files set aside by older code are still listed below
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    # Entries with no set-aside copy (it could not be moved, or the file was
    # missing) are marked seen by a later line naming them.
    seen = {(e['seen_of'][0], e['seen_of'][1]) for e in entries
            if isinstance(e.get('seen_of'), list) and len(e['seen_of']) == 2}
    for entry in entries:
        if 'seen_of' in entry:
            continue
        aside = entry.get('aside')
        if aside and not os.path.exists(aside):
            continue          # marked seen (moved) or removed by hand
        if not aside and (entry.get('seen') or (entry.get('file'), entry.get('at')) in seen):
            continue
        out.append(entry)
    # Set aside by other code before this module (settings.json, alerts.json):
    # the same signal, so they are shown too.
    # Compared normalised: a path written with / is the same file as the one
    # listdir gives with \ on Windows (board files are named with /).
    listed = {os.path.normpath(e['aside']) for e in out if e.get('aside')}
    try:
        names = os.listdir('conf')
    except OSError:
        names = []
    for name in sorted(names):
        full = os.path.join('conf', name)
        if '.unreadable-' in name and os.path.normpath(full) not in listed and os.path.isfile(full):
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
        elif not aside:
            # Nothing to move (it could not be set aside, or the file was
            # missing): recorded as seen, so it stops showing.
            _record({'seen_of': [entry.get('file'), entry.get('at')], 'at': time.time()})
            moved += 1
    return moved
