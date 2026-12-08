"""
Pfeiffer total-pressure gauge controllers that speak the mnemonic protocol:
the MaxiGauge TPG 256 (six gauges) and the ActiveLine TPG 361/362/366.

Protocol (TPG 36x: Pfeiffer BG 5510 BDE / B §1.2-1.5 and BG 5511 BDE for the
TPG 366, in the lab's LabVIEW project under PV ActiveLine/Documents):
  send     "PR1" CR [LF]
  receive  ACK CR LF            (NAK CR LF: not understood)
  send     ENQ
  receive  "a,sx.xxxxEsxx" CR LF
with a = 0 ok, 1 underrange, 2 overrange, 3 sensor error, 4 sensor off,
5 no sensor, 6 identification error (BG 5510 p.10). SEN switches gauges
(0 no change, 1 off, 2 on; answer 0 cannot switch, 1 off, 2 on, p.12), TID
names them (p.13), UNI gives the unit (0 mbar, 1 Torr, 2 Pa, 3 Micron,
4 hPa, 5 V, p.25), AYT gives model, part and serial number (TPG 36x only,
p.32). Default 9600 8N1 (p.25: 0 -> 9600).

The TPG 256 has no manual in the project: its use of the same mnemonics for
six gauges, without AYT, and with UNI 0 mbar / 1 Torr / 2 Pa, is from the
MaxiGauge's documentation as generally known, to be checked on the unit.
"""

import re
from typing import Any, Dict, List, Optional

from .base import ActionSpec, DeviceError, DeviceRefused, Driver, ReadingSpec, SerialSettings, value

ACK, NAK, ENQ = b'\x06', b'\x15', b'\x05'
# Gauge types (TID) that SEN can switch: cold cathode (IKR, IMR, IKT, IMT),
# Pirani/cold cathode (PKR, MPT), Pirani/Bayard-Alpert (PBR), hot ion (HPT).
SWITCHABLE = ('IKR', 'IMR', 'IKT', 'IMT', 'PKR', 'MPT', 'PBR', 'HPT')
STATUS = {0: 'ok', 1: 'underrange', 2: 'overrange', 3: 'error', 4: 'off', 5: 'no_sensor', 6: 'error'}
STATUS_TEXT = {1: 'below the range', 2: 'above the range', 3: 'sensor error', 4: 'switched off',
               5: 'no gauge', 6: 'identification error'}
UNITS_36X = {0: 'mbar', 1: 'Torr', 2: 'Pa', 3: 'micron', 4: 'hPa', 5: 'V'}
UNITS_256 = {0: 'mbar', 1: 'Torr', 2: 'Pa'}


def ask(link, mnemonic: str) -> str:
    """One mnemonic exchange: the answer line, without CR LF."""
    link.discard_input()
    link.write(mnemonic.encode('ascii') + b'\r\n')
    first = link.read_until(b'\n')
    if first.startswith(NAK):
        raise DeviceRefused(f'{mnemonic} not understood by the gauge controller')
    if not first.startswith(ACK):
        raise DeviceError(f'unexpected answer to {mnemonic}: {first[:40]!r}')
    link.write(ENQ)
    return link.read_until(b'\n').decode('ascii', 'replace').strip()


def parse_pressure(text: str):
    """'0,+1.2345E-03' -> (status code, value)."""
    match = re.fullmatch(r'\s*(\d)\s*,\s*([-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?)\s*', text)
    if not match:
        raise DeviceError(f'not a pressure: {text[:40]!r}')
    return int(match.group(1)), float(match.group(2))


