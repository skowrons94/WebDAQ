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

Next to it, `control-<port>.address` says which address the server listens on
when that is one address and not all of them (`--host 192.168.1.5`): such a
server cannot be reached at 127.0.0.1, and a stop that could not find it could
only end the process. Nothing secret is in it.

scripts/webdaq_deploy.py reads the files (`standalone.py stop`). It does not
import this package (it runs without the server's environment), so the file
names are written there a second time; a test keeps the two in step.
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
_host: str = ''                   # the one address it listens on, '' for all

# "Every address": reached at 127.0.0.1 like a server that names none.
_ANY_ADDRESS = ('', '0.0.0.0', '::', '[::]', '*')


def path(port: int) -> str:
    return os.path.join(instance.instance_dir(), f'control-{int(port)}.token')


def address_path(port: int) -> str:
    return os.path.join(instance.instance_dir(), f'control-{int(port)}.address')


def _one_address(host) -> str:
    host = str(host or '').strip()
    return '' if host in _ANY_ADDRESS else host[:255]


def listen_host() -> str:
    """The one address this server listens on; '' when it listens on all."""
    return _host


def _addresses_of(host: str) -> set:
    import socket
    try:
        return {info[4][0].split('%')[0] for info in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError):
        return set()


def from_own_address(remote_addr) -> bool:
    """
    Whether a request arrived from the address this server itself listens on.

    A server bound to one address of this computer is reached there by the
    programs on this computer too, and they then show that address and not
    127.0.0.1. Never true for a server that listens on every address: there
    this computer's own requests come from the loopback address.
    """
    if not _host or not remote_addr:
        return False
    return str(remote_addr).split('%')[0] in _addresses_of(_host)


def start(port: int, host: Optional[str] = None) -> Optional[str]:
    """
    Make this server's token and write it down. None when the file could not be
    written: the server still runs, and can still be stopped from its window or
    from the page — only `standalone.py stop` will have to say it cannot.
    """
    global _token, _port, _host
    token = secrets.token_hex(32)
    target = path(port)
    _host = _one_address(host)
    try:
        # Always replaced or removed: the one of a server that listened
        # elsewhere would send the next stop to the wrong address.
        if _host:
            with open(address_path(port), 'w', encoding='utf-8') as f:
                f.write(_host + '\n')
        else:
            os.unlink(address_path(port))
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning(f'The address of this server could not be written to {address_path(port)} ({e}).')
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
            try:
                os.unlink(address_path(port))
            except OSError:
                pass
    except OSError:
        pass
