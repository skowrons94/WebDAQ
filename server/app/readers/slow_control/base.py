"""
What every slow-control driver is: a device on a serial port that says what
it reads and what it can be told to do, and talks its own protocol.

A driver never retries a command and never sends anything on its own: the
manager (service.py) asks it to read on a cadence and to act
only when a person asked.
"""

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple


class DeviceError(Exception):
    """The device did not answer, or answered something that is not its protocol."""


class DeviceBusy(DeviceError):
    """The device is held by another computer (a cDAQ reserved elsewhere):
    nothing is tried again until a person asks (Connect)."""


class DeviceRefused(Exception):
    """The device answered and refused (an error code, a NAK): the message says why."""


@dataclass(frozen=True)
class ReadingSpec:
    id: str
    label: str
    unit: str = ''
    # pressure | speed | temperature | power | current | voltage | state | hours
    kind: str = 'state'

    def describe(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ParamSpec:
    id: str
    label: str
    unit: str = ''
    min: Optional[float] = None
    max: Optional[float] = None

    def describe(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ActionSpec:
    id: str
    label: str
    # Ask before sending; `danger`: the page asks for the device's name typed.
    confirm: bool = True
    danger: bool = False
    params: Tuple[ParamSpec, ...] = ()
    description: str = ''
    # The reading it changes: the page shows the button on that reading's row.
    reading: str = ''

    def describe(self) -> Dict[str, Any]:
        return {'id': self.id, 'label': self.label, 'confirm': self.confirm, 'danger': self.danger,
                'description': self.description, 'params': [p.describe() for p in self.params],
                'reading': self.reading}


# A reading's value as the manager keeps it.
#   status: ok | off | underrange | overrange | error | no_sensor
def value(v: Any, status: str = 'ok', text: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {'value': v, 'status': status}
    if text:
        out['text'] = text
    return out


@dataclass
class SerialSettings:
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = 'N'        # N, E, O
    stopbits: float = 1
    timeout: float = 1.0

    def merged(self, overrides: Optional[Dict[str, Any]]) -> 'SerialSettings':
        out = SerialSettings(**asdict(self))
        for key, v in (overrides or {}).items():
            if key == 'baudrate' and int(v) in (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200):
                out.baudrate = int(v)
            elif key == 'bytesize' and int(v) in (7, 8):
                out.bytesize = int(v)
            elif key == 'parity' and str(v).upper() in ('N', 'E', 'O'):
                out.parity = str(v).upper()
            elif key == 'stopbits' and float(v) in (1, 2):
                out.stopbits = float(v)
            elif key == 'timeout' and 0.05 <= float(v) <= 10:
                out.timeout = float(v)
        return out

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


class Driver:
    """One device. Subclasses set the class attributes and the four methods."""

    key = ''
    label = ''
    kind = 'gauge'                   # gauge | pump
    description = ''
    serial = SerialSettings()
    # RS-485 or pump-number address: (default, min, max), or None.
    address: Optional[Tuple[int, int, int]] = None
    # Where each part of the protocol comes from: shown in the drivers list.
    source = ''
    # 'serial': a serial port; 'daqmx': an NI-DAQmx chassis (daqmx.py).
    link_kind = 'serial'
    # Whether the device needs a setup (its channels, names, interlocks): the
    # device's "config", given in a setup file (setups.py), checked by check_config.
    configured = False

    def __init__(self, link, address: Optional[int] = None, info: Optional[Dict[str, Any]] = None,
                 config: Optional[Dict[str, Any]] = None):
        self.link = link
        self.addr = address if address is not None else (self.address[0] if self.address else None)
        # What the probe found (model, channels), kept with the device.
        self.info = dict(info or {})
        self.config = config or {}

    # ── Overridden ──
    @classmethod
    def probe(cls, link, address: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """A harmless read-only question: what is this, or None if it is not us."""
        raise NotImplementedError

    def readings(self) -> List[ReadingSpec]:
        raise NotImplementedError

    def actions(self) -> List[ActionSpec]:
        return []

    def read(self) -> Dict[str, Dict[str, Any]]:
        raise NotImplementedError

    def act(self, action: str, params: Dict[str, Any]) -> str:
        """Do it once; answer what was done. Raises DeviceRefused / DeviceError."""
        raise DeviceRefused(f'{self.label} has no action "{action}".')

    @classmethod
    def check_config(cls, config: Any, stored: bool = False, notes: Optional[List[str]] = None,
                     kept: Optional[set] = None) -> Dict[str, Any]:
        """The setup, checked and cleaned; ValueError says what is wrong. A
        device of any kind may carry interlocks ({"requires": [...]})."""
        if not config:
            return {}
        if not isinstance(config, dict) or set(config) - {'requires'}:
            raise ValueError(f'{cls.label} takes no setup but interlocks ("requires").')
        from . import interlocks
        sample = cls(None, None, {})
        readings = sample.readings()
        words = sample.state_words() if hasattr(sample, 'state_words') else None
        requires = interlocks.check_requires(
            config.get('requires'), {a.id for a in sample.actions()},
            {r.id for r in readings if r.kind == 'state'}, {r.id for r in readings if r.kind != 'state'},
            words=None if stored else words, kept=kept, stored=stored,
            names={**{r.id: r.label for r in readings}, **{a.id: a.label for a in sample.actions()}})
        return {'requires': requires} if requires else {}

    def requirements(self, action: str) -> List[Dict[str, Any]]:
        """What must hold before the action is sent (interlocks.py):
        [{'device': label or '', 'reading': id, 'is'|'is_not'|'below'|'above': value,
          'message': why}]. The manager checks them on the last readings."""
        return [dict(c, message=r.get('message', '')) for r in (self.config.get('requires') or [])
                if r['action'] == action for c in r['when']]

    # ── Shared ──
    def action(self, action_id: str) -> Optional[ActionSpec]:
        for a in self.actions():
            if a.id == action_id:
                return a
        return None

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {'key': cls.key, 'label': cls.label, 'kind': cls.kind, 'description': cls.description,
                'link': cls.link_kind, 'configured': cls.configured,
                'serial_defaults': cls.serial.as_dict(),
                'address': ({'default': cls.address[0], 'min': cls.address[1], 'max': cls.address[2]}
                            if cls.address else None),
                'source': cls.source}


def check_params(spec: ActionSpec, given: Dict[str, Any]) -> Dict[str, float]:
    """The action's parameters as numbers within their limits, or DeviceRefused."""
    out: Dict[str, float] = {}
    for p in spec.params:
        raw = (given or {}).get(p.id)
        try:
            number = float(raw)
        except (TypeError, ValueError):
            raise DeviceRefused(f'{p.label} is a number.')
        if number != number or (p.min is not None and number < p.min) or (p.max is not None and number > p.max):
            unit = f' {p.unit}' if p.unit else ''
            if p.min is not None and p.max is not None:
                limits = f'from {p.min:g} to {p.max:g}{unit}'
            elif p.min is not None:
                limits = f'at least {p.min:g}{unit}'
            elif p.max is not None:
                limits = f'at most {p.max:g}{unit}'
            else:
                limits = 'a number'
            raise DeviceRefused(f'{p.label} is {limits}.')
        out[p.id] = number
    return out
