"""
The board routes: the board list and its changes, the boards' state during a
run (/experiment/..., on the blueprint 'experiment' that runs/routes.py adds
the run routes to: the audit trail names those endpoints so), and the
digitizer drivers (/daq/...): which there are, what a driver finds on its
links, and the settings of a board drawn from its driver's schema.

CAEN registers are under /digitizer (routes_caen.py), the SIS3316 under
/sis3316 (routes_sis3316.py). Installing a driver file is an installation
matter: routes/site.py.
"""

import logging

from flask import Blueprint, jsonify, request

from ..core.fields import SettingError, changed_settings, default_settings
from ..services import board_scanner, demo
from ..utils.jwt_utils import jwt_required_custom, experiment_admin_required
from .acquisition import get_acquisition, mixed_notice, run_refusal
from .drivers import registry
from .drivers.base import DriverError, changed_board_settings, guarded
from .manager import BoardConfigError, get_manager
from . import sync_chain
from .settings import is_running, needs_idle, not_during_transition

logger = logging.getLogger(__name__)

bp = Blueprint('daq', __name__)
experiment = Blueprint('experiment', __name__)


def daq_mgr():
    return get_manager(test_flag=demo.test_flag())


def run_acq():
    return get_acquisition(test_flag=demo.test_flag())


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
@not_during_transition
def scan(key):
    """What the driver finds without being told where."""
    info, refusal = _driver_or_refusal(key)
    if refusal:
        return refusal
    driver = info.driver
    if not driver.capabilities.scan or driver.pages:
        return jsonify({'message': f'{info.label} cannot look for boards by itself: '
                                   f'fill in how the board is reached.'}), 400
    if is_running():
        return jsonify({'message': 'A run is going: boards can be looked for once it has stopped.'}), 409
    try:
        found = guarded(driver.scan, driver.probe_timeout_s, 'scan') or []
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
@not_during_transition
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
        found = guarded(lambda: driver.probe(board), driver.probe_timeout_s, 'probe') or {}
    except Exception as e:
        return jsonify({'message': f'Nothing answered: {e}'}), 404
    return jsonify({'model': found.get('model'), 'serial': found.get('serial'),
                    'firmware': found.get('firmware'), 'channels': found.get('channels')}), 200


@bp.route('/daq/boards', methods=['GET'])
@jwt_required_custom
def list_boards():
    """The board list with, for each board, its driver: name, version, what
    it offers and which pages it has."""
    manager = daq_mgr()
    boards = manager.get_boards()
    described = []
    for board in boards:
        entry = dict(board)
        entry.update(registry.describe_board(board))
        described.append(entry)
    return jsonify({
        'boards': described,
        # Boards of different drivers share no clock: the run page says so.
        'mixed_drivers_notice': mixed_notice(boards),
        # Why a run would be refused as far as the drivers go, before Start is pressed.
        'problem': run_refusal(boards) if boards else None,
    }), 200


def _generic_board(board_id):
    """(board, driver info), or a refusal, for the settings drawn from a schema."""
    manager = daq_mgr()
    board = manager.get_board_info(board_id)
    if board is None:
        return None, None, (jsonify({'message': f'There is no board {board_id}.'}), 404)
    info = registry.get(registry.board_kind(board))
    if info is None or info.driver is None:
        return None, None, (jsonify({'message': registry.missing_reason(board)}), 409)
    if info.driver.pages:
        return None, None, (jsonify({'message': f'A {info.label} is set up under DAQ settings.'}), 409)
    return board, info, None


def _apply_changes(driver, board, changes, running: bool):
    """Check and store what a page sent, and tell the driver.

    Returns {'settings', 'applied', 'message'}: during a run a driver that
    cannot change settings online keeps taking data with the old ones, and the
    new ones wait in the file for the next start. SettingError refuses."""
    settings = changed_board_settings(driver, driver.load_settings(board), changes)
    driver.save_settings(board, settings)
    if running and not driver.capabilities.online_settings:
        return {'settings': settings, 'applied': False,
                'message': 'Saved. A run is going: the new settings apply from the next run.'}
    try:
        driver.settings_changed(board, settings)
    except DriverError as e:
        return {'settings': settings, 'applied': False, 'message': f'Saved, but not applied: {e}'}
    except Exception as e:
        logger.error(f'{driver.key}.settings_changed(board {board.get("id")}) failed: {e}', exc_info=True)
        return {'settings': settings, 'applied': False,
                'message': f'Saved, but the driver could not apply them: {e}'}
    return {'settings': settings, 'applied': True, 'message': ''}


