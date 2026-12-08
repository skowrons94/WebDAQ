# app/routes/experiment.py
# The board and experiment routes under /experiment/. The run routes are in
# runs/routes.py, on the same blueprint (endpoint names 'experiment.*').
import logging

from flask import request, jsonify

from ..utils.jwt_utils import jwt_required_custom, experiment_admin_required
from ..services import run_fields
from ..services import experiment_info
from ..services.daq_manager import BoardConfigError
from ..services import sync_chain
from ..services import driver_runs
from ..hardware.daq import registry as daq_drivers
from ..runs import controller as run_controller
from ..runs.routes import bp
from ..runs.state import is_running, needs_idle, not_during_transition

logger = logging.getLogger(__name__)

daq_mgr = run_controller.daq_mgr
caen_acq = run_controller.caen_acq


def _scanning():
    """A board scan opens boards one after another: no board is added meanwhile."""
    if run_controller._scanning():
        return jsonify({'message': 'A board scan is going: wait for it to finish, or cancel it.',
                        'code': 'scanning'}), 409
    return None


@bp.route("/experiment/run_fields", methods=['GET'])
@jwt_required_custom
def get_run_fields():
    """The run parameters and run types of this experiment (services/run_fields.py)."""
    return jsonify({**run_fields.load_all(), 'types': list(run_fields.TYPES)}), 200


