"""
Leybold COOLVAC cryopumps with the COOL.DRIVE controller, on RS-232.

Everything here is from the cold-head instructions in the lab's LabVIEW
project (manuals/Leybold/cryo-cold_head.pdf, 300373558_002_C2, §4.2.1-4.2.2,
pp.46-52):
  9600 baud, 7 data bits, even parity, 1 stop bit, no handshake (p.46);
  message "$" "P" nn <command> <checksum> CR, nn = the pump number set on the
  COOL.DRIVE; answer "$" z [data] <checksum> CR, z = A (or B until the first
  S1 after power-up), E/F unknown command or address, G/H not possible now
  (pp.47, 49);
  checksum: sum of the data field (from the byte after "$") mod 256, bits
  7,6 XORed into bits 1,0, cut to 6 bits, plus 0x30 (p.47, examples p.48);
  S1 status bits: 1 motor on, 2 forevacuum valve open, 4 TC1 on, 6 power
  reset bit (p.50); J / K temperatures of stages 1 / 2 in K; L pressure in
  mTorr at TC; p pressure in mbar (COOL.DRIVE only, p.52); t? 0 ready,
  1 cooling down, 2 regenerating; e "@" no fault, "B" fault; A1 cool down,
  A0 off (warm up); N1 total regeneration, N0 quit regeneration; @ software
  version; Y? operating hours (pp.50, 52).
"""

import re
from typing import Any, Dict, List, Optional

from .base import ActionSpec, DeviceError, DeviceRefused, Driver, ReadingSpec, SerialSettings, value

STATES = {'0': 'ready', '1': 'cooling down', '2': 'regenerating'}
REFUSED = {'E': 'command or pump number unknown', 'F': 'command or pump number unknown',
           'G': 'not possible now (e.g. backing pump not running)', 'H': 'not possible now'}


def checksum(field: str) -> str:
    total = sum(ord(c) & 0x7F for c in field) % 256
    total ^= (total >> 6) & 0x3
    return chr((total & 0x3F) + 0x30)


def message(address: int, command: str) -> bytes:
    field = f'P{address:02d}{command}'
    return ('$' + field + checksum(field) + '\r').encode('ascii')


def exchange(link, address: int, command: str) -> str:
    """Send one command; answer the data of the reply (after z, before the checksum)."""
    link.discard_input()
    link.write(message(address, command))
    raw = link.read_until(b'\r').decode('ascii', 'replace').rstrip('\r\n')
    if not raw.startswith('$') or len(raw) < 3:
        raise DeviceError(f'unexpected answer to {command}: {raw[:40]!r}')
    field, check = raw[1:-1], raw[-1]
    if checksum(field) != check:
        raise DeviceError(f'checksum wrong in {raw[:40]!r}')
    z, data = field[0], field[1:]
    if z in REFUSED:
        raise DeviceRefused(f'{command}: {REFUSED[z]}')
    if z not in ('A', 'B'):
        raise DeviceError(f'unexpected answer to {command}: {raw[:40]!r}')
    return data


def _kelvin(k: Optional[float]) -> Dict[str, Any]:
    """A stage temperature; one that cannot be (no value, 0 K or less, above
    400 K) is an error, never a cold pump to an interlock."""
    if k is None or not 0 < k < 400:
        return value(None, 'error', 'Not plausible' if k is not None else 'No value')
    return value(k)


def _number(text: str) -> Optional[float]:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


class CoolDrive(Driver):
    key = 'leybold_cryo'
    label = 'Leybold COOLVAC cryopump (COOL.DRIVE)'
    kind = 'pump'
    description = 'Cryopump: stage temperatures, pressure, cool down, warm up, regeneration.'
    source = 'Leybold 300373558_002_C2, RS 232 interface (§4.2).'
    serial = SerialSettings(9600, 7, 'E', 1, 0.8)
    address = (1, 0, 99)

    @classmethod
    def probe(cls, link, address=None) -> Optional[Dict[str, Any]]:
        addr = cls.address[0] if address is None else address
        try:
            version = exchange(link, addr, '@')
        except (DeviceError, DeviceRefused):
            return None
        return {'model': 'COOL.DRIVE' if version.startswith('CD') else 'COOLVAC', 'firmware': version,
                'address': addr}

    def state_words(self) -> Dict[str, set]:
        """The words its state readings can show (rules on them are checked against them)."""
        return {'state': set(STATES.values()) | {'fault', 'off', 'unknown'}, 'motor': {'on', 'off'},
                'valve': {'open', 'closed'}}

    def readings(self) -> List[ReadingSpec]:
        return [ReadingSpec('state', 'State', '', 'state'),
                ReadingSpec('t1', 'First stage', 'K', 'temperature'),
                ReadingSpec('t2', 'Second stage', 'K', 'temperature'),
                ReadingSpec('pressure', 'Pressure', 'mbar', 'pressure'),
                ReadingSpec('motor', 'Cold head', '', 'state'),
                ReadingSpec('valve', 'Forevacuum valve', '', 'state')]

    def actions(self) -> List[ActionSpec]:
        return [ActionSpec('cool_down', 'Cool down', confirm=True),
                ActionSpec('warm_up', 'Off (warm up)', confirm=True, danger=True,
                           description='The pump warms up and releases what it holds.'),
                ActionSpec('regenerate', 'Total regeneration', confirm=True, danger=True),
                ActionSpec('stop_regeneration', 'Quit regeneration', confirm=True)]

    def read(self) -> Dict[str, Dict[str, Any]]:
        a = self.addr
        bits = exchange(self.link, a, 'S1')
        status = ord(bits[0]) if bits else 0
        out = {'motor': value('on' if status & 0x01 else 'off', 'ok' if status & 0x01 else 'off'),
               'valve': value('open' if status & 0x02 else 'closed')}
        out['t1'] = _kelvin(_number(exchange(self.link, a, 'J')))
        out['t2'] = _kelvin(_number(exchange(self.link, a, 'K')))
        try:
            mantissa = exchange(self.link, a, 'p')
            out['pressure'] = value(_number(mantissa))
        except DeviceRefused:
            mtorr = _number(exchange(self.link, a, 'L'))
            out['pressure'] = value(None if mtorr is None else round(mtorr * 1.33322e-3, 6))
        state = exchange(self.link, a, 't?').strip()
        fault = exchange(self.link, a, 'e').strip()
        if fault and fault != '@':
            out['state'] = value('fault', 'error', 'Fault: see the COOL.DRIVE')
        elif state[:1] == '2':
            out['state'] = value('regenerating', 'ok')
        elif not status & 0x01:
            out['state'] = value('off', 'off')
        else:
            out['state'] = value(STATES.get(state[:1], 'unknown'), 'ok')
        return out

    def act(self, action: str, params: Dict[str, Any]) -> str:
        commands = {'cool_down': ('A1', 'Cool down sent.'), 'warm_up': ('A0', 'Off sent: the pump warms up.'),
                    'regenerate': ('N1', 'Total regeneration started.'),
                    'stop_regeneration': ('N0', 'Regeneration quit.')}
        if action not in commands:
            raise DeviceRefused(f'No action "{action}" on the cryopump.')
        code, said = commands[action]
        exchange(self.link, self.addr, code)
        return said
