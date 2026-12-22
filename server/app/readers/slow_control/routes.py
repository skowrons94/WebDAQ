"""
Slow control: the gauges and pumps on serial ports (service.py).

Everyone who may look reads; operators send commands; administrators add,
change and remove devices and look for new ones.
"""

from flask import Blueprint, g, jsonify, request

from . import interlocks, registry, service as slow_control, setups
from .service import SlowControlError
from ...utils.jwt_utils import current_account, experiment_admin_required, jwt_required_custom

bp = Blueprint('slow_control', __name__)


def _refused(e: SlowControlError):
    body = {'message': str(e)}
    if getattr(e, 'code', None):
        body['code'] = e.code          # 'no_answer': the page offers "Add anyway"
    return jsonify(body), e.status


def _simulated() -> bool:
    if request.args.get('simulated') in ('1', 'true', 'yes'):
        return True
    try:
        from ...services import demo
        return demo.enabled()
    except Exception:
        return False


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.route('/slow_control/drivers', methods=['GET'])
@jwt_required_custom
def list_drivers():
    """The kinds of device this server can talk to."""
    out = []
    for cls in registry.drivers().values():
        sample = cls(None, None, {})
        out.append({**cls.describe(),
                    'readings_template': [r.describe() for r in sample.readings()],
                    'actions': [a.describe() for a in sample.actions()]})
    return jsonify(out)


@bp.route('/slow_control/ports', methods=['GET'])
@jwt_required_custom
def list_ports():
    return jsonify(slow_control.get_manager().ports(_simulated()))


