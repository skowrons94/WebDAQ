"""
Interlocks: what must hold before a command is sent, checked on the last
readings (the device's own, or another device's by its name).

A condition that cannot be checked (the other device is off, silent or
unknown, the reading has no value) refuses: an interlock never lets a
command through on a guess. Nothing is ever sent on its own here.
"""

from typing import Any, Dict, List, Optional, Tuple


OPS = ('is', 'is_not', 'below', 'above')
MAX_RULES = 200
MAX_CONDITIONS = 20
# A reading older than this is not used to allow or to judge anything.
MAX_AGE_S = 60.0


OP_WORDS = {'is': 'is', 'is_not': 'is not', 'below': 'below', 'above': 'above'}


def check_requires(requires: Any, actions: set, states: set, numbers: set,
                   what_action: str = 'a command of this device',
                   words: Optional[Dict[str, set]] = None, kept: Optional[set] = None,
                   kind: str = 'interlock', names: Optional[Dict[str, str]] = None,
                   stored: bool = False) -> List[Dict[str, Any]]:
    """A device's interlocks, checked and cleaned: each names one of its
    `actions`; a condition on its own readings names one it measures (a word
    for `states`, a number for `numbers`); one on another device is checked
    when the command is sent. ValueError says what is wrong."""
    requires = requires or []
    if not isinstance(requires, list):
        raise ValueError('requires is a list.')
    if len(requires) > MAX_RULES or any(isinstance(r, dict) and isinstance(r.get('when'), list)
                                        and len(r['when']) > MAX_CONDITIONS for r in requires):
        raise ValueError(f'At most {MAX_RULES} rules of {MAX_CONDITIONS} conditions each.')
    n = lambda key: (names or {}).get(key, key)        # a command or reading as the page shows it
    out = []
    for r in requires:
        if not isinstance(r, dict) or not isinstance(r.get('action'), str) or r.get('action') not in actions:
            raise ValueError(f'No command "{str((r or {}).get("action"))[:40]}" ({what_action}).')
        when = r.get('when')
        if not isinstance(when, list) or not when:
            raise ValueError(f'the {kind} of {n(r["action"])}: "when" is a list of conditions.')
        conditions = []
        for c in when:
            if isinstance(c, dict) and set(c) == {'run'}:
                if c['run'] != 'stopped':
                    raise ValueError(f'the {kind} of {n(r["action"])}: the run condition is {{"run": "stopped"}}.')
                conditions.append({'run': 'stopped'})
                continue
            ops = [op for op in OPS if isinstance(c, dict) and op in c]
            # Exactly one test and nothing else: a key that is not read would be a rule silently dropped.
            if not isinstance(c, dict) or len(ops) != 1 or not str(c.get('reading') or '') or \
                    set(c) - {'device', 'reading', ops[0]}:
                raise ValueError(f'the {kind} of {n(r["action"])}: a condition is {{"reading": id, '
                                 f'"is" | "is_not" | "below" | "above": value}}, with "device" for another device.')
            op = ops[0]
            # A word test on a word reading (a stored older rule, or one spared
            # since it was loaded: as it was).
            own = states | numbers if stored or condition_key(r['action'], c) in (kept or set()) else states
            if op in ('below', 'above'):
                v = c[op]
                if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not -1e30 <= v <= 1e30:
                    raise ValueError(f'the {kind} of {n(r["action"])}: "{OP_WORDS[op]}" takes a number.')
                own = numbers
            elif isinstance(c[op], (dict, list)) or c[op] is None or str(c[op]).strip() == '':
                raise ValueError(f'the {kind} of {n(r["action"])}: "{OP_WORDS[op]}" takes a word or a number.')
            # The name as it is stored decides: a blank one is this device's own reading.
            other = str(c.get('device') or '').strip()[:60]
            # (A stored condition spared at load, as it was, is not refused here.)
            if not other and c['reading'] not in own and condition_key(r['action'], c) not in (kept or set()):
                raise ValueError(
                    f'the {kind} of {n(r["action"])}: {n(str(c["reading"])[:40])} is a word, not a number.'
                    if op in ('below', 'above') and c['reading'] in states else
                    f'the {kind} of {n(r["action"])}: {n(str(c["reading"])[:40])} is a number, not a word.'
                    if op in ('is', 'is_not') and c['reading'] in numbers else
                    f'the {kind} of {n(r["action"])}: {n(str(c["reading"])[:40])} is not measured '
                    f'(it needs both end switches).'
                    if c['reading'] in (names or {}) and c['reading'] not in states | numbers else
                    f'the {kind} of {n(r["action"])}: this device has no channel "{str(c["reading"])[:40]}".')
            # A word this device's reading can show: a typo would be a rule that never matches.
            known = (words or {}).get(c['reading']) if not other and op in ('is', 'is_not') else None
            # A condition stored as it is (an older rule) is not refused for its
            # word when other rules are saved: it is judged "cannot be told".
            if known and condition_key(r['action'], c) in (kept or set()):
                known = None
            if known and not any(_matches(c[op], w) for w in known):
                raise ValueError(f'the {kind} of {n(r["action"])}: "{str(c[op])[:30]}" is not a state of '
                                 f'{n(c["reading"])} (it shows {", ".join(sorted(known))}).')
            # "device" only when it names another one: the file reads as written.
            conditions.append({**({'device': other} if other else {}), 'reading': str(c['reading'])[:40], op: c[op]})
        out.append({'action': r['action'], 'when': conditions, 'message': str(r.get('message') or '')[:200]})
    return out


