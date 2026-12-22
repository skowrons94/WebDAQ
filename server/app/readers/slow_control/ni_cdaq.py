"""
An NI CompactDAQ chassis (cDAQ-9185 and the like) with relays, digital
inputs, 4-20 mA inputs and RTDs, all named in the device's setup:

    {"outputs":  [{"id": "venting_valve", "label": "Venting valve", "line": "Mod2/port0/line1",
                   "on": "Open", "off": "Close", "invert": false,
                   "feedback": {"on": "venting_open", "off": "venting_closed"}, "travel_s": 10,
                   "cycle_s": 0, "danger": []}],
     "inputs":   [{"id": "venting_open", "label": "Venting open", "line": "Mod1/port0/line2",
                   "invert": false, "show": false}],
     "currents": [{"id": "flow", "label": "Water flow", "channel": "Mod3/ai0", "unit": "l/min",
                   "kind": "flow", "scale": [0.004, 0.0, 0.020, 10.0]}],
     "rtds":     [{"id": "t1", "label": "Cold head", "channel": "Mod4/ai0", "rtd_type": "PT_3851",
                   "wires": 4, "r0": 100, "min_c": -220, "max_c": 150}],
     "requires": [{"action": "venting_valve_on", "when": [{"reading": "bypass_valve", "is": "Closed"}],
                   "message": "Close the bypass valve first."}],
     "supply":   ["Mod1/port0/line18", "Mod1/port0/line19"]}

Nothing here is particular to one laboratory: the setup is (setups.py).
An output with end switches shows where the valve is ("Open", "Closed",
"Moving"); one without shows the relay's state, read back from the chassis
(or, where it cannot be read back, what this server last wrote to it).
"by_relay": true takes that state for the valve's (its switches not wired):
"Moving" for travel_s after a command, and rules may test it. A
power cycle (cycle_s > 0) switches the output off, waits, and on again.
"supply" lines are held high while the chassis is held: end switches wired
between such a line and an input read only then.
"""

import re
import time
from typing import Any, Dict, List, Optional, Tuple

import logging

from . import daqmx, interlocks, protection
from .base import ActionSpec, DeviceBusy, DeviceError, DeviceRefused, Driver, ReadingSpec, value

logger = logging.getLogger(__name__)

_ID = re.compile(r'^[a-z][a-z0-9_]{0,39}$')
MAX_CHANNELS = 64
MAX_CYCLE_S = 10.0
SUPPLY_SETTLE_S = 0.1
KINDS = ('pressure', 'temperature', 'current', 'voltage', 'flow', 'power', 'speed', 'state')



def _text(raw: Any, what: str, limit: int = 60, default: Optional[str] = None) -> str:
    text = ' '.join(str(raw if raw is not None else (default or '')).split())[:limit]
    if not text:
        raise ValueError(f'{what} needs a name.')
    return text


def _number(raw: Any, what: str, low: float, high: float, default: Optional[float] = None) -> float:
    if raw is None and default is not None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f'{what} is a number.')
    try:
        n = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f'{what} is a number.')
    if n != n or not low <= n <= high:
        raise ValueError(f'{what} is from {low:g} to {high:g}.')
    return n


def _flag(raw: Any, what: str, default: bool) -> bool:
    """true or false, nothing else: "false" as text would be taken as true."""
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise ValueError(f'{what} is true or false.')
    return raw


def _ids(entries: Any, what: str) -> List[Dict[str, Any]]:
    if entries is None:
        return []
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError(f'{what} is a list of objects.')
    if len(entries) > MAX_CHANNELS:
        raise ValueError(f'At most {MAX_CHANNELS} {what}.')
    for e in entries:
        if not _ID.match(str(e.get('id') or '')):
            raise ValueError(f'{what}: "{str(e.get("id"))[:40]}" is not an id (a-z, 0-9, _).')
    return entries


