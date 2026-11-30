# app/routes/backup.py
"""
Backups of the running experiment (services/backup.py): the list, one made
now, downloading one, removing one made by hand.

Administrators only, reading included: an archive holds the logbook and bot
passwords of conf/. There is no restore here on purpose — it is done from a
terminal, into a new directory (scripts/backup.py), never over the experiment
the server is running.
"""
import os

from flask import Blueprint, current_app, jsonify, request, send_file

from ..services import backup
from ..utils.jwt_utils import installation_admin_required, jwt_required_custom

bp = Blueprint('backup', __name__)


@bp.errorhandler(backup.BackupNotFound)
def _not_found(error):
    return jsonify({'message': str(error)}), 404


@bp.errorhandler(backup.BackupError)
def _backup_error(error):
    return jsonify({'message': str(error)}), 400


def _database():
    return backup.database_path(current_app.config.get('SQLALCHEMY_DATABASE_URI'))


def _trends_bytes():
    from ..services import metric_store
    try:
        return os.path.getsize(metric_store.FILE_NAME)
    except OSError:
        return None


@bp.route('/backups', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def list_backups():
    return jsonify({
        'backups': backup.list_backups(),
        'directory': backup.backups_dir(),
        'experiment': os.path.basename(os.getcwd()),
        'keep_automatic': backup.KEEP_AUTOMATIC,
        # Whether the daily archive is made (conf/backup.json).
        'automatic': backup.automatic_enabled(),
        'record_max_bytes': backup.RECORD_MAX_BYTES,
        # How large the trends are now, for the "include trends" box (null:
        # this experiment has no built-in store).
        'trends_bytes': _trends_bytes(),
    }), 200


@bp.route('/backups/settings', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_backup_settings():
    """Body: {"automatic": true|false}: whether an archive is made every day."""
    body = request.get_json(silent=True)
    value = backup.set_automatic(body.get('automatic') if isinstance(body, dict) else None)
    return jsonify({'automatic': value}), 200


@bp.route('/backups', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def create_backup():
    """Body (optional): {"with_credentials": false} for an archive without the
    passwords, {"with_trends": true} to add the built-in store of rates and
    trends (large; left out otherwise)."""
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise backup.BackupError('The request is an object, or empty.')
    made = backup.create(database=_database(), kind='manual',
                         with_credentials=body.get('with_credentials', True),
                         with_trends=body.get('with_trends', False))
    return jsonify({'backup': made}), 201


@bp.route('/backups/<name>', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def download_backup(name):
    return send_file(backup.path_of(name), mimetype='application/zip', as_attachment=True,
                     download_name=f'{os.path.basename(os.getcwd()) or "experiment"}-{name}')


@bp.route('/backups/<name>', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def delete_backup(name):
    backup.delete(name)
    return jsonify({'backups': backup.list_backups()}), 200
