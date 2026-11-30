# app/routes/site.py
"""The installation's own settings (services/site.py): name, modules, template."""
from flask import Blueprint, jsonify, request, send_file

from ..services import site
from ..utils.jwt_utils import installation_admin_required, jwt_required_custom

bp = Blueprint('site', __name__)


@bp.errorhandler(site.SiteError)
def _site_error(error):
    return jsonify({'message': str(error)}), 400


@bp.route('/site', methods=['GET'])
def get_site():
    """Public: the login page shows the name, and every page hides what is off."""
    return jsonify(site.public()), 200


@bp.route('/site/logo', methods=['GET'])
def get_logo():
    """Public, like the name: the login page shows the laboratory's logo."""
    path, kind = site.logo_file()
    if not path:
        return jsonify({'message': 'This installation has no logo.'}), 404
    response = send_file(path, mimetype=site.LOGO_TYPES[kind], max_age=3600)
    # What was stored was checked (services/site.py); this is the second
    # lock: opened on its own, the file may run nothing, load nothing and is
    # not to be taken for anything but the image type it is sent as.
    response.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@bp.route('/site/logo', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_logo():
    """The image itself as the body, or a form upload under "file"."""
    # Refused by its announced length before it is read, and never read past
    # the limit: an upload here is small by definition.
    limit = site.LOGO_MAX_BYTES
    if request.content_length is not None and request.content_length > limit + 64 * 1024:
        raise site.SiteError(f'The logo is at most {limit // 1024} kB.')
    upload = request.files.get('file') if request.files else None
    data = upload.stream.read(limit + 1) if upload is not None else request.stream.read(limit + 1)
    site.save_logo(data)
    return jsonify(site.describe()), 200


@bp.route('/site/logo', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def delete_logo():
    site.delete_logo()
    return jsonify(site.describe()), 200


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