class NiCDaq(Driver):
    key = 'ni_cdaq'
    label = 'NI CompactDAQ chassis'
    kind = 'io'
    description = 'Relays, digital inputs, 4-20 mA inputs and RTDs of a cDAQ, named in a setup file.'
    source = 'NI-DAQmx (nidaqmx Python package and the NI-DAQmx driver).'
    link_kind = 'daqmx'
    configured = True

    # ── The setup ───────────────────────────────────────────────────────────
    @classmethod
    def check_config(cls, config: Any, stored: bool = False, notes: Optional[List[str]] = None,
                     kept: Optional[set] = None) -> Dict[str, Any]:
        """`stored`: a setup kept by an older version, read leniently where that
        is safe (its trips on one output merged, words not checked, a rule on a
        release dropped and said); one given now is refused instead."""
        if not isinstance(config, dict):
            raise ValueError('The setup is an object: outputs, inputs, currents, rtds, requires.')
        unknown = set(config) - {'outputs', 'inputs', 'currents', 'rtds', 'requires', 'read_only', 'supply',
                                 'protect', 'watchdog_s', 'watchdog_network'}
        if unknown:
            raise ValueError(f'The setup has no "{sorted(unknown)[0]}".')
        out: Dict[str, Any] = {'outputs': [], 'inputs': [], 'currents': [], 'rtds': [], 'requires': [],
                               'read_only': _flag(config.get('read_only'), 'read_only', False), 'supply': []}
        seen: set = set()
        lines: Dict[str, str] = {}

        def take(e, kind, what):
            if e['id'] in seen:
                raise ValueError(f'"{e["id"]}" is used twice.')
            seen.add(e['id'])
            key = 'line' if kind == 'line' else 'channel'
            ch = daqmx.canonical(e.get(key))
            if not daqmx.channel_ok(ch, kind):
                raise ValueError(f'{what} "{e["id"]}": {key} is like '
                                 f'{"Mod2/port0/line3" if kind == "line" else "Mod3/ai0"}.')
            if ch in lines:
                raise ValueError(f'{ch} is used by "{lines[ch]}" and "{e["id"]}".')
            lines[ch] = e['id']
            return ch

        supply = config.get('supply') or []
        if not isinstance(supply, list) or len(supply) > MAX_CHANNELS:
            raise ValueError('supply is a list of lines.')
        for raw in supply:
            seen.discard('supply')
            out['supply'].append(take({'id': 'supply', 'line': raw}, 'line', 'Supply'))
        seen.discard('supply')
        for e in _ids(config.get('inputs'), 'inputs'):
            out['inputs'].append({'id': e['id'], 'label': _text(e.get('label'), e['id'], default=e['id']),
                                  'line': take(e, 'line', 'Input'), 'invert': _flag(e.get('invert'), f'invert of "{e["id"]}"', False),
                                  'on': _text(e.get('on'), 'on', 20, 'On'), 'off': _text(e.get('off'), 'off', 20, 'Off'),
                                  'show': _flag(e.get('show'), f'show of "{e["id"]}"', True)})
        inputs = {i['id'] for i in out['inputs']}
        switch_of: Dict[str, str] = {}      # an end-switch input -> the valve it belongs to
        for e in _ids(config.get('outputs'), 'outputs'):
            fb = e.get('feedback')
            if fb is not None:
                if not isinstance(fb, dict) or set(fb) - {'on', 'off'} or not fb or \
                        not all(isinstance(v, str) for v in fb.values()):
                    raise ValueError(f'Output "{e["id"]}": feedback is {{"on": input id, "off": input id}}.')
                for side in fb.values():
                    if side not in inputs:
                        raise ValueError(f'Output "{e["id"]}": no input "{str(side)[:40]}".')
                if len(fb) == 2 and fb['on'] == fb['off']:
                    said = f'Output "{e["id"]}": its two end switches are one input'
                    if not stored:
                        raise ValueError(said + '.')
                    if notes is not None:       # loads: always in error, so its trips act, interlocks refuse
                        notes.append(said + ': it is always in error until changed')
                for side in set(fb.values()):
                    other = switch_of.setdefault(side, e['id'])
                    if other != e['id']:
                        # One switch cannot report two valves (one would read the other's side).
                        said = f'Outputs "{other}" and "{e["id"]}" share the end switch "{side}"'
                        if not stored:
                            raise ValueError(said + '.')
                        if notes is not None:
                            notes.append(said + ': each reads the other until changed')
            by_relay = _flag(e.get('by_relay'), f'by_relay of "{e["id"]}"', False)
            if by_relay and fb:
                raise ValueError(f'Output "{e["id"]}": told by its relay or by its end switches, not both.')
            danger = e.get('danger', [])
            if not isinstance(danger, list) or not all(isinstance(d, str) for d in danger) or \
                    set(danger) - {'on', 'off', 'cycle'}:
                raise ValueError(f'Output "{e["id"]}": danger is a list of "on", "off", "cycle".')
            out['outputs'].append({
                'id': e['id'], 'label': _text(e.get('label'), e['id'], default=e['id']),
                'line': take(e, 'line', 'Output'), 'invert': _flag(e.get('invert'), f'invert of "{e["id"]}"', False),
                'on': _text(e.get('on'), 'on', 20, 'On'), 'off': _text(e.get('off'), 'off', 20, 'Off'),
                'feedback': dict(fb) if fb else None, 'by_relay': by_relay,
                'travel_s': _number(e.get('travel_s'), f'travel_s of "{e["id"]}"', 0, 600, 10.0),
                'cycle_s': _number(e.get('cycle_s'), f'cycle_s of "{e["id"]}"', 0, MAX_CYCLE_S, 0.0),
                'danger': sorted(set(danger))})
        names = [o['label'].casefold() for o in out['outputs']]
        twice = next((o['label'] for o in out['outputs'] if names.count(o['label'].casefold()) > 1), None)
        if twice:
            raise ValueError(f'Two outputs are called "{twice}": the name typed to confirm must say which.')
        for e in _ids(config.get('currents'), 'currents'):
            scale = e.get('scale')
            if scale is not None:
                if not (isinstance(scale, list) and len(scale) == 4):
                    raise ValueError(f'Current "{e["id"]}": scale is [mA-low in A, value, mA-high in A, value].')
                limit = 300 if e.get('log') else 1e12          # a decade: 10**300 at most
                scale = [_number(x, f'scale of "{e["id"]}"', -1e12, 1e12) for x in scale[0::2]]
                scale = [scale[0], _number(e['scale'][1], f'scale of "{e["id"]}"', -limit, limit),
                         scale[1], _number(e['scale'][3], f'scale of "{e["id"]}"', -limit, limit)]
                if scale[0] == scale[2]:
                    raise ValueError(f'Current "{e["id"]}": the two currents of the scale differ.')
            kind = str(e.get('kind') or 'current')
            if kind not in KINDS:
                raise ValueError(f'Current "{e["id"]}": kind is one of {", ".join(KINDS)}.')
            out['currents'].append({'id': e['id'], 'label': _text(e.get('label'), e['id'], default=e['id']),
                                    'channel': take(e, 'ai', 'Current'),
                                    'unit': str(e.get('unit') or ('mA' if scale is None else ''))[:12],
                                    'kind': kind, 'scale': scale, 'log': _flag(e.get('log'), f'log of "{e["id"]}"', False),
                                    'min_a': _number(e.get('min_a'), 'min_a', -0.025, 0.025, 0.0),
                                    'max_a': _number(e.get('max_a'), 'max_a', -0.025, 0.025, 0.02),
                                    'sim': _number(e.get('sim'), 'sim', -0.025, 0.025, 0.012)})
        for e in _ids(config.get('rtds'), 'rtds'):
            rtd_type = str(e.get('rtd_type') or 'PT_3851')
            if rtd_type not in ('PT_3750', 'PT_3851', 'PT_3911', 'PT_3916', 'PT_3920', 'PT_3928'):
                raise ValueError(f'RTD "{e["id"]}": rtd_type is PT_3851, PT_3750, PT_3916, ….')
            wires = int(_number(e.get('wires'), 'wires', 2, 4, 4))
            out['rtds'].append({'id': e['id'], 'label': _text(e.get('label'), e['id'], default=e['id']),
                                'channel': take(e, 'ai', 'RTD'), 'rtd_type': rtd_type, 'wires': wires,
                                'r0': _number(e.get('r0'), 'r0', 10, 10000, 100.0),
                                'excitation_a': _number(e.get('excitation_a'), 'excitation_a', 0.0001, 0.01, 0.001),
                                'min_c': _number(e.get('min_c'), 'min_c', -273, 1000, -200.0),
                                'max_c': _number(e.get('max_c'), 'max_c', -273, 1000, 150.0),
                                'sim': _number(e.get('sim'), 'sim', -273, 1000, 21.0)})
        for c in out['currents']:
            if c['min_a'] >= c['max_a']:
                raise ValueError(f'Current "{c["id"]}": min_a is below max_a.')
        for r in out['rtds']:
            if r['min_c'] >= r['max_c']:
                raise ValueError(f'RTD "{r["id"]}": min_c is below max_c.')
        # What an interlock may look at: a reading the device measures (an
        # output without end switches is only what was written to it).
        states, numbers = rule_sets(dict(out, watchdog_s=config.get('watchdog_s')))
        actions = {a for o in out['outputs'] for a in (f"{o['id']}_on", f"{o['id']}_off", f"{o['id']}_cycle")}
        # Two words reading the same: its state could not be told (a trip would never send).
        for e, on, off in [(o, _state_word(o['on']), _state_word(o['off'])) for o in out['outputs']] + \
                [(i, i['on'], i['off']) for i in out['inputs']]:
            if interlocks._matches(on, off):     # as the rules compare ("1" and "1.0" too)
                said = f'{e["label"]}: "{e["on"]}" and "{e["off"]}" read the same; give them different words'
                if not stored:
                    raise ValueError(said + '.')
                if notes is not None:
                    notes.append(said)
        words = words_of(out)
        requires, protect = config.get('requires'), config.get('protect')
        names = {e['id']: e['label'] for kind in ('outputs', 'inputs', 'currents', 'rtds') for e in out[kind]}
        for o in out['outputs']:
            names.update({f"{o['id']}_on": f"{o['label']}: {o['on']}", f"{o['id']}_off": f"{o['label']}: {o['off']}",
                          f"{o['id']}_cycle": f"{o['label']}: Power cycle"})
        if stored:
            # An older setup's word its reading cannot show: kept as written,
            # judged "cannot be told" (state_words below). Said.
            found = _unshown_words(requires, protect, words, names, numbers, one_switches(out))
            if kept is not None and hasattr(kept, 'update'):
                kept.update(found)      # these, as they are, are not refused when other rules are saved
        out['requires'] = interlocks.check_requires(requires, actions, states, numbers,
                                                     'an output id with _on, _off or _cycle',
                                                     words=None if stored else words, kept=kept, names=names,
                                                     stored=stored)
        # Releasing a relay (closing a valve that closes without power) is
        # always allowed: an interlock on it could stop an emergency close.
        # A setup that has one (an older one: LabVIEW's venting rule) keeps
        # loading; the rule is dropped and said in the log.
        releases = protection.safe_actions(out['outputs'])
        for r in [r for r in out['requires'] if r['action'] in releases]:
            o = releases[r['action']]
            said = f'"{o["label"]}: {o["on"] if o["invert"] else o["off"]}" releases its relay and is always allowed'
            if not stored:
                raise ValueError(f'{said}: it takes no interlock.')
            logger.warning(f'slow control: the interlock on {r["action"]} is dropped: {said}')
            if notes is not None:
                notes.append(f'the interlock of {names.get(r["action"], r["action"])} is dropped: {said}')
        out['requires'] = [r for r in out['requires'] if r['action'] not in releases]
        # A supply line feeds end switches: on a module of inputs, never on
        # one with relays (a typo there would switch a relay on).
        slots = lambda lines: {daqmx.slot_of(x) for x in lines}
        relay_slots = slots(o['line'] for o in out['outputs'])
        input_slots = slots(i['line'] for i in out['inputs'])
        for line in out['supply']:
            if daqmx.slot_of(line) in relay_slots:
                raise ValueError(f'Supply {line}: its module has relays (outputs); a supply line goes on the '
                                 f'module of the end switches.')
            if daqmx.slot_of(line) not in input_slots:
                raise ValueError(f'Supply {line}: no input on its module to feed.')
        if stored and isinstance(protect, list):
            merged = protection.merged(protect)
            if len(merged) != len(protect) and notes is not None:
                for r in merged:
                    group = [x for x in protect if isinstance(x, dict) and x.get('action') == r.get('action')]
                    if len(group) < 2:
                        continue
                    raw_waits = [x.get('lost_s', protection.DEFAULT_LOST_S) for x in group]
                    # Compared as numbers (10 and 10.0 are one wait).
                    waits = sorted({f'{w:g}' if isinstance(w, (int, float)) and not isinstance(w, bool) else str(w)
                                    for w in raw_waits})
                    said = (f'the trips of {names.get(r.get("action"), r.get("action"))} were made one '
                            f'(all their conditions kept)')
                    if len(waits) > 1:
                        lost = r.get('lost_s')
                        said += (f'; a lost reading now releases after {lost:g} s (they had {", ".join(map(str, waits))})'
                                 if lost else '; a lost reading is now only announced')
                    notes.append(said)
            protect = merged
        out['protect'] = protection.check_protect(protect, out['outputs'], states, numbers,
                                                  None if stored else words, kept, names=names, stored=stored)
        watchdog = config.get('watchdog_s', 0) or 0
        if isinstance(watchdog, bool) or not isinstance(watchdog, (int, float)) or not (watchdog == 0 or 2 <= watchdog <= 60):
            raise ValueError('The watchdog is 0 (off) or from 2 to 60 seconds.')
        out['watchdog_s'] = float(watchdog)
        # Off unless asked: a network that drops does not mean the vacuum is in danger.
        out['watchdog_network'] = _flag(config.get('watchdog_network'), 'watchdog_network', False)
        return out

    # ── What it reads and does ──────────────────────────────────────────────
    def _cfg(self, part: str) -> List[Dict[str, Any]]:
        return list(self.config.get(part) or [])

    @classmethod
    def probe(cls, link, address: Optional[int] = None) -> Optional[Dict[str, Any]]:
        if getattr(link, 'kind', '') != 'daqmx':
            return None
        return link.describe() or None

    def state_words(self) -> Dict[str, set]:
        """The words each of its own state readings can show (as check_config)."""
        return words_of(self.config)

    def rule_kinds(self) -> Tuple[set, set]:
        """Its readings a rule may test: (words, numbers), as check_config."""
        return rule_sets(self.config)

    def readings(self) -> List[ReadingSpec]:
        out = [ReadingSpec(o['id'], o['label'], '', 'state') for o in self._cfg('outputs')]
        out += [ReadingSpec(i['id'], i['label'], '', 'state') for i in self._cfg('inputs') if i['show']]
        # A current is a number whatever it stands for (one of kind "state" too).
        out += [ReadingSpec(c['id'], c['label'], c['unit'], 'current' if c['kind'] == 'state' else c['kind'])
                for c in self._cfg('currents')]
        out += [ReadingSpec(r['id'], r['label'], '°C', 'temperature') for r in self._cfg('rtds')]
        if self.config.get('watchdog_s'):
            out.append(ReadingSpec('watchdog', 'Watchdog', '', 'state'))
        return out

    def actions(self) -> List[ActionSpec]:
        # Read only: connected to compare with what is there, nothing offered.
        if self.config.get('read_only'):
            return []
        out = []
        if self.config.get('watchdog_s'):
            out.append(ActionSpec('watchdog_clear', 'Clear watchdog', confirm=True, reading='watchdog',
                                  description='The relays stay as the watchdog left them (off) until switched.'))
        for o in self._cfg('outputs'):
            out.append(ActionSpec(f"{o['id']}_on", o['on'], danger='on' in o['danger'], reading=o['id'],
                                  description=f"{o['label']}: {o['on'].lower()}."))
            out.append(ActionSpec(f"{o['id']}_off", o['off'], danger='off' in o['danger'], reading=o['id'],
                                  description=f"{o['label']}: {o['off'].lower()}."))
            if o['cycle_s']:
                # It ends switched on: as dangerous as "on" is, and as "off".
                out.append(ActionSpec(f"{o['id']}_cycle", 'Power cycle',
                                      danger=bool({'cycle', 'off', 'on'} & set(o['danger'])),
                                      reading=o['id'],
                                      description=f"{o['label']}: {o['off'].lower()}, {o['cycle_s']:g} s, "
                                                  f"{o['on'].lower()}."))
        return out

    def requirements(self, action: str) -> List[Dict[str, Any]]:
        # A power cycle switches off, then on: it obeys the "off" and the "on" rules too.
        base = action[:-len('_cycle')] if action.endswith('_cycle') else None
        names = {action} | ({base + '_off', base + '_on'} if base else set())
        return [dict(c, message=r['message']) for r in self._cfg('requires') if r['action'] in names
                for c in r['when']]

    def _follow(self) -> None:
        """A simulated chassis moves the end switches as the valves would."""
        if not hasattr(self.link, 'follow'):
            return
        inputs = {i['id']: i for i in self._cfg('inputs')}

        def line(o, side):
            i = inputs.get(o['feedback'].get(side, ''))
            return i['line'] if i else ''
        mapping = {}
        for o in self._cfg('outputs'):
            if o['feedback']:
                # The line high means "on" unless the output is inverted.
                on, off = line(o, 'on'), line(o, 'off')
                mapping[o['line']] = (off, on, o['travel_s']) if o['invert'] else (on, off, o['travel_s'])
        self.link.follow(mapping)

    def read(self) -> Dict[str, Dict[str, Any]]:
        self._follow()
        # The end switches' supply, held from the first read (read only too):
        # switches just fed get a moment before they are read.
        # Called with no lines too: lines a changed setup no longer lists go low.
        if self.link.supply(self._cfg('supply')):
            time.sleep(SUPPLY_SETTLE_S)
        # The watchdog over every relay: armed, or disarmed when the setup has none.
        # One that cannot be armed is said, and reading goes on (it is an extra).
        armed_error = None
        try:
            self.link.watchdog(self.config.get('watchdog_s') or 0, [o['line'] for o in self._cfg('outputs')],
                               bool(self.config.get('watchdog_network')))
        except DeviceError as e:
            armed_error = str(e)
        inputs = self._cfg('inputs')
        states = self.link.read_lines([i['line'] for i in inputs])
        seen = {i['id']: bool(s) != i['invert'] for i, s in zip(inputs, states)}
        out: Dict[str, Dict[str, Any]] = {}
        for i in inputs:
            if i['show']:
                out[i['id']] = value(i['on'] if seen[i['id']] else i['off'])
        outputs = self._cfg('outputs')
        for o, level in zip(outputs, self.link.read_outputs([o['line'] for o in outputs])):
            out[o['id']] = self._output_state(o, seen, level)
        # The analog modules each on their own: one that fails (a module out,
        # a broken channel) spoils only its readings, not the valves' (trips act on those).
        currents = self._cfg('currents')
        for c, amps in zip(currents, _or_errors(self.link.read_currents, currents, out)):
            if amps is not None:
                out[c['id']] = _current_value(c, amps)
        if self.config.get('watchdog_s'):
            out['watchdog'] = value(None, 'error', f'Not armed: {armed_error}'[:200]) if armed_error else \
                value('Expired', 'error', 'Expired: relays switched off') if self.link.watchdog_expired() else value('OK')
        rtds = self._cfg('rtds')
        for r, celsius in zip(rtds, _or_errors(self.link.read_rtds, rtds, out)):
            if celsius is None:
                continue
            out[r['id']] = value(round(celsius, 3)) if r['min_c'] - 5 <= celsius <= r['max_c'] + 5 else \
                value(None, 'error', 'No sensor')
        return out

    def _output_state(self, o: Dict[str, Any], seen: Dict[str, bool], level: Optional[bool] = None) -> Dict[str, Any]:
        # The relay as the chassis has it (`level`, read back), else what this
        # server wrote, until the chassis is reserved anew.
        written = daqmx.recalled(self.link.name, o['line'])
        asked = (level != o['invert']) if level is not None else None if written is None else written[0]
        if not o['feedback']:
            if asked is None:
                return value(None, 'unknown', 'Unknown')
            word = _state_word(o['on'] if asked else o['off'])
            # Not read back: what this server wrote, not a measurement (the text says so).
            if level is None:
                return value(word, 'set', f'{word} (set here)')
            if o.get('by_relay') and written is not None and written[0] == asked and \
                    time.monotonic() - written[1] < o['travel_s']:
                return dict(value(None, 'moving', 'Moving'), asked=word)
            return value(word)
        on = seen.get(o['feedback'].get('on', ''), None)
        off = seen.get(o['feedback'].get('off', ''), None)
        if on and off:
            return value(None, 'error', 'Both switches on')
        # A side without a switch is never guessed from the other one.
        where = 'Open' if on else 'Closed' if off else None
        travelling = written is not None and time.monotonic() - written[1] < o['travel_s']
        expected = None if asked is None else ('Open' if asked else 'Closed')
        if travelling and where != expected:
            # Asked to move and not there yet: whatever the switches still say.
            return dict(value(None, 'moving', 'Moving'), asked=expected)
        if where is None:
            if 'on' in o['feedback'] and 'off' in o['feedback']:
                return value(None, 'error', 'Neither switch on')
            side = 'Open' if 'on' in o['feedback'] else 'Closed'
            if expected == side:
                # Driven to its switch's side and not there after its travel time:
                # the switch or the valve is at fault (never "known not there").
                return dict(value(None, 'error', f'Not {side.lower()} (asked {side.lower()})'), asked=side)
            # Its only switch off: shown, never tested by a rule (rules need both
            # switches). `relay`: the side its relay drives it to, for a trip on
            # this output to see it released.
            if expected is None:
                return value(None, 'unknown', f'Not {side.lower()} (relay not known)')
            return dict(value(None, 'unknown', f'Not {side.lower()}'), relay=expected)
        if expected and expected != where:
            # Driven the other way and not gone: between its sides for a rule.
            return dict(value(where, 'error', f'{where} (asked {expected.lower()})'), asked=expected)
        return value(where)

    def act(self, action: str, params: Dict[str, Any]) -> str:
        if self.config.get('read_only'):
            raise DeviceRefused('read only: its setup sends no commands.')
        if action == 'watchdog_clear' and self.config.get('watchdog_s'):
            self.link.clear_watchdog()
            return 'Watchdog cleared: the relays stay off until switched.'
        for o in self._cfg('outputs'):
            for suffix, state in (('_on', True), ('_off', False), ('_cycle', None)):
                if action != o['id'] + suffix or (state is None and not o['cycle_s']):
                    continue
                if state is None:
                    self._write(o, False)
                    # Waiting, alive: the watchdog is fed meanwhile.
                    until = time.monotonic() + o['cycle_s']
                    while time.monotonic() < until:
                        self.link.touch()
                        time.sleep(min(0.5, max(0.0, until - time.monotonic())))
                    why = self.before_on() if getattr(self, 'before_on', None) else None
                    if why:
                        raise DeviceRefused(f"{o['label']} was switched {o['off'].lower()} and is left so: {why}")
                    try:
                        self._write(o, True)
                    except DeviceError as e:
                        raise DeviceError(f"{o['label']} was switched {o['off'].lower()} and could not be "
                                          f"switched {o['on'].lower()} again: {e}")
                    return f"{o['label']}: {o['off'].lower()}, {o['cycle_s']:g} s, {o['on'].lower()}."
                self._write(o, state)
                return f"{o['label']}: {(o['on'] if state else o['off']).lower()}."
        raise DeviceRefused(f'no action "{action}".')

    def _write(self, o: Dict[str, Any], state: bool) -> None:
        # A command the relay already has (read back) moves nothing: no travel
        # is started (a redundant Close shows no "Moving").
        try:
            before = self.link.read_outputs([o['line']])[0]
        except Exception:
            before = None
        self.link.write_line(o['line'], state != o['invert'])
        daqmx.remember(self.link.name, o['line'], state,
                       moved=None if before is None else (before != o['invert']) != state)


