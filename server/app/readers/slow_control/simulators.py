"""
Simulated slow-control devices: fake serial ports that answer in each
device's own protocol, so the real driver code runs against them.

Port names: "sim:<driver key>:<n>". All simulated devices of one server share
one small vacuum: the scroll pump brings the fore line down, the turbo (which
refuses to start while the fore line is above 10 mbar) and the cryopump bring
the chamber down, and the gauges read it, with some noise. Pumps spin up and
down over seconds.
"""

import math
import random
import threading
import time
from typing import Any, Dict, List, Optional

from . import edwards, leybold_cryo, pfeiffer_gauge, pfeiffer_turbo
from .base import SerialSettings

ATM = 1000.0          # mbar


class Vacuum:
    """The shared state the simulators read and change."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.t = clock()
        self.fore = ATM          # mbar, behind the turbo
        self.chamber = ATM
        self.scroll = {'on': False, 'speed': 0.0, 'standby': False, 'hours': 1234.0}
        self.turbo = {'on': False, 'speed': 0.0, 'standby': False}
        self.next = {'on': False, 'speed': 0.0}
        self.cryo = {'on': False, 'regen': False, 't1': 295.0, 't2': 295.0}

    def step(self) -> None:
        with self.lock:
            now = self.clock()
            dt = min(60.0, max(0.0, now - self.t))
            self.t = now
            if dt == 0:
                return

            def spin(pump, full, rate):
                target = (full * (0.7 if pump.get('standby') else 1.0)) if pump['on'] else 0.0
                step = rate * dt
                pump['speed'] += max(-step, min(step, target - pump['speed']))

            spin(self.scroll, 30.0, 10.0)        # Hz, about 3 s to full speed
            spin(self.turbo, 1500.0, 150.0)      # Hz, about 10 s
            spin(self.next, 1500.0, 150.0)
            if self.fore > 10.0:                 # a turbo cannot run on a high fore line
                for t in (self.turbo, self.next):
                    if t['on'] and t['speed'] > 300:
                        t['speed'] -= 300 * dt
            cold = self.cryo['on'] and not self.cryo['regen']
            for stage, low in (('t1', 65.0), ('t2', 12.0)):
                target = low if cold else 295.0
                self.cryo[stage] += (target - self.cryo[stage]) * min(1.0, dt / 20.0)
            # Fore line: the scroll pump to 2e-2 mbar, else leaks back up.
            fore_floor = 2e-2 if self.scroll['speed'] > 15 else ATM
            self.fore = _approach(self.fore, fore_floor, dt / 8.0)
            turbo = max(self.turbo['speed'], self.next['speed']) / 1500.0
            floor = self.fore
            if turbo > 0.8 or self.cryo['t2'] < 20.0:
                floor = 3e-7
            elif turbo > 0.1:
                floor = self.fore / 100.0
            self.chamber = _approach(self.chamber, floor, dt / (12.0 if floor < self.chamber else 30.0))
            if self.scroll['on']:
                self.scroll['hours'] += dt / 3600.0

    def pressure(self, which: str = 'chamber') -> float:
        self.step()
        p = self.fore if which == 'fore' else self.chamber
        return p * (1 + random.gauss(0, 0.01))


def _approach(p: float, floor: float, fraction: float) -> float:
    """Pressures move on a log scale."""
    lp, lf = math.log10(max(p, 1e-12)), math.log10(max(floor, 1e-12))
    return 10 ** (lp + (lf - lp) * min(1.0, fraction))


_world = Vacuum()
_world_lock = threading.Lock()


def world() -> Vacuum:
    return _world


def reset_world(clock=time.monotonic) -> Vacuum:
    """A fresh vacuum (tests)."""
    global _world
    with _world_lock:
        _world = Vacuum(clock)
    return _world


class SimulatedPort:
    """The part of pyserial the drivers use. `answer(message)` gives the reply bytes."""

    terminator = b'\r'

    def __init__(self, name: str, settings: SerialSettings):
        self.name = name
        self.timeout = settings.timeout
        self.settings = settings
        self._in = b''
        self._out = b''
        self.is_open = True
        # Tests switch a device off: it then answers nothing.
        self.silent = False

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise OSError('port closed')
        self._in += data
        while True:
            message = self._take()
            if message is None:
                break
            reply = None if self.silent else self.answer(message)
            if reply:
                self._out += reply
        return len(data)

    def _take(self) -> Optional[bytes]:
        idx = self._in.find(self.terminator)
        if idx < 0:
            return None
        message, self._in = self._in[:idx + len(self.terminator)], self._in[idx + len(self.terminator):]
        return message

    def read_until(self, expected: bytes = b'\n', size: Optional[int] = None) -> bytes:
        idx = self._out.find(expected)
        if idx < 0:
            data, self._out = self._out, b''
            return data
        data, self._out = self._out[:idx + len(expected)], self._out[idx + len(expected):]
        return data

    @property
    def in_waiting(self) -> int:
        return len(self._out)

    def reset_input_buffer(self) -> None:
        self._out = b''

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.is_open = False

    def answer(self, message: bytes) -> Optional[bytes]:
        raise NotImplementedError


# ── Pfeiffer gauges ──────────────────────────────────────────────────────────

class GaugeSim(SimulatedPort):
    """TPG 36x / TPG 256: mnemonic, ACK, then the line on ENQ."""

    def __init__(self, name, settings, model: str, channels: int, gauges: List[str]):
        super().__init__(name, settings)
        self.model, self.channels, self.gauges = model, channels, gauges
        self.on = [True] * channels
        self.pending: Optional[str] = None

    def write(self, data: bytes) -> int:
        if data == pfeiffer_gauge.ENQ:
            if not self.silent:
                self._out += ((self.pending or '0000') + '\r\n').encode('ascii')
            self.pending = None
            return 1
        return super().write(data)

    def _take(self):
        # Messages end in CR LF; ENQ is handled in write.
        idx = self._in.find(b'\r\n')
        if idx < 0:
            return None
        message, self._in = self._in[:idx], self._in[idx + 2:]
        return message

    def answer(self, message: bytes) -> Optional[bytes]:
        text = message.decode('ascii', 'replace').strip()
        reply = self.reply(text)
        if reply is None:
            return pfeiffer_gauge.NAK + b'\r\n'
        self.pending = reply
        return pfeiffer_gauge.ACK + b'\r\n'

    def reply(self, text: str) -> Optional[str]:
        if text == 'AYT':
            return None if self.model == 'TPG 256' else f'{self.model},PTG28290,44990000,010100,010100'
        if text == 'TID':
            return ','.join(self.gauges)
        if text == 'UNI':
            return '0'
        if text.startswith('PR') and text[2:].isdigit():
            n = int(text[2:])
            if not 1 <= n <= self.channels:
                return None
            return self._pressure(n)
        if text.startswith('SEN'):
            fields = text.split(',')[1:]
            for i, f in enumerate(fields[:self.channels]):
                if f == '1' and self._switchable(i):
                    self.on[i] = False
                elif f == '2' and self._switchable(i):
                    self.on[i] = True
            return ','.join('0' if not self._switchable(i) else ('2' if self.on[i] else '1')
                            for i in range(self.channels))
        return None

    def _switchable(self, i: int) -> bool:
        return self.gauges[i] in ('IKR', 'PKR', 'PBR', 'IMR')

    def _pressure(self, n: int) -> str:
        kind = self.gauges[n - 1]
        if kind in ('noSEn', 'noid'):
            return '5,2.0000E-02'
        if not self.on[n - 1]:
            return '4,0.0000E+00'
        p = world().pressure('fore' if n % 2 == 0 else 'chamber')
        if kind == 'TPR' and p < 5e-4:          # a Pirani reads no lower
            return f'1,{5e-4:.4E}'
        if kind == 'IKR' and p > 1e-2:          # a cold cathode reads no higher
            return f'2,{1e-2:.4E}'
        return f'0,{p:.4E}'


# ── Edwards nXDS / nEXT ──────────────────────────────────────────────────────

class EdwardsSim(SimulatedPort):
    def __init__(self, name, settings, turbo: bool):
        super().__init__(name, settings)
        self.turbo = turbo

    def answer(self, message: bytes) -> Optional[bytes]:
        text = message.decode('ascii', 'replace').strip()
        w = world()
        w.step()
        pump = w.next if self.turbo else w.scroll
        if text == ('?S851' if self.turbo else '?S801'):
            obj = text[1:]
            ident = 'nEXT85H;D39722000 A' if self.turbo else 'nXDS10i;D37305000 B;30'
            return f'={obj} {ident}\r'.encode()
        if text in ('?V852',) and self.turbo or text == '?V802' and not self.turbo:
            obj = text[1:]
            status = (0x2 if pump['on'] else 0) | (0x1 if not pump['on'] and pump['speed'] > 1 else 0)
            full = 1500.0 if self.turbo else 30.0
            if pump['on'] and pump['speed'] >= 0.8 * full:
                status |= 0x8
            if pump.get('standby') and pump['on']:
                status |= 0x4
            if self.turbo:
                return f'={obj} {int(pump["speed"])};{status:08X}\r'.encode()
            return f'={obj} {int(pump["speed"])};{status | 0x400:04X};0000;0000;0000\r'.encode()
        if text == ('?V859' if self.turbo else '?V808'):
            return f'={text[1:]} {28 + int(pump["speed"] / (60 if self.turbo else 3))};31\r'.encode()
        if text == ('?V860' if self.turbo else '?V809'):
            power = int(pump['speed'] * (0.8 if self.turbo else 8))
            return f'={text[1:]} 480;{power // 48};{power}\r'.encode()
        if text == '?V810' and not self.turbo:
            return f'=V810 {int(pump["hours"])}\r'.encode()
        start_obj = '!C852' if self.turbo else '!C802'
        if text.startswith(start_obj + ' '):
            arg = text.split()[-1]
            if arg not in ('0', '1'):
                return f'*{start_obj[1:]} 4\r'.encode()
            pump['on'] = arg == '1'
            return f'*{start_obj[1:]} 0\r'.encode()
        if text.startswith('!C803 ') and not self.turbo:
            pump['standby'] = text.split()[-1] == '1'
            return b'*C803 0\r'
        if text[:1] in '?!' and len(text) >= 5:
            return f'*{text[1:5]} 2\r'.encode()
        return None


# ── Pfeiffer HiPace ──────────────────────────────────────────────────────────

class HiPaceSim(SimulatedPort):
    """Two pumps on one RS-485 bus, addresses 1 and 2 (they share the simulated
    turbo's state: enough to try two devices on one port)."""

    def __init__(self, name, settings, address: int = 1):
        super().__init__(name, settings)
        self.address = address
        self.addresses = {address, address + 1}

    def answer(self, message: bytes) -> Optional[bytes]:
        text = message.decode('ascii', 'replace').rstrip('\r')
        if len(text) < 13 or pfeiffer_turbo.checksum(text[:-3]) != text[-3:]:
            return None
        address, action, parameter = int(text[:3]), int(text[3:5]), int(text[5:8])
        if address not in self.addresses:
            return None                          # no pump with that address on the bus
        data = text[10:10 + int(text[8:10])]
        w = world()
        w.step()
        t = w.turbo
        if action == 10:
            if parameter == 10:
                if data == '111111' and w.fore > 10.0:
                    return pfeiffer_turbo.telegram(address, 10, parameter, '_LOGIC')
                t['on'] = data == '111111'
            elif parameter == 2:
                t['standby'] = data == '111111'
            else:
                return pfeiffer_turbo.telegram(address, 10, parameter, 'NO_DEF')
            return pfeiffer_turbo.telegram(address, 10, parameter, data)
        values = {349: 'TC 110', 312: '010150', 309: f'{int(t["speed"]):06d}',
                  10: '111111' if t['on'] else '000000', 2: '111111' if t['standby'] else '000000',
                  303: '000000', 310: f'{int(t["speed"] / 1500 * 120):06d}',
                  316: f'{int(t["speed"] / 1500 * 60):06d}', 346: f'{30 + int(t["speed"] / 100):06d}',
                  342: f'{28 + int(t["speed"] / 150):06d}'}
        reply = values.get(parameter, 'NO_DEF')
        return pfeiffer_turbo.telegram(address, 10, parameter, reply)


# ── Leybold COOL.DRIVE ───────────────────────────────────────────────────────

class CoolDriveSim(SimulatedPort):
    def __init__(self, name, settings, address: int = 1):
        super().__init__(name, settings)
        self.address = address
        self.reset_bit = False

    def answer(self, message: bytes) -> Optional[bytes]:
        text = message.decode('ascii', 'replace').rstrip('\r')
        if not text.startswith('$P') or len(text) < 5:
            return None
        field, check = text[1:-1], text[-1]
        if leybold_cryo.checksum(field) != check:
            return None
        if int(field[1:3]) != self.address:
            return self._reply('F', '')
        command = field[3:]
        w = world()
        w.step()
        c = w.cryo
        z = 'A' if self.reset_bit else 'B'
        if command == 'S1':
            self.reset_bit = True
            bits = 0x80 | 0x20 | (0x01 if c['on'] else 0) | (0x08 if c['on'] else 0)
            return self._reply('A', chr(bits & 0x7F | 0x40))
        if command == 'J':
            return self._reply(z, f'+{c["t1"]:06.1f}')
        if command == 'K':
            return self._reply(z, f'+{c["t2"]:06.1f}')
        if command == 'p':
            p = w.pressure('chamber')
            mantissa, exponent = f'{p:.1e}'.split('e')
            return self._reply(z, f'+{mantissa}e{int(exponent):+03d}')
        if command == 'L':
            return self._reply(z, f'+{w.pressure("chamber") / 1.33322e-3:06.1f}')
        if command == 't?':
            state = '2' if c['regen'] else ('1' if c['on'] and c['t2'] > 20 else '0')
            return self._reply(z, state)
        if command == 'e':
            return self._reply(z, '@')
        if command == '@':
            return self._reply(z, 'CD010701')
        if command == 'A1':
            c['on'], c['regen'] = True, False
            return self._reply(z, '')
        if command == 'A0':
            c['on'] = False
            return self._reply(z, '')
        if command == 'N1':
            if not w.scroll['on']:
                return self._reply('G', '')      # backing pump not running
            c['regen'] = True
            return self._reply(z, '')
        if command == 'N0':
            c['regen'] = False
            return self._reply(z, '')
        return self._reply('E', '')

    @staticmethod
    def _reply(z: str, data: str) -> bytes:
        field = z + data
        return ('$' + field + leybold_cryo.checksum(field) + '\r').encode('ascii')


# ── The simulated ports offered ──────────────────────────────────────────────

PORTS = {
    'pfeiffer_tpg256': 'MaxiGauge TPG 256 (simulated)',
    'pfeiffer_tpg36x': 'TPG 362 (simulated)',
    'pfeiffer_turbo': 'HiPace turbo, RS-485 addresses 1 and 2 (simulated)',
    'edwards_nxds': 'nXDS scroll pump (simulated)',
    'edwards_next': 'nEXT turbo (simulated)',
    'leybold_cryo': 'COOL.DRIVE cryopump, pump 1 (simulated)',
}

# One simulated port per name for the life of the server, as a cable would be.
_open: Dict[str, SimulatedPort] = {}
_open_lock = threading.Lock()


def ports() -> List[Dict[str, Any]]:
    return [{'port': f'sim:{key}:1', 'description': label, 'hwid': 'simulated', 'simulated': True}
            for key, label in PORTS.items()]


def open_port(name: str, settings: SerialSettings) -> SimulatedPort:
    parts = name.split(':')
    if len(parts) != 3 or parts[1] not in PORTS:
        raise OSError(f'{name}: no such simulated port')
    key = parts[1]
    with _open_lock:
        port = _open.get(name)
        if port is None:
            port = _make(key, name, settings)
            _open[name] = port
        elif port.is_open:
            # As a real port opened exclusively: a second open fails.
            raise OSError(f'{name} is busy (already open)')
        port.is_open = True
        port.timeout = settings.timeout
        port.settings = settings
        port._out = b''
        return port


def _make(key: str, name: str, settings: SerialSettings) -> SimulatedPort:
    if key == 'pfeiffer_tpg256':
        return GaugeSim(name, settings, 'TPG 256', 6, ['TPR', 'IKR', 'PKR', 'TPR', 'noSEn', 'noSEn'])
    if key == 'pfeiffer_tpg36x':
        return GaugeSim(name, settings, 'TPG362', 2, ['PKR', 'TPR'])
    if key == 'pfeiffer_turbo':
        return HiPaceSim(name, settings)
    if key == 'edwards_nxds':
        return EdwardsSim(name, settings, turbo=False)
    if key == 'edwards_next':
        return EdwardsSim(name, settings, turbo=True)
    return CoolDriveSim(name, settings)


def forget_ports() -> None:
    """Throw away the simulated cables (tests)."""
    with _open_lock:
        _open.clear()
