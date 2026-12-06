"""GET /me/snoozes, PUT /me/snoozes/<key> {"minutes": 60}, DELETE /me/snoozes/<key>
(services/snoozes.py): the warnings this person has hidden for a while."""

from flask import Blueprint, jsonify, request

from ..services import snoozes
from ..utils.jwt_utils import current_account, jwt_required_custom

bp = Blueprint('snoozes', __name__)


def _me() -> str:
    user = current_account()
    return user.username if user is not None else ''


@bp.route('/me/snoozes', methods=['GET'])
@jwt_required_custom
def list_snoozes():
    return jsonify({'hidden': snoozes.active(_me()), 'choices_min': list(snoozes.CHOICES_MIN)}), 200


@bp.route('/me/snoozes/<path:key>', methods=['PUT'])
@jwt_required_custom
def set_snooze(key):
    body = request.get_json(silent=True) or {}
    try:
        return jsonify({'hidden': snoozes.hide(_me(), key, body.get('minutes'))}), 200
    except snoozes.SnoozeError as e:
        return jsonify({'message': str(e), 'error': str(e)}), 400


@bp.route('/me/snoozes/<path:key>', methods=['DELETE'])
@jwt_required_custom
def clear_snooze(key):
    return jsonify({'hidden': snoozes.show(_me(), key)}), 200