def _unshown_words(requires: Any, protect: Any, words: Dict[str, set], names: Dict[str, str],
                   numbers: set = frozenset(), one_switch: frozenset = frozenset()) -> Dict[str, str]:
    """See check_config (stored): an older setup's word its own reading cannot
    show. The rules stay as written; such a condition cannot be told when
    judged (an interlock refuses, a trip fires after its lost wait). Said."""
    found: Dict[str, str] = {}          # condition -> what is said about it
    for kind, rules in (('interlock', requires), ('trip', protect)):
        for r in rules if isinstance(rules, list) else []:
            for c in (r.get('when') if isinstance(r, dict) and isinstance(r.get('when'), list) else []):
                why = never_told(c, words, numbers, names, one_switch)
                if why is not None:
                    found[interlocks.condition_key(r.get('action'), c)] = (
                        f'the {kind} of {names.get(r.get("action"), r.get("action"))}: {why}: ' + (
                            ('judged on that switch until the rule is changed; while it is off it is not known '
                             + ('(refused)' if kind == 'interlock' else '(a trip acts after its lost wait, with 0 never)'))
                            if why.endswith('only one end switch') else
                            f'it cannot be told ({"refused" if kind == "interlock" else "fires after its lost wait"}) '
                            f'until the rule is changed'))
    return found