class _PfeifferGauge(Driver):
    kind = 'gauge'
    serial = SerialSettings(9600, 8, 'N', 1, 0.6)
    units: Dict[int, str] = UNITS_36X
    channels_default = 2

    def _channels(self) -> int:
        return int(self.info.get('channels') or self.channels_default)

    def _unit(self) -> str:
        return str(self.info.get('unit') or 'mbar')

    def readings(self) -> List[ReadingSpec]:
        names = self.info.get('gauges') or []
        out = []
        for n in range(1, self._channels() + 1):
            gauge = names[n - 1] if n - 1 < len(names) and names[n - 1] not in ('noSEn', 'noid', '') else ''
            out.append(ReadingSpec(f'p{n}', f'Gauge {n}' + (f' ({gauge})' if gauge else ''), self._unit(),
                                   'pressure'))
        return out

    def actions(self) -> List[ActionSpec]:
        """On and off for the gauges that can be switched: those with a high
        voltage or a filament (cold cathode, Bayard-Alpert, their combinations).
        A Pirani or a capacitance gauge is always on (SEN answers 0, "cannot
        switch"); a channel with no gauge has nothing to switch. A gauge of
        unknown type (TID not asked) keeps its buttons."""
        names = self.info.get('gauges') or []
        out = []
        for n in range(1, self._channels() + 1):
            gauge = names[n - 1].strip().upper() if n - 1 < len(names) else ''
            if gauge and not gauge.startswith(SWITCHABLE):
                continue
            out.append(ActionSpec(f'gauge{n}_on', f'Gauge {n} on', confirm=False))
            out.append(ActionSpec(f'gauge{n}_off', f'Gauge {n} off', confirm=True))
        return out

    def read(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for n in range(1, self._channels() + 1):
            try:
                answer = ask(self.link, f'PR{n}')
            except DeviceRefused:
                # A channel this controller does not have (a TPG 361 asked
                # for gauge 2, as when it was added without asking it): no
                # gauge there, and the others are read all the same.
                out[f'p{n}'] = value(None, 'no_sensor', 'no such gauge on this controller')
                continue
            status, number = parse_pressure(answer)
            state = STATUS.get(status, 'error')
            out[f'p{n}'] = value(number if status in (0, 1, 2) else None, state, STATUS_TEXT.get(status))
        return out

    def act(self, action: str, params: Dict[str, Any]) -> str:
        match = re.fullmatch(r'gauge(\d)_(on|off)', action)
        if not match or not 1 <= int(match.group(1)) <= self._channels():
            raise DeviceRefused(f'No action "{action}" on this gauge controller.')
        n, on = int(match.group(1)), match.group(2) == 'on'
        fields = ['0'] * self._channels()
        fields[n - 1] = '2' if on else '1'
        answer = ask(self.link, 'SEN,' + ','.join(fields)).split(',')
        state = answer[n - 1].strip() if len(answer) >= n else ''
        if state == '0':
            raise DeviceRefused(f'Gauge {n} cannot be switched (a Pirani or linear gauge is always on).')
        return f"Gauge {n} {'on' if state == '2' else 'off'}."

    @classmethod
    def _unit_of(cls, link) -> str:
        try:
            return cls.units.get(int(ask(link, 'UNI').split(',')[0]), 'mbar')
        except (DeviceError, DeviceRefused, ValueError):
            return 'mbar'


class TPG36x(_PfeifferGauge):
    key = 'pfeiffer_tpg36x'
    label = 'Pfeiffer TPG 361/362/366 (ActiveLine)'
    description = 'Gauge controller for one, two or six ActiveLine gauges.'
    source = 'Pfeiffer BG 5510 BDE / B and BG 5511 BDE (TPG 36x communication).'
    units = UNITS_36X

    @classmethod
    def probe(cls, link, address=None) -> Optional[Dict[str, Any]]:
        try:
            fields = [f.strip() for f in ask(link, 'AYT').split(',')]
        except (DeviceError, DeviceRefused):
            return None
        model = fields[0] if fields else ''
        match = re.fullmatch(r'TPG\s*36(\d)', model, re.I)
        if not match:
            return None
        channels = {'1': 1, '2': 2, '6': 6}.get(match.group(1), 2)
        info = {'model': model, 'channels': channels, 'serial_number': fields[2] if len(fields) > 2 else '',
                'firmware': fields[3] if len(fields) > 3 else ''}
        try:
            info['gauges'] = [g.strip() for g in ask(link, 'TID').split(',')][:channels]
        except (DeviceError, DeviceRefused):
            pass
        info['unit'] = cls._unit_of(link)
        return info


class TPG256(_PfeifferGauge):
    key = 'pfeiffer_tpg256'
    label = 'Pfeiffer MaxiGauge TPG 256'
    description = 'Gauge controller for up to six gauges.'
    source = 'MaxiGauge mnemonics as generally documented (no manual in the project): check on the unit.'
    units = UNITS_256
    channels_default = 6

    @classmethod
    def probe(cls, link, address=None) -> Optional[Dict[str, Any]]:
        # A TPG 36x answers AYT; the MaxiGauge does not know it.
        try:
            ask(link, 'AYT')
            return None
        except DeviceRefused:
            pass
        except DeviceError:
            return None
        try:
            gauges = [g.strip() for g in ask(link, 'TID').split(',')]
        except (DeviceError, DeviceRefused):
            return None
        if len(gauges) != 6:
            return None
        return {'model': 'TPG 256', 'channels': 6, 'gauges': gauges, 'unit': cls._unit_of(link)}
