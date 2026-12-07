"""
Routes about digitizer drivers (app/hardware/daq): which there are, what a
driver finds on its links, and the settings of a board that is drawn from its
driver's schema.

Adding and removing a board stay where they were (/experiment/add_board with
a "driver" and its "connection"); CAEN registers stay under /digitizer and the
SIS3316 under /sis3316. Installing a driver file is an installation matter:
routes/site.py.
"""

import logging

from flask import Blueprint, jsonify, request

from ..hardware.current.base import SettingError, changed_settings, default_settings
from ..hardware.daq import registry
from ..services import demo, driver_runs
from ..services.daq_manager import get_daq_manager
from ..utils.jwt_utils import jwt_required_custom
from ..services.daq_manager import outside_start_and_stop

logger = logging.getLogger(__name__)

bp = Blueprint('daq', __name__)


def _manager():
    return get_daq_manager(test_flag=demo.test_flag())


def _driver_or_refusal(key):
    info = registry.get(key)
    if info is None or info.driver is None:
        reason = registry.why_unavailable(key)
        message = (f'The driver "{key}" could not be loaded: {reason}' if reason
                   else f'There is no driver called "{key}".')
        return None, (jsonify({'message': message}), 404)
    return info, None


@bp.route('/daq/drivers', methods=['GET'])
@jwt_required_custom
def list_drivers():
    """Every driver: built in, added, and what could not be loaded (with the reason)."""
    described = []
    for info in registry.drivers():
        entry = info.describe()
        # The demo source is offered only while the experiment is in demo
        # mode, and then alone (services/demo.py).
        entry['offered'] = bool(info.available and (
            demo.enabled() if entry.get('demo_only') else (not demo.enabled() or demo.test_flag())))
        described.append(entry)
    return jsonify({'drivers': described, 'plugins_dir': registry.plugins_dir(),
                    'demo': demo.enabled()}), 200


@bp.route('/daq/drivers/<key>/scan', methods=['POST'])
@jwt_required_custom
@outside_start_and_stop()
def scan(key):
    """What the driver finds without being told where."""
    info, refusal = _driver_or_refusal(key)
    if refusal:
        return refusal
    driver = info.driver
    if not driver.capabilities.scan or driver.pages:
        return jsonify({'message': f'{info.label} cannot look for boards by itself: '
                                   f'fill in how the board is reached.'}), 400
    if _manager().is_running():
        return jsonify({'message': 'A run is going: boards can be looked for once it has stopped.'}), 409
    try:
        found = driver_runs.guarded(driver.scan, driver.probe_timeout_s, 'scan') or []
    except Exception as e:
        return jsonify({'message': f'{info.label} could not look for boards: {e}'}), 502
    cleaned = []
    for entry in found if isinstance(found, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get('connection'), dict):
            cleaned.append({'label': str(entry.get('label') or entry.get('model') or 'Board'),
                            'connection': entry['connection'],
                            'model': entry.get('model'), 'serial': entry.get('serial'),
                            'channels': entry.get('channels')})
    return jsonify({'found': cleaned}), 200


@bp.route('/daq/drivers/<key>/probe', methods=['POST'])
@jwt_required_custom
@outside_start_and_stop()
def probe(key):
    """Ask the driver what is at an address, without adding it."""
    info, refusal = _driver_or_refusal(key)
    if refusal:
        return refusal
    driver = info.driver
    if driver.pages:
        return jsonify({'message': f'{info.label} boards are checked on their own form.'}), 400
    body = request.get_json(silent=True) or {}
    try:
        connection = changed_settings(driver.connection_schema, default_settings(driver.connection_schema),
                                      body.get('connection') or {})
    except SettingError as e:
        return jsonify({'message': str(e)}), 400
    board = {'id': -1, 'driver': key, 'connection': connection}
    try:
        found = driver_runs.guarded(lambda: driver.probe(board), driver.probe_timeout_s, 'probe') or {}
    except Exception as e:
        return jsonify({'message': f'Nothing answered: {e}'}), 404
    return jsonify({'model': found.get('model'), 'serial': found.get('serial'),
                    'firmware': found.get('firmware'), 'channels': found.get('channels')}), 200


@bp.route('/daq/boards', methods=['GET'])
@jwt_required_custom
def list_boards():
    """The board list with, for each board, its driver: name, version, what
    it offers and which pages it has."""
    manager = _manager()
    boards = manager.get_boards()
    described = []
    for board in boards:
        entry = dict(board)
        entry.update(registry.describe_board(board))
        described.append(entry)
    return jsonify({
        'boards': described,
        # Boards of different drivers share no clock: the run page says so.
        'mixed_drivers_notice': driver_runs.mixed_notice(boards),
        # Why a run would be refused as far as the drivers go, before Start is pressed.
        'problem': driver_runs.run_refusal(boards) if boards else None,
    }), 200


def _generic_board(board_id):
    """(board, driver info), or a refusal, for the settings drawn from a schema."""
    manager = _manager()
    board = manager.find_board_with_id(board_id)
    if board is None:
        return None, None, (jsonify({'message': f'There is no board {board_id}.'}), 404)
    key = registry.driver_key(board)
    info = registry.get(key)
    if info is None or info.driver is None:
        return None, None, (jsonify({'message': registry.missing_reason(board)}), 409)
    if info.driver.pages:
        return None, None, (jsonify({'message': f'A {info.label} is set up under DAQ settings.'}), 409)
    return board, info, None


def _settings_body(board, info):
    driver = info.driver
    manager = _manager()
    return {
        'board': dict(board, **registry.describe_board(board)),
        'board_schema': [f.to_dict() for f in driver.board_schema],
        'channel_schema': [f.to_dict() for f in driver.channel_schema],
        'settings': driver_runs.load_settings(driver, board),
        'running': bool(manager.is_running()),
        'online': bool(driver.capabilities.online_settings),
        'data_formats': [f.describe() for f in driver.data_formats],
    }


@bp.route('/daq/boards/<board_id>/settings', methods=['GET'])
@jwt_required_custom
def get_board_settings(board_id):
    board, info, refusal = _generic_board(board_id)
    if refusal:
        return refusal
    return jsonify(_settings_body(board, info)), 200


@bp.route('/daq/boards/<board_id>/settings', methods=['PUT'])
@jwt_required_custom
def set_board_settings(board_id):
    """Change settings: {'board': {key: value}, 'channels': {"<n>": {key: value}}}.
    All or nothing; the answer says whether they are in effect already."""
    board, info, refusal = _generic_board(board_id)
    if refusal:
        return refusal
    try:
        result = driver_runs.apply_changes(info.driver, board, request.get_json(silent=True),
                                           running=bool(_manager().is_running()))
    except SettingError as e:
        return jsonify({'message': str(e)}), 400
    body = _settings_body(board, info)
    body.update({'applied': result['applied'], 'message': result['message']})
    return jsonify(body), 200
