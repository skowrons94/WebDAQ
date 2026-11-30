# app/routes/site.py
"""The installation's own settings (services/site.py): name, modules, template."""
from flask import Blueprint, jsonify, request

from ..services import site
from ..utils.jwt_utils import installation_admin_required, jwt_required_custom

bp = Blueprint('site', __name__)


@bp.errorhandler(site.SiteError)
def _site_error(error):
    return jsonify({'message': str(error)}), 400


@bp.route('/site', methods=['GET'])
def get_site():
    """Public: the login page shows the name, and every page hides what is off."""
    settings = site.load()
    return jsonify({'name': settings['name'], 'modules': settings['modules']}), 200


@bp.route('/site/settings', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def get_settings():
    return jsonify(site.describe()), 200


@bp.route('/site/settings', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_settings():
    site.save(request.get_json(silent=True))
    return jsonify(site.describe()), 200


@bp.route('/site/template', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def save_template():
    """Make the running experiment's settings what a new experiment starts with."""
    files = site.save_template()
    return jsonify({'template': files}), 200


@bp.route('/site/template', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def clear_template():
    site.clear_template()
    return jsonify({'template': []}), 200
