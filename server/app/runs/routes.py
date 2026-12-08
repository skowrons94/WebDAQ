"""
The run routes: start, stop, reset, the next run's number and saving, the
run records (notes, flag, labels) and the run lists. The URLs are under
/experiment/, on the blueprint 'experiment' of the board routes
(boards/routes.py; the audit trail names the endpoints so).
"""
import logging
import os
from datetime import datetime

from flask import jsonify, request

from app import db
from . import controller, records, state
from .directories import run_dir
from .state import needs_idle
from ..boards.routes import experiment as bp
from ..models.run_metadata import RunMetadata
from ..services import accounts, demo, experiment_info, run_fields
from ..services.run_metadata_snapshot import sync_run_metadata_file
from ..utils.jwt_utils import jwt_required_custom, current_account, current_token
from ..utils.times import local_iso

logger = logging.getLogger(__name__)

daq_mgr = state.daq()
MAX_RUN_NUMBER = controller.MAX_RUN_NUMBER
STOP_WAIT_S = 60


def _run_number(value):
    """The run number a request names, or None when it names none."""
    if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 <= number <= MAX_RUN_NUMBER else None


def _busy():
    return jsonify({'message': state.BUSY_MESSAGE, 'code': 'busy'}), 409


def _answer(result):
    body, status = result
    return jsonify(body), status


# ── start, stop, reset ───────────────────────────────────────────────────────

@bp.route('/experiment/start_run', methods=['POST'])
@jwt_required_custom
def start_run():
    # One start at a time: a double click, two browsers.
    lock = state.run_lock()
    if not lock.acquire(blocking=False):
        return _busy()
    try:
        account = current_account()
        body = request.get_json(silent=True) or {}
        return _answer(controller.start(daq_mgr.get_run_number(), save=bool(daq_mgr.get_save_data()),
                                        overwrite=body.get('overwrite') is True, by=(account.id, account.username)))
    finally:
        lock.release()


@bp.route('/experiment/stop_run', methods=['POST'])
@jwt_required_custom
def stop_run():
    # Waits for a start or stop already going: two people pressing Stop at
    # once then get "Run stopped" and "No run is going", not an error.
    lock = state.run_lock()
    if not lock.acquire(timeout=STOP_WAIT_S):
        return _busy()
    try:
        account = current_account()
        return _answer(controller.stop('stop', by=account.username if account is not None else 'server'))
    finally:
        lock.release()


@bp.route('/experiment/reset', methods=['POST'])
@jwt_required_custom
def reset():
    # During a run only on purpose: the page's Force reset, offered after a
    # Stop or a reset that failed, says {"force": true}. Boards still
    # acquiring with no run (a Stop that did not stop them) are what the
    # plain reset is for; when they still do not stop, Force reset lets go
    # of them.
    body = request.get_json(silent=True)
    force = isinstance(body, dict) and body.get('force') is True
    if daq_mgr.is_running() and not force:
        return jsonify({'message': 'A run is going: stop it first. After a Stop that failed, use Force reset.',
                        'code': 'running'}), 409
    if controller.reset(force=force):
        if force and controller.acq.last_stop_error:
            return jsonify({'message': 'Acquisition reset', 'warnings': [
                f'not every board stopped ({controller.acq.last_stop_error}): they were let go of and may '
                f'still be acquiring. Check them or switch them off and on.']})
        return jsonify(0)
    if controller.acq.is_running():
        return jsonify({'message': f'Not every board stopped ({controller.acq.last_stop_error or "unknown error"}). '
                                   'Try again, or use Force reset to let go of them.',
                        'code': 'reset_failed'}), 500
    return _busy()


# ── the next run ─────────────────────────────────────────────────────────────

@bp.route('/experiment/set_save_data', methods=['POST'])
@jwt_required_custom
@needs_idle('data saving')
def update_save_data():
    save = (request.get_json(silent=True) or {}).get('value')
    if not isinstance(save, bool):
        return jsonify({'message': 'value must be true or false.'}), 400
    daq_mgr.set_save_data(save)
    return jsonify(daq_mgr.get_save_data())