def condition_key(action: Any, c: Any) -> str:
    """One condition of one command, comparable across saves."""
    import json
    return json.dumps([action, {k: v for k, v in (c or {}).items() if v not in ('', None)}], sort_keys=True, default=str)


def _matches(text: Any, expected: Any) -> bool:
    """Words without case; numbers as numbers (1 is 1.0)."""
    try:
        a, b = float(str(text).strip()), float(str(expected).strip())
        if a == a and b == b:
            return a == b
    except ValueError:
        pass
    return str(text).strip().casefold() == str(expected).strip().casefold()


def refusal(manager, device: Dict[str, Any], conditions: List[Dict[str, Any]]) -> Optional[str]:
    """Why the command may not be sent, or None. Call with the manager's
    device list stable (the port lock held is enough: readings are read
    under the manager's lock)."""
    for c in conditions:
        why = _check(manager, device, c)
        if why:
            return f"{c['message']} {why}" if c.get('message') else why
    return None


def _word_test_tells_value(c: Dict[str, Any]) -> bool:
    try:
        float(str(c.get('is', c.get('is_not', ''))).strip())
        return True
    except ValueError:
        return False


def _word_test_tells(manager, target: Dict[str, Any], c: Dict[str, Any]) -> bool:
    """An "is" test on a number reading (a stored older rule) is told only for a
    number ("is 0"); a word on a number ("is low") cannot be told."""
    return c['reading'] not in rule_kinds(manager._specs(target))[1] or _word_test_tells_value(c)