def never_told(c: Any, words: Dict[str, set], numbers: set, names: Optional[Dict[str, str]] = None,
               one_switch: frozenset = frozenset()) -> Optional[str]:
    """Why a condition on a device's own reading (an older stored rule) is not
    one a rule may test now, or None: a word its reading never shows, a word
    test on a number, or a valve with one end switch. The load and the prune of
    spared rules both ask this."""
    name = (names or {}).get(c.get('reading'), c.get('reading')) if isinstance(c, dict) else None
    if isinstance(c, dict) and not c.get('device') and c.get('reading') in one_switch:
        return f'{name} has only one end switch'
    w = unshown(c, words)
    if w is not None:
        return f'"{w}" is not a state of {name}'
    if isinstance(c, dict) and not c.get('device') and c.get('reading') in numbers \
            and ('is' in c or 'is_not' in c) and not interlocks._word_test_tells_value(c):
        return f'"{c.get("is", c.get("is_not"))}" is a word, {name} a number'
    return None


def unshown(c: Any, words: Dict[str, set]) -> Optional[str]:
    """The word of an own-reading condition that its reading cannot show, or None."""
    if not isinstance(c, dict) or c.get('device') or c.get('reading') not in words:
        return None
    op = 'is' if 'is' in c else 'is_not' if 'is_not' in c else None
    if op and isinstance(c[op], (str, int, float)) and not any(interlocks._matches(c[op], w) for w in words[c['reading']]):
        return str(c[op])
    return None


