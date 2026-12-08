# app/routes/experiments.py
"""
The experiments of this installation (services/experiments.py): the list, a
new one, archiving, and opening another — Settings → Installation, for
administrators of the installation. What the header needs, the name of the one
that is open, is for everyone who may open it.
"""
from flask import Blueprint, jsonify, request

from ..services import experiments
from ..utils.jwt_utils import current_account, installation_admin_required, jwt_required_custom

bp = Blueprint('experiments', __name__)


@bp.errorhandler(experiments.ExperimentError)
def _refused(error):
    return jsonify({'message': str(error)}), error.status


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.route('/experiments/current', methods=['GET'])
@jwt_required_custom
def current_experiment():
    """Which experiment this server is running. Also what a page asks while it
    waits for the server to come back in another one."""
    return jsonify(experiments.current()), 200


@bp.route('/experiments', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def list_experiments():
    return jsonify(experiments.listing()), 200


@bp.route('/experiments', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def create_experiment():
    """A new, empty experiment under the base folder, from the template. It is
    not opened: the server stays where it is until someone opens it."""
    return jsonify({'experiment': experiments.create(_body().get('name'))}), 201


@bp.route('/experiments/discover', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def discover_experiments():
    """The experiments in the base folder that are not on the list yet."""
    return jsonify(experiments.discover()), 200


@bp.route('/experiments/existing', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def add_experiment():
    """Put a folder that already holds an experiment on the list."""
    data = _body()
    return jsonify({'experiment': experiments.add_existing(data.get('directory'), data.get('name'))}), 201


@bp.route('/experiments/base', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_base():
    """The folder new experiments are made in."""
    return jsonify({'base': experiments.set_base(_body().get('directory'))}), 200


@bp.route('/experiments/<experiment_id>', methods=['PATCH'])
@jwt_required_custom
@installation_admin_required
def update_experiment(experiment_id):
    """Archive or unarchive ({"archived": true}), or rename on the list
    ({"name": ...}). Nothing on the disk is touched; there is no way to delete."""
    data = _body()
    if 'archived' not in data and 'name' not in data:
        raise experiments.ExperimentError("Send 'archived' (true or false) or 'name'.")
    result = None
    if 'name' in data:
        result = experiments.rename(experiment_id, data.get('name'))
    if 'archived' in data:
        result = experiments.set_archived(experiment_id, data.get('archived'))
    return jsonify({'experiment': result}), 200


@bp.route('/experiments/<experiment_id>/open', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def open_experiment(experiment_id):
    """
    Make this the experiment the server runs: it stops cleanly and starts
    again there, which takes some seconds. Refused while a run is going, and
    where this server was started in a way that fixes its experiment.
    """
    from ..runs import controller as run_controller, state as run_state
    _run_lock = run_state.run_lock()
    # Held from the check until the server is gone, so that no run can be
    # started in the experiment that is being left.
    if not _run_lock.acquire(blocking=False):
        raise experiments.ExperimentError('A run is being started or stopped. Try again in a moment.', 409)
    try:
        going = run_state.is_running() or run_controller.caen_acq.is_running()
        entry = experiments.prepare_open(experiment_id, run_going=bool(going))
        from flask import current_app
        current_app.logger.warning(f"Opening the experiment in {entry['directory']} (asked by "
                                   f"{current_account().username}): the server restarts there")
        experiments.open_experiment(entry, on_failure=_run_lock.release)
    except Exception:
        _run_lock.release()
        raise
    return jsonify({'restarting': True, 'experiment': experiments.describe(entry, with_size=False)}), 202