def _check(manager, device: Dict[str, Any], c: Dict[str, Any]) -> Optional[str]:
    if c.get('run') == 'stopped':
        return _run_refusal()
    target = device
    if c.get('device'):
        with manager.lock:
            target = _named(manager, c['device'])
        if target is None:
            return f"{c['device']} is not a slow-control device here."
    name = _label(manager, target, c['reading'])
    if target is not device:
        name = f"{target['label']}: {name}"
    w = _unshown(manager, target, c)
    if w is not None:
        return f'{name}: "{w}" is not a state it shows: change the rule.'
    if not target['enabled'] or manager.state_of(target) != 'ok':
        return f'{name} is not known now ({target["label"]} is not read).'
    v = _value(manager, target, c['reading'])
    if not v:
        return f'{name} is not known now.'
    if ('is' in c or 'is_not' in c) and not _word_test_tells(manager, target, c):
        return f'{name}: a word test on a number (an older rule) cannot be told: change the rule.'
    shown = v.get('value') if v.get('value') is not None else v.get('text')
    # A state the device reports as off ("stopped") is known: it can be asked for.
    known = v.get('status') in WORD_STATUS
    if 'is' in c:
        return None if known and _matches(shown, c['is']) else \
            f"{name} must be {c['is']} (it is {shown if shown is not None else 'unknown'})."
    if 'is_not' in c:
        return None if known and shown is not None and not _matches(shown, c['is_not']) else \
            f"{name} must not be {c['is_not']} (it is {shown if shown is not None else 'unknown'})."
    number = v.get('value')
    if not isinstance(number, (int, float)) or isinstance(number, bool):
        return f'{name} has no value now.'
    status = v.get('status')
    limit = float(c['below'] if 'below' in c else c['above'])
    if 'below' in c:
        # Under range reports the bottom of the range: still below.
        ok = status in ('ok', 'underrange') and number < limit
        return None if ok else f'{name} must be below {limit:g}.'
    ok = status in ('ok', 'overrange') and number > limit
    return None if ok else f'{name} must be above {limit:g}.'


def holds(manager, device: Dict[str, Any], c: Dict[str, Any]) -> Optional[bool]:
    """Whether a condition holds now: True, False, or None when it cannot be
    told (a device off or silent, no value, a reading in error). A trip
    (protection.py) fires on True, and on None that lasts."""
    target = device
    if c.get('device'):
        with manager.lock:
            target = _named(manager, c['device'])
        if target is None:
            return None
    if not target['enabled'] or manager.state_of(target) != 'ok':
        return None
    v = _value(manager, target, c['reading'])
    if not v:
        return None
    status = v.get('status')
    unshown = _unshown(manager, target, c)
    if unshown is not None:
        # A valve showing a clean side is surely not the other (a stored rule on a
        # side its switches cannot show); any other old word: cannot be told.
        sides = ('Open', 'Closed')
        if not (status in WORD_STATUS and any(_matches(v.get('value'), s) for s in sides)
                and any(_matches(unshown, s) for s in sides)):
            return None
    if ('is' in c or 'is_not' in c) and not _word_test_tells(manager, target, c):
        return None
    if 'is' in c or 'is_not' in c:
        shown = v.get('value') if v.get('value') is not None else v.get('text')
        if shown is None or status not in WORD_STATUS + KNOWN_NOT:
            return None
        if v.get('asked') is not None:
            # A valve driven toward a side and not (only) there: maybe there ("is"
            # that side holds, for a trip to act), maybe where its switches show it;
            # surely not a clean side ("is not" any side holds).
            word = c['is'] if 'is' in c else c['is_not']
            if 'is_not' in c:
                return True
            if _matches(v['asked'], word) or (v.get('value') is not None and _matches(v['value'], word)):
                return True
            return None if v.get('value') is None else False
        if status in KNOWN_NOT and v.get('value') is None:
            outputs = {o.get('id') for o in (target.get('config') or {}).get('outputs') or []}
            if c['reading'] not in outputs:
                # Not a valve or relay (a number in error, a pump's status not
                # read): not known, never "surely not".
                return None
            # Moving or between its switches: surely not a clean side ("is not
            # Closed" holds at once), maybe on its way to any ("is Open" cannot
            # be told: it waits its lost wait).
            return None if 'is' in c else True
        if status in KNOWN_NOT:
            shown = v.get('value')      # a pump's "fault": compared by its value
        return _matches(shown, c['is']) if 'is' in c else not _matches(shown, c['is_not'])
    number = v.get('value')
    if not isinstance(number, (int, float)) or isinstance(number, bool):
        return None
    limit = float(c['below'] if 'below' in c else c['above'])
    # A gauge at the end of its range reports that end: above its range is
    # above any limit within it, below its range below any.
    if number != number or number in (float('inf'), float('-inf')):
        return None                     # not a number to compare: cannot be told
    # Past the end of its range a gauge reports that end: it decides a test only
    # when that end is already past the limit; otherwise it cannot be told (never
    # "surely not": a gauge topping out under a trip's limit would never trip).
    if status == 'overrange':
        if 'above' in c:
            return True if number >= limit else None
        return False if number >= limit else None
    if status == 'underrange':
        if 'below' in c:
            return True if number <= limit else None
        return False if number <= limit else None
    if status != 'ok':
        return None
    return number > limit if 'above' in c else number < limit


