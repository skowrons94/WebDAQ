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
* reserve a chassis this computer holds already: the reservation outlives the
  server, and NI may reset a chassis when it is reserved (every relay off), so
  it is reserved only once NI says it is not ours (_ours);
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


def remember(name: str, line: str, state: bool, moved: Optional[bool] = None) -> None:
    """What was written to a line and since when (a valve's travel counts from
    it). `moved`, from the relay read back before the write:
    - True (it was otherwise): a real move, from now;
    - False (it was already so): the time already kept for this state stays (a
      second Close during a travel does not end it), else long ago (nothing moved);
    - None (not read back): the time kept for this state stays, else now."""
    with _written_lock:
        before = _written.get((name, line))
        same = before is not None and before[0] == bool(state)
        if moved is True or (moved is None and not same):
            _written[(name, line)] = (bool(state), time.monotonic())
        elif moved is False and not same:
            _written[(name, line)] = (bool(state), float('-inf'))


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


READBACK_RETRY_S = 60.0
# Modules whose lines are inputs or outputs as a task makes them.
BIDIRECTIONAL = ('NI 9401', 'NI 9402', 'NI 9403')


def slot_of(channel: str) -> int:
    """"Mod2/port0/line3" -> 2 (0 when it is not a channel)."""
    m = _CHANNEL.match(str(channel or ''))
    return int(m.group(1)) if m else 0


def channel_ok(text: str, kind: str) -> bool:
    """A channel by slot: lines "ModN/portP/lineL", analog inputs "ModN/aiK"."""
    m = _CHANNEL.match(str(text or ''))
    return bool(m) and (m.group(3) is not None if kind == 'line' else m.group(4) is not None)


# Chassis an administrator chose to take from another computer: the next
# reservation of each overrides, once.
_take_over: set = set()
_take_over_lock = threading.Lock()


def allow_take_over(name: str) -> None:
    with _take_over_lock:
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
    if name.startswith(SIM_PREFIX):
        with _sims_lock:
            chassis = _sims.get(name)
        if chassis is not None:
            if chassis.fail:
                raise DeviceError(f'{name}: {chassis.fail}')
            chassis.reserved = chassis.is_open = False
    else:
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
    with _take_over_lock:
        _take_over.discard(name)
    forget(name)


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

    # The chassis's watchdog: its relays released if this server goes silent.
    def watchdog(self, timeout_s: float, lines: List[str], network: bool = False) -> None:
        """Armed (timeout_s > 0) over these output lines, or disarmed (0);
        `network`: it also expires when the chassis loses its network."""

    def watchdog_expired(self) -> bool:
        return False

    def clear_watchdog(self) -> None:
        pass

    def touch(self) -> None:
        """This server is alive (a long command waiting): the watchdog is fed."""


