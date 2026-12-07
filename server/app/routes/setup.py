# app/routes/setup.py
"""
The setup guide (services/setup_guide.py) and demo mode (services/demo.py).

The guide's own routes only keep how far it got; what its steps change goes
through the routes of the Settings page. Administrators of the installation
only, reading included: nobody else is ever shown the guide.

Demo mode belongs to the experiment: everybody who can open it may ask
whether it is on (the pages say so on every screen), its administrators
switch it.
"""
import os

from flask import Blueprint, jsonify, request

from ..services import demo, setup_guide
from ..utils.jwt_utils import (current_account, experiment_admin_required,
                               installation_admin_required, jwt_required_custom)
from ..services.daq_manager import outside_start_and_stop

bp = Blueprint('setup', __name__)


@bp.errorhandler(setup_guide.GuideError)
@bp.errorhandler(demo.DemoError)
def _refusal(error):
    return jsonify({'message': str(error)}), 400


# ── The guide ────────────────────────────────────────────────────────────────

@bp.route('/setup/guide', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def get_guide():
    return jsonify(setup_guide.describe()), 200


@bp.route('/setup/guide', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_guide():
    account = current_account()
    setup_guide.update(request.get_json(silent=True), account.username if account else None)
    return jsonify(setup_guide.describe()), 200


@bp.route('/setup/storage', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def get_storage():
    """Where the data of this experiment go, and the room left there."""
    return jsonify(setup_guide.storage(os.getcwd())), 200


# ── Demo mode ────────────────────────────────────────────────────────────────

def _daq():
    from ..services.daq_manager import get_daq_manager
    return get_daq_manager(test_flag=demo.test_flag())


@bp.route('/experiment/demo', methods=['GET'])
@jwt_required_custom
def get_demo():
    return jsonify(demo.describe(_daq().get_boards())), 200


@bp.route('/experiment/demo', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
@outside_start_and_stop()
def set_demo():
    """Body: {"enabled": true|false}. Deletes nothing: the boards stay in the
    list and runs already taken stay marked as what they were."""
    body = request.get_json(silent=True)
    value = body.get('enabled') if isinstance(body, dict) else None
    if not isinstance(value, bool):
        raise demo.DemoError('enabled is true or false.')
    daq = _daq()
    if daq.is_running():
        return jsonify({'message': 'Stop the run first: demo mode is not switched during a run.'}), 409
    if value != demo.enabled():
        demo.set_enabled(value)
        # The current module follows: the simulated beam where none is
        # measured, and never a simulated beam outside demo mode.
        from . import current as current_routes
        current_routes.demo_mode_changed(value)
    return jsonify(demo.describe(daq.get_boards())), 200
