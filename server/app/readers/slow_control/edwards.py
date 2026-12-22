"""
Edwards pumps on the Edwards serial protocol: the nXDS scroll pump and the
nEXT turbo.

nXDS — Edwards A73501860 Issue B "Serial Comms Interface" (in the lab's
LabVIEW project, manuals/Edwards):
  9600 8N1, no handshake, upper-case ASCII, CR terminated (§3.3, p.6);
  "?" query, "!" command; command letter, three-digit object, optional
  space and data (§3.4, p.7);
  ?S0 / ?S801 identity "type;software;design Hz" (Table 3, p.8);
  !C802 1 start, !C802 0 stop, reply "*C802 r" with r the error code
  0..5 (§3.6, p.12; Table 5, p.11-12);
  ?V802 -> "=V802 Hz;sys1;sys2;warning;fault" in hex words (§3.9.1, p.16);
  !C803 1/0 standby / full speed (§3.6.2, p.12);
  ?V808 pump;controller °C, ?V809 0.1 V;0.1 A;0.1 W, ?V810 run hours
  (Table 3, p.9); ?V826 service status (§3.9.2, p.19).
  The serial-enable pin must be linked for any command to be accepted
  (§3.2, p.6), and a pump started from the front panel or the parallel
  inputs can only be stopped from there (p.1, §3.8): the pump answers 5.

nEXT — no serial manual in the project (only the nEXT85 data sheet, which
says it has RS-232/485). The same message format is assumed with the turbo
objects as generally documented for the nEXT: !C852 1/0 start/stop,
?V852 "speed;status", ?V859 temperatures, ?V860 link readings. To be
checked on the pump before relying on it.
"""

import re
from typing import Any, Dict, List, Optional

from .base import ActionSpec, DeviceError, DeviceRefused, Driver, ReadingSpec, SerialSettings, value

ERRORS = {1: 'invalid command for this object', 2: 'invalid query or command', 3: 'missing parameter',
          4: 'parameter out of range',
          5: 'not possible now (the pump was started from its front panel or parallel inputs, '
             'or serial enable is not linked)'}

# System status register 1 (Table 7, p.17).
_DECEL, _RUNNING, _STANDBY, _NORMAL = 0x1, 0x2, 0x4, 0x8
_SERIAL_ENABLE = 0x400
# System status register 2 (Table 8): service due, warning, alarm.
_SERVICE, _WARNING, _ALARM = 0x10, 0x40, 0x80
FAULTS = {1: 'over voltage', 2: 'over current', 3: 'over temperature', 4: 'under temperature',
          5: 'power stage', 8: 'hardware fault latch', 9: 'EEPROM', 11: 'no parameter set',
          12: 'self test', 13: 'serial enable lost while running', 14: 'overload time-out',
          15: 'acceleration time-out'}


def query(link, obj: str) -> str:
    """'?V802' -> the data after '=V802 '."""
    link.discard_input()
    link.write(obj.encode('ascii') + b'\r')
    answer = link.read_until(b'\r').decode('ascii', 'replace').strip()
    expected = '=' + obj[1:]
    if answer.startswith('*' + obj[1:]):
        code = answer.split()[-1]
        raise DeviceRefused(f'{obj}: {ERRORS.get(int(code), "error " + code) if code.isdigit() else code}')
    if not answer.startswith(expected):
        raise DeviceError(f'unexpected answer to {obj}: {answer[:40]!r}')
    return answer[len(expected):].strip()


def command(link, obj: str, data: str) -> None:
    link.discard_input()
    link.write(f'{obj} {data}\r'.encode('ascii'))
    answer = link.read_until(b'\r').decode('ascii', 'replace').strip()
    match = re.fullmatch(r'\*' + re.escape(obj[1:]) + r'\s+(\d+)', answer)
    if not match:
        raise DeviceError(f'unexpected answer to {obj}: {answer[:40]!r}')
    code = int(match.group(1))
    if code:
        raise DeviceRefused(ERRORS.get(code, f'error {code}'))


