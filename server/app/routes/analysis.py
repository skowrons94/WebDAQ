"""Authenticated experiment-local analysis and serial batch conversion.

Nothing here may compete with a run for the disk or the CPU: a job or a batch
is refused while a run is going, and one already going stops (at its next
chunk of events, or before its next conversion) as soon as a run starts.

Workflows are stored in conf/ of the working directory, which is the
experiment's directory, so each experiment keeps its own.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import uuid

from flask import Blueprint, current_app, jsonify, request

from ..models.run_metadata import RunMetadata
from ..utils.jwt_utils import jwt_required_custom
from ..services import analysis, run_data, analysis_workflows, run_fields
from ..services.daq_manager import get_daq_manager
from .data import _boards_of

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')
RUN_ACTIVE = 'A run is in progress: analysis and batch conversion wait until it stops, so they never compete with the acquisition.'
RUN_STARTED = 'Stopped: a run started. Run it again when the run has ended.'


def run_active():
    return get_daq_manager(test_flag=TEST_FLAG).is_running()


def stop_reason():
    """Asked by a job between chunks of events."""
    return RUN_STARTED if run_active() else None

bp = Blueprint('analysis', __name__)
_lock = threading.Lock()
_jobs = {}
_batch = {'state': 'idle', 'runs': []}


def metadata_snapshot():
    # 'parameters': what each run recorded for the experiment's run
    # parameters (services/run_fields.py), runs from before them included.
    return {r.run_number: {'run_number': r.run_number, 'complete': r.end_time is not None,
                          'charge_uC': r.accumulated_charge, 'parameters': run_fields.values(r),
                          'target_name': r.target_name, 'run_type': r.run_type, 'flag': r.flag,
                          # Local wall-clock time, as the date filters compare it.
                          'start_time': r.start_time.isoformat() if r.start_time else None,
                          'end_time': r.end_time.isoformat() if r.end_time else None}
            for r in RunMetadata.query.all()}


def number_parameters():
    """The run parameters a node can read a number from: the experiment's
    own, and any that runs here recorded under an earlier list."""
    found = {f['key']: {'key': f['key'], 'label': f['label'], 'unit': f.get('unit', '')}
             for f in run_fields.load() if f['type'] == 'number'}
    for record in RunMetadata.query.all():
        for key, entry in run_fields.entries(record).items():
            if key not in found and entry.get('type') == 'number':
                found[key] = {'key': key, 'label': entry.get('label') or key, 'unit': entry.get('unit', '')}
    return list(found.values())


def catalog_for_this_experiment():
    """The node catalogue, with the run parameters of this experiment offered
    wherever a node asks for one (the pages draw a list from 'options')."""
    keys = [''] + [p['key'] for p in number_parameters()]
    catalog = copy.deepcopy(analysis.CATALOG)
    for kind, names in (('load_runs', ('parameter',)), ('beam_energy', ('parameter', 'add'))):
        for name in names:
            catalog[kind]['params'][name]['options'] = keys
    return catalog


def library_path():
    # A single-workflow file of the first version of this page,
    # conf/analysis-workflow.json, is read once as "Previous workflow".
    return Path('conf/analysis-workflows.json')


def payload():
    if request.content_length and request.content_length > 1_000_000:
        raise analysis.AnalysisError('Workflow exceeds the 1 MB limit.')
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise analysis.AnalysisError('Expected a JSON object.')
    return body


@bp.errorhandler(analysis.AnalysisError)
def invalid(error):
    return jsonify({'message': str(error)}), getattr(error, 'status', 400)


@bp.get('/analysis/context')
@jwt_required_custom
def context():
    saved, warning, active = None, None, None
    try:
        library = analysis_workflows.read(library_path())
        active = next((w for w in library['workflows'] if w['id'] == library.get('active_id')), None)
        if active:
            saved = active['graph']
    except analysis.AnalysisError as exc:
        warning = str(exc)
    from ..services.analysis_examples import examples
    identity = f'{Path.cwd()}|{current_app.config["SQLALCHEMY_DATABASE_URI"]}'
    try:
        analysis.root_module(); uproot_missing = None
    except analysis.AnalysisError as exc:
        uproot_missing = str(exc)
    return jsonify({'project_id': hashlib.sha256(identity.encode()).hexdigest()[:16],
                    'project_name': Path.cwd().name, 'catalog': catalog_for_this_experiment(),
                    'run_parameters': number_parameters(),
                    'examples': examples(), 'workflow': saved, 'active_workflow': {k: v for k, v in active.items() if k != 'graph'} if active else None,
                    'warning': warning, 'uproot_missing': uproot_missing, 'run_active': run_active()})


@bp.get('/analysis/runs')
@jwt_required_custom
def run_formats():
    """Which completed runs this page can analyse, and why not the others."""
    out = {}
    for record in RunMetadata.query.all():
        kind = analysis.run_format(record.run_number)
        converted = bool(run_data.converted_root(run_data.list_files(record.run_number)))
        reason = None
        if kind == 'hdf5' and not converted:
            reason = analysis.SIS3316_REASON
        elif kind == 'listmode' and not converted:
            reason = analysis.LISTMODE_REASON
        out[record.run_number] = {'format': kind, 'converted': converted, 'analysable': reason is None, 'reason': reason}
    return jsonify({'runs': out})


@bp.get('/analysis/workflows')
@jwt_required_custom
def workflows():
    data = analysis_workflows.read(library_path())
    return jsonify({'workflows': [{k: v for k, v in w.items() if k != 'graph'}
                                  for w in data['workflows']]})


@bp.post('/analysis/workflows')
@jwt_required_custom
def create_workflow():
    return jsonify(analysis_workflows.save(library_path(), payload())), 201


@bp.put('/analysis/workflows/<ident>')
@jwt_required_custom
def update_workflow(ident):
    return jsonify(analysis_workflows.save(library_path(), payload(), ident))


@bp.post('/analysis/workflows/<ident>/load')
@jwt_required_custom
def load_workflow(ident):
    with analysis_workflows.lock:
        data = analysis_workflows.read(library_path())
        row = next((w for w in data['workflows'] if w['id'] == ident), None)
        if row is None:
            return jsonify({'message': 'Workflow not found.'}), 404
        data['active_id'] = ident
        analysis_workflows.write(library_path(), data)
    return jsonify(row)


@bp.post('/analysis/query')
@jwt_required_custom
def query_runs():
    params = payload()
    known = analysis.CATALOG['load_runs']['params']
    if set(params) - set(known) or any(not isinstance(v, str) for v in params.values()):
        raise analysis.AnalysisError('Invalid query fields.')
    metadata = metadata_snapshot()
    runs = analysis.resolve_runs(params, metadata)
    return jsonify({'runs': runs})


@bp.get('/analysis/runs/<int:run>/schema')
@jwt_required_custom
def schema(run):
    record = RunMetadata.query.filter_by(run_number=run).first()
    if not record or not record.end_time:
        raise analysis.AnalysisError('Select a completed run.')
    if run_data.get_conversion_manager().status(run)['state'] in ('running', 'failed'):
        return jsonify({'message': 'Finish a successful conversion before inspecting this run.'}), 409
    try:
        return jsonify({'files': analysis.inspect_run(run)})
    except (OSError, ValueError, KeyError) as exc:
        raise analysis.AnalysisError(str(exc)) from exc


@bp.post('/analysis/execute')
@jwt_required_custom
def execute():
    if run_active():
        return jsonify({'message': RUN_ACTIVE}), 409
    graph = payload()
    analysis.validate_graph(graph)
    metadata = metadata_snapshot()
    with _lock:
        if _batch['state'] == 'running' or any(j['state'] == 'running' for j in _jobs.values()):
            return jsonify({'message': 'Wait for the current analysis or batch conversion to finish.'}), 409
        while len(_jobs) >= 10:
            del _jobs[next(iter(_jobs))]
        ident = uuid.uuid4().hex
        _jobs[ident] = {'id': ident, 'state': 'running', 'node': None}
    def worker():
        def progress(node):
            with _lock:
                _jobs[ident]['node'] = node
        try:
            result = analysis.execute(graph, metadata, progress, stop_reason)
            # Refuse non-finite output instead of returning invalid JSON.
            json.dumps(result, allow_nan=False)
            with _lock:
                _jobs[ident].update(state='done', result=result)
        except analysis.AnalysisStopped as exc:
            with _lock:
                _jobs[ident].update(state='stopped', message=str(exc))
        except Exception as exc:
            with _lock:
                _jobs[ident].update(state='failed', message=str(exc))
    threading.Thread(target=worker, name='offline-analysis', daemon=True).start()
    return jsonify({'id': ident}), 202


@bp.get('/analysis/jobs/<ident>')
@jwt_required_custom
def job(ident):
    with _lock:
        state = copy.deepcopy(_jobs.get(ident))
    if state is None:
        return jsonify({'message': 'Analysis job expired or server restarted. Run the workflow again.'}), 404
    return jsonify(state)


@bp.get('/analysis/conversions')
@jwt_required_custom
def conversion_status():
    with _lock:
        result = copy.deepcopy(_batch)
    return jsonify(result)


@bp.post('/analysis/conversions')
@jwt_required_custom
def convert_batch():
    if run_active():
        return jsonify({'message': RUN_ACTIVE}), 409
    body = payload()
    runs = analysis.parse_runs(body.get('runs', []))
    metadata = metadata_snapshot()
    manager = run_data.get_conversion_manager()
    # Coincidence files are converted without RUReader.
    if not manager.available() and any(analysis.run_format(r) != 'coincidences' for r in runs):
        return jsonify({'message': 'RUReader is unavailable. Install it or set RUREADER_BIN.'}), 409
    rows, options = [], {}
    for run in runs:
        files = run_data.list_files(run)
        if run not in metadata or not metadata[run]['complete'] or not files['data']:
            raise analysis.AnalysisError(f'Run {run}: conversion requires a completed run with raw data.')
        if analysis.run_format(run) == 'hdf5':
            rows.append({'run': run, 'state': 'skipped', 'message': analysis.SIS3316_REASON})
            continue
        if analysis.run_format(run) == 'listmode':
            rows.append({'run': run, 'state': 'skipped', 'message': analysis.LISTMODE_REASON})
            continue
        state = manager.status(run)['state']
        if state in ('running', 'failed'):
            raise analysis.AnalysisError(f'Run {run}: conversion is {state}. Check its logbook conversion tab before batching.')
        done = run_data.converted_root(files)
        rows.append({'run': run, 'state': 'skipped' if done else 'queued',
                     'message': 'Existing ROOT output preserved.' if done else ''})
        options[run] = {'boards': _boards_of(run)}
    with _lock:
        if _batch['state'] == 'running' or any(j['state'] == 'running' for j in _jobs.values()):
            return jsonify({'message': 'Wait for the current analysis or batch conversion to finish.'}), 409
        _batch.update(state='running', runs=rows)
    def worker():
        try:
            for row in rows:
                if row['state'] == 'skipped':
                    continue
                # A conversion already going finishes (RUReader cannot be
                # paused), but none is started once a run is on.
                if run_active():
                    with _lock:
                        for rest in rows:
                            if rest['state'] == 'queued':
                                rest.update(state='stopped', message=RUN_STARTED)
                    break
                run = row['run']
                # Also cooperate with conversions started from the logbook.
                started, message = manager.start(run, options[run])
                with _lock:
                    row.update(state='running' if started else 'failed', message=message)
                if not started:
                    continue
                while True:
                    state = manager.status(run)
                    if state['state'] != 'running':
                        with _lock:
                            row.update(state=state['state'], message='\n'.join(state.get('log', [])))
                        break
                    time.sleep(0.5)
            with _lock:
                _batch['state'] = ('failed' if any(row['state'] == 'failed' for row in rows)
                                   else 'stopped' if any(row['state'] == 'stopped' for row in rows) else 'done')
        except Exception as exc:
            with _lock:
                for row in rows:
                    if row['state'] in ('queued', 'running'):
                        row.update(state='failed', message=str(exc))
                _batch['state'] = 'failed'
    threading.Thread(target=worker, name='batch-root-conversion', daemon=True).start()
    return jsonify({'state': 'running'}), 202


# ── Saved analyses (services/analysis_reports.py) ───────────────────────────

def _author():
    from ..utils.jwt_utils import current_account
    user = current_account()
    return user.username if user is not None else ''


def _finished_result(body):
    """The result of a finished job of this server, by its id."""
    ident = body.get('job_id')
    with _lock:
        job = copy.deepcopy(_jobs.get(ident)) if isinstance(ident, str) else None
    if job is None or job.get('state') != 'done' or 'result' not in job:
        raise analysis.AnalysisError('That analysis is not finished, or has expired. Run the workflow again.')
    return job['result']


@bp.get('/analysis/reports')
@jwt_required_custom
def list_reports():
    from ..services import analysis_reports
    return jsonify({'reports': analysis_reports.listing(), 'kinds': list(analysis_reports.KINDS)})


@bp.get('/analysis/reports/<ident>')
@jwt_required_custom
def get_report(ident):
    from ..services import analysis_reports
    version = request.args.get('version')
    try:
        number = int(version) if version else None
    except ValueError:
        raise analysis.AnalysisError('The version is a number.') from None
    return jsonify(analysis_reports.get(ident, number))


@bp.post('/analysis/reports')
@jwt_required_custom
def create_report():
    """{"name", "kind", "note", "job_id"}: a new report from a finished analysis."""
    from ..services import analysis_reports
    body = payload()
    report = analysis_reports.create(body, _finished_result(body), _author())
    return jsonify(analysis_reports.get(report['id'])), 201


@bp.post('/analysis/reports/<ident>/versions')
@jwt_required_custom
def add_report_version(ident):
    """{"job_id", "note"}: the next version of a report, from a finished analysis."""
    from ..services import analysis_reports
    body = payload()
    analysis_reports.add_version(ident, _finished_result(body), _author(), body.get('note') or '')
    return jsonify(analysis_reports.get(ident)), 201


@bp.put('/analysis/reports/<ident>')
@jwt_required_custom
def update_report(ident):
    """{"name", "kind", "note"}: any of them."""
    from ..services import analysis_reports
    analysis_reports.update(ident, payload())
    return jsonify(analysis_reports.get(ident))


@bp.delete('/analysis/reports/<ident>')
@jwt_required_custom
def delete_report(ident):
    """Its author or an administrator of the experiment."""
    from ..services import analysis_reports
    from ..utils.jwt_utils import experiment_role
    report = analysis_reports.get(ident)
    if experiment_role() != 'admin' and report['author'] != _author():
        return jsonify({'message': 'Only its author or an administrator can delete a report.'}), 403
    analysis_reports.delete(ident)
    return jsonify({'deleted': ident})
