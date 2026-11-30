"""
Replacing a file with its new version, on every system.

Settings are written to a temporary file and moved over the old one, so a
reader sees the old content or the new, never half of either. On Linux the move
always succeeds. On Windows it is refused while any program has the old file
open — a request reading it at that instant, an antivirus scan, an editor — and
the refusal passes within milliseconds in the first two cases. So the move is
tried again for a short while before the failure is the caller's to handle.
"""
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
