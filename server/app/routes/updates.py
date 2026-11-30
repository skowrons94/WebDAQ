# app/routes/updates.py
"""Whether a newer release exists (services/updates.py). Administrators only."""
from flask import Blueprint, jsonify

from ..services import updates
from ..utils.jwt_utils import installation_admin_required, jwt_required_custom

bp = Blueprint('updates', __name__)


@bp.route('/site/updates', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def get_updates():
    """What is known: asks nobody."""
    return jsonify(updates.status()), 200


@bp.route('/site/updates/check', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def check_updates():
    """Ask GitHub now. Refused while the check is switched off: an installation
    that said it contacts nobody does not, whoever presses the button."""
    if not updates.status()['enabled']:
        return jsonify({'message': 'The update check is switched off for this installation '
                                   '(Settings → Installation).'}), 409
    return jsonify(updates.check()), 200