def status(manager, device: Dict[str, Any]) -> Dict[str, Any]:
    """Every command of the device with its conditions and whether each
    holds now (on the last readings): what the page shows and edits. A read
    only chassis lists the commands it would have."""
    from . import registry
    config = dict(device.get('config') or {})
    read_only = bool(config.get('read_only'))
    specs = registry.get(device['driver'])(None, device.get('address'), device.get('info'),
                                           dict(config, read_only=False) if config else config)
    actions = []
    for a in specs.actions():
        conditions, seen = [], []
        for c in specs.requirements(a.id):
            when = {k: v for k, v in c.items() if k != 'message' and v != ''}
            if when in seen:            # a power cycle inherits the "off" rules: once is enough
                continue
            seen.append(when)
            why = _check(manager, device, c)
            conditions.append({'when': when, 'message': c.get('message', ''), 'text': _text(manager, device, c),
                               'ok': why is None, 'why': why, 'now': _now(manager, device, c)})
        held = manager.guard.blocks(device['id'], a.id)
        if held:
            conditions.append({'when': {}, 'message': '', 'text': 'Its trip', 'ok': False, 'why': held, 'now': held})
        actions.append({'id': a.id, 'label': a.label, 'reading': getattr(a, 'reading', '') or '',
                        'target': _label(manager, device, a.reading) if getattr(a, 'reading', '') else device['label'],
                        'allowed': all(c['ok'] for c in conditions), 'conditions': conditions})
    return {'read_only': read_only, 'actions': actions, 'requires': list(config.get('requires') or []),
            'protect': list(config.get('protect') or []), 'trips': manager.guard.describe(device),
            'safe_actions': _safe_actions(device)}


def _safe_actions(device: Dict[str, Any]) -> List[Dict[str, str]]:
    """The commands a trip may send (each releases a relay), for the editor."""
    from .protection import safe_actions
    outputs = (device.get('config') or {}).get('outputs') or []
    return [{'id': a, 'label': f"{o['label']}: {o['on'] if o.get('invert') else o['off']}"}
            for a, o in safe_actions(outputs).items()]


def _text(manager, device: Dict[str, Any], c: Dict[str, Any]) -> str:
    """A condition as words: "Bypass valve is Closed", "Maxi Gauge: Gauge 1 below 0.01 mbar"."""
    if c.get('run') == 'stopped':
        return 'No run going'
    target = device
    if c.get('device'):
        with manager.lock:
            target = _named(manager, c['device'])
    name = _label(manager, target, c['reading']) if target else c['reading']
    if c.get('device'):
        name = f"{c['device']}: {name}"
    unit = ''
    if target is not None:
        unit = next((s.unit for s in manager._specs(target).readings() if s.id == c['reading']), '')
    for op, word in (('is', 'is'), ('is_not', 'is not'), ('below', 'below'), ('above', 'above')):
        if op in c:
            value = f'{float(c[op]):g}' if op in ('below', 'above') else c[op]
            return f'{name} {word} {value}{" " + unit if unit and op in ("below", "above") else ""}'
    return name


