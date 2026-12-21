"""
NI-DAQmx chassis (a cDAQ on Ethernet or USB) as a slow-control "port":

    daqmx:<device name or IP address>    a real chassis, through the nidaqmx package
    sim:ni_cdaq:<n>                      a simulated one, in this server

Channels are named by slot, as on the chassis: "Mod2/port0/line3",
"Mod3/ai0". The link turns them into the module names NI-DAQmx gave.

What a link never does:
* take a chassis another computer has reserved, unless an administrator
  chose Take over for it (one override, then as before); otherwise a refusal
  leaves the chassis as it was;
* write when it opens or reads: a write is one line, in a task of its own,
  only when a person asked (service.py: act). The one exception is the
  setup's "supply" lines, held high to feed end switches;
* write when it reads the outputs back (a task of its own, read and closed);
* reset the chassis.

Release (an administrator) gives the reservation back, so another computer
can reserve the chassis; nothing is written.
"""

import ipaddress
import logging
import random
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import DeviceBusy, DeviceError

logger = logging.getLogger(__name__)

PREFIX = 'daqmx:'
SIM_PREFIX = 'sim:ni_cdaq:'
_CHANNEL = re.compile(r'^Mod([0-9]{1,2})/((port[0-9]{1,2}/line[0-9]{1,2})|(ai[0-9]{1,3}))$', re.ASCII)


# What this server wrote to each output, by chassis name: forgotten whenever
# the chassis is reserved anew (its outputs may then be at their power-up
# states), so an output without feedback is never shown from an old write.
_written: Dict[Tuple[str, str], Tuple[bool, float]] = {}
_written_lock = threading.Lock()
# The chassis this server holds: reserved once, not again at every reconnect.
_reserved: set = set()
_reserved_lock = threading.Lock()


def remember(name: str, line: str, state: bool) -> None:
    with _written_lock:
        _written[(name, line)] = (bool(state), time.monotonic())


def recalled(name: str, line: str) -> Optional[Tuple[bool, float]]:
    with _written_lock:
        return _written.get((name, line))


def forget(name: Optional[str] = None) -> None:
    with _written_lock:
        for key in [k for k in _written if name is None or k[0] == name]:
            del _written[key]


def handles(name: str) -> bool:
    return name.startswith(PREFIX) or name.startswith(SIM_PREFIX)


def canonical(text: str) -> str:
    """"Mod02/port0/line03" -> "Mod2/port0/line3": one name per channel."""
    return re.sub(r'(?<=[a-z])0+(?=[0-9])', '', str(text or '').strip())


def channel_ok(text: str, kind: str) -> bool:
    """A channel by slot: lines "ModN/portP/lineL", analog inputs "ModN/aiK"."""
    m = _CHANNEL.match(str(text or ''))
    return bool(m) and (m.group(3) is not None if kind == 'line' else m.group(4) is not None)


# Chassis an administrator chose to take from another computer: the next
# reservation of each overrides, once.
_take_over: set = set()


def allow_take_over(name: str) -> None:
    with _reserved_lock:
        _take_over.add(name)


def _taking_over(name: str) -> bool:
    """Whether this open may override (and uses up the permission)."""
    if name in _take_over:
        _take_over.discard(name)
        return True
    return False


def release(name: str) -> None:
    """Give a chassis back (its tasks closed by the caller): its reservation is
    dropped so another computer (LabVIEW) can reserve it. Nothing is written;
    the outputs stay as they are until someone reserves it."""
    with _reserved_lock:
        _reserved.discard(name)
        _take_over.discard(name)
    forget(name)
    if name.startswith(SIM_PREFIX):
        with _sims_lock:
            chassis = _sims.get(name)
        if chassis is not None:
            chassis.reserved = chassis.is_open = False
        return
    try:
        import nidaqmx
        import nidaqmx.system
    except ImportError:
        raise DeviceError('NI-DAQmx is not installed on the server.')
    target = name[len(PREFIX):].strip()
    try:
        _find(nidaqmx, target).unreserve_network_device()
    except DeviceError:
        raise
    except Exception as e:
        raise DeviceError(f'{target}: {_short(e)}')