@bp.route('/slow_control/discover', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def start_discovery():
    """Ask every free port (or the ones given) which device is on it."""
    data = _body()
    ports, drivers = data.get('ports'), data.get('drivers')
    if ports is not None and not isinstance(ports, list) or drivers is not None and not isinstance(drivers, list):
        return jsonify({'message': 'ports and drivers are lists.'}), 400
    try:
        return jsonify(slow_control.get_manager().start_discovery(ports, drivers, _simulated())), 202
    except SlowControlError as e:
        return _refused(e)


@bp.route('/slow_control/discover', methods=['GET'])
@jwt_required_custom
def discovery_status():
    return jsonify(slow_control.get_manager().discovery_status())


@bp.route('/slow_control/devices', methods=['GET'])
@jwt_required_custom
def list_devices():
    return jsonify(slow_control.get_manager().list())


@bp.route('/slow_control/devices', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def add_device():
    data = _body()
    try:
        device = slow_control.get_manager().add(data)
    except SlowControlError as e:
        return _refused(e)
    g.audit_extra = {'device': device['label'], 'port': device['port']}
    return jsonify(device), 201


@bp.route('/slow_control/setup', methods=['GET'])
@jwt_required_custom
@experiment_admin_required
def save_setup():
    """The devices as a setup file."""
    return jsonify(setups.export(slow_control.get_manager()))


@bp.route('/slow_control/setup', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def load_setup():
    """Add (or update, by name) the devices of a setup file."""
    try:
        result = setups.load(slow_control.get_manager(), _body(), simulated=request.args.get('simulated') in ('1', 'true'))
    except SlowControlError as e:
        return _refused(e)
    g.audit_extra = {'added': ', '.join(result['added'])[:200], 'updated': ', '.join(result['updated'])[:200]}
    return jsonify(result)


@bp.route('/slow_control/setups', methods=['GET'])
@jwt_required_custom
@experiment_admin_required
def list_stored_setups():
    """The setup files on this computer."""
    return jsonify(setups.stored())


@bp.route('/slow_control/setups/<path:name>/load', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def load_stored_setup(name):
    try:
        result = setups.load(slow_control.get_manager(), setups.read_stored(name),
                             simulated=request.args.get('simulated') in ('1', 'true'))
    except SlowControlError as e:
        return _refused(e)
    g.audit_extra = {'setup': name[:80], 'added': ', '.join(result['added'])[:200],
                     'updated': ', '.join(result['updated'])[:200]}
    return jsonify(result)


@bp.route('/slow_control/setups/<path:name>', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def save_stored_setup(name):
    """The devices saved on this computer under `name`."""
    try:
        saved = setups.store(slow_control.get_manager(), name)
    except SlowControlError as e:
        return _refused(e)
    g.audit_extra = {'setup': saved}
    return jsonify({'name': saved})


@bp.route('/slow_control/status', methods=['GET'])
@jwt_required_custom
def load_status():
    """Stored devices that could not be loaded, and what an older stored setup
    had that is read otherwise now: shown at the top of the page."""
    manager = slow_control.get_manager()
    return jsonify({'unloaded': [{'label': str(d.get('label') or ''), 'driver': str(d.get('driver') or ''),
                                  'port': str(d.get('port') or ''),
                                  'why': manager.unloaded_why.get(str(d.get('label')), '')}
                                 for d in manager.unloaded if isinstance(d, dict)],
                    'load_error': manager.load_error,
                    # A note on an old condition goes once its rule no longer has it.
                    'notes': list(manager.load_notes) + [note for keys in manager.grandfathered.values()
                                                         for key, note in keys.items()
                                                         if key in _conditions_now(manager)]})


def _conditions_now(manager) -> set:
    out = set()
    with manager.lock:
        for d in manager.devices:
            for kind in ('requires', 'protect'):
                for r in (d.get('config') or {}).get(kind) or []:
                    for c in r.get('when') or []:
                        out.add(interlocks.condition_key(r['action'], c))
    return out


@bp.route('/slow_control/unloaded/<path:label>', methods=['DELETE'])
@jwt_required_custom
@experiment_admin_required
def remove_unloaded(label):
    """A stored device that cannot load, taken out of the file (so a corrected
    one can be added or loaded)."""
    manager = slow_control.get_manager()
    g.audit_extra = {'device': label[:60]}
    with manager.lock:
        gone = [d for d in manager.unloaded if isinstance(d, dict) and str(d.get('label') or '') == label]
        if not gone:
            return jsonify({'message': 'No such stored device.'}), 404
        naming = interlocks.rules_naming_label(manager, label)
        if naming:
            return jsonify({'message': f'{label} is named by {"; ".join(naming)}: change those first.'}), 409
        manager.unloaded = [d for d in manager.unloaded if not any(d is x for x in gone)]
        if not manager.unloaded:
            manager.load_error = None               # nothing left that did not load
        for d in gone:
            if d.get('id'):
                manager.retired[slow_control.slug(label)] = str(d['id'])[:16]
        manager._save()
    return jsonify({'removed': label})


@bp.route('/slow_control/scheme', methods=['GET'])
@jwt_required_custom
def get_scheme():
    """The drawing of the setup, or null."""
    return jsonify({'scheme': slow_control.get_manager().scheme})


@bp.route('/slow_control/scheme', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def put_scheme():
    """A new drawing ({"scheme": {...}}), or none ({"scheme": null})."""
    try:
        scheme = slow_control.get_manager().set_scheme(_body().get('scheme'))
    except SlowControlError as e:
        return _refused(e)
    g.audit_extra = {'items': len(scheme['items']) if scheme else 0}
    return jsonify({'scheme': scheme})


@bp.route('/slow_control/devices/<device_id>', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def update_device(device_id):
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    body = _body()
    if device is not None:
        g.audit_extra = {'device': device['label']}      # a refused change names its device too
        # Read only switched on or off: said as such in the audit log.
        before = bool((device.get('config') or {}).get('read_only'))
        asked = (body.get('config') or {}).get('read_only') if isinstance(body.get('config'), dict) else None
        if isinstance(asked, bool) and asked != before:
            g.audit_extra['read_only'] = 'on' if asked else 'off'
    try:
        changed = manager.update(device_id, body)
    except SlowControlError as e:
        return _refused(e)
    g.audit_extra['device'] = (device or changed)['label']
    return jsonify(changed)


@bp.route('/slow_control/devices/<device_id>', methods=['DELETE'])
@jwt_required_custom
@experiment_admin_required
def remove_device(device_id):
    device = slow_control.get_manager().get(device_id)
    if device is not None:
        g.audit_extra = {'device': device['label']}      # a refused removal names its device too
    # Interlocks or trips naming it would refuse, or release, for good: they
    # are changed first (no force: a protection is not removed by the way).
    named = slow_control.get_manager().rules_naming(device_id)
    if named:
        return jsonify({'message': f'Named by {"; ".join(named[:3])}{" and others" if len(named) > 3 else ""}: '
                                   f'change those rules first.', 'code': 'used_by_interlocks', 'rules': named}), 409
    # An alert rule on one of its readings would go quiet without a word: say
    # which, and remove it only when asked again with ?force=1.
    if request.args.get('force') not in ('1', 'true'):
        users = _rules_watching(device_id)
        if users:
            names = ', '.join(f'"{n}"' for n in users[:3]) + (' and others' if len(users) > 3 else '')
            return jsonify({'message': f'Used by the alert rule {names}.', 'code': 'used_by_rules',
                            'rules': users}), 409
    try:
        removed = slow_control.get_manager().remove(device_id)
    except SlowControlError as e:
        return _refused(e)
    g.audit_extra = {'device': removed['label']}
    return jsonify(removed)


@bp.route('/slow_control/devices/<device_id>/rules', methods=['GET'])
@jwt_required_custom
def device_rules(device_id):
    """The alert rules watching a reading of this device: the page asks before removing it."""
    return jsonify({'rules': _rules_watching(device_id)})


def _rules_watching(device_id: str) -> list:
    """The names of the alert rules that watch a reading of this device."""
    try:
        from ...services.alerting import get_alert_manager
        rules = list(get_alert_manager().rules)
    except Exception:
        return []
    return [r.get('name') or r.get('id') for r in rules
            if (r.get('params') or {}).get('source') == 'slow_control'
            and (r.get('params') or {}).get('device') == device_id]


@bp.route('/slow_control/devices/<device_id>/actions/<action>', methods=['POST'])
@jwt_required_custom
def device_action(device_id, action):
    """Send one command to one device. Never retried; refused when the device
    has not answered lately."""
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    if device is not None:
        spec = manager._specs(device).action(action)
        # The valve or relay it is for, with the command: "Venting valve: Open".
        what = manager.confirm_word(device, spec) if spec else ''
        label = spec.label if spec else action
        g.audit_extra = {'device': device['label'],
                         'action_label': f'{what}: {label}' if what and what != device['label'] else label}
    account = current_account()
    body = _body()
    params = body.get('params') or {}
    if not isinstance(params, dict):
        return jsonify({'message': 'params is an object.'}), 400
    try:
        # A dangerous command carries the device's name, typed by the person.
        result = manager.act(device_id, action, params, who=account.username if account else '',
                             confirm=body.get('confirm') if isinstance(body.get('confirm'), str) else None)
    except SlowControlError as e:
        return _refused(e)
    return jsonify(result), 200 if result['ok'] else 502


@bp.route('/slow_control/devices/<device_id>/connect', methods=['POST'])
@jwt_required_custom
def connect_device(device_id):
    """One more try at a device another computer held: never overriding."""
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    if device is not None:
        g.audit_extra = {'device': device['label']}
    try:
        return jsonify(manager.connect(device_id))
    except SlowControlError as e:
        return _refused(e)


@bp.route('/slow_control/devices/<device_id>/take_over', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def take_over_device(device_id):
    """A chassis another computer holds, taken from it (its tasks stop there).
    Nothing is written; the device's name confirms it."""
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    if device is None:
        return jsonify({'message': 'No such device.'}), 404
    g.audit_extra = {'device': device['label']}
    if ' '.join(str(_body().get('confirm') or '').split()).casefold() != device['label'].casefold():
        return jsonify({'message': f'Take over needs the device name as confirmation: send "confirm": '
                                   f'"{device["label"]}".', 'code': 'confirm'}), 400
    try:
        return jsonify(manager.connect(device_id, take_over=True))
    except SlowControlError as e:
        return _refused(e)


@bp.route('/slow_control/devices/<device_id>/config', methods=['GET'])
@jwt_required_custom
@experiment_admin_required
def device_config(device_id):
    """The device's setup as stored (a chassis: its channels and interlocks), to edit it."""
    device = slow_control.get_manager().get(device_id)
    if device is None:
        return jsonify({'message': 'No such device.'}), 404
    return jsonify({'config': device.get('config') or {}})


@bp.route('/slow_control/devices/<device_id>/interlocks', methods=['GET'])
@jwt_required_custom
def device_interlocks(device_id):
    """Each command with its conditions and whether they hold now."""
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    if device is None:
        return jsonify({'message': 'No such device.'}), 404
    return jsonify(interlocks.status(manager, device))


@bp.route('/slow_control/devices/<device_id>/interlocks', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def put_interlocks(device_id):
    """The device's interlocks ({"requires": [...]}), checked as a setup file's."""
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    if device is None:
        return jsonify({'message': 'No such device.'}), 404
    g.audit_extra = {'device': device['label']}
    requires = _body().get('requires')
    if not isinstance(requires, list):
        return jsonify({'message': 'requires is a list.'}), 400
    try:
        with manager.lock:          # the setup as it is now, not as it was read before
            current = manager.get(device_id)
            manager.update(device_id, {'config': dict((current or device).get('config') or {}, requires=requires)})
    except SlowControlError as e:
        return _refused(e)
    return jsonify(interlocks.status(manager, manager.get(device_id)))


@bp.route('/slow_control/devices/<device_id>/protect', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def put_protect(device_id):
    """The device's trips ({"protect": [...]}), checked as a setup file's."""
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    if device is None:
        return jsonify({'message': 'No such device.'}), 404
    g.audit_extra = {'device': device['label']}
    protect = _body().get('protect')
    if not isinstance(protect, list):
        return jsonify({'message': 'protect is a list.'}), 400
    try:
        with manager.lock:
            current = manager.get(device_id) or device
            manager.update(device_id, {'config': dict(current.get('config') or {}, protect=protect)})
    except SlowControlError as e:
        return _refused(e)
    return jsonify(interlocks.status(manager, manager.get(device_id)))


@bp.route('/slow_control/devices/<device_id>/trips/<int:index>/ack', methods=['POST'])
@jwt_required_custom
def acknowledge_trip(device_id, index):
    """A trip acknowledged (operators): its output may be commanded again,
    only once its conditions no longer hold."""
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    if device is None:
        return jsonify({'message': 'No such device.'}), 404
    rules = (device.get('config') or {}).get('protect') or []
    g.audit_extra = {'device': device['label'],
                     'trip': interlocks.action_text(manager, device, rules[index]['action'])
                     if 0 <= index < len(rules) else str(index)}
    # The trip the page showed: the list may have changed since.
    body = request.get_json(silent=True)
    wanted = body.get('action') if isinstance(body, dict) else None
    if wanted is not None and not (0 <= index < len(rules) and rules[index]['action'] == wanted):
        return jsonify({'message': 'The trips were changed meanwhile: look again.'}), 409
    try:
        manager.guard.acknowledge(device_id, index)
    except SlowControlError as e:
        return _refused(e)
    return jsonify(interlocks.status(manager, manager.get(device_id)))


@bp.route('/slow_control/devices/<device_id>/release', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def release_device(device_id):
    """A chassis given back, for another computer to reserve. Nothing is
    written; the device's name confirms it."""
    manager = slow_control.get_manager()
    device = manager.get(device_id)
    if device is None:
        return jsonify({'message': 'No such device.'}), 404
    g.audit_extra = {'device': device['label']}
    if ' '.join(str(_body().get('confirm') or '').split()).casefold() != device['label'].casefold():
        return jsonify({'message': f'Release needs the device name as confirmation: send "confirm": '
                                   f'"{device["label"]}".', 'code': 'confirm'}), 400
    try:
        return jsonify(manager.release(device_id))
    except SlowControlError as e:
        return _refused(e)


@bp.route('/slow_control/history', methods=['GET'])
@jwt_required_custom
def history():
    try:
        minutes = float(request.args.get('minutes', 60))
    except ValueError:
        return jsonify({'message': 'minutes is a number.'}), 400
    try:
        return jsonify(slow_control.get_manager().history(request.args.get('device', ''),
                                                          request.args.get('reading', ''), minutes))
    except SlowControlError as e:
        return _refused(e)


@bp.route('/slow_control/metrics', methods=['GET'])
@jwt_required_custom
def offered_metrics():
    """Every numeric reading, by the name it is stored under: for stats.csv
    and the alert rules."""
    return jsonify(slow_control.get_manager().metrics_offered())