def _now(manager, device: Dict[str, Any], c: Dict[str, Any]) -> str:
    """What the condition looks at, as it is now: "295 K", "above the range", "a run is going"."""
    if c.get('run') == 'stopped':
        return _run_refusal() or 'no run'
    target = device
    if c.get('device'):
        with manager.lock:
            target = _named(manager, c['device'])
        if target is None:
            return 'not here'
    if not target['enabled'] or manager.state_of(target) != 'ok':
        return 'not read'
    with manager.lock:
        v = manager.runtime[target['id']].values.get(c['reading']) if target['id'] in manager.runtime else None
    if not v:
        return 'not known'
    if v.get('text') and v.get('status') != 'ok':
        return str(v['text'])
    value = v.get('value')
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        unit = next((s.unit for s in manager._specs(target).readings() if s.id == c['reading']), '')
        text = f'{value:.4g}' if 1e-3 <= abs(value) < 1e5 or value == 0 else f'{value:.1e}'
        return f'{text}{" " + unit if unit else ""}'
    return str(value if value is not None else v.get('text') or 'not known')


WORD_STATUS = ('ok', 'off')


def _unshown(manager, device: Dict[str, Any], c: Dict[str, Any]) -> Optional[str]:
    """The word of a condition on a device's own reading that it never shows."""
    if not ('is' in c or 'is_not' in c):
        return None
    words = getattr(manager._specs(device), 'state_words', None)
    if words is None:
        return None
    from .ni_cdaq import unshown
    return unshown(dict(c, device=''), words())
# States a device reports that are surely not the word asked for: a valve
# moving or with neither switch, a pump at fault (a trip's "is_not" holds).
KNOWN_NOT = ('moving', 'error')


def rule_kinds(driver) -> Tuple[set, set]:
    """A device's readings a rule may test: (told by a word, by a number)."""
    if hasattr(driver, 'rule_kinds'):
        return driver.rule_kinds()
    specs = driver.readings()
    return {s.id for s in specs if s.kind == 'state'}, {s.id for s in specs if s.kind != 'state'}


def names_device(name: Any, label: str) -> bool:
    """Whether a condition's or drawing item's device name names this device,
    as names are told apart (their stored form): "Gauss" never finds "Gauß".
    No name (a device's own reading) names no other device."""
    from .service import slug
    return bool(str(name or '').strip()) and slug(str(name)) == slug(label)


def _named(manager, label: str) -> Optional[Dict[str, Any]]:
    """The device a rule names (call with the manager's lock held)."""
    return next((d for d in manager.devices if names_device(label, d['label'])), None)


def _value(manager, device: Dict[str, Any], reading: str) -> Optional[Dict[str, Any]]:
    """The last value of a reading, if it is recent: none older than
    MAX_AGE_S, none from the future (a clock set back)."""
    with manager.lock:
        rt = manager.runtime.get(device['id'])
        v = rt.values.get(reading) if rt else None
        last = rt.last_ok if rt else None
    if not v or last is None:
        return None
    age = manager.clock() - last
    if age < -1.0 or age > MAX_AGE_S:
        return None
    return v


def _label(manager, device: Dict[str, Any], reading: str) -> str:
    for spec in manager._specs(device).readings():
        if spec.id == reading:
            return manager.reading_label(device, spec.id, spec.label)
    return reading


def action_text(manager, device: Dict[str, Any], action: str) -> str:
    """A command as the page shows it ("Inlet valve: Open", a pump's "Start"), read only or not."""
    spec = manager._specs(device).action(action)
    if spec is not None:
        return f'{_label(manager, device, spec.reading)}: {spec.label}' if getattr(spec, 'reading', '') else spec.label
    for o in (device.get('config') or {}).get('outputs') or []:
        for suffix, word in (('_on', o.get('on')), ('_off', o.get('off')), ('_cycle', 'Power cycle')):
            if action == f"{o.get('id')}{suffix}":
                return f"{_label(manager, device, o['id'])}: {word}"
    return action


