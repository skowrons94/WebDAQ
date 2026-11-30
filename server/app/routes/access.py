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
