"""
Interlocks: what must hold before a command is sent, checked on the last
readings (the device's own, or another device's by its name).

A condition that cannot be checked (the other device is off, silent or
unknown, the reading has no value) refuses: an interlock never lets a
command through on a guess. Nothing is ever sent on its own here.
"""

from typing import Any, Dict, List, Optional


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