class _Feeder:
    """Resets a watchdog every quarter of its timeout while the link has been
    alive (read, written or touched) within that timeout: a server that stops
    reading, a computer or network that dies, all let it expire."""

    def __init__(self, timeout_s: float, reset, alive):
        self.timeout_s, self.reset, self.alive = timeout_s, reset, alive
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name='slowcontrol-watchdog', daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while not self.stop.wait(self.timeout_s / 4):
            if time.monotonic() - self.alive() < self.timeout_s:
                try:
                    self.reset()
                except Exception as e:
                    logger.warning(f'slow control: the watchdog could not be reset ({_short(e)})')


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
        self._no_readback_until = 0.0
        self._alive = time.monotonic()
        self._wd = None                 # the watchdog task, armed
        self._wd_key = None
        self._feeder: Optional[_Feeder] = None
        self._products: Dict[int, str] = {}
        try:
            self.device = _find(nidaqmx, target)
            with _take_over_lock:
                override = _taking_over(name)
            if override and self._is_network(self.device):
                # Taken from another computer only when an administrator
                # chose to (Take over): it stops that computer's tasks.
                self.device.reserve_network_device(override_reservation=True)
            # Opened afresh (after an error, a switch-off, another computer
            # meanwhile): what was written before is not taken as still there.
            forget(name)
            self.modules = self._ours(self._list_modules)
            if not self.modules and self._is_network(self.device):
                # Never reserved here: its modules may not be known before.
                self._reserve()
                self.modules = self._list_modules()
        except DeviceError:
            raise
        except Exception as e:
            if held_elsewhere(e):
                raise DeviceBusy(f'{target} is reserved by another computer (LabVIEW?): nothing was changed. '
                                 f'Free it there, then Connect.')
            raise DeviceError(_reserved_text(e, target))

    def _list_modules(self) -> Dict[int, str]:
        return {int(m.compact_daq_slot_num): m.name for m in self.device.chassis_module_devices}

    def _reserve(self) -> None:
        logger.warning(f'slow control: {self.name} is reserved for this computer (its relays may go off)')
        self.device.reserve_network_device(override_reservation=False)
        forget(self.name)

    def _ours(self, use):
        """use() on the chassis as it is, reserved first (never with override)
        only if NI says it is not this computer's. Not for a command, nor
        once tasks are open (lost in use): then it is opened again first."""
        try:
            return use()
        except Exception as e:
            if not _not_ours(e) or self._tasks or self._wd is not None:
                raise
            self._reserve()
            return use()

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
            # One task of each kind: the one of a setup changed since holds its channels.
            if key[0] in ('di', 'ai', 'rtd'):
                for old in [k for k in self._tasks if k[0] == key[0] and k != key]:
                    self._drop(old)
            task = self.nidaqmx.Task()
            try:
                make(task)
            except Exception:
                task.close()
                raise
            self._tasks[key] = task
        return task

    def _read(self, key: Tuple, make, n: int) -> List[Any]:
        def read():
            try:
                return self._task(key, make).read()
            except Exception:
                self._drop(key)
                raise

        with self._lock:
            try:
                data = self._ours(read)
                self._alive = time.monotonic()
            except Exception as e:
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
                self._alive = time.monotonic()
            except Exception as e:
                self._lost(e)
                raise DeviceError(f'{self.name}: {_short(e)}')

    def supply(self, lines: List[str]) -> bool:
        names = ','.join(self.physical(x) for x in lines)
        key = ('supply', names)
        group = self.constants.LineGrouping.CHAN_PER_LINE
        with self._lock:
            if key in self._tasks:
                return False
            # Exactly these lines: one no longer listed is set low, its task closed.
            for old in [k for k in self._tasks if k[0] == 'supply']:
                gone = [x for x in old[1].split(',') if x not in names.split(',')]
                try:
                    if gone:
                        with self.nidaqmx.Task() as t:
                            t.do_channels.add_do_chan(','.join(gone), line_grouping=group)
                            self._drop(old)
                            t.write([False] * len(gone) if len(gone) > 1 else False, auto_start=True)
                except Exception as e:
                    logger.warning(f'slow control: {self.name}: supply lines {",".join(gone)} not set low ({_short(e)})')
                self._drop(old)
            if not lines:
                return False

            def hold():
                try:
                    # Kept open: the lines stay high while this server holds the chassis.
                    task = self._task(key, lambda t: t.do_channels.add_do_chan(names, line_grouping=group))
                    task.write([True] * len(lines) if len(lines) > 1 else True, auto_start=True)
                except Exception:
                    self._drop(key)
                    raise
            try:
                self._ours(hold)
            except Exception as e:
                self._lost(e)
                raise DeviceError(f'{self.name}: {_short(e)}')
        return True

    def read_outputs(self, lines: List[str]) -> List[Optional[bool]]:
        if not lines or time.monotonic() < self._no_readback_until:
            return [None] * len(lines)
        # A line of a module that goes both ways (NI 9401/9402/9403) would be
        # made an output by a task on it: those are not read back.
        both = [x for x in lines if self._product(slot_of(x)) in BIDIRECTIONAL]
        if both:
            asked = [x for x in lines if x not in both]
            got = dict(zip(asked, self.read_outputs(asked))) if asked else {}
            return [got.get(x) for x in lines]
        names = ','.join(self.physical(x) for x in lines)

        def read():
            # A task of its own, read and closed: nothing is written.
            with self.nidaqmx.Task() as task:
                task.do_channels.add_do_chan(names, line_grouping=self.constants.LineGrouping.CHAN_PER_LINE)
                return task.read()

        with self._lock:
            try:
                data = self._ours(read)
            except Exception as e:
                self._lost(e)
                if _not_ours(e) or 'reserv' in str(e).lower():
                    raise DeviceError(f'{self.name}: {_short(e)}')
                logger.warning(f'slow control: {self.name}: the outputs cannot be read back ({_short(e)}); '
                               f'tried again in {READBACK_RETRY_S:g} s')
                self._no_readback_until = time.monotonic() + READBACK_RETRY_S
                return [None] * len(lines)
        data = list(data) if isinstance(data, (list, tuple)) else [data]
        return [bool(v) for v in data[:len(lines)]] + [None] * (len(lines) - len(data))

    def _product(self, slot: int) -> str:
        if slot not in self._products:
            self._products[slot] = _product(self.modules[slot], self.nidaqmx) if slot in self.modules else ''
        return self._products[slot]

    def _lost(self, e: Exception) -> None:
        """A chassis that no longer counts as ours (rebooted, taken): what was
        written to it is forgotten. Held by another computer: busy, not tried
        again until asked."""
        if 'reserv' in str(e).lower() or _not_ours(e) or held_elsewhere(e):
            forget(self.name)
        if held_elsewhere(e):
            raise DeviceBusy(f'{self.name} is reserved by another computer (LabVIEW?): nothing is sent. '
                             f'Free it there, then Connect.')

    def read_currents(self, channels: List[Dict[str, Any]]) -> List[float]:
        if not channels:
            return []
        # The settings are in the key: a channel changed in the setup gets a new task.
        key = ('ai', tuple((c['channel'], c.get('min_a', 0.0), c.get('max_a', 0.02)) for c in channels))

        def make(task):
            for c in channels:
                task.ai_channels.add_ai_current_chan(self.physical(c['channel']), min_val=c.get('min_a', 0.0),
                                                     max_val=c.get('max_a', 0.02))
        return [float(v) for v in self._read(key, make, len(channels))]

    def read_rtds(self, channels: List[Dict[str, Any]]) -> List[float]:
        if not channels:
            return []
        c = self.constants
        key = ('rtd', tuple((x['channel'], x['rtd_type'], x['wires'], x['r0'], x['min_c'], x['max_c'],
                             x['excitation_a']) for x in channels))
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

    def touch(self) -> None:
        self._alive = time.monotonic()

    def watchdog(self, timeout_s: float, lines: List[str], network: bool = False) -> None:
        key = (float(timeout_s or 0), tuple(lines), bool(network))
        if key == self._wd_key:
            return
        self._disarm()
        if not timeout_s or not lines:
            self._wd_key = key
            return
        from nidaqmx.constants import Level
        from nidaqmx.system.watchdog import WatchdogTask
        from nidaqmx.types import DOExpirationState
        with self._lock:
            try:
                task = WatchdogTask(self.device.name, timeout=float(timeout_s))
                task.cfg_watchdog_do_expir_states([DOExpirationState(physical_channel=self.physical(x),
                                                                     expiration_state=Level.LOW) for x in lines])
                if network:
                    try:
                        task.expir_trig_trig_on_network_conn_loss = True
                    except Exception as e:
                        logger.warning(f'slow control: {self.name}: the watchdog cannot watch the network ({_short(e)})')
                task.start()
            except Exception as e:
                try:
                    task.close()
                except Exception:
                    pass
                raise DeviceError(f'{self.name}: the watchdog could not be armed: {_short(e)}')
            self._wd, self._wd_key = task, key
        self._alive = time.monotonic()
        self._feeder = _Feeder(float(timeout_s), self._reset_watchdog, lambda: self._alive)

    def _reset_watchdog(self) -> None:
        with self._lock:
            if self._wd is not None:
                self._wd.reset_timer()

    def watchdog_expired(self) -> bool:
        with self._lock:
            try:
                return bool(self._wd is not None and self._wd.expired)
            except Exception:
                return False

    def clear_watchdog(self) -> None:
        with self._lock:
            if self._wd is not None:
                self._wd.clear_expiration()
        self._alive = time.monotonic()

    def _disarm(self) -> None:
        if self._feeder is not None:
            self._feeder.stop.set()
            self._feeder = None
        with self._lock:
            if self._wd is not None:
                try:
                    self._wd.close()
                except Exception:
                    pass
            self._wd, self._wd_key = None, None

    def close(self) -> None:
        # Closed on purpose (switched off, released, the server stopping): the
        # watchdog is disarmed, it is not an expiry.
        self._disarm()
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
# "Network device is not reserved for this host" (NETWORK_DEVICE_NOT_RESERVED_BY_HOST).
NOT_RESERVED_HERE = -201388