def _settings_body(board, info):
    driver = info.driver
    return {
        'board': dict(board, **registry.describe_board(board)),
        'board_schema': [f.to_dict() for f in driver.board_schema],
        'channel_schema': [f.to_dict() for f in driver.channel_schema],
        'settings': driver.load_settings(board),
        'running': is_running(),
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
        result = _apply_changes(info.driver, board, request.get_json(silent=True), running=is_running())
    except SettingError as e:
        return jsonify({'message': str(e)}), 400
    body = _settings_body(board, info)
    body.update({'applied': result['applied'], 'message': result['message']})
    return jsonify(body), 200


# ── /experiment: the board list and the boards during a run ─────────────────

# Route for adding CAEN boards
@experiment.route("/experiment/add_board", methods=['POST'])
@jwt_required_custom
@needs_idle('the boards')
def add_caen():
    board_config = request.get_json()
    if not isinstance(board_config, dict):
        return jsonify({'message': 'The board to add is required.'}), 400
    if board_scanner.scanning():
        return jsonify({'message': 'A board scan is going: wait for it to finish, or cancel it.',
                        'code': 'scanning'}), 409

    try:
        added = daq_mgr().add_board(board_config)
    except BoardConfigError as e:
        # The configuration is wrong (e.g. a duplicate board ID) — tell the
        # operator exactly what to fix rather than reporting a connection error.
        return jsonify({'message': str(e)}), 409

    if added:
        return jsonify(daq_mgr().get_boards()), 200
    # A driver says why (no file at that path, nothing listening at that
    # address); the CAEN library only that it could not connect.
    reason = daq_mgr().last_add_error
    if isinstance(reason, str) and reason:
        if 'firmware' in reason:            # it answered: its firmware is not usable
            return jsonify({'message': reason}), 409
        return jsonify({'message': f'The board did not answer: {reason}'}), 404
    return jsonify({'message': 'Failed to connect to the board!'}), 404

# Route for removing a CAEN board
@experiment.route("/experiment/remove_board", methods=['POST'])
@jwt_required_custom
@needs_idle('the boards')
def remove_caen():
    body = request.get_json(silent=True) or {}
    if body.get("id") is None or isinstance(body["id"], (dict, list)):
        return jsonify({'message': 'The id of the board to remove is required.'}), 400
    board_id = str(body["id"])
    
    if daq_mgr().remove_board(board_id):
        return jsonify(daq_mgr().get_boards()), 200
    else:
        return jsonify({'message': 'Failed to remove board'}), 404

# ── Multi-board synchronisation ──────────────────────────────────────────────
# The boards can be started as a daisy chain so they share one time origin: the
# first board (lowest id) is the master and is started LAST by software, after
# every other board has been armed to wait for its RUN signal on S-IN/GPI.

@experiment.route("/experiment/get_sync_settings", methods=['GET'])
@jwt_required_custom
def get_sync_settings():
    """How the boards are synchronised, and what would stop the chain starting.

    The chain model and its checks live in boards/sync_chain.py, next to the
    explanation of how caendaq starts a synchronised run.
    """
    # The CAEN daisy chain: an SIS3316 is not part of it (it starts on its own).
    # Nor is a board of any other driver.
    status = sync_chain.chain_status([b for b in daq_mgr().get_boards()
                                      if registry.board_kind(b) == registry.CAEN])
    # Boards of different drivers share no clock: said wherever the
    # synchronisation is shown.
    status['mixed_drivers_notice'] = mixed_notice(daq_mgr().get_boards())
    return jsonify(status)


@experiment.route("/experiment/board_info", methods=['GET'])
@jwt_required_custom
def get_live_board_info():
    """Full CAEN board identity + acquisition registers for the current run.

    Only populated while a run is configured (that is when the digitizers are
    open); otherwise `boards` is empty and only the software versions are known."""
    boards = daq_mgr().get_boards()
    return jsonify({
        'boards': run_acq().board_info_all(),
        'software': run_acq().software_versions(boards if not run_acq().get_boards() else None),
        'sync_mode': run_acq().sync_mode(boards),
        'running': run_acq().is_running(),
        'mixed_drivers_notice': mixed_notice(boards),
    })


# Route for sending CAEN board
@experiment.route("/experiment/get_board_configuration", methods=['GET'])
@jwt_required_custom
def get_board_configuration():
    return jsonify(daq_mgr().get_boards())

@experiment.route('/experiment/file_bandwidth', methods=['GET'])
@jwt_required_custom
def get_file_bandwidth():
    return jsonify(daq_mgr().get_file_bandwidth())

@experiment.route('/experiment/stats', methods=['GET'])
@jwt_required_custom
def get_stats():
    """Live per-board / per-channel rates (event/pileup/lost/satu per second and
    file write rate) from the caendaq statistics collector."""
    return jsonify(run_acq().stats()), 200

@experiment.route('/experiment/rate_history', methods=['GET'])
@jwt_required_custom
def get_rate_history_route():
    """The rates of the whole run (kept after it stops, until the next one).
    ?since=<t>&generation=<g> returns only the newer points while the history
    has not been thinned since (generation unchanged)."""
    from ..services.rate_history import get_rate_history
    since = request.args.get('since', type=float)
    generation = request.args.get('generation', type=int)
    return jsonify(get_rate_history().snapshot(since, generation)), 200

@experiment.route('/experiment/board_diagnostics', methods=['GET'])
@jwt_required_custom
def get_board_diagnostics():
    """Every readout counter caendaq keeps per board this run (buffers, bytes,
    dropped blocks, comm errors, decoded events, FAIL aggregates), for the Board
    Health page. Empty between runs, since the counters live with the run."""
    return jsonify({
        'running': run_acq().is_running(),
        'boards': run_acq().board_diagnostics(),
        'fail_meaning': run_acq().board_fail_meaning(),
    }), 200

# Route to get board status information
@experiment.route("/experiment/get_board_status", methods=['GET'])
@jwt_required_custom
def get_board_status():
    """
    Get current status of all boards from the monitoring thread.
    Returns status information including whether boards have failed.
    """
    board_status = daq_mgr().get_board_status()
    return jsonify(board_status), 200

# Route to refresh all board connections
@experiment.route("/experiment/refresh_board_connections", methods=['POST'])
@jwt_required_custom
@not_during_transition
def refresh_board_connections():
    """
    Refresh all persistent digitizer connections.
    Useful when boards are not responding properly.
    """
    try:
        if is_running():
            return jsonify({'message': 'Cannot refresh board connections while DAQ is running'}), 400
        
        boards = daq_mgr().get_boards()
        if not boards:
            return jsonify({'message': 'No boards configured'}), 404
        
        refreshed_count = 0
        failed_boards = []
        
        # Refresh each board connection
        for board in boards:
            board_id = str(board['id'])
            if daq_mgr().refresh_board_connection(board_id):
                refreshed_count += 1
            else:
                failed_boards.append(board_id)
        
        if failed_boards:
            message = f'Refreshed {refreshed_count}/{len(boards)} board connections. Failed boards: {", ".join(failed_boards)}'
            return jsonify({'message': message, 'refreshed': refreshed_count, 'failed': failed_boards}), 207
        else:
            message = f'Successfully refreshed all {refreshed_count} board connections'
            return jsonify({'message': message, 'refreshed': refreshed_count}), 200
            
    except Exception as e:
        return jsonify({'message': f'Error refreshing board connections: {str(e)}'}), 500


@experiment.route("/experiment/reset_board", methods=['POST'])
@jwt_required_custom
@needs_idle('the boards')
def reset_board():
    """Reset board: its connection closed and reopened; a CAEN board also gets
    a software reset (its registers are written again at the next run start)."""
    board_id = str((request.get_json(silent=True) or {}).get('id', ''))
    if not any(str(b['id']) == board_id for b in daq_mgr().daq_state['boards']):
        return jsonify({'message': f'No board {board_id!r}'}), 404
    if daq_mgr().reset_board(board_id):
        return jsonify({'message': f'Board {board_id} reset'}), 200
    return jsonify({'message': f'Board {board_id} did not answer the reset'}), 500


# Auto-restart on board failure routes

@experiment.route("/experiment/get_auto_restart", methods=['GET'])
@jwt_required_custom
def get_auto_restart():
    """
    Get auto-restart on board failure setting.
    Returns whether auto-restart is enabled and the delay before restart.
    """
    return jsonify({
        'enabled': daq_mgr().get_auto_restart_enabled(),
        'delay': daq_mgr().get_auto_restart_delay(),
        'pending': daq_mgr().is_restart_pending(),
        'last_restart_info': daq_mgr().get_last_restart_info()
    }), 200


@experiment.route("/experiment/set_auto_restart", methods=['POST'])
@jwt_required_custom
def set_auto_restart():
    """
    Set auto-restart on board failure setting.
    Request body: { "enabled": bool, "delay": int (optional, default 30 seconds) }
    """
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'message': 'Send {"enabled": true or false, "delay": seconds}.'}), 400
    enabled = data.get('enabled', False)
    delay = data.get('delay', 30)
    # Checked before anything is saved: "false" as text must not switch it on,
    # and a bad delay must not leave the switch changed and the delay not.
    if not isinstance(enabled, bool):
        return jsonify({'message': 'enabled is true or false.'}), 400
    if delay is not None and (isinstance(delay, bool) or not isinstance(delay, (int, float))
                              or delay != delay or not 5 <= delay <= 3600):
        return jsonify({'message': 'The delay is a number of seconds from 5 to 3600.'}), 400

    daq_mgr().set_auto_restart_enabled(enabled)
    if delay is not None:
        daq_mgr().set_auto_restart_delay(int(delay))

    return jsonify({
        'message': f'Auto-restart {"enabled" if enabled else "disabled"}',
        'enabled': daq_mgr().get_auto_restart_enabled(),
        'delay': daq_mgr().get_auto_restart_delay()
    }), 200


