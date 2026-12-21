"""
Pfeiffer HiPace turbo pumps (TC 110 / TC 400 / DCU) on the "Pfeiffer Vacuum
protocol" over RS-485.

No manual for it is in the lab's project (the Pfeiffer Vacuum LabVIEW library
there wraps it). What follows is the protocol as Pfeiffer generally documents
it for its electronic drive units — to be checked on the pump:

  telegram  AAA AC PPP LL DATA CCC CR
    AAA   address 001..255 (parameter 797; 001 from the factory)
    AC    action: 00 = data request, 10 = control command / reply
    PPP   parameter number
    LL    data length
    DATA  "=?" for a request; 6 digits for boolean_old ("111111"/"000000"),
          u_integer and u_real (value x 100)
    CCC   sum of the ASCII codes of every character before it, mod 256,
          as three digits
  The answer has action 10 and carries the value; "NO_DEF", "_RANGE" and
  "_LOGIC" are refusals.
  Parameters: 010 pumping station on/off, 023 motor on/off, 002 standby,
  303 error code, 309 actual speed (Hz), 310 drive current (A, u_real),
  316 drive power (W), 346 motor temperature, 330 power-stage temperature,
  342 bearing temperature, 349 drive name, 312 software version.
  9600 8N1.
"""

import re
from typing import Any, Dict, List, Optional

from .base import ActionSpec, DeviceError, DeviceRefused, Driver, ReadingSpec, SerialSettings, value

REFUSALS = {'NO_DEF': 'parameter not known to this pump', '_RANGE': 'value out of range',
            '_LOGIC': 'not possible now'}


def checksum(text: str) -> str:
    return f'{sum(text.encode("ascii")) % 256:03d}'


def telegram(address: int, action: int, parameter: int, data: str) -> bytes:
    body = f'{address:03d}{action:02d}{parameter:03d}{len(data):02d}{data}'
    return (body + checksum(body) + '\r').encode('ascii')


def parse(raw: bytes, address: int, parameter: int) -> str:
    text = raw.decode('ascii', 'replace').rstrip('\r\n')
    if len(text) < 13:
        raise DeviceError(f'answer too short: {text[:40]!r}')
    body, ccc = text[:-3], text[-3:]
    if checksum(body) != ccc:
        raise DeviceError(f'checksum wrong in {text[:40]!r}')
    if int(body[:3]) != address or int(body[5:8]) != parameter:
        raise DeviceError(f'answer for another address or parameter: {text[:40]!r}')
    length = int(body[8:10])
    data = body[10:10 + length]
    if data in REFUSALS:
        raise DeviceRefused(f'parameter {parameter:03d}: {REFUSALS[data]}')
    return data


class HiPace(Driver):
    key = 'pfeiffer_turbo'
    label = 'Pfeiffer HiPace turbo pump'
    kind = 'pump'
    description = 'Turbomolecular pump with TC 110/400 or DCU, RS-485 address 1 to 255.'
    source = 'Pfeiffer Vacuum protocol as generally documented (no manual in the project): check on the pump.'
    serial = SerialSettings(9600, 8, 'N', 1, 0.6)
    address = (1, 1, 255)

    def _ask(self, parameter: int) -> str:
        return self.request(self.link, self.addr, parameter)

    @staticmethod
    def request(link, address: int, parameter: int) -> str:
        link.discard_input()
        link.write(telegram(address, 0, parameter, '=?'))
        return parse(link.read_until(b'\r'), address, parameter)

    def _set(self, parameter: int, data: str) -> str:
        self.link.discard_input()
        self.link.write(telegram(self.addr, 10, parameter, data))
        return parse(self.link.read_until(b'\r'), self.addr, parameter)

    @classmethod
    def probe(cls, link, address=None) -> Optional[Dict[str, Any]]:
        addr = address or cls.address[0]
        try:
            name = cls.request(link, addr, 349).strip()
        except (DeviceError, DeviceRefused, ValueError):
            return None
        info = {'model': name or 'HiPace', 'address': addr}
        try:
            info['firmware'] = cls.request(link, addr, 312).strip()
        except (DeviceError, DeviceRefused, ValueError):
            pass
        return info

    def state_words(self) -> Dict[str, set]:
        """The words its state reading can show (rules on it are checked against them)."""
        return {'state': {'running', 'starting', 'stopping', 'stopped', 'fault'}}

    def readings(self) -> List[ReadingSpec]:
        return [ReadingSpec('state', 'State', '', 'state'),
                ReadingSpec('speed', 'Speed', 'Hz', 'speed'),
                ReadingSpec('current', 'Drive current', 'A', 'current'),
                ReadingSpec('power', 'Drive power', 'W', 'power'),
                ReadingSpec('t_motor', 'Motor temperature', '°C', 'temperature'),
                ReadingSpec('t_bearing', 'Bearing temperature', '°C', 'temperature')]

    def actions(self) -> List[ActionSpec]:
        return [ActionSpec('start', 'Start', confirm=True,
                           description='Pumping station on: the backing pump must be running.'),
                ActionSpec('stop', 'Stop', confirm=True, danger=True),
                ActionSpec('standby_on', 'Standby on', confirm=True),
                ActionSpec('standby_off', 'Standby off', confirm=False)]

    def read(self) -> Dict[str, Dict[str, Any]]:
        def number(parameter: int, scale: float = 1.0):
            raw = self._ask(parameter)
            return round(int(raw) / scale, 2) if re.fullmatch(r'\d+', raw) else None

        speed = number(309)
        on = self._ask(10).strip() == '111111'
        error = self._ask(303).strip()
        out = {'speed': value(speed), 'current': value(number(310, 100)), 'power': value(number(316)),
               't_motor': value(number(346)), 't_bearing': value(number(342))}
        if error and error not in ('000000', 'no Err', 'noErr'):
            out['state'] = value('fault', 'error', f'Error {error}')
        elif on:
            out['state'] = value('running' if speed else 'starting', 'ok')
        else:
            out['state'] = value('stopping' if speed else 'stopped', 'ok' if speed else 'off')
        return out

    # What a refusal of a switch means, in words (the pump only says "_LOGIC").
    _WHY = {'_LOGIC': 'not possible now (is the backing pump running and the fore line pumped down?)',
            '_RANGE': 'value out of range', 'NO_DEF': 'not known to this pump'}

    def act(self, action: str, params: Dict[str, Any]) -> str:
        what = {'start': (10, '111111', 'start', 'Start sent.'), 'stop': (10, '000000', 'stop', 'Stop sent.'),
                'standby_on': (2, '111111', 'go to standby', 'Standby on.'),
                'standby_off': (2, '000000', 'leave standby', 'Standby off.')}.get(action)
        if what is None:
            raise DeviceRefused(f'No action "{action}" on the turbo.')
        parameter, data, verb, done = what
        try:
            self._set(parameter, data)
        except DeviceRefused as e:
            code = next((k for k in self._WHY if REFUSALS[k] in str(e)), None)
            raise DeviceRefused(f'it would not {verb}: {self._WHY[code]}' if code else str(e))
        return done