def _find(nidaqmx, target: str):
    """The chassis by NI name or IP address (added to this computer's list
    if needed, without reserving it)."""
    try:
        ipaddress.ip_address(target)
        by_ip = True
    except ValueError:
        by_ip = False
    for d in nidaqmx.system.System.local().devices:
        if d.name == target:
            return d
        if by_ip:
            try:
                if d.tcpip_ethernet_ip == target:
                    return d
            except Exception:
                pass
    if by_ip:
        return nidaqmx.system.Device.add_network_device(target, attempt_reservation=False)
    raise DeviceError(f'No NI-DAQmx device "{target}" on this computer.')


def open_link(name: str) -> 'Link':
    if name.startswith(SIM_PREFIX):
        return simulated(name)
    return NiLink(name, name[len(PREFIX):].strip())


class Link:
    """What the cDAQ driver calls. Values: lines as booleans, currents in A,
    temperatures in degrees C."""

    kind = 'daqmx'
    name = ''

    def read_lines(self, lines: List[str]) -> List[bool]:
        raise NotImplementedError

    def write_line(self, line: str, value: bool) -> None:
        raise NotImplementedError

    def supply(self, lines: List[str]) -> bool:
        """Hold lines high (the supply of end switches wired between them and
        an input); True when they were set now, not already."""
        return False

    def read_outputs(self, lines: List[str]) -> List[Optional[bool]]:
        """The outputs' states as the chassis has them, without writing; None
        where it cannot tell."""
        return [None] * len(lines)

    def read_currents(self, channels: List[Dict[str, Any]]) -> List[float]:
        raise NotImplementedError

    def read_rtds(self, channels: List[Dict[str, Any]]) -> List[float]:
        raise NotImplementedError

    def describe(self) -> Dict[str, Any]:
        """The chassis: model, serial number, modules by slot."""
        return {}

    def discard_input(self) -> None:
        pass

    def close(self) -> None:
        pass


# ── A real chassis ───────────────────────────────────────────────────────────

