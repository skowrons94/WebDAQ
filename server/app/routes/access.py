# app/routes/access.py
"""Who may open this experiment (services/experiment_access.py): Settings → Access."""
from flask import Blueprint, jsonify, request

from ..services import experiment_access
from ..utils.jwt_utils import current_account, experiment_admin_required, jwt_required_custom

bp = Blueprint('access', __name__)


@bp.errorhandler(experiment_access.AccessError)
def _access_error(error):
    return jsonify({'message': str(error)}), error.status


@bp.route('/experiment/access', methods=['GET'])
@jwt_required_custom
def get_access():
    """Whoever is in may see who else is. Someone who is not never gets here
    (utils/jwt_utils.py refuses them before any route)."""
    return jsonify(experiment_access.describe(current_account())), 200


@bp.route('/experiment/access', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def set_access():
    """Body: {"restricted": true|false, "members": {username: role}} — either or
    both; what is not given stays as it is."""
    user = current_account()
    state = experiment_access.save(request.get_json(silent=True), by=user)
    return jsonify(experiment_access.describe(user, state)), 200


# ── Asking to join (a restricted experiment) ────────────────────────────────

@bp.route('/experiment/access/request', methods=['GET'])
@jwt_required_custom
def get_my_request():
    """Whether this account has asked to join, and when."""
    return jsonify({'request': experiment_access.my_request(current_account())}), 200


@bp.route('/experiment/access/request', methods=['POST'])
@jwt_required_custom
def ask_to_join():
    """{"note": "who I am, why"}: ask the experiment's administrators to be let in."""
    body = request.get_json(silent=True) or {}
    return jsonify({'request': experiment_access.ask_to_join(current_account(), body.get('note'))}), 201


@bp.route('/experiment/access/request', methods=['DELETE'])
@jwt_required_custom
def withdraw_request():
    experiment_access.withdraw(current_account())
    return jsonify({'request': None}), 200


@bp.route('/experiment/access/requests/<username>', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def answer_request(username):
    """{"role": "viewer" | "operator" | "admin"} to take them in; {"role": null} to turn it down."""
    body = request.get_json(silent=True) or {}
    user = current_account()
    state = experiment_access.answer_request(username, body.get('role'), by=user)
    return jsonify(experiment_access.describe(user, state)), 200
