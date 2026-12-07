"""
Board configuration files (conf/<name>_<id>.json): one lock and one writer.

Several request threads, the waveform switch and board setup all read, change
and rewrite these files. Every read-modify-write holds BOARD_FILE_LOCK, and
every write goes through write_json_atomic, so an edit is never lost to an
interleaved rewrite and a reader never sees half a file.
"""

import json
import os
import shutil
import tempfile
import threading
from .files import replace as replace_file

BOARD_FILE_LOCK = threading.RLock()


def write_json_atomic(path: str, data, indent: int = 4, backup: bool = False) -> None:
    """Write `data` as JSON to `path` atomically.

    Writes a temporary file in the same directory, fsyncs it, copies the
    original's permission mode, then renames it over the target (resolving a
    symlink, so the link itself is kept). The temporary file is removed if
    anything fails. Raises on failure.
    """
    target = os.path.realpath(path)
    directory = os.path.dirname(target) or '.'
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(target) + '.', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(target):
            shutil.copymode(target, tmp)
        else:
            os.chmod(tmp, 0o666 & ~_umask())
        replace_file(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if backup:
        # The last good copy, for conf_files.load_json to restore from when the
        # file is found damaged (a board's register settings, after a power cut).
        try:
            write_json_atomic(path + '.bak', data, indent)
        except OSError as e:
            import logging
            logging.getLogger(__name__).warning(f'{path}: the last good copy could not be kept: {e}')


def _write_private_once(path: str, data, indent: int = 4) -> None:
    """Write settings that hold a password, token or key: atomically, UTF-8,
    readable by this account only (0600 where the system has modes)."""
    directory = os.path.dirname(os.path.abspath(path)) or '.'
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=indent, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        replace_file(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_umask_once() -> int:
    # Setting and restoring the umask is the only portable way to read it, and
    # for that moment every file any thread creates is world-writable: so it
    # is done once, at import, before the server's threads start.
    mask = os.umask(0o022)
    os.umask(mask)
    return mask


_UMASK_AT_IMPORT = _read_umask_once()


def _umask() -> int:
    """The process umask, read without changing it (Linux reports it in
    /proc/self/status); elsewhere the one read at import."""
    try:
        with open('/proc/self/status', 'r') as f:
            for line in f:
                if line.startswith('Umask:'):
                    return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):
        pass
    return _UMASK_AT_IMPORT


def write_private_json(path: str, data, indent: int = 4) -> None:
    """Write settings that hold a password, token or key: atomically, UTF-8,
    readable by this account only (0600 where the system has modes); the last
    good copy (<path>.bak, private too) is what a file cut short is restored
    from (utils/conf_files.py)."""
    _write_private_once(path, data, indent)
    try:
        _write_private_once(path + '.bak', data, indent)
    except OSError:
        pass
