# app/routes/diagnostics.py
"""
The System page: what is wrong and what to do (services/diagnostics.py), and
the support bundle an administrator sends when help is needed
(services/support_bundle.py).

    GET  /diagnostics                 the report; fuller for administrators
    GET  /diagnostics/summary         for the header: is anything red
    PUT  /diagnostics/settings        the free space below which the disk is a warning
    POST /diagnostics/database-check  ask SQLite whether the databases are sound
    GET  /diagnostics/bundle          what a bundle would hold, before the download
    POST /diagnostics/bundle          the bundle (administrators of the installation)
    GET  /diagnostics/restart         whether the server can be restarted from here
    POST /diagnostics/restart         restart it (administrators of the installation)

Every session may read the report: a viewer following a run should see that
the disk is filling too. The log lines in it are for operators, as the server
log is elsewhere; paths and addresses are for administrators.
"""
import io
import os

from flask import Blueprint, g, jsonify, request, send_file

from ..services import diagnostics, server_restart, support_bundle
from ..utils.jwt_utils import (current_token, experiment_admin_required, has_experiment_role,
                               installation_admin_required, is_installation_admin,
                               jwt_required_custom)

bp = Blueprint('diagnostics', __name__)


@bp.errorhandler(diagnostics.DiagnosticsError)
def _refusal(error):
    return jsonify({'message': str(error)}), 400


def _is_admin() -> bool:
    return bool(is_installation_admin() or has_experiment_role('admin'))


def _reads_the_log() -> bool:
    """Operators and administrators, with a session: the server log is not
    handed to a script's token anywhere else either (routes/ui.py)."""
    return bool(has_experiment_role('operator')) and current_token() is None


def _browser_ms():
    """?now=<milliseconds since 1970 on the asking computer>, or None."""
    try:
        value = float(request.args.get('now', ''))
    except ValueError:
        return None
    # Anything else is not a clock (and nan compares with nothing).
    return value if 0 < value < 1e14 else None


@bp.route('/diagnostics', methods=['GET'])
@jwt_required_custom
def get_report():
    full = diagnostics.report(fresh=request.args.get('fresh') == '1')
    return jsonify(diagnostics.for_reader(full, admin=_is_admin(), operator=_reads_the_log(),
                                          browser_ms=_browser_ms())), 200


@bp.route('/diagnostics/summary', methods=['GET'])
@jwt_required_custom
def get_summary():
    return jsonify(diagnostics.summary(diagnostics.report())), 200


@bp.route('/diagnostics/settings', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def set_settings():
    """Body: {"disk_warning_gb": 20}."""
    return jsonify(diagnostics.save_settings(request.get_json(silent=True))), 200


@bp.route('/diagnostics/database-check', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def check_databases():
    """Reads every page of the run database (and, quickly, of the store of
    rates and trends): seconds for a large one. Changes nothing."""
    results = []
    for name, path, quick in diagnostics.databases(with_accounts=is_installation_admin()):
        result = diagnostics.integrity_check(path, quick=quick)
        results.append({'name': name, 'ok': result['ok'], 'message': result['message'],
                        'seconds': result['seconds'], 'checked_at': result['checked_at']})
    return jsonify({'databases': results}), 200


@bp.route('/diagnostics/bundle', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def bundle_contents():
    return jsonify(support_bundle.plan()), 200


@bp.route('/diagnostics/bundle', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def make_bundle():
    """A POST, so that it is in the audit trail: a file with the settings of
    the installation left it, and who took it is worth knowing."""
    full = diagnostics.for_reader(diagnostics.report(fresh=True), admin=True, operator=True,
                                  browser_ms=_browser_ms())
    data, _manifest = support_bundle.build_bytes(report=full, live=True)
    return send_file(io.BytesIO(data), mimetype='application/zip', as_attachment=True,
                     download_name=support_bundle.file_name(os.path.basename(os.getcwd())))


# ── Restart server ───────────────────────────────────────────────────────────
# The pages neither start nor stop the DAQ server: it runs as a service. What
# an administrator can ask from a browser is a restart, and only where the
# server knows that something starts it again (services/server_restart.py).

def _run_going() -> bool:
    from ..runs import controller as run_controller, state as run_state
    return bool(run_state.is_running() or run_controller.caen_acq.is_running())


@bp.route('/diagnostics/restart', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def restart_state():
    return jsonify({**server_restart.state(), 'run_going': _run_going()}), 200


@bp.route('/diagnostics/restart', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def restart_server():
    """
    Body: {"confirm_run": true} to restart although a run is going — the run
    is closed properly first, as by any clean stop. The server answers, stops
    and is started again by its supervisor; sessions stay valid.
    """
    from ..runs.state import run_lock
    _run_lock = run_lock()
    body = request.get_json(silent=True)
    confirmed = isinstance(body, dict) and body.get('confirm_run') is True
    # Held from the check until the server is gone, so that no run is started
    # in a server that is about to stop.
    if not _run_lock.acquire(blocking=False):
        return jsonify({'message': 'A run is being started or stopped. Try again in a moment.',
                        'code': 'busy'}), 409
    try:
        going = _run_going()
        server_restart.request(run_going=going, confirmed=confirmed, on_failure=_run_lock.release)
    except server_restart.RestartRefused as refused:
        _run_lock.release()
        return jsonify({'message': str(refused), 'code': refused.code}), 409
    except Exception:
        _run_lock.release()
        raise
    if going:
        g.audit_extra = {'during_run': 'yes'}
    from flask import current_app
    from ..utils.jwt_utils import current_account
    current_app.logger.warning(f'The DAQ server is being restarted from the System page by '
                               f'{current_account().username}' + (' during a run' if going else ''))
    return jsonify({'restarting': True, 'during_run': going}), 202
