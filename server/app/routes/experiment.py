# app/routes/experiment.py
# The experiment's own routes under /experiment/ (its description, its run
# fields). The run routes are in runs/routes.py and the board routes in
# boards/routes.py, on the same blueprint (endpoint names 'experiment.*').
import logging

from flask import request, jsonify

from ..utils.jwt_utils import jwt_required_custom
from ..services import run_fields
from ..services import experiment_info
from ..runs.routes import bp

logger = logging.getLogger(__name__)


@bp.route("/experiment/run_fields", methods=['GET'])
@jwt_required_custom
def get_run_fields():
    """The run parameters and run types of this experiment (services/run_fields.py)."""
    return jsonify({**run_fields.load_all(), 'types': list(run_fields.TYPES)}), 200


@bp.route("/experiment/run_fields", methods=['PUT'])
@jwt_required_custom
def set_run_fields():
    """Replace `fields`, `run_types`, or both. Runs already taken keep what they recorded."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not ({'fields', 'run_types'} & set(data)):
        return jsonify({'message': 'Give fields, run_types, or both.'}), 400
    try:
        saved = run_fields.save(fields=data.get('fields'), run_types=data.get('run_types'))
    except run_fields.RunFieldError as e:
        return jsonify({'message': str(e)}), 400
    return jsonify({**saved, 'types': list(run_fields.TYPES)}), 200


@bp.route("/experiment/info", methods=['GET'])
@jwt_required_custom
def get_experiment_info():
    """What this experiment says about itself, with its identifier (services/experiment_info.py)."""
    return jsonify(experiment_info.public(experiment_info.load())), 200


@bp.route("/experiment/info", methods=['PUT'])
@jwt_required_custom
def set_experiment_info():
    """Change the fields given; the others, and the identifier, stay."""
    try:
        saved = experiment_info.save(request.get_json(silent=True))
    except experiment_info.ExperimentInfoError as e:
        return jsonify({'message': str(e)}), 400
    return jsonify(experiment_info.public(saved)), 200