def _fields(text: str) -> List[str]:
    return [f.strip() for f in text.split(';')]


def _int(text: str) -> Optional[int]:
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


class NXDS(Driver):
    key = 'edwards_nxds'
    label = 'Edwards nXDS scroll pump'
    kind = 'pump'
    description = 'Dry scroll pump. Serial enable (pin 5 to pin 2) must be linked in the cable.'
    source = 'Edwards A73501860 Issue B, Serial Comms Interface.'
    serial = SerialSettings(9600, 8, 'N', 1, 0.6)

    @classmethod
    def probe(cls, link, address=None) -> Optional[Dict[str, Any]]:
        try:
            fields = _fields(query(link, '?S801'))
        except (DeviceError, DeviceRefused):
            return None
        if not fields or not re.match(r'n?XDS|nXR', fields[0], re.I):
            return None
        return {'model': fields[0], 'firmware': fields[1] if len(fields) > 1 else '',
                'design_hz': _int(fields[2]) if len(fields) > 2 else None}

    def readings(self) -> List[ReadingSpec]:
        return [ReadingSpec('state', 'State', '', 'state'),
                ReadingSpec('speed', 'Speed', 'Hz', 'speed'),
                ReadingSpec('power', 'Motor power', 'W', 'power'),
                ReadingSpec('current', 'Motor current', 'A', 'current'),
                ReadingSpec('t_pump', 'Pump temperature', '°C', 'temperature'),
                ReadingSpec('t_controller', 'Controller temperature', '°C', 'temperature'),
                ReadingSpec('hours', 'Run hours', 'h', 'hours')]

    def actions(self) -> List[ActionSpec]:
        return [ActionSpec('start', 'Start', confirm=True),
                ActionSpec('stop', 'Stop', confirm=True, danger=True,
                           description='Stopping the backing pump under a running turbo vents the turbo.'),
                ActionSpec('standby', 'Standby speed', confirm=True),
                ActionSpec('full_speed', 'Full speed', confirm=False)]

    def read(self) -> Dict[str, Dict[str, Any]]:
        fields = _fields(query(self.link, '?V802'))
        speed = _int(fields[0])
        words = [int(w, 16) for w in fields[1:5] if re.fullmatch(r'[0-9A-Fa-f]{1,4}', w)]
        if speed is None or len(words) < 4:
            # A reply damaged or cut short is never read as "stopped": not known.
            out = {'speed': value(speed, 'ok' if speed is not None else 'error'),
                   'state': value(None, 'error', 'Status not read')}
        else:
            sys1, sys2, _warning, fault = words
            out = {'speed': value(speed), 'state': value(*self._state(speed, sys1, sys2, fault))}
        temps = _fields(query(self.link, '?V808'))
        for key, raw in zip(('t_pump', 't_controller'), temps):
            t = _int(raw)
            out[key] = value(None, 'no_sensor') if t in (None, -200) else value(t)
        link = _fields(query(self.link, '?V809'))
        if len(link) >= 3:
            out['current'] = value(round((_int(link[1]) or 0) / 10, 1))
            out['power'] = value(round((_int(link[2]) or 0) / 10, 1))
        hours = _fields(query(self.link, '?V810'))
        out['hours'] = value(_int(hours[0]))
        return out

    def state_words(self) -> Dict[str, set]:
        """The words its state reading can show (rules on it are checked against them)."""
        return {'state': {'running', 'starting', 'standby', 'stopping', 'stopped', 'fault'}}

    @staticmethod
    def _state(speed: int, sys1: int, sys2: int, fault: int):
        if sys2 & _ALARM or fault:
            names = [FAULTS[b] for b in FAULTS if fault & (1 << b)]
            return 'fault', 'error', 'Fault: ' + (', '.join(names) or 'see the pump')
        if sys1 & _DECEL:
            return 'stopping', 'ok', None
        if sys1 & _RUNNING:
            if sys1 & _STANDBY:
                return 'standby', 'ok', None
            return ('running', 'ok', None) if sys1 & _NORMAL else ('starting', 'ok', None)
        return 'stopped', 'off', None

    def act(self, action: str, params: Dict[str, Any]) -> str:
        if action == 'start':
            command(self.link, '!C802', '1')
            return 'Start sent.'
        if action == 'stop':
            command(self.link, '!C802', '0')
            return 'Stop sent.'
        if action == 'standby':
            command(self.link, '!C803', '1')
            return 'Standby speed set.'
        if action == 'full_speed':
            command(self.link, '!C803', '0')
            return 'Full speed set.'
        raise DeviceRefused(f'No action "{action}" on the nXDS.')