def _run_refusal() -> Optional[str]:
    """Not while a run is going, starting or stopping; not when that cannot be told."""
    try:
        from ...runs import state
        if state.is_running():
            return 'Not during a run.'
        if state.run_lock().locked():
            return 'A run is starting or stopping.'
    except Exception:
        return 'Whether a run is going is not known.'
    return None


# ── Rules that name devices ──────────────────────────────────────────────────

def renamed(devices: List[Dict[str, Any]], old: str, new: str) -> List[Dict[str, Any]]:
    """The devices with their rules naming `old` naming `new` instead."""
    same = lambda name: names_device(name, old)

    def moved(rules):
        return [dict(r, when=[dict(c, device=new) if same(c.get('device')) else c for c in r['when']])
                for r in rules or []]
    out = []
    for d in devices:
        config = d.get('config') or {}
        if any(same(c.get('device')) for k in ('requires', 'protect') for r in config.get(k) or [] for c in r['when']):
            d = dict(d, config=dict(config, **{k: moved(config[k]) for k in ('requires', 'protect') if k in config}))
        out.append(d)
    return out


def renamed_keys(spared: Dict[str, Dict[str, str]], old: str, new: str) -> Dict[str, Dict[str, str]]:
    """The old conditions spared, those naming `old` naming `new` instead."""
    import json
    out = {}
    for device_id, keys in spared.items():
        out[device_id] = {}
        for key, note in keys.items():
            action, c = json.loads(key)
            if names_device(c.get('device'), old):
                key = condition_key(action, dict(c, device=new))
            out[device_id][key] = note
    return out


def follow_rename(manager, old: str, new: str) -> None:
    """Rules, old conditions spared and scheme items naming a device follow
    its new name (call with the manager's lock held): a rename never leaves a
    rule that cannot pass."""
    same = lambda name: names_device(name, old)
    manager.devices = renamed(manager.devices, old, new)
    manager.grandfathered = renamed_keys(manager.grandfathered, old, new)
    if manager.scheme:
        manager.scheme = dict(manager.scheme, items=[dict(i, device=new) if same(i.get('device')) else i
                                                     for i in manager.scheme['items']])


def foreign_word_problems(manager, devices: List[Dict[str, Any]], kept: Optional[Dict[str, Dict[str, str]]] = None,
                          missing: bool = False) -> List[Dict[str, str]]:
    """Conditions naming another device's state reading with a word that
    device never shows (a typo, or that device's words changed), a reading it
    has not, or (`missing`) a device that is not here: the rule would never
    hold, or a trip would release on "cannot be told". `kept`: device id ->
    old conditions spared."""
    out = []
    for d in devices:
        config = d.get('config') or {}
        spared = (kept or {}).get(d['id'], {})
        for kind in ('requires', 'protect'):
            for r in config.get(kind) or []:
                for c in r.get('when') or []:
                    key = condition_key(r['action'], c)
                    if not c.get('device') or key in spared:
                        continue
                    what = rule_what(manager, d, kind, r['action'])
                    why = _foreign_problem(manager, c, missing)
                    if why:
                        out.append({'device_id': d['id'], 'key': key, 'text': f'{what}: {why}'})
    return out


SPARED = 'it cannot be told until the rule is changed'
JUDGED = 'judged as before until the rule is changed'


ONE_SWITCH = 'judged on that switch until the rule is changed; while it is off it is not known (a trip acts after its lost wait, with 0 never)'


def spared_note(problem: str, numeric: bool = False) -> str:
    """The note on a stored rule another device's reading no longer allows:
    one on a relay without switches or a word on a number is still judged."""
    if problem.endswith('has only one end switch'):
        # (An interlock on it refuses while it is off; a trip waits its lost time.)
        return ONE_SWITCH if ': the trip of ' in problem else ONE_SWITCH.split(' (a trip')[0] + ' (refused)'
    still = problem.endswith('(it needs both end switches)') or \
        (problem.endswith('is a number, not a word') and numeric)
    return JUDGED if still else SPARED


