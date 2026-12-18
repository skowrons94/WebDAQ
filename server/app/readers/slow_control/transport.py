"""
The serial ports slow-control devices are on: real ones through pyserial,
simulated ones ("sim:<driver>:<n>") through simulators.py, both behind the
same few calls (Link).
"""

import logging
import re
import threading
from typing import Any, Dict, List, Optional

from .base import DeviceError, SerialSettings

logger = logging.getLogger(__name__)

SIM_PREFIX = 'sim:'
# A serial port on the network: socket://host:port, rfc2217://host:port.
NETWORK = re.compile(r'^(socket|rfc2217)://[A-Za-z0-9.-]{1,253}:\d{1,5}$')


class Link:
    """One open port: write a message, read up to a terminator."""

    def __init__(self, port: Any, name: str):
        self.port = port
        self.name = name

    def write(self, data: bytes) -> None:
        # No flush(): it waits for the line to drain and ignores the port's
        # write timeout, so a wedged adapter would hold the port lock for good.
        # The answer is read with its own timeout anyway.
        try:
            self.port.write(data)
        except Exception as e:
            raise DeviceError(f'{self.name}: could not write ({e})')

    def read_until(self, terminator: bytes = b'\r', timeout: Optional[float] = None) -> bytes:
        """Up to and with the terminator; what came before a timeout is an error."""
        try:
            if timeout is not None:
                old, self.port.timeout = self.port.timeout, timeout
            try:
                data = self.port.read_until(terminator)
            finally:
                if timeout is not None:
                    self.port.timeout = old
        except Exception as e:
            raise DeviceError(f'{self.name}: could not read ({e})')
        if not data.endswith(terminator):
            raise DeviceError(f'{self.name}: no answer' if not data else
                              f'{self.name}: answer cut short ({data[:40]!r})')
        return data

    def discard_input(self) -> None:
        try:
            self.port.reset_input_buffer()
        except Exception:
            pass

    def close(self) -> None:
        try:
            self.port.close()
        except Exception:
            pass


def open_link(name: str, settings: SerialSettings) -> Link:
    """Open a port by name. Raises DeviceError when it cannot be opened."""
    from . import daqmx
    if daqmx.handles(name):
        return daqmx.open_link(name)
    if name.startswith(SIM_PREFIX):
        from . import simulators
        try:
            return Link(simulators.open_port(name, settings), name)
        except OSError as e:
            raise DeviceError(f'{name} could not be opened: {e}')
    try:
        import serial
    except ImportError:
        raise DeviceError('pyserial is not installed on the server.')
    parity = {'N': serial.PARITY_NONE, 'E': serial.PARITY_EVEN, 'O': serial.PARITY_ODD}[settings.parity]
    bytesize = serial.SEVENBITS if settings.bytesize == 7 else serial.EIGHTBITS
    stopbits = serial.STOPBITS_TWO if settings.stopbits == 2 else serial.STOPBITS_ONE
    try:
        if NETWORK.match(name):
            # A serial device server (Moxa NPort and the like), raw TCP or RFC 2217.
            port = serial.serial_for_url(name, baudrate=settings.baudrate, bytesize=bytesize, parity=parity,
                                         stopbits=stopbits, timeout=settings.timeout,
                                         write_timeout=settings.timeout)
        else:
            port = serial.Serial(name, baudrate=settings.baudrate, bytesize=bytesize, parity=parity,
                                 stopbits=stopbits, timeout=settings.timeout, write_timeout=settings.timeout,
                                 exclusive=True)
    except Exception as e:
        raise DeviceError(f'{name} could not be opened: {e}')
    return Link(port, name)


def list_ports(simulated: bool = False) -> List[Dict[str, Any]]:
    """The serial ports of this computer, and the simulated ones if asked."""
    found: List[Dict[str, Any]] = []
    try:
        from serial.tools import list_ports as lp
        for p in sorted(lp.comports(), key=lambda p: p.device):
            found.append({'port': p.device, 'description': p.description or '', 'hwid': p.hwid or '',
                          'simulated': False})
    except Exception as e:
        logger.debug(f'slow control: no serial port list ({e})')
    if simulated:
        from . import simulators
        found.extend(simulators.ports())
    return found


# One lock per port name: devices sharing an RS-485 bus take turns.
_port_locks: Dict[str, threading.RLock] = {}
_port_locks_lock = threading.Lock()


def port_lock(name: str) -> threading.RLock:
    with _port_locks_lock:
        return _port_locks.setdefault(name, threading.RLock())


# ── One open handle per port, shared ────────────────────────────────────────
# A real port is opened exclusively: two devices on one RS-485 bus, or a
# probe of a port a device reads, must use the handle that is already open.
# Every user takes a reference (acquire) and gives it back (release); the
# port is closed when the last one is given back. Call both with the port's
# lock held.

_shared: Dict[str, List[Any]] = {}          # name -> [Link, references]
_shared_lock = threading.Lock()


def acquire(name: str, settings: SerialSettings) -> Link:
    """The port's open link (opened now if nobody holds it). Raises DeviceError."""
    with _shared_lock:
        entry = _shared.get(name)
        if entry is not None:
            entry[1] += 1
            return entry[0]
    link = open_link(name, settings)
    with _shared_lock:
        entry = _shared.get(name)
        if entry is not None:            # opened meanwhile by another caller
            entry[1] += 1
            link.close()
            return entry[0]
        _shared[name] = [link, 1]
    return link


def release(name: str) -> None:
    """Give back one reference; the last one closes the port."""
    link = None
    with _shared_lock:
        entry = _shared.get(name)
        if entry is None:
            return
        entry[1] -= 1
        if entry[1] <= 0:
            link = entry[0]
            del _shared[name]
    if link is not None:
        link.close()


def link_of(name: str) -> Optional[Link]:
    """The port's open link, if someone holds it (no reference taken)."""
    with _shared_lock:
        entry = _shared.get(name)
        return entry[0] if entry else None


def references(name: str) -> int:
    """How many users hold the port open (0: closed)."""
    with _shared_lock:
        entry = _shared.get(name)
        return entry[1] if entry else 0


def forget_all() -> None:
    """Close every shared port (tests)."""
    with _shared_lock:
        links = [e[0] for e in _shared.values()]
        _shared.clear()
    for link in links:
        link.close()