def _or_errors(read, channels: List[Dict[str, Any]], out: Dict[str, Dict[str, Any]]) -> List[Optional[float]]:
    """Read a group of analog channels; when the module fails, each of them is an
    error and the rest of the read goes on. A chassis taken by another computer
    still ends the read (DeviceBusy)."""
    if not channels:
        return []
    try:
        return list(read(channels))
    except DeviceBusy:
        raise
    except DeviceError as e:
        for c in channels:
            out[c['id']] = value(None, 'error', str(e)[:200])
        return [None] * len(channels)


def words_of(cfg: Dict[str, Any]) -> Dict[str, set]:
    """The words each state reading of a chassis can show: a valve's, from the
    end switches it has (only a closed switch: it shows Closed, or not)."""
    words = {}
    for o in cfg.get('outputs') or []:
        fb = o.get('feedback')
        words[o['id']] = ({w for side, w in (('on', 'Open'), ('off', 'Closed')) if side in fb} if fb
                          else {_state_word(o['on']), _state_word(o['off'])})
    words.update({i['id']: {i['on'], i['off']} for i in cfg.get('inputs') or []})
    words['watchdog'] = {'OK', 'Expired'}
    return words


def one_switches(cfg: Dict[str, Any]) -> frozenset:
    """The valves of a chassis with only one end switch (shown, never tested by a rule)."""
    return frozenset(o['id'] for o in cfg.get('outputs') or []
                     if isinstance(o.get('feedback'), dict) and len({'on', 'off'} & set(o['feedback'])) == 1)