def rule_what(manager, device: Dict[str, Any], kind: str, action: str) -> str:
    """One rule as every message names it: "cDAQ: the trip of Bypass valve: Close"."""
    return (f'{device["label"]}: the {"interlock" if kind == "requires" else "trip"} of '
            f'{action_text(manager, device, action)}')


def _foreign_problem(manager, c: Dict[str, Any], missing: bool) -> Optional[str]:
    from .ni_cdaq import unshown
    other = _named(manager, c['device'])
    if other is None:
        return f'no device "{c["device"]}" here' if missing else None
    driver = manager._specs(other)
    if c.get('reading') not in {s.id for s in driver.readings()}:
        return f'{c["device"]} has no channel "{c.get("reading")}"'
    # As on its own readings (the same sets): a test that could never be told is refused.
    states, numbers = rule_kinds(driver)
    name = f'{c["device"]}: {_label(manager, other, c["reading"])}'
    if c['reading'] not in states | numbers:
        from .ni_cdaq import one_switches
        if c['reading'] in one_switches(other.get('config') or {}):
            return f'{name} has only one end switch'
        return f'{name} is not measured (it needs both end switches)'
    if ('below' in c or 'above' in c) and c['reading'] not in numbers:
        return f'{name} is a word, not a number'
    if ('is' in c or 'is_not' in c) and c['reading'] not in states:
        return f'{name} is a number, not a word'
    words = getattr(manager._specs(other), 'state_words', None)
    w = unshown(dict(c, device=''), words()) if words else None
    return (f'"{w}" is not a state of {c["device"]}: {_label(manager, other, c["reading"])} '
            f'(it shows {", ".join(sorted(words()[c["reading"]]))})' if w is not None else None)


def spare_stored(manager) -> None:
    """At load: rules naming other devices as an older version accepted them
    (a word not shown, a device not here, a test its reading cannot take) are
    kept as written and said on the page, as old words on a device's own are."""
    import json
    for p in foreign_word_problems(manager, manager.devices, manager.grandfathered, missing=True):
        c = json.loads(p['key'])[1]
        manager.grandfathered.setdefault(p['device_id'], {})[p['key']] = (
            f"{p['text']}: {spared_note(p['text'], _word_test_tells_value(c))}")


def prune_grandfathered(manager) -> None:
    """Old conditions are spared only as they were loaded and while their word
    is still not shown: changed, removed or now valid, they are judged as any
    other from then on (call with the manager's lock held)."""
    import json
    by_id = {d['id']: d for d in manager.devices}
    for device_id, keys in list(manager.grandfathered.items()):
        d = by_id.get(device_id)
        present: Dict[str, str] = {}            # condition -> the kind of its rule
        if d is not None:
            for kind in ('requires', 'protect'):
                for r in (d.get('config') or {}).get(kind) or []:
                    for c in r.get('when') or []:
                        present[condition_key(r['action'], c)] = kind
        for key in list(keys):
            if d is None or key not in present:
                del keys[key]
                continue
            action, c = json.loads(key)
            if c.get('device'):
                still = _foreign_problem(manager, c, missing=True)
                if still is not None:           # said as it is now (a device added may have no such reading)
                    keys[key] = (f'{rule_what(manager, d, present[key], action)}: {still}: '
                                 f'{spared_note(still, _word_test_tells_value(c))}')
            else:
                # As at load (the same question): a word never shown, or a word on a number.
                from .ni_cdaq import never_told, one_switches
                driver = manager._specs(d)
                words = driver.state_words() if hasattr(driver, 'state_words') else {}
                still = never_told(c, words, rule_kinds(driver)[1], one_switch=one_switches(d.get('config') or {}))
            if still is None:
                del keys[key]
        if not keys and d is None:
            del manager.grandfathered[device_id]


