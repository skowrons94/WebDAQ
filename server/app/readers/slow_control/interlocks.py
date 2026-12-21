"""
Interlocks: what must hold before a command is sent, checked on the last
readings (the device's own, or another device's by its name).

A condition that cannot be checked (the other device is off, silent or
unknown, the reading has no value) refuses: an interlock never lets a
command through on a guess. Nothing is ever sent on its own here.
"""

from typing import Any, Dict, List, Optional


OPS = ('is', 'is_not', 'below', 'above')


def check_requires(requires: Any, actions: set, states: set, numbers: set,
                   what_action: str = 'a command of this device') -> List[Dict[str, Any]]:
    """A device's interlocks, checked and cleaned: each names one of its
    `actions`; a condition on its own readings names one it measures (a word
    for `states`, a number for `numbers`); one on another device is checked
    when the command is sent. ValueError says what is wrong."""
    requires = requires or []
    if not isinstance(requires, list):
        raise ValueError('requires is a list.')
    out = []
    for r in requires:
        if not isinstance(r, dict) or not isinstance(r.get('action'), str) or r.get('action') not in actions:
            raise ValueError(f'requires: no action "{str((r or {}).get("action"))[:40]}" ({what_action}).')
        when = r.get('when')
        if not isinstance(when, list) or not when:
            raise ValueError(f'requires of {r["action"]}: "when" is a list of conditions.')
        conditions = []
        for c in when:
            if isinstance(c, dict) and set(c) == {'run'}:
                if c['run'] != 'stopped':
                    raise ValueError(f'requires of {r["action"]}: the run condition is {{"run": "stopped"}}.')
                conditions.append({'run': 'stopped'})
                continue
            ops = [op for op in OPS if isinstance(c, dict) and op in c]
            if not isinstance(c, dict) or len(ops) != 1 or not str(c.get('reading') or ''):
                raise ValueError(f'requires of {r["action"]}: a condition is {{"reading": id, '
                                 f'"is" | "is_not" | "below" | "above": value}}, with "device" for another device.')
            op = ops[0]
            own = states | numbers
            if op in ('below', 'above'):
                v = c[op]
                if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not -1e30 <= v <= 1e30:
                    raise ValueError(f'{op} in requires of {r["action"]} is a number.')
                own = numbers
            elif isinstance(c[op], (dict, list)) or c[op] is None or str(c[op]).strip() == '':
                raise ValueError(f'requires of {r["action"]}: {op} is a word or a number.')
            if not c.get('device') and c['reading'] not in own:
                raise ValueError(f'requires of {r["action"]}: no {"number" if op in ("below", "above") else "reading"} '
                                 f'"{str(c["reading"])[:40]}" measured by this device.')
            conditions.append({'device': str(c.get('device') or '')[:60], 'reading': str(c['reading'])[:40], op: c[op]})
        out.append({'action': r['action'], 'when': conditions, 'message': str(r.get('message') or '')[:200]})
    return out


def _matches(text: Any, expected: Any) -> bool:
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


def _check(manager, device: Dict[str, Any], c: Dict[str, Any]) -> Optional[str]:
    if c.get('run') == 'stopped':
        return _run_refusal()
    target = device
    if c.get('device'):
        with manager.lock:
            target = next((d for d in manager.devices
                           if d['label'].casefold() == c['device'].casefold()), None)
        if target is None:
            return f"{c['device']} is not a slow-control device here."
    name = _label(manager, target, c['reading'])
    if target is not device:
        name = f"{target['label']}: {name}"
    if not target['enabled'] or manager.state_of(target) != 'ok':
        return f'{name} is not known now ({target["label"]} is not read).'
    with manager.lock:
        v = (manager.runtime[target['id']].values.get(c['reading']) if target['id'] in manager.runtime else None)
    if not v:
        return f'{name} is not known now.'
    shown = v.get('value') if v.get('value') is not None else v.get('text')
    if 'is' in c:
        return None if v.get('status') == 'ok' and _matches(shown, c['is']) else \
            f"{name} must be {c['is']} (it is {shown if shown is not None else 'unknown'})."
    if 'is_not' in c:
        return None if v.get('status') == 'ok' and shown is not None and not _matches(shown, c['is_not']) else \
            f"{name} must not be {c['is_not']}."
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
        actions.append({'id': a.id, 'label': a.label, 'reading': getattr(a, 'reading', '') or '',
                        'target': _label(manager, device, a.reading) if getattr(a, 'reading', '') else device['label'],
                        'allowed': all(c['ok'] for c in conditions), 'conditions': conditions})
    return {'read_only': read_only, 'actions': actions, 'requires': list(config.get('requires') or [])}


def _text(manager, device: Dict[str, Any], c: Dict[str, Any]) -> str:
    """A condition as words: "Bypass valve is Closed", "Maxi Gauge: Gauge 1 below 0.01 mbar"."""
    if c.get('run') == 'stopped':
        return 'No run going'
    target = device
    if c.get('device'):
        with manager.lock:
            target = next((d for d in manager.devices if d['label'].casefold() == c['device'].casefold()), None)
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
            target = next((d for d in manager.devices if d['label'].casefold() == c['device'].casefold()), None)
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
        return f'{value:.3g}{" " + unit if unit else ""}'
    return str(value if value is not None else v.get('text') or 'not known')


def _label(manager, device: Dict[str, Any], reading: str) -> str:
    for spec in manager._specs(device).readings():
        if spec.id == reading:
            return manager.reading_label(device, spec.id, spec.label)
    return reading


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
