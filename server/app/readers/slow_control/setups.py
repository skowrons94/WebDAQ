"""
A setup: the slow-control devices of one laboratory in one file, to load
into an experiment (opt in) or save from it. Nothing in the server is
particular to one setup; a device is removed to opt out.

    {"devices": [{"label": "cDAQ", "driver": "ni_cdaq", "port": "daqmx:192.168.100.44",
                  "poll_s": 1, "enabled": false, "config": {...},
                  "readings": {"p_beamline": {"graphite": true}}}, ...]}

Loading adds each device as an administrator would, without asking the
hardware (it may not be connected yet); one the file has enabled starts
reading once the whole file is in. A device whose name is already there
gets the file's setup and readings (its id, and so its alert rules, stay;
it keeps reading or not as now); its port and driver must be the same.
"""

import os
import threading
from typing import Any, Dict, List

from . import registry
from .. import sink
from ...utils import conf_files, instance
from .scheme import check as scheme_check
from .service import Manager, SlowControlError, _config

KEYS = ('label', 'driver', 'port', 'address', 'serial', 'poll_s', 'enabled', 'config', 'readings')

# Setup files on this computer, so the page needs none from the browser's:
# the ones saved here, then the examples a checkout has.
_EXAMPLES = os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'doc', 'examples', 'slow_control')


def saved_folder() -> str:
    return os.path.join(instance.instance_dir(), 'slow_control_setups')


def _folders():
    return (('saved', saved_folder()), ('example', os.path.abspath(_EXAMPLES)))


def stored() -> List[Dict[str, str]]:
    """[{"name", "where": "saved" | "example"}], a saved one hiding an example of its name."""
    out: Dict[str, str] = {}
    for where, folder in _folders():
        try:
            files = sorted(os.listdir(folder), key=str.casefold)
        except OSError:
            continue
        for f in files:
            if f.endswith('.json') and not f.startswith('.'):
                out.setdefault(f[:-5], where)
    return [{'name': n, 'where': w} for n, w in out.items()]


def _check_name(name: str) -> str:
    name = ' '.join(str(name or '').split())
    if not name or name.startswith('.') or any(c in name for c in '/\\:*?"<>|') or len(name) > 80:
        raise SlowControlError('A setup name is a few words, without / \\ : * ? " < > |.', 400)
    return name


def read_stored(name: str) -> Any:
    name = _check_name(name)
    for where, folder in _folders():
        path = os.path.join(folder, name + '.json')
        if os.path.isfile(path):
            return conf_files.peek(path)      # damaged: None, which load() refuses
    raise SlowControlError(f'No setup named {name} on this computer.', 404)


def store(manager: Manager, name: str) -> str:
    """The devices (and scheme) saved on this computer as `name`."""
    name = _check_name(name)
    os.makedirs(saved_folder(), exist_ok=True)
    conf_files.save_json(os.path.join(saved_folder(), name + '.json'), export(manager))
    return name


def export(manager: Manager) -> Dict[str, Any]:
    with manager.lock:
        out: Dict[str, Any] = {'devices': [{k: d.get(k) for k in KEYS if d.get(k) not in (None, {}, '')}
                                           | {'enabled': d['enabled']} for d in manager.devices]
                               # Stored devices not loaded go along as they are: never lost on the way.
                               + [d for d in manager.unloaded if isinstance(d, dict)]}
        if manager.scheme is not None:
            out['scheme'] = manager.scheme
        return out


def simulated_port(raw: Dict[str, Any], n: int) -> str:
    """The simulated port standing in for a device's real one."""
    cls = registry.get(str(raw.get('driver') or ''))
    if cls is not None and cls.link_kind == 'daqmx':
        return f'sim:ni_cdaq:{n}'
    return f'sim:{raw.get("driver")}:{n}'