def removed_but_named(manager, device: Dict[str, Any], raw: Any) -> Optional[str]:
    """A channel taken out of a chassis's setup while its own rules name it,
    said with its name and the rules (anything malformed is left to the setup check)."""
    if not isinstance(raw, dict):
        return None
    config = device.get('config') or {}
    labels = {str(e.get('id')): e.get('label') or e.get('id') for part in ('outputs', 'inputs', 'currents', 'rtds')
              for e in config.get(part) or [] if isinstance(e, dict)}   # its channels (not the watchdog)
    now = set()
    for part in ('outputs', 'inputs', 'currents', 'rtds'):
        if not isinstance(raw.get(part), list):
            return None
        # A hidden input is not read: as good as taken out for a rule.
        now |= {str(e.get('id')) for e in raw[part] if isinstance(e, dict) and e.get('show', True) is not False}
    out: Dict[str, List[str]] = {}
    for kind in ('requires', 'protect'):
        for r in raw.get(kind) or []:
            for c in (r.get('when') or []) if isinstance(r, dict) else []:
                rid = c.get('reading') if isinstance(c, dict) and not str(c.get('device') or '').strip() else None
                if rid in labels and rid not in now:
                    what = rule_what(manager, device, kind, r.get('action'))
                    if what not in out.setdefault(rid, []):
                        out[rid].append(what)
    # Its own rules on a command of an output taken out (its interlocks, its trip).
    for kind in ('requires', 'protect'):
        for r in raw.get(kind) or []:
            action = str(r.get('action')) if isinstance(r, dict) else ''
            for oid in labels:
                if oid not in now and action in (f'{oid}_on', f'{oid}_off', f'{oid}_cycle'):
                    what = rule_what(manager, device, kind, action)
                    if what not in out.setdefault(oid, []):
                        out[oid].append(what)
    for d in manager.devices:
        if d['id'] == device['id']:
            continue
        for kind in ('requires', 'protect'):
            for r in (d.get('config') or {}).get(kind) or []:
                for c in r.get('when') or []:
                    rid = c.get('reading')
                    if names_device(c.get('device'), device['label']) and rid in labels and rid not in now:
                        what = rule_what(manager, d, kind, r['action'])
                        if what not in out.setdefault(rid, []):
                            out[rid].append(what)
    if not out:
        return None
    rid, rules = next(iter(out.items()))
    return f'{labels[rid]} is named by {"; ".join(rules)}: change those rules first.'


def judge_with(manager, trial: List[Dict[str, Any]], missing: bool = False,
               spared: Optional[Dict[str, Dict[str, str]]] = None) -> None:
    """Every device's rules on other devices' readings, as the list would be
    (call with the manager's lock held): a word a reading never shows, or a
    reading that is no more, refuses the change."""
    from .service import SlowControlError
    saved, manager.devices = manager.devices, trial
    try:
        problems = foreign_word_problems(manager, trial, manager.grandfathered if spared is None else spared,
                                         missing=missing)
    finally:
        manager.devices = saved
    if problems:
        raise SlowControlError(problems[0]['text'] + '.')


def rules_naming(manager, device_id: str) -> List[str]:
    """The interlocks and trips of other devices that name this one."""
    device = manager.get(device_id)
    if device is None:
        return []
    return rules_naming_label(manager, device['label'], device_id)


def rules_naming_label(manager, label: str, device_id: Optional[str] = None) -> List[str]:
    """The interlocks and trips of other devices that name `label`."""
    out = []
    with manager.lock:
        for d in manager.devices:
            if d['id'] == device_id:
                continue                    # its own rules go with it
            config = d.get('config') or {}
            for kind in ('requires', 'protect'):
                for r in config.get(kind) or []:
                    if any(names_device(c.get('device'), label) for c in r['when']):
                        out.append(rule_what(manager, d, kind, r['action']))
    return out