@bp.route('/experiment/set_limit_data_size', methods=['POST'])
@jwt_required_custom
@needs_idle('the file size limit')
def update_limit_size():
    from ..utils import inputs
    daq_mgr.set_limit_data_size(inputs.boolean(inputs.body(), 'value', required=True, what='value'))
    return jsonify(daq_mgr.get_limit_data_size())


@bp.route('/experiment/set_data_size_limit', methods=['POST'])
@jwt_required_custom
@needs_idle('the file size limit')
def update_file_size_limit():
    data = request.get_json(silent=True)
    value = data.get('value') if isinstance(data, dict) else None
    # A whole number (the page sends one; "100" is taken too), at most 10^9.
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10 ** 9:
        return jsonify({'message': 'The size limit must be a whole number from 0 to 1000000000'}), 400
    daq_mgr.set_data_size_limit(value)
    return jsonify(daq_mgr.get_data_size_limit())


@bp.route('/experiment/get_save_data', methods=['GET'])
@jwt_required_custom
def get_save_data():
    return jsonify(daq_mgr.get_save_data())


@bp.route('/experiment/get_limit_data_size', methods=['GET'])
@jwt_required_custom
def get_limit_size():
    return jsonify(daq_mgr.get_limit_data_size())


@bp.route('/experiment/get_data_size_limit', methods=['GET'])
@jwt_required_custom
def get_file_size_limit():
    return jsonify(daq_mgr.get_data_size_limit())


@bp.route('/experiment/get_run_number', methods=['GET'])
@jwt_required_custom
def get_run_number():
    return jsonify(daq_mgr.get_run_number())


@bp.route('/experiment/set_run_number', methods=['POST'])
@jwt_required_custom
@needs_idle('the run number')
def set_run_number():
    run_number = _run_number((request.get_json(silent=True) or {}).get('value'))
    if run_number is None:
        return jsonify({'message': f'The run number must be a whole number from 0 to {MAX_RUN_NUMBER}'}), 400
    daq_mgr.set_run_number(run_number)
    return jsonify(daq_mgr.get_run_number())


@bp.route('/experiment/next_free_run', methods=['GET'])
@jwt_required_custom
def next_free_run():
    """What Start offers instead of overwriting an earlier run."""
    return jsonify({'run': records.next_free_run(daq_mgr.get_run_number())})


@bp.route('/experiment/check_run_directory', methods=['GET'])
@jwt_required_custom
def check_run_directory():
    """Whether a saved start now would overwrite a run: Start's own rule."""
    return jsonify(records.run_exists(int(daq_mgr.get_run_number())))


# Whether a run is going, without a login: scripts/lunadaq asks before it
# stops the server. Says nothing more than the run bar of the login page.
@bp.route('/experiment/run_active', methods=['GET'])
def run_active():
    return jsonify({'running': state.is_running(), 'run': daq_mgr.get_run_number(),
                    'acquiring': not state.is_running() and controller.acq.is_running()})


@bp.route('/experiment/get_run_status', methods=['GET'])
@jwt_required_custom
def get_run_status():
    return jsonify(daq_mgr.is_running())


@bp.route('/experiment/get_start_time', methods=['GET'])
@jwt_required_custom
def get_start_time():
    return jsonify(daq_mgr.get_start_time())


# ── run records ──────────────────────────────────────────────────────────────

def _not_found():
    return jsonify({'message': 'Run not found', 'code': 'run_not_found'}), 404


def _save(row):
    db.session.commit()
    sync_run_metadata_file(row)


@bp.route('/experiment/add_note', methods=['POST'])
@jwt_required_custom
def add_note():
    data = request.get_json(silent=True) or {}
    run_number = _run_number(data.get('run_number'))
    note = data.get('note')
    if run_number is None or not isinstance(note, str):
        return jsonify({'message': 'A run_number and a note are required.'}), 400
    with records.lock:
        row = RunMetadata.query.filter_by(run_number=run_number).first()
        if row is None:
            return _not_found()
        row.notes = note
        _save(row)
    return jsonify({'message': 'Note added successfully'}), 200