@bp.route("/experiment/run_fields", methods=['PUT'])
@jwt_required_custom
def set_run_fields():
    """Replace `fields`, `run_types`, or both. Runs already taken keep what they recorded."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not ({'fields', 'run_types'} & set(data)):
        return jsonify({'message': 'Give fields, run_types, or both.'}), 400
    try:
        saved = run_fields.save(fields=data.get('fields'), run_types=data.get('run_types'))
    except run_fields.RunFieldError as e:
        return jsonify({'message': str(e)}), 400
    return jsonify({**saved, 'types': list(run_fields.TYPES)}), 200


@bp.route("/experiment/info", methods=['GET'])
@jwt_required_custom
def get_experiment_info():
    """What this experiment says about itself, with its identifier (services/experiment_info.py)."""
    return jsonify(experiment_info.public(experiment_info.load())), 200


@bp.route("/experiment/info", methods=['PUT'])
@jwt_required_custom
def set_experiment_info():
    """Change the fields given; the others, and the identifier, stay."""
    try:
        saved = experiment_info.save(request.get_json(silent=True))
    except experiment_info.ExperimentInfoError as e:
        return jsonify({'message': str(e)}), 400
    return jsonify(experiment_info.public(saved)), 200


# Route for adding CAEN boards
@bp.route("/experiment/add_board", methods=['POST'])
@jwt_required_custom
@needs_idle('the boards')
def add_caen():
    board_config = request.get_json()
    if not isinstance(board_config, dict):
        return jsonify({'message': 'The board to add is required.'}), 400
    refused = _scanning()
    if refused:
        return refused

    try:
        added = daq_mgr.add_board(board_config)
    except BoardConfigError as e:
        # The configuration is wrong (e.g. a duplicate board ID) — tell the
        # operator exactly what to fix rather than reporting a connection error.
        return jsonify({'message': str(e)}), 409

    if added:
        return jsonify(daq_mgr.get_boards()), 200
    # A driver says why (no file at that path, nothing listening at that
    # address); the CAEN library only that it could not connect.
    reason = getattr(daq_mgr, 'last_add_error', None)
    if isinstance(reason, str) and reason:
        if 'firmware' in reason:            # it answered: its firmware is not usable
            return jsonify({'message': reason}), 409
        return jsonify({'message': f'The board did not answer: {reason}'}), 404
    return jsonify({'message': 'Failed to connect to the board!'}), 404

# Route for removing a CAEN board
@bp.route("/experiment/remove_board", methods=['POST'])
@jwt_required_custom
@needs_idle('the boards')
def remove_caen():
    body = request.get_json(silent=True) or {}
    if body.get("id") is None or isinstance(body["id"], (dict, list)):
        return jsonify({'message': 'The id of the board to remove is required.'}), 400
    board_id = str(body["id"])
    
    if daq_mgr.remove_board(board_id):
        return jsonify(daq_mgr.get_boards()), 200
    else:
        return jsonify({'message': 'Failed to remove board'}), 404

# ── Multi-board synchronisation ──────────────────────────────────────────────
# The boards can be started as a daisy chain so they share one time origin: the
# first board (lowest id) is the master and is started LAST by software, after
# every other board has been armed to wait for its RUN signal on S-IN/GPI.

@bp.route("/experiment/get_sync_settings", methods=['GET'])
@jwt_required_custom
def get_sync_settings():
    """How the boards are synchronised, and what would stop the chain starting.

    The chain model and its checks live in services/sync_chain.py, next to the
    explanation of how caendaq starts a synchronised run.
    """
    # The CAEN daisy chain: an SIS3316 is not part of it (it starts on its own).
    # Nor is a board of any other driver.
    status = sync_chain.chain_status([b for b in daq_mgr.get_boards()
                                      if daq_drivers.driver_key(b) == daq_drivers.CAEN])
    # Boards of different drivers share no clock: said wherever the
    # synchronisation is shown.
    status['mixed_drivers_notice'] = driver_runs.mixed_notice(daq_mgr.get_boards())
    return jsonify(status)


@bp.route("/experiment/board_info", methods=['GET'])
@jwt_required_custom
def get_live_board_info():
    """Full CAEN board identity + acquisition registers for the current run.

    Only populated while a run is configured (that is when the digitizers are
    open); otherwise `boards` is empty and only the software versions are known."""
    return jsonify({
        'boards': caen_acq.board_info_all(),
        'software': caen_acq.software_versions(),
        'sync_mode': caen_acq.sync_mode(daq_mgr.get_boards()),
        'running': caen_acq.is_running(),
        'mixed_drivers_notice': driver_runs.mixed_notice(daq_mgr.get_boards()),
    })


# Route for sending CAEN board
@bp.route("/experiment/get_board_configuration", methods=['GET'])
@jwt_required_custom
def get_board_configuration():
    return jsonify(daq_mgr.get_boards())

@bp.route('/experiment/file_bandwidth', methods=['GET'])
@jwt_required_custom
def get_file_bandwidth():
    return jsonify(daq_mgr.get_file_bandwidth())

@bp.route('/experiment/stats', methods=['GET'])
@jwt_required_custom
def get_stats():
    """Live per-board / per-channel rates (event/pileup/lost/satu per second and
    file write rate) from the caendaq statistics collector."""
    return jsonify(caen_acq.stats()), 200

@bp.route('/experiment/rate_history', methods=['GET'])
@jwt_required_custom
def get_rate_history_route():
    """The rates of the whole run (kept after it stops, until the next one).
    ?since=<t>&generation=<g> returns only the newer points while the history
    has not been thinned since (generation unchanged)."""
    from ..services.rate_history import get_rate_history
    since = request.args.get('since', type=float)
    generation = request.args.get('generation', type=int)
    return jsonify(get_rate_history().snapshot(since, generation)), 200

@bp.route('/experiment/board_diagnostics', methods=['GET'])
@jwt_required_custom
def get_board_diagnostics():
    """Every readout counter caendaq keeps per board this run (buffers, bytes,
    dropped blocks, comm errors, decoded events, FAIL aggregates), for the Board
    Health page. Empty between runs, since the counters live with the run."""
    return jsonify({
        'running': caen_acq.is_running(),
        'boards': caen_acq.board_diagnostics(),
        'fail_meaning': caen_acq.board_fail_meaning(),
    }), 200

# Route to get board status information
@bp.route("/experiment/get_board_status", methods=['GET'])
@jwt_required_custom
def get_board_status():
    """
    Get current status of all boards from the monitoring thread.
    Returns status information including whether boards have failed.
    """
    board_status = daq_mgr.get_board_status()
    return jsonify(board_status), 200

# Route to refresh all board connections
@bp.route("/experiment/refresh_board_connections", methods=['POST'])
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
        
        boards = daq_mgr.get_boards()
        if not boards:
            return jsonify({'message': 'No boards configured'}), 404
        
        refreshed_count = 0
        failed_boards = []
        
        # Refresh each board connection
        for board in boards:
            board_id = str(board['id'])
            if daq_mgr.refresh_board_connection(board_id):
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


# Auto-restart on board failure routes

@bp.route("/experiment/get_auto_restart", methods=['GET'])
@jwt_required_custom
def get_auto_restart():
    """
    Get auto-restart on board failure setting.
    Returns whether auto-restart is enabled and the delay before restart.
    """
    return jsonify({
        'enabled': daq_mgr.get_auto_restart_enabled(),
        'delay': daq_mgr.get_auto_restart_delay(),
        'pending': daq_mgr.is_restart_pending(),
        'last_restart_info': daq_mgr.get_last_restart_info()
    }), 200


@bp.route("/experiment/set_auto_restart", methods=['POST'])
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

    daq_mgr.set_auto_restart_enabled(enabled)
    if delay is not None:
        daq_mgr.set_auto_restart_delay(int(delay))

    return jsonify({
        'message': f'Auto-restart {"enabled" if enabled else "disabled"}',
        'enabled': daq_mgr.get_auto_restart_enabled(),
        'delay': daq_mgr.get_auto_restart_delay()
    }), 200


@bp.route("/experiment/get_restart_status", methods=['GET'])
@jwt_required_custom
def get_restart_status():
    """
    Get current restart status.
    Returns whether a restart is pending and info about the last restart.
    """
    return jsonify({
        'pending': daq_mgr.is_restart_pending(),
        'last_restart_info': daq_mgr.get_last_restart_info()
    }), 200


# Telegram notification routes

@bp.route("/experiment/get_telegram_settings", methods=['GET'])
@jwt_required_custom
def get_telegram_settings():
    """
    Get current Telegram notification settings.
    Returns enabled status, masked bot token, and chat ID.
    """
    settings = daq_mgr.get_telegram_settings()
    return jsonify(settings), 200


@bp.route("/experiment/set_telegram_settings", methods=['POST'])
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

    daq_mgr.set_telegram_settings(enabled=enabled, bot_token=bot_token, chat_id=chat_id)

    return jsonify({
        'message': 'Telegram settings updated',
        'settings': daq_mgr.get_telegram_settings()
    }), 200


@bp.route("/experiment/test_telegram", methods=['POST'])
@jwt_required_custom
def test_telegram():
    """
    Send a test message to verify Telegram configuration.
    """
    result = daq_mgr.test_telegram_connection()
    status_code = 200 if result['success'] else 400
    return jsonify(result), status_code


@bp.route("/experiment/confirm_boards", methods=['POST'])
@jwt_required_custom
@needs_idle('the boards')
def confirm_boards():
    """The boards rebuilt from their register files (after a damaged settings
    file) were checked on the Boards page: runs may start again."""
    return jsonify({'confirmed': daq_mgr.confirm_boards()}), 200
