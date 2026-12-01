# app/routes/updates.py
"""
Whether a newer release exists (services/updates.py), and installing one
(services/update_install.py). Administrators of the installation only, and
closed to API tokens as a whole (utils/jwt_utils.py): installing a version is
a person's decision.
"""
from flask import Blueprint, current_app, jsonify, request

from ..services import update_install, updates
from ..utils.jwt_utils import current_account, installation_admin_required, jwt_required_custom

bp = Blueprint('updates', __name__)

# More than any release; what is larger is not read at all.
MAX_UPLOAD_BYTES = update_install.MAX_DOWNLOAD_BYTES


@bp.errorhandler(update_install.UpdateRefused)
def _refused(error):
    return jsonify({'message': error.message}), error.status


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _status(status=None) -> dict:
    status = dict(status if status is not None else updates.status())
    status['install'] = update_install.describe(status)
    return status


def _database():
    from ..services import backup
    return backup.database_path(current_app.config.get('SQLALCHEMY_DATABASE_URI'))


@bp.route('/site/updates', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def get_updates():
    """What is known: asks nobody."""
    return jsonify(_status()), 200


@bp.route('/site/updates/check', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def check_updates():
    """Ask GitHub now. Refused while the check is switched off: an installation
    that said it contacts nobody does not, whoever presses the button."""
    if not updates.status()['enabled']:
        return jsonify({'message': 'The update check is switched off for this installation '
                                   '(Settings → Installation).'}), 409
    return jsonify(_status(updates.check())), 200


@bp.route('/site/updates/settings', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_update_settings():
    """The channel, a pinned version, how long a new version has to come up."""
    update_install.save_settings(request.get_json(silent=True))
    return jsonify(_status()), 200


@bp.route('/site/updates/install', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def install_update():
    """Download (unless it is unpacked already), check, back up, switch: the
    server restarts at the end. The page follows `install.job`."""
    update_install.start_install(_body().get('version'), by=current_account().username,
                                 database=_database())
    return jsonify(_status()), 202


@bp.route('/site/updates/upload', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def upload_update():
    """A release brought as files (no way out of the laboratory network): the
    archive for this computer and the SHA256SUMS of its release, optionally
    SHA256SUMS.sig. Checked and unpacked; installing is the step after."""
    if request.content_length is not None and request.content_length > MAX_UPLOAD_BYTES:
        return jsonify({'message': 'That is larger than any release of WebDAQ.'}), 413
    files = request.files if request.files else {}
    archive, sums, signature = files.get('file'), files.get('sums'), files.get('signature')
    if archive is None or not archive.filename:
        return jsonify({'message': 'Send the release file as "file" and its SHA256SUMS as "sums".'}), 400
    small = update_install.MAX_SMALL_FILE_BYTES
    result = update_install.receive_upload(
        archive.save, archive.filename.replace('\\', '/').rsplit('/', 1)[-1],
        sums.read(small) if sums is not None else None,
        signature.read(small) if signature is not None else None)
    return jsonify(dict(_status(), uploaded=result)), 200


@bp.route('/site/updates/go-back', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def go_back():
    """Switch to the version that was in use before the last update: the server restarts."""
    result = update_install.go_back(by=current_account().username)
    return jsonify(dict(_status(), going_back=result)), 202


@bp.route('/site/updates/schedule', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_schedule():
    """Install this version at a chosen time, if no run is going then."""
    data = _body()
    update_install.set_schedule(data.get('version'), data.get('at'), by=current_account().username)
    return jsonify(_status()), 200


@bp.route('/site/updates/schedule', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def delete_schedule():
    update_install.clear_schedule()
    return jsonify(_status()), 200
