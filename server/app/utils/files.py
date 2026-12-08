"""
Replacing a file with its new version, on every system.

Settings are written to a temporary file and moved over the old one, so a
reader sees the old content or the new, never half of either. On Linux the move
always succeeds. On Windows it is refused while any program has the old file
open — a request reading it at that instant, an antivirus scan, an editor — and
the refusal passes within milliseconds in the first two cases. So the move is
tried again for a short while before the failure is the caller's to handle.

Also here: a file or database error said in plain words (plain_error).
"""
import errno
import os
import time


def replace(source: str, destination: str, wait_s: float = 2.0) -> None:
    deadline = time.monotonic() + wait_s
    delay = 0.01
    while True:
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            # Not a matter of waiting on POSIX: there it is a real refusal.
            if os.name != 'nt' or time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.2)


def plain_error(e: BaseException) -> str:
    """An error as the operator reads it: "the disk is full", "data/run14
    cannot be written", the database's reason without its SQL statement, the
    kind of error when its message is empty."""
    e = getattr(e, 'orig', None) or e          # SQLAlchemy wraps the database's error
    if isinstance(e, OSError):
        if e.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)):
            return 'the disk is full'
        if e.errno == errno.EFBIG:
            return 'the file is larger than the disk allows'
        if e.errno in (errno.EACCES, errno.EPERM, errno.EROFS) and e.filename:
            return f'{e.filename} cannot be written'
    text = str(e).strip()
    low = text.lower()
    if 'database or disk is full' in low or 'no space left' in low:
        return 'the disk is full'
    if 'disk i/o error' in low:
        return 'the database could not be written: is the disk full?'
    if 'readonly database' in low:
        return 'the database cannot be written'
    return (text.splitlines()[0] if text else type(e).__name__)[:200]