class NiLink(Link):
    def __init__(self, name: str, target: str):
        self.name = name
        try:
            import nidaqmx
            import nidaqmx.system
            from nidaqmx import constants
        except ImportError:
            raise DeviceError('NI-DAQmx is not installed on the server (pip install nidaqmx, and the '
                              'NI-DAQmx driver).')
        self.nidaqmx, self.constants = nidaqmx, constants
        self._tasks: Dict[Tuple, Any] = {}
        self._lock = threading.Lock()
        self._no_readback = False
        try:
            self.device = _find(nidaqmx, target)
            with _reserved_lock:
                if self._is_network(self.device) and name not in _reserved:
                    # Taken from another computer only when an administrator
                    # chose to (Take over): it stops that computer's tasks.
                    self.device.reserve_network_device(override_reservation=_taking_over(name))
                    _reserved.add(name)
                else:
                    _taking_over(name)
            # Opened afresh (after an error, a switch-off, another computer
            # meanwhile): what was written before is not taken as still there.
            forget(name)
            self.modules = {int(m.compact_daq_slot_num): m.name for m in self.device.chassis_module_devices}
        except DeviceError:
            raise
        except Exception as e:
            if held_elsewhere(e):
                raise DeviceBusy(f'{target} is reserved by another computer (LabVIEW?): nothing was changed. '
                                 f'Free it there, then Connect.')
            raise DeviceError(_reserved_text(e, target))

    @staticmethod
    def _is_network(device) -> bool:
        try:
            return bool(device.tcpip_ethernet_ip)
        except Exception:
            return False

    def physical(self, channel: str) -> str:
        m = _CHANNEL.match(channel)
        if not m:
            raise DeviceError(f'{channel}: not a channel (Mod2/port0/line3, Mod3/ai0)')
        slot = int(m.group(1))
        if slot not in self.modules:
            raise DeviceError(f'No module in slot {slot} of {self.device.name}.')
        return f'{self.modules[slot]}/{m.group(2)}'

    def _task(self, key: Tuple, make) -> Any:
        task = self._tasks.get(key)
        if task is None:
            task = self.nidaqmx.Task()
            try:
                make(task)
            except Exception:
                task.close()
                raise
            self._tasks[key] = task
        return task

    def _read(self, key: Tuple, make, n: int) -> List[Any]:
        with self._lock:
            try:
                data = self._task(key, make).read()
            except Exception as e:
                self._drop(key)
                self._lost(e)
                raise DeviceError(f'{self.name}: {_short(e)}')
        return list(data) if isinstance(data, (list, tuple)) else [data] * n

    def _drop(self, key: Tuple) -> None:
        task = self._tasks.pop(key, None)
        if task is not None:
            try:
                task.close()
            except Exception:
                pass

    def read_lines(self, lines: List[str]) -> List[bool]:
        if not lines:
            return []
        group = self.constants.LineGrouping.CHAN_PER_LINE
        names = ','.join(self.physical(x) for x in lines)
        values = self._read(('di', names), lambda t: t.di_channels.add_di_chan(names, line_grouping=group),
                            len(lines))
        return [bool(v) for v in values]

    def write_line(self, line: str, value: bool) -> None:
        name = self.physical(line)
        with self._lock:
            try:
                with self.nidaqmx.Task() as task:
                    task.do_channels.add_do_chan(name, line_grouping=self.constants.LineGrouping.CHAN_PER_LINE)
                    task.write(bool(value), auto_start=True)
            except Exception as e:
                self._lost(e)
                raise DeviceError(f'{self.name}: {_short(e)}')

    def supply(self, lines: List[str]) -> bool:
        if not lines:
            return False
        names = ','.join(self.physical(x) for x in lines)
        key = ('supply', names)
        group = self.constants.LineGrouping.CHAN_PER_LINE
        with self._lock:
            if key in self._tasks:
                return False
            try:
                # Kept open: the lines stay high while this server holds the chassis.
                task = self._task(key, lambda t: t.do_channels.add_do_chan(names, line_grouping=group))
                task.write([True] * len(lines) if len(lines) > 1 else True, auto_start=True)
            except Exception as e:
                self._drop(key)
                self._lost(e)
                raise DeviceError(f'{self.name}: {_short(e)}')
        return True

    def read_outputs(self, lines: List[str]) -> List[Optional[bool]]:
        if not lines or self._no_readback:
            return [None] * len(lines)
        names = ','.join(self.physical(x) for x in lines)
        with self._lock:
            try:
                # A task of its own, read and closed: nothing is written.
                with self.nidaqmx.Task() as task:
                    task.do_channels.add_do_chan(names, line_grouping=self.constants.LineGrouping.CHAN_PER_LINE)
                    data = task.read()
            except Exception as e:
                self._lost(e)
                if 'reserv' in str(e).lower():
                    raise DeviceError(f'{self.name}: {_short(e)}')
                logger.warning(f'slow control: {self.name}: the outputs cannot be read back ({_short(e)})')
                self._no_readback = True
                return [None] * len(lines)
        data = list(data) if isinstance(data, (list, tuple)) else [data]
        return [bool(v) for v in data[:len(lines)]] + [None] * (len(lines) - len(data))

    def _lost(self, e: Exception) -> None:
        """A chassis that no longer counts as ours (rebooted, taken): reserved
        again at the next open, and what was written to it forgotten. Taken
        by another computer: busy, not tried again until asked."""
        if 'reserv' in str(e).lower() or held_elsewhere(e):
            with _reserved_lock:
                _reserved.discard(self.name)
            forget(self.name)
        if held_elsewhere(e):
            raise DeviceBusy(f'{self.name} was taken by another computer: nothing more is sent. '
                             f'Free it there, then Connect.')

    def read_currents(self, channels: List[Dict[str, Any]]) -> List[float]:
        if not channels:
            return []
        key = ('ai', tuple(c['channel'] for c in channels))

        def make(task):
            for c in channels:
                task.ai_channels.add_ai_current_chan(self.physical(c['channel']), min_val=c.get('min_a', 0.0),
                                                     max_val=c.get('max_a', 0.02))
        return [float(v) for v in self._read(key, make, len(channels))]

    def read_rtds(self, channels: List[Dict[str, Any]]) -> List[float]:
        if not channels:
            return []
        c = self.constants
        key = ('rtd', tuple(x['channel'] for x in channels))
        wires = {2: c.ResistanceConfiguration.TWO_WIRE, 3: c.ResistanceConfiguration.THREE_WIRE,
                 4: c.ResistanceConfiguration.FOUR_WIRE}

        def make(task):
            for x in channels:
                task.ai_channels.add_ai_rtd_chan(
                    self.physical(x['channel']), min_val=x['min_c'], max_val=x['max_c'],
                    units=c.TemperatureUnits.DEG_C, rtd_type=getattr(c.RTDType, x['rtd_type']),
                    resistance_config=wires[x['wires']], current_excit_source=c.ExcitationSource.INTERNAL,
                    current_excit_val=x['excitation_a'], r_0=x['r0'])
        return [float(v) for v in self._read(key, make, len(channels))]

    def describe(self) -> Dict[str, Any]:
        d = self.device
        return {'model': str(d.product_type), 'serial': f'{d.dev_serial_num:X}' if d.dev_serial_num else '',
                'device': d.name,
                'modules': {str(slot): _product(name, self.nidaqmx) for slot, name in sorted(self.modules.items())}}

    def close(self) -> None:
        with self._lock:
            for key in list(self._tasks):
                self._drop(key)
        # The reservation is kept: giving it back would let another computer
        # take the outputs while this server still shows them.


