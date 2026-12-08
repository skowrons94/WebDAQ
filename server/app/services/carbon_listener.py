"""
A Carbon plaintext listener: the port everything that "sends to Graphite"
already knows how to talk to, feeding WebDAQ's built-in store instead.

    <metric name> <value> <timestamp>\\n        (one line per point, over TCP)

That is the whole protocol, and it is why it is offered: the native
acquisition, the picoammeter of another computer, a laboratory's slow-control
script written years ago for Graphite — all of them work unchanged when the
address they send to is this one.

It listens on this computer only unless told otherwise: the protocol has no
password, so opening it to the network is a decision (Settings → Monitoring).
From another computer a script can also use the HTTP route, which has one.

One thread serves every connection. It never blocks on the store (points go
to a queue), a line that is not a point is counted and skipped, a sender that
never ends its line is cut off, and a port that is already taken — a real
Graphite on the same computer — is said in words and tried again now and
then, never a reason for the server not to start.
"""

import errno
import logging
import os
import selectors
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

DEFAULT_PORT = 2003
DEFAULT_HOST = '127.0.0.1'

# Carbon's own limits are of this order; a metric line is a few dozen bytes.
MAX_LINE_BYTES = 1024
MAX_CONNECTIONS = 200
IDLE_TIMEOUT_S = 300.0
# A port taken at start may be free a moment later (the previous server still
# closing, a Graphite container being stopped).
RETRY_BIND_S = 20.0

Sink = Callable[[List[Tuple[str, float, Optional[float]]]], int]


def parse_line(line: bytes) -> Optional[Tuple[str, float, Optional[float]]]:
    """One line as (name, value, timestamp), or None if it is not a point."""
    parts = line.split()
    if len(parts) != 3:
        return None
    try:
        name = parts[0].decode('ascii')
        value = float(parts[1])
        stamp = float(parts[2])
    except (UnicodeDecodeError, ValueError):
        return None
    if value != value or stamp != stamp:
        return None
    # Carbon's "-1": stamp it on arrival.
    return name, value, (None if stamp == -1 else stamp)


def parse_lines(text: bytes) -> Tuple[List[Tuple[str, float, Optional[float]]], int]:
    """(points, how many lines were not points) for a block of whole lines."""
    points, bad = [], 0
    for line in text.split(b'\n'):
        line = line.strip()
        if not line:
            continue
        point = parse_line(line) if len(line) <= MAX_LINE_BYTES else None
        if point is None:
            bad += 1
        else:
            points.append(point)
    return points, bad


def bind_error(host: str, port: int, error: OSError) -> str:
    """Why the port could not be opened, for the person at the settings page."""
    code = getattr(error, 'errno', None)
    if code in (errno.EADDRINUSE, 10048):
        return f'Port {port} is already used by another program, often a Graphite server.'
    if code in (errno.EACCES, 10013):
        return (f'This account may not open port {port}. Choose a port above 1024.')
    if code in (errno.EADDRNOTAVAIL, 10049):
        return f'{host} is not an address of this computer.'
    return f'Port {port} could not be opened: {error}.'


class _Connection:
    __slots__ = ('sock', 'buffer', 'skipping', 'last')

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.buffer = bytearray()
        self.skipping = False        # inside a line that outgrew MAX_LINE_BYTES
        self.last = time.monotonic()


