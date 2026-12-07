# app/routes/deposits.py
"""
Depositing runs in a data repository (services/deposits.py), and which
repository that is.

Who may do what: everybody who may open the experiment sees the deposits and
the DOIs they gave; everything else — the repository's address and token,
making a draft, sending, publishing, discarding — is for the experiment's
administrators, logged in as themselves. The whole blueprint is closed to API
tokens (utils/jwt_utils.py): a script does not publish.
"""

import logging

from flask import Blueprint, g, jsonify, request

from ..services import dataset, deposits, exports
from ..utils.jwt_utils import current_account, experiment_admin_required, jwt_required_custom

logger = logging.getLogger(__name__)

bp = Blueprint('deposits', __name__)


@bp.errorhandler(deposits.DepositError)
@bp.errorhandler(dataset.DatasetError)
@bp.errorhandler(exports.ExportError)
def _refused(error):
    return jsonify({'message': str(error)}), error.status


def _body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise deposits.DepositError('The request is a JSON object.')
    return data


def _about(identifier) -> dict:
    """Tell the audit trail which deposit this request is about."""
    deposit = deposits.get(identifier)
    g.audit_extra = {'title': deposit.get('title'), 'doi': deposit.get('doi'),
                     'where': deposit.get('base_url'), 'runs': len(deposit.get('runs') or [])}
    return deposit


# ── The repository ───────────────────────────────────────────────────────────

@bp.route('/repository', methods=['GET'])
@jwt_required_custom
@experiment_admin_required
def get_repository():
    """The repository of this experiment. The token is never sent back: only whether there is one."""
    return jsonify(deposits.public_settings())


@bp.route('/repository', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def set_repository():
    """Body: any of base_url, token, community, default_license, test."""
    saved = deposits.save_settings(_body())
    g.audit_extra = {'where': saved['base_url']}
    return jsonify(saved)


@bp.route('/repository/test', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def test_repository():
    """Ask the repository whether it accepts the token. Changes nothing, there or here."""
    return jsonify(deposits.test_connection())


# ── Deposits ─────────────────────────────────────────────────────────────────

@bp.route('/deposits', methods=['GET'])
@jwt_required_custom
def list_deposits():
    """The deposits of this experiment; ?run=41 for the ones a run is in."""
    run = request.args.get('run')
    if run not in (None, ''):
        try:
            number = int(run)
        except ValueError:
            raise deposits.DepositError('run must be a whole number, 0 or more.')
        return jsonify({'deposits': deposits.for_run(number)})
    return jsonify({'deposits': deposits.list_deposits()})


@bp.route('/deposits/prefill', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def prefill_deposit():
    """The form of a new deposit, filled in. Body: {"selection": …, "contents": […], "version_of": id}."""
    body = _body()
    return jsonify(deposits.prefill(body.get('selection'), body.get('contents'), body.get('version_of')))


@bp.route('/deposits', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def create_deposit():
    """
    Make a draft on the repository and start sending the runs. Body:
    {"selection": …, "contents": […], "form": {...}, "version_of": id}.
    Nothing is published.
    """
    body = _body()
    user = current_account()
    made = deposits.start(body.get('selection'), body.get('contents'), body.get('form'),
                          by=user.username if user is not None else None,
                          version_of=body.get('version_of'))
    g.audit_extra = {'title': made.get('title'), 'doi': made.get('doi'), 'where': made.get('base_url'),
                     'runs': len(made.get('runs') or [])}
    return jsonify({'deposit': made}), 202


@bp.route('/deposits/<identifier>', methods=['GET'])
@jwt_required_custom
def get_deposit(identifier):
    return jsonify({'deposit': deposits.public(deposits.get(identifier))})


@bp.route('/deposits/<identifier>/resume', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def resume_deposit(identifier):
    _about(identifier)
    return jsonify({'deposit': deposits.resume(identifier)}), 202


@bp.route('/deposits/<identifier>/stop', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def stop_deposit(identifier):
    _about(identifier)
    return jsonify({'deposit': deposits.stop(identifier)})


@bp.route('/deposits/<identifier>/refresh', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def refresh_deposit(identifier):
    """Ask the repository whether the draft was published or removed there."""
    _about(identifier)
    refreshed = deposits.refresh(identifier)
    g.audit_extra['now'] = refreshed.get('status')
    return jsonify({'deposit': refreshed})


@bp.route('/deposits/<identifier>/publish', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def publish_deposit(identifier):
    """Body: {"confirm": "publish"}. Cannot be undone."""
    _about(identifier)
    return jsonify({'deposit': deposits.publish(identifier, _body().get('confirm'))})


@bp.route('/deposits/<identifier>/discard', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def discard_deposit(identifier):
    _about(identifier)
    return jsonify({'deposit': deposits.discard(identifier)})


@bp.route('/deposits/<identifier>', methods=['DELETE'])
@jwt_required_custom
@experiment_admin_required
def delete_deposit(identifier):
    _about(identifier)
    deposits.remove(identifier)
    return jsonify({'deposits': deposits.list_deposits()})