@experiment.route("/experiment/get_restart_status", methods=['GET'])
@jwt_required_custom
def get_restart_status():
    """
    Get current restart status.
    Returns whether a restart is pending and info about the last restart.
    """
    return jsonify({
        'pending': daq_mgr().is_restart_pending(),
        'last_restart_info': daq_mgr().get_last_restart_info()
    }), 200


# Telegram notification routes

@experiment.route("/experiment/get_telegram_settings", methods=['GET'])
@jwt_required_custom
def get_telegram_settings():
    """
    Get current Telegram notification settings.
    Returns enabled status, masked bot token, and chat ID.
    """
    settings = daq_mgr().get_telegram_settings()
    return jsonify(settings), 200


@experiment.route("/experiment/set_telegram_settings", methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_telegram_settings():
    """
    Update Telegram notification settings.
    Request body: { "enabled": bool, "bot_token": string, "chat_id": string }
    All fields are optional - only provided fields will be updated.
    """
    data = request.get_json(silent=True) or {}
    enabled = data.get('enabled')
    bot_token = data.get('bot_token')
    chat_id = data.get('chat_id')

    daq_mgr().set_telegram_settings(enabled=enabled, bot_token=bot_token, chat_id=chat_id)

    return jsonify({
        'message': 'Telegram settings updated',
        'settings': daq_mgr().get_telegram_settings()
    }), 200


@experiment.route("/experiment/test_telegram", methods=['POST'])
@jwt_required_custom
def test_telegram():
    """
    Send a test message to verify Telegram configuration.
    """
    result = daq_mgr().test_telegram_connection()
    status_code = 200 if result['success'] else 400
    return jsonify(result), status_code


@experiment.route("/experiment/confirm_boards", methods=['POST'])
@jwt_required_custom
@needs_idle('the boards')
def confirm_boards():
    """The boards rebuilt from their register files (after a damaged settings
    file) were checked on the Boards page: runs may start again."""
    return jsonify({'confirmed': daq_mgr().confirm_boards()}), 200