def load(manager: Manager, data: Any, simulated: bool = False) -> Dict[str, Any]:
    """`simulated`: every device on a simulated port instead of its own (a
    setup tried out before the hardware is there)."""
    devices = data.get('devices') if isinstance(data, dict) else None
    if not isinstance(devices, list) or not devices or not all(isinstance(d, dict) for d in devices):
        raise SlowControlError('A setup file is {"devices": [...]}.')
    if simulated:
        devices = [dict(d, port=simulated_port(d, i + 1)) for i, d in enumerate(devices)]
    # The scheme, if the file has one, checked before anything changes; a
    # file without one leaves the experiment's as it is ("scheme": null removes it).
    new_scheme = None
    if 'scheme' in data and data['scheme'] is not None:
        try:
            new_scheme = scheme_check(data['scheme'])
        except ValueError as e:
            raise SlowControlError(f'Scheme: {e} Nothing was loaded.')
    added: List[str] = []
    updated: List[str] = []
    # Checked whole before anything changes: a file with one bad device
    # changes nothing.
    plan = []
    with manager.lock:
        by_label = {d['label'].casefold(): d for d in manager.devices}
    seen: set = set()
    for raw in devices:
        label = ' '.join(str(raw.get('label') or '').split())
        if label.casefold() in seen:
            raise SlowControlError(f'The setup names {label or raw.get("driver") or "a device"} twice. '
                                   f'Nothing was loaded.')
        seen.add(label.casefold())
        old = by_label.get(label.casefold())
        if old is not None and (old['driver'] != raw.get('driver') or old['port'] != raw.get('port')):
            raise SlowControlError(f'{label} is already here with another driver or port: remove it first. '
                                   f'Nothing was loaded.', 409)
        plan.append((raw, old))
        if old is not None and 'config' in raw:
            try:
                _config(registry.get(old['driver']), raw['config'], who=label,
                        kept=dict(manager.grandfathered.get(old['id'], {})))
            except SlowControlError as e:
                raise SlowControlError(f'{e} Nothing was loaded.', e.status)
    new_ids: List[str] = []
    enable: List[Any] = []
    # The devices this load changes, as they are now: put back on failure.
    with manager.lock:
        before = {old['id']: dict(old) for _, old in plan if old is not None}
        retired = dict(manager.retired)
        spared = {k: dict(v) for k, v in manager.grandfathered.items()}
    manager.loading = threading.get_ident()     # devices named by a rule may come later in the file
    raw = None
    try:
        for raw, old in plan:
            if old is None:
                # Added switched off: nothing is read (no chassis reserved)
                # until the whole file has gone in.
                device = manager.add(dict({k: raw.get(k) for k in KEYS if k in raw}, enabled=False), probe=False)
                new_ids.append(device['id'])
                enable.append((device['id'], bool(raw.get('enabled', True))))
                if raw.get('readings'):
                    manager.update(device['id'], {'readings': raw['readings']})
                added.append(device['label'])
            else:
                # A device already here keeps reading or not, as it does now.
                change = {k: raw[k] for k in ('config', 'poll_s') if k in raw}
                if raw.get('readings'):
                    change['readings'] = raw['readings']
                manager.update(old['id'], change)
                updated.append(old['label'])
        # The whole setup in: a rule naming a device that is still not here refuses it.
        from . import interlocks
        manager.loading = None
        raw = None                      # the whole setup is judged: the message names its device
        with manager.lock:
            interlocks.judge_with(manager, list(manager.devices), missing=True)
    except Exception as e:
        manager.loading = None
        _restore(manager, before, new_ids)
        manager.retired = retired           # ids a device of the failed load took come back
        manager.grandfathered = spared      # and the old conditions it made judged are spared again
        status = e.status if isinstance(e, SlowControlError) else 500
        name = f'{raw.get("label") or raw.get("driver")}: ' if raw else ''
        said = str(e)
        # Most messages name their device already ("cDAQ: the trip of ..."): not twice.
        named = any(said.startswith(f'{d.get("label")}: ') for d in devices if isinstance(d, dict)) or \
            any(said.startswith(f'{d["label"]}: ') for d in manager.devices)
        raise SlowControlError(f'{"" if named else name}{said} Nothing was loaded.', status)
    if 'scheme' in data:
        manager.set_scheme(new_scheme)
    for device_id, on in enable:
        if on:
            manager.update(device_id, {'enabled': True})
    return {'added': added, 'updated': updated, 'scheme': 'scheme' in data and new_scheme is not None}


def _restore(manager: Manager, before: Dict[str, Dict[str, Any]], new_ids: List[str]) -> None:
    """The devices this load added removed, the ones it changed as they were
    (with their stats.csv columns), and their readings forgotten."""
    for device_id in new_ids:
        try:
            manager.remove(device_id, check=False)
        except SlowControlError:
            pass
    with manager.lock:
        for device_id, old in before.items():
            now = manager.get(device_id)
            if now is None:
                continue
            sink.sync_stats(manager._stats_paths(now), manager._stats_paths(old))
            manager.devices = [old if d['id'] == device_id else d for d in manager.devices]
            if now.get('config') != old.get('config'):
                manager.forget_readings(device_id)
        manager._save()