def _product(name: str, nidaqmx) -> str:
    try:
        return str(nidaqmx.system.Device(name).product_type)
    except Exception:
        return ''


# NI-DAQmx: "The device is reserved by another host" (error_codes.py,
# NETWORK_DEVICE_RESERVED_BY_ANOTHER_HOST).
RESERVED_ELSEWHERE = -201420


def held_elsewhere(e: Exception) -> bool:
    return getattr(e, 'error_code', None) == RESERVED_ELSEWHERE or \
        'reserved by another' in str(e).lower()


def _short(e: Exception) -> str:
    text = ' '.join(str(e).split())
    return text[:240]


def _reserved_text(e: Exception, target: str) -> str:
    text = _short(e)
    if 'reserv' in text.lower():
        return f'{target} is reserved by another computer: nothing was changed. Free it there first.'
    return f'{target}: {text}'


# ── A simulated chassis ─────────────────────────────────────────────────────

class SimChassis(Link):
    """Lines remember what was written; a valve's end switches follow its
    output after its travel time (set by the driver: follow()); currents
    and temperatures wander a little around a value of their own."""

    MODULES = {'1': 'NI 9403', '2': 'NI 9485', '3': 'NI 9203', '4': 'NI 9217'}

    def __init__(self, name: str):
        self.name = name
        self.lines: Dict[str, bool] = {}
        self.changed: Dict[str, float] = {}
        self.follows: Dict[str, Tuple[str, str, float]] = {}
        self.analog: Dict[str, float] = {}
        self.writes: List[Tuple[str, bool]] = []
        self.fail: Optional[str] = None
        # Another computer holds it: opening is refused, as NI refuses a reservation.
        self.held_elsewhere = False
        self.opens = 0
        self.is_open = False
        self.reserved = False           # by this server (release() gives it back)
        self.supplied: List[str] = []   # lines held high (supply), not in writes
        self.readback = True            # the outputs can be read back
        self.lock = threading.Lock()

    def follow(self, mapping: Dict[str, Tuple[str, str, float]]) -> None:
        """output line -> (line on when it is on, line on when it is off, seconds)."""
        with self.lock:
            self.follows.update(mapping)
            for out, (on, off, _) in mapping.items():
                state = self.lines.get(out, False)
                self.lines.setdefault(on, state)
                self.lines.setdefault(off, not state)

    def _check(self) -> None:
        if self.held_elsewhere:
            raise DeviceBusy(f'{self.name} was taken by another computer: nothing more is sent. '
                             f'Free it there, then Connect.')
        if self.fail:
            raise DeviceError(f'{self.name}: {self.fail}')

    def _settle(self) -> None:
        now = time.monotonic()
        for out, (on, off, travel) in self.follows.items():
            state = self.lines.get(out, False)
            if now - self.changed.get(out, -1e9) < travel:
                self.lines[on] = self.lines[off] = False
            else:
                self.lines[on], self.lines[off] = state, not state

    def read_lines(self, lines: List[str]) -> List[bool]:
        with self.lock:
            self._check()
            self._settle()
            return [bool(self.lines.get(x, False)) for x in lines]

    def write_line(self, line: str, value: bool) -> None:
        with self.lock:
            self._check()
            self.writes.append((line, bool(value)))
            if self.lines.get(line) != bool(value):
                self.changed[line] = time.monotonic()
            self.lines[line] = bool(value)

    def supply(self, lines: List[str]) -> bool:
        with self.lock:
            self._check()
            new = [x for x in lines if x not in self.supplied]
            self.supplied += new
            for x in new:
                self.lines[x] = True
            return bool(new)

    def read_outputs(self, lines: List[str]) -> List[Optional[bool]]:
        with self.lock:
            self._check()
            if not self.readback:
                return [None] * len(lines)
            return [bool(self.lines.get(x, False)) for x in lines]

    def _wander(self, channel: str, centre: float, spread: float) -> float:
        v = self.analog.get(channel, centre)
        v += (centre - v) * 0.2 + random.gauss(0, spread)
        self.analog[channel] = v
        return v

    def read_currents(self, channels: List[Dict[str, Any]]) -> List[float]:
        with self.lock:
            self._check()
            return [self._wander(c['channel'], float(c.get('sim', 0.012)), 0.00005) for c in channels]

    def read_rtds(self, channels: List[Dict[str, Any]]) -> List[float]:
        with self.lock:
            self._check()
            return [self._wander(c['channel'], float(c.get('sim', 21.0)), 0.05) for c in channels]

    def describe(self) -> Dict[str, Any]:
        return {'model': 'cDAQ-9185 (simulated)', 'serial': '', 'device': self.name, 'modules': dict(self.MODULES)}

    def close(self) -> None:
        self.is_open = False


_sims: Dict[str, SimChassis] = {}
_sims_lock = threading.Lock()


def simulated(name: str) -> SimChassis:
    """One simulated chassis per name for the life of the server."""
    if not re.match(r'^sim:ni_cdaq:\d{1,2}$', name):
        raise DeviceError(f'{name}: no such simulated chassis')
    with _sims_lock:
        chassis = _sims.get(name)
        if chassis is None:
            chassis = _sims[name] = SimChassis(name)
            forget(name)
        chassis.opens += 1
        with _reserved_lock:
            if _taking_over(name):
                chassis.held_elsewhere = False
        if chassis.held_elsewhere:
            raise DeviceBusy(f'{name} is reserved by another computer (LabVIEW?): nothing was changed. '
                             f'Free it there, then Connect.')
        chassis.is_open = chassis.reserved = True
        return chassis


def forget_simulated() -> None:
    with _sims_lock:
        _sims.clear()
    with _reserved_lock:
        _reserved.clear()
    forget()