class NEXT(Driver):
    key = 'edwards_next'
    label = 'Edwards nEXT turbo pump'
    kind = 'pump'
    description = 'Turbomolecular pump. Its serial objects are assumed, not from a manual: check on the pump.'
    source = 'Edwards serial format (A73501860) with nEXT objects 852/859/860 as generally documented: unverified.'
    serial = SerialSettings(9600, 8, 'N', 1, 0.6)

    @classmethod
    def probe(cls, link, address=None) -> Optional[Dict[str, Any]]:
        try:
            fields = _fields(query(link, '?S851'))
        except (DeviceError, DeviceRefused):
            return None
        if not fields or not re.match(r'n?EXT', fields[0], re.I):
            return None
        return {'model': fields[0], 'firmware': fields[1] if len(fields) > 1 else ''}

    def readings(self) -> List[ReadingSpec]:
        return [ReadingSpec('state', 'State', '', 'state'),
                ReadingSpec('speed', 'Speed', 'Hz', 'speed'),
                ReadingSpec('power', 'Motor power', 'W', 'power'),
                ReadingSpec('t_motor', 'Motor temperature', '°C', 'temperature'),
                ReadingSpec('t_controller', 'Controller temperature', '°C', 'temperature')]

    def actions(self) -> List[ActionSpec]:
        return [ActionSpec('start', 'Start', confirm=True,
                           description='Start only with the backing pump running and the pressure low.'),
                ActionSpec('stop', 'Stop', confirm=True, danger=True)]

    def state_words(self) -> Dict[str, set]:
        return {'state': {'running', 'starting', 'stopping', 'stopped'}}

    def read(self) -> Dict[str, Dict[str, Any]]:
        fields = _fields(query(self.link, '?V852'))
        speed = _int(fields[0])
        status = int(fields[1], 16) if len(fields) > 1 and re.fullmatch(r'[0-9A-Fa-f]{1,8}', fields[1]) else None
        # Same bit meanings as the nXDS system register 1 assumed: unverified.
        if speed is None or status is None:
            state = (None, 'error', 'Status not read')        # never "stopped" from a damaged reply
        elif status & _DECEL:
            state = ('stopping', 'ok', None)
        elif status & _RUNNING:
            state = ('running', 'ok', None) if status & _NORMAL else ('starting', 'ok', None)
        else:
            state = ('stopped', 'off', None)
        out = {'speed': value(speed, 'ok' if speed is not None else 'error'), 'state': value(*state)}
        temps = _fields(query(self.link, '?V859'))
        for key, raw in zip(('t_motor', 't_controller'), temps):
            t = _int(raw)
            out[key] = value(None, 'no_sensor') if t in (None, -200) else value(t)
        link = _fields(query(self.link, '?V860'))
        if len(link) >= 3:
            out['power'] = value(round((_int(link[2]) or 0) / 10, 1))
        return out

    def act(self, action: str, params: Dict[str, Any]) -> str:
        if action == 'start':
            command(self.link, '!C852', '1')
            return 'Start sent.'
        if action == 'stop':
            command(self.link, '!C852', '0')
            return 'Stop sent.'
        raise DeviceRefused(f'No action "{action}" on the nEXT.')