def _not_ours(e: Exception) -> bool:
    return getattr(e, 'error_code', None) == NOT_RESERVED_HERE or 'not reserved' in str(e).lower()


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
        self.wd_timeout = 0.0           # the watchdog, as a chassis keeps it
        self.wd_lines: List[str] = []
        self.wd_fed = time.monotonic()
        self.wd_expired = False
        self.alive = time.monotonic()
        self.feeder: Optional[_Feeder] = None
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
        self._expire()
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
            self.alive = time.monotonic()
            self._settle()
            return [bool(self.lines.get(x, False)) for x in lines]

    def write_line(self, line: str, value: bool) -> None:
        with self.lock:
            self._check()
            if self.wd_expired:
                raise DeviceError(f'{self.name}: the watchdog expired; clear it to write again')
            self.alive = time.monotonic()
            self.writes.append((line, bool(value)))
            if self.lines.get(line, False) != bool(value):        # a line never written is off, as a relay is
                self.changed[line] = time.monotonic()
            self.lines[line] = bool(value)

    def supply(self, lines: List[str]) -> bool:
        with self.lock:
            self._check()
            for x in self.supplied:
                if x not in lines:
                    self.lines[x] = False           # no longer listed: low
            new = [x for x in lines if x not in self.supplied]
            self.supplied = list(lines)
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

    def _expire(self) -> None:
        if self.wd_timeout and not self.wd_expired and time.monotonic() - self.wd_fed > self.wd_timeout:
            self.wd_expired = True
            for x in self.wd_lines:
                self.lines[x] = False
                self.changed[x] = time.monotonic()

    def touch(self) -> None:
        self.alive = time.monotonic()

    def watchdog(self, timeout_s: float, lines: List[str], network: bool = False) -> None:
        with self.lock:
            if (float(timeout_s or 0), list(lines)) == (self.wd_timeout, self.wd_lines):
                return
            self._disarm()
            self.wd_timeout, self.wd_lines = float(timeout_s or 0), list(lines)
            self.wd_fed = self.alive = time.monotonic()
        if self.wd_timeout:
            self.feeder = _Feeder(self.wd_timeout, self._feed, lambda: self.alive)

    def _feed(self) -> None:
        with self.lock:
            self._expire()
            self.wd_fed = time.monotonic()

    def watchdog_expired(self) -> bool:
        with self.lock:
            self._expire()
            return self.wd_expired

    def clear_watchdog(self) -> None:
        with self.lock:
            self.wd_expired = False
            self.wd_fed = self.alive = time.monotonic()

    def _disarm(self) -> None:
        if self.feeder is not None:
            self.feeder.stop.set()
            self.feeder = None

    def close(self) -> None:
        self.is_open = False
        self._disarm()
        self.wd_timeout, self.wd_lines = 0.0, []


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
        with _take_over_lock:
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
    forget()