def rule_sets(cfg: Dict[str, Any]) -> Tuple[set, set]:
    """What a rule may test on a chassis: (readings told by a word, by a number).
    An output without end switches is only what was written to it: neither,
    unless its setup says it is told by its relay read back (by_relay)."""
    # A valve is told only with both end switches (one switch cannot tell a
    # valve still moving from one arrived, nor a broken switch from the other side).
    states = {o['id'] for o in cfg.get('outputs') or []
              if o.get('by_relay') or
              isinstance(o.get('feedback'), dict) and 'on' in o['feedback'] and 'off' in o['feedback']}
    states |= {i['id'] for i in cfg.get('inputs') or [] if i.get('show', True)}
    if cfg.get('watchdog_s'):
        states.add('watchdog')
    numbers = {c['id'] for c in cfg.get('currents') or []} | {r['id'] for r in cfg.get('rtds') or []}
    return states, numbers


def _state_word(button: str) -> str:
    """A button's name as a state: "Close" -> "Closed"."""
    return 'Closed' if button.strip().lower() == 'close' else button


def _current_value(c: Dict[str, Any], amps: float) -> Dict[str, Any]:
    if amps != amps or amps < -0.0005 or amps > 0.0235:
        return value(None, 'error', 'Out of range')
    if c['scale'] is None:
        return value(round(amps * 1000, 4))
    a0, v0, a1, v1 = c['scale']
    if amps < 0.0035 and min(a0, a1) >= 0.004:
        return value(None, 'error', 'Wire broken')
    if (amps < 0.0038 or amps >= 0.021) and min(a0, a1) >= 0.004:
        # NAMUR NE43: 3.5-3.8 mA, or 21 mA and more, is the transmitter saying
        # it has a fault (never the end of its scale).
        return value(None, 'error', 'Signal fault')

    def scaled(a):
        v = v0 + (a - a0) * (v1 - v0) / (a1 - a0)
        return 10 ** v if c['log'] else v
    # Outside the scale: the end of the scale is kept, as a gauge does, and
    # called under or over by its value against the other end's.
    low, high = sorted((a0, a1))
    if amps < low - 0.0001 or amps > high + 0.0001:
        end, other = (low, high) if amps < low else (high, low)
        return value(scaled(end), 'underrange' if scaled(end) < scaled(other) else 'overrange')
    return value(scaled(amps))


def forget_written() -> None:
    daqmx.forget()


__all__ = ['NiCDaq', 'DeviceError']