@bp.route('/experiment/append_run_note', methods=['POST'])
@jwt_required_custom
def append_run_note():
    """Add one line to a run's notes, stamped "[22 Oct 02:10 author]" with the
    server's time; the author is the name typed by the shifter, else the
    account. Returns the notes as they now are."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': 'Expected a JSON object'}), 400
    text = str(data.get('text') or '').strip()[:5000]
    if not text:
        return jsonify({'message': 'The note is empty'}), 400
    run_number = _run_number(data.get('run_number'))
    if run_number is None:
        return jsonify({'message': 'run_number must be a number'}), 400
    account = current_account().username or ''
    author = str(data.get('author') or '').strip()[:40] or account
    # A typed name (a shared shift account) keeps the account beside it; a
    # script's API token signs as the script.
    if account and current_token() is None and author.casefold() != account.casefold():
        author = f'{author}, {account}'
    line = f"[{datetime.now():%d %b %H:%M}{' ' + author if author else ''}] {text}"
    with records.lock:
        row = RunMetadata.query.filter_by(run_number=run_number).first()
        if row is None:
            return _not_found()
        existing = (row.notes or '').rstrip()
        row.notes = f'{existing}\n\n{line}\n' if existing else f'{line}\n'
        _save(row)
        return jsonify({'notes': row.notes}), 200


@bp.route('/experiment/update_run_notes', methods=['POST'])
@jwt_required_custom
def update_run_notes():
    """Replace a run's notes with the edited text. With `base_notes` (the text
    the editor started from), notes added meanwhile are kept: appended below
    the edit when they came after it, refused with 409 when the text was
    changed some other way."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': 'Expected a JSON object'}), 400
    run_number = _run_number(data.get('run_number'))
    notes = str(data.get('notes') or '')
    base = data.get('base_notes')
    if run_number is None:
        return jsonify({'message': 'Missing run_number'}), 400
    with records.lock:
        row = RunMetadata.query.filter_by(run_number=run_number).first()
        if row is None:
            return _not_found()
        current = row.notes or ''
        merged = False
        if base is not None and current != base:
            start = str(base).rstrip()
            if not current.startswith(start):
                return jsonify({'message': 'These notes were changed by someone else meanwhile; '
                                           'the latest version is attached.', 'notes': current}), 409
            extra = current[len(start):].strip()
            if extra:
                notes = f'{notes.rstrip()}\n\n{extra}\n'
                merged = True
        row.notes = notes
        _save(row)
    return jsonify({'message': 'Notes updated successfully', 'notes': notes, 'merged': merged}), 200


@bp.route('/experiment/update_run_flag', methods=['POST'])
@jwt_required_custom
def update_run_flag():
    data = request.get_json(silent=True) or {}
    run_number = _run_number(data.get('run_number'))
    flag = data.get('flag')
    if run_number is None or not flag:
        return jsonify({'message': 'Missing run_number or flag'}), 400
    if flag not in ['good', 'unknown', 'bad']:
        return jsonify({'message': 'Invalid flag value. Must be good, unknown, or bad'}), 400
    row = RunMetadata.query.filter_by(run_number=run_number).first()
    if row is None:
        return _not_found()
    row.flag = flag
    _save(row)
    return jsonify({'message': 'Flag updated successfully', 'flag': flag}), 200