class CarbonListener:
    def __init__(self, sink: Sink, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 retry_bind_s: float = RETRY_BIND_S):
        self.sink = sink
        self.host = host or DEFAULT_HOST
        self.port = int(port)
        self.retry_bind_s = float(retry_bind_s)

        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._ready = threading.Event()        # the first attempt to bind is over
        self._lock = threading.Lock()
        self._listening = False
        self._bound_port: Optional[int] = None
        self._error: Optional[str] = None
        self._in_use = False                   # the port is another program's
        self._connections = 0
        self._counters = {'lines': 0, 'accepted': 0, 'rejected': 0, 'connections_total': 0,
                          'connections_refused': 0}
        self._last_point: Optional[float] = None

    # ── life cycle ───────────────────────────────────────────────────────────
    def start(self, wait_s: float = 2.0) -> bool:
        """Start listening; True if the port is open when this returns."""
        if self._thread is not None and self._thread.is_alive():
            return self._listening
        self._stop.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name='carbon-listener', daemon=True)
        self._thread.start()
        self._ready.wait(wait_s)
        return self._listening

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5)
        self._thread = None

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                'listening': self._listening,
                'host': self.host,
                'port': self._bound_port or self.port,
                'error': self._error,
                'in_use': self._in_use,
                'connections': self._connections,
                'last_point': self._last_point,
                **self._counters,
            }

    @property
    def bound_port(self) -> Optional[int]:
        return self._bound_port

    # ── the thread ───────────────────────────────────────────────────────────
    def _bind(self) -> Optional[socket.socket]:
        family = socket.AF_INET6 if ':' in self.host else socket.AF_INET
        server = socket.socket(family, socket.SOCK_STREAM)
        try:
            if os.name == 'nt':
                # On Windows SO_REUSEADDR lets two programs share a port, each
                # getting some of the connections; this asks for the opposite.
                server.setsockopt(socket.SOL_SOCKET, getattr(socket, 'SO_EXCLUSIVEADDRUSE', -5), 1)
            else:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((self.host, self.port))
            server.listen(64)
            server.setblocking(False)
        except OSError as e:
            server.close()
            message = bind_error(self.host, self.port, e)
            with self._lock:
                first = self._error != message
                self._error, self._listening, self._bound_port = message, False, None
                self._in_use = getattr(e, 'errno', None) in (errno.EADDRINUSE, 10048)
            if first:
                logger.warning(f'Built-in metric store, listener on {self.host}:{self.port}: {message}')
            return None
        with self._lock:
            self._error, self._listening, self._in_use = None, True, False
            self._bound_port = server.getsockname()[1]
        logger.info(f'Built-in metric store: taking Graphite (Carbon) lines on '
                    f'{self.host}:{self._bound_port}')
        return server

    def _run(self) -> None:
        server: Optional[socket.socket] = None
        selector = selectors.DefaultSelector()
        connections: Dict[int, _Connection] = {}
        try:
            while not self._stop.is_set():
                if server is None:
                    server = self._bind()
                    self._ready.set()
                    if server is None:
                        self._stop.wait(self.retry_bind_s)
                        continue
                    selector.register(server, selectors.EVENT_READ, None)
                try:
                    events = selector.select(timeout=0.5)
                except OSError:
                    events = []
                for key, _mask in events:
                    if key.data is None:
                        self._accept(server, selector, connections)
                    else:
                        self._read(key.data, selector, connections)
                if connections:
                    now = time.monotonic()
                    for conn in [c for c in connections.values() if now - c.last > IDLE_TIMEOUT_S]:
                        self._drop(conn, selector, connections)
        except Exception as e:                      # never take the server down
            logger.error(f'The metric listener stopped: {e}')
            with self._lock:
                self._error = f'The listener stopped: {e}'
        finally:
            for conn in list(connections.values()):
                self._drop(conn, selector, connections)
            if server is not None:
                try:
                    selector.unregister(server)
                except (KeyError, ValueError, OSError):
                    pass
                server.close()
            selector.close()
            with self._lock:
                self._listening = False
                self._connections = 0
            self._ready.set()

    def _accept(self, server, selector, connections) -> None:
        try:
            sock, _address = server.accept()
        except OSError:
            return
        if len(connections) >= MAX_CONNECTIONS:
            sock.close()
            with self._lock:
                self._counters['connections_refused'] += 1
            return
        sock.setblocking(False)
        conn = _Connection(sock)
        connections[sock.fileno()] = conn
        selector.register(sock, selectors.EVENT_READ, conn)
        with self._lock:
            self._connections = len(connections)
            self._counters['connections_total'] += 1

    def _drop(self, conn: _Connection, selector, connections) -> None:
        # What was sent without a final newline is a line all the same.
        if conn.buffer and not conn.skipping:
            self._take(bytes(conn.buffer))
        conn.buffer = bytearray()
        try:
            selector.unregister(conn.sock)
        except (KeyError, ValueError, OSError):
            pass
        connections.pop(conn.sock.fileno(), None)
        try:
            conn.sock.close()
        except OSError:
            pass
        with self._lock:
            self._connections = len(connections)

    def _read(self, conn: _Connection, selector, connections) -> None:
        try:
            data = conn.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b''
        if not data:
            self._drop(conn, selector, connections)
            return
        conn.last = time.monotonic()
        buffer = conn.buffer
        buffer.extend(data)
        cut = buffer.rfind(b'\n')
        if cut == -1:
            if len(buffer) > MAX_LINE_BYTES:
                # Not a line and not going to be: forget it up to its end.
                if not conn.skipping:
                    with self._lock:
                        self._counters['lines'] += 1
                        self._counters['rejected'] += 1
                conn.skipping = True
                del buffer[:]
            return
        whole = bytes(buffer[:cut])
        del buffer[:cut + 1]
        if conn.skipping:
            # The rest of the overlong line ends at the first newline.
            first = whole.find(b'\n')
            whole = b'' if first == -1 else whole[first + 1:]
            conn.skipping = False
        if whole:
            self._take(whole)

    def _take(self, text: bytes) -> None:
        points, bad = parse_lines(text)
        accepted = 0
        if points:
            try:
                accepted = int(self.sink(points))
            except Exception as e:
                logger.debug(f'metric listener: the store did not take {len(points)} points: {e}')
        with self._lock:
            self._counters['lines'] += len(points) + bad
            self._counters['accepted'] += accepted
            self._counters['rejected'] += bad + (len(points) - accepted)
            if accepted:
                self._last_point = time.time()
