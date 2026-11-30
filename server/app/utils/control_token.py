"""
A way for this computer — and nobody else — to ask the server to stop cleanly.

Ctrl+C in its window and "Stop server" on the page both close a run in progress
and release the hardware. A service manager, a script or the Task Scheduler has
neither a console nor a session: on Windows all it can do is end the process,
which leaves the run open. So at start the server writes a random token to a
private file in the installation directory (next to secret.key), and
`POST /api/server-control {"action": "stop"}` is accepted without a session
when it arrives from this computer *and* carries that token (routes/ui.py).
Whoever can read the file could already end the process: the token gives
nothing new away, it only makes the stop a clean one.

    <installation directory>/control-<port>.token

One file per port, so two servers on one computer (a real one and a simulated
one, say) do not take each other's stop. Removed at a clean exit; one left by
a crash is replaced at the next start and opens nothing meanwhile — the server
compares with the token it holds in memory, never with the file.

scripts/webdaq_deploy.py reads the file (`standalone.py stop`). It does not
import this package (it runs without the server's environment), so the file
name is written there a second time; a test keeps the two in step.
"""

import hmac
import logging
import os
import secrets
from typing import Optional

from . import instance

logger = logging.getLogger(__name__)

# The header the token travels in.
HEADER = 'X-WebDAQ-Control'

_token: Optional[str] = None      # this server's, while it serves
_port: Optional[int] = None


def path(port: int) -> str:
    return os.path.join(instance.instance_dir(), f'control-{int(port)}.token')


def start(port: int) -> Optional[str]:
    """
    Make this server's token and write it down. None when the file could not be
    written: the server still runs, and can still be stopped from its window or
    from the page — only `standalone.py stop` will have to say it cannot.
    """
    global _token, _port
    token = secrets.token_hex(32)
    target = path(port)
    try:
        # Never widen what a previous file allowed, and never write through a
        # link someone put in its place: remove, then create exclusively with
        # the permissions it is to have from its first byte (as secret.key).
        try:
            os.unlink(target)
        except FileNotFoundError:
            pass
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='ascii') as f:
            f.write(token + '\n')
    except OSError as e:
        logger.warning(f'The control token could not be written to {target} ({e}): this server can be '
                       f'stopped from its window or from the page, but not with "standalone.py stop".')
        _token, _port = None, None
        return None
    _token, _port = token, int(port)
    return token


def matches(given) -> bool:
    """Whether this is the running server's token. Compared in constant time."""
    if not _token or not isinstance(given, str) or not given:
        return False
    return hmac.compare_digest(_token.encode('ascii'), given.strip().encode('utf-8', 'replace'))


def read(port: int) -> Optional[str]:
    """What is written for the server on this port, or None."""
    try:
        with open(path(port), 'r', encoding='ascii', errors='replace') as f:
            token = f.read().strip()
    except OSError:
        return None
    # Only what start() writes: anything else is a damaged file.
    return token if len(token) == 64 and all(c in '0123456789abcdef' for c in token) else None


def stop() -> None:
    """Remove this server's file at exit — only if it is still this server's:
    a server started on the same port since then has written its own."""
    global _token, _port
    token, port = _token, _port
    _token, _port = None, None
    if not token or port is None:
        return
    try:
        if read(port) == token:
            os.unlink(path(port))
    except OSError:
        pass