@bp.route('/experiment/add_run_metadata', methods=['POST'])
@jwt_required_custom
def add_run_metadata():
    """
    Label a run: its name, its type, and the experiment's run parameters.

    Body: run_number, and any of target_name, run_type and
    parameters = {key: value}. What is not named is left as it is.
    terminal_voltage and probe_voltage are also accepted at the top level, as
    they were before the parameters were the experiment's to choose.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'run_number' not in data:
        return jsonify({'message': 'run_number is required'}), 400
    run_number = _run_number(data['run_number'])
    if run_number is None:
        return jsonify({'message': 'run_number must be a number'}), 400

    labels = {}
    for key, what in (('target_name', 'The run name'), ('run_type', 'The run type')):
        if key in data:
            value = data[key]
            if value is not None and not isinstance(value, str):
                return jsonify({'message': f'{key} is text'}), 400
            value = (value or '').strip()
            if len(value) > 64:
                return jsonify({'message': f'{what} is at most 64 characters.'}), 400
            labels[key] = value or None

    fields = run_fields.load()
    known = {f['key'] for f in fields}
    parameters = data.get('parameters') or {}
    if not isinstance(parameters, dict):
        return jsonify({'message': 'parameters is an object of key and value'}), 400
    # The DOI a repository gave this run once it was deposited; '' takes it away.
    if 'doi' in data:
        try:
            labels['doi'] = experiment_info.clean_doi(data['doi'], 'The DOI of the run') or None
        except experiment_info.ExperimentInfoError as e:
            return jsonify({'message': str(e)}), 400
    parameters = dict(parameters)
    for key in run_fields.LEGACY_COLUMNS:
        if key not in data or key in parameters:
            continue
        if key in known:
            parameters[key] = data[key]
        elif data[key] not in (None, '', 0, '0'):
            # Said out loud: a script written for the two voltages would
            # otherwise be told "saved" while nothing was.
            return jsonify({'message': f'{key} is not a run parameter of this experiment. Add it '
                                       f'under Settings → Run parameters, or leave it out.'}), 400

    # Read, change and write as one step: two people labelling the same run at
    # the same moment must both keep what they entered.
    with records.lock:
        db.session.expire_all()
        row = RunMetadata.query.filter_by(run_number=run_number).first()
        if row is None:
            return _not_found()
        # One mistyped parameter must not cost the run its name, type and the
        # other parameters: the valid ones are saved, the refused ones named.
        try:
            refused = run_fields.apply_valid(row, parameters, fields)
        except run_fields.RunFieldError as e:
            db.session.rollback()
            return jsonify({'message': str(e)}), 400
        if refused and not labels and len(refused) == len(parameters):
            db.session.rollback()
            return jsonify({'message': next(iter(refused.values())), 'refused': refused}), 400
        for key, value in labels.items():
            setattr(row, key, value)
        _save(row)
    if refused:
        names = {f['key']: f['label'] for f in fields}
        said = '; '.join(f"{names.get(k, k)} ({run_fields.short_reason(names.get(k, k), why)})"
                         for k, why in refused.items())
        return jsonify({'message': f'Saved, except {said}.', 'refused': refused}), 200
    return jsonify({'message': 'Run metadata added successfully'}), 200


def _listed(run):
    """What the run lists show of a run. `has_data`: whether data/run<N>/
    exists (a row with no end and no folder is a number never used up)."""
    return {
        'run_number': run.run_number,
        'identifier': experiment_info.urn(run.identifier),
        'doi': run.doi,
        # Server-local time, sent with its offset from UTC (utils/times.py).
        'start_time': local_iso(run.start_time),
        'end_time': local_iso(run.end_time),
        'has_data': os.path.isdir(run_dir(run.run_number)),
        'notes': run.notes,
        'target_name': run.target_name,
        'terminal_voltage': run.terminal_voltage,
        'probe_voltage': run.probe_voltage,
        'run_type': run.run_type,
        # {key: {value, label, type, unit, …}}: each with the definition it was entered under.
        'parameters': run_fields.entries(run),
        'accumulated_charge': run.accumulated_charge,
        'user_id': run.user_id,
        'username': accounts.run_username(run),
        'flag': run.flag,
        # Demo or test mode: not measured data (services/demo.py).
        'simulated': demo.record_is_simulated(run.get_software_versions()),
    }


@bp.route('/experiment/get_run_metadata/<run_number>', methods=['GET'])
@jwt_required_custom
def get_run_metadata(run_number):
    run = RunMetadata.query.filter_by(run_number=run_number).first()
    if run is not None:
        return jsonify({**_listed(run),
                        'identifier': experiment_info.urn(experiment_info.run_identifier(run)),
                        'stopped_by': run.stopped_by,
                        # Acquisition provenance captured at run start (empty for older runs).
                        'board_info': run.get_board_info(),
                        'software_versions': run.get_software_versions(),
                        'sync_mode': run.sync_mode}), 200
    # ?missing_ok=1: "no record" is an expected answer (the poller asks about
    # the next run number, which normally has none).
    if request.args.get('missing_ok', '').lower() in ('1', 'true', 'yes'):
        return jsonify(None), 200
    return _not_found()


@bp.route('/experiment/get_run_metadata', methods=['GET'])
@jwt_required_custom
def get_all_run_metadata():
    runs = sorted(RunMetadata.query.all(), key=lambda x: x.run_number, reverse=True)
    experiment_info.ensure_run_identifiers(runs)
    return jsonify([_listed(run) for run in runs]), 200
