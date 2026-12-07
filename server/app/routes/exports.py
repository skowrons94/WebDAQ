# app/routes/exports.py
"""
Getting data out: datasets of chosen runs (services/dataset.py,
services/exports.py), the run table as a file, and how to cite.

Who may do what: everybody who may open the experiment sees the exports, the
run table and the citation; operators (and API tokens that may act) ask for an
export, stop it, check it, download it and remove it; where else than the
experiment's own exports/ a dataset is written, and how long exports are
kept, is for the experiment's administrators.
"""

import logging
import os

from flask import Blueprint, Response, g, jsonify, request, send_file

from ..services import citation, dataset, experiment_info, exports
from ..utils.jwt_utils import (current_account, experiment_admin_required, experiment_role,
                               jwt_required_custom)

logger = logging.getLogger(__name__)

bp = Blueprint('exports', __name__)


@bp.errorhandler(dataset.DatasetError)
@bp.errorhandler(exports.ExportError)
def _refused(error):
    return jsonify({'message': str(error)}), error.status


def _body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise exports.ExportError('The request is a JSON object.')
    return data


def _is_admin() -> bool:
    return experiment_role() == 'admin'


def _numbers(text) -> list:
    """Run numbers given in an address: 41,42,50-53."""
    numbers = []
    for piece in (text or '').split(','):
        piece = piece.strip()
        if not piece:
            continue
        first, dash, last = piece.partition('-')
        try:
            low = int(first)
            high = int(last) if dash else low
        except ValueError:
            raise exports.ExportError('runs is a list of run numbers, like 41,42,50-53.')
        if low < 0 or high < low or high - low > dataset.MAX_RUNS or high > 2 ** 31 - 1:
            raise exports.ExportError('runs is a list of run numbers, like 41,42,50-53.')
        numbers.extend(range(low, high + 1))
        if len(numbers) > dataset.MAX_RUNS:
            raise exports.ExportError('Too many runs in one request.')
    return numbers


def _selection_from_query() -> dict:
    """The runs a GET names: ?runs=41,42 or ?from=&to=&run_type=&flag=; all of them otherwise."""
    numbers = _numbers(request.args.get('runs'))
    if numbers:
        return dataset.clean_selection({'runs': numbers})
    chosen = {'from': request.args.get('from'), 'to': request.args.get('to'),
              'run_types': request.args.getlist('run_type'), 'flags': request.args.getlist('flag')}
    if any(chosen.values()):
        return dataset.clean_selection({'filter': chosen})
    return {'all': True}


@bp.route('/exports/options', methods=['GET'])
@jwt_required_custom
def options():
    """What the export dialog offers."""
    return jsonify({
        'contents': dataset.CONTENTS,
        'formats': [
            {'key': 'zip', 'label': 'One zip file'},
            {'key': 'split', 'label': 'One zip file per run'},
            {'key': 'directory', 'label': 'A directory on the acquisition computer'},
        ],
        'folder': exports.folder(),
        # The names only: where they are is the installation's business.
        'locations': [item['name'] for item in exports.locations()] if _is_admin() else [],
        'keep_days': exports.keep_days(),
        'reserve_bytes': exports.RESERVE_BYTES,
        'browser_download_max': exports.BROWSER_DOWNLOAD_MAX,
    })


@bp.route('/exports/settings', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def set_export_settings():
    """Body: {"keep_days": 14}: after how many days an export is removed."""
    return jsonify({'keep_days': exports.set_keep_days(_body().get('keep_days'))})


@bp.route('/exports/estimate', methods=['POST'])
@jwt_required_custom
def estimate():
    """
    What an export would hold and how large it would be, before it is asked
    for. Body: {"selection": …, "contents": […], "location": name}.
    """
    body = _body()
    selection = dataset.clean_selection(body.get('selection'))
    contents = dataset.clean_contents(body.get('contents'))
    location = body.get('location')
    if location not in (None, '') and not _is_admin():
        raise exports.ExportError('Only an administrator of this experiment chooses another folder.', 403)
    where = exports._location_path(location) if location not in (None, '') else exports.folder()
    planned = dataset.plan(selection, contents)
    return jsonify({
        'runs': planned['run_numbers'],
        'n_runs': len(planned['run_numbers']),
        'skipped': planned['skipped'],
        'description': planned['description'],
        'by_content': planned['by_content'],
        'left_out': planned['left_out'],
        'log_entries': planned['log_entries'],
        'total_bytes': planned['total_bytes'],
        'total_files': planned['total_files'],
        **exports.room(planned['total_bytes'], where),
    })


@bp.route('/exports', methods=['GET'])
@jwt_required_custom
def list_exports():
    return jsonify({'exports': exports.list_exports(), 'folder': exports.folder(),
                    'keep_days': exports.keep_days()})


@bp.route('/exports', methods=['POST'])
@jwt_required_custom
def create_export():
    """
    Start an export. Body: {"selection": …, "contents": […], "format":
    "zip"|"split"|"directory", "compress": false, "location": name}.
    Answers at once; the dataset is written in the background.
    """
    body = _body()
    location = body.get('location')
    if location not in (None, '') and not _is_admin():
        raise exports.ExportError('Only an administrator of this experiment chooses another folder.', 403)
    user = current_account()
    made = exports.create(body.get('selection'), body.get('contents'), body.get('format', 'zip'),
                          body.get('compress', False), location,
                          by=user.username if user is not None else None)
    g.audit_extra = {'what': made['description'], 'export': made['id']}
    return jsonify({'export': made}), 202


@bp.route('/exports/<identifier>', methods=['GET'])
@jwt_required_custom
def get_export(identifier):
    return jsonify({'export': exports.public(exports.get(identifier))})


def _about(identifier) -> dict:
    state = exports.get(identifier)
    g.audit_extra = {'what': state.get('description'), 'export': state['id']}
    return state


@bp.route('/exports/<identifier>/cancel', methods=['POST'])
@jwt_required_custom
def cancel_export(identifier):
    state = _about(identifier)
    if state.get('kind') == 'deposit':
        # A deposit is built and cancelled through its own page, where the
        # same rule as for removing it applies.
        raise exports.ExportError('This dataset belongs to a deposit: discard the deposit instead.', 409)
    return jsonify({'export': exports.cancel(identifier)})


@bp.route('/exports/<identifier>/verify', methods=['POST'])
@jwt_required_custom
def verify_export(identifier):
    """Read every file of the export again and compare it with its checksum. In the background."""
    _about(identifier)
    return jsonify({'export': exports.verify(identifier)}), 202


@bp.route('/exports/<identifier>', methods=['DELETE'])
@jwt_required_custom
def delete_export(identifier):
    state = _about(identifier)
    if state.get('kind') == 'deposit':
        raise exports.ExportError('This dataset belongs to a deposit: remove the deposit instead.', 409)
    if state.get('location') and not _is_admin():
        raise exports.ExportError('This dataset was written to another folder by an administrator: '
                                  'only an administrator of this experiment removes it.', 403)
    exports.delete(identifier)
    return jsonify({'exports': exports.list_exports()})


@bp.route('/exports/<identifier>/download', methods=['GET'])
@jwt_required_custom
def download_export(identifier):
    """
    The zip of a finished export (?part=<file name> where it is several).
    Sent from the disk a piece at a time, and in ranges: an interrupted
    download goes on where it stopped (curl -C -).
    """
    state = exports.get(identifier)
    if state.get('kind') == 'deposit' and experiment_role() not in ('operator', 'admin'):
        # A deposit not published yet is a draft: only those who may work on
        # it download it (a viewer reads the published record).
        raise exports.ExportError('A deposit draft is downloaded by operators and administrators.', 403)
    path = exports.output_path(identifier, request.args.get('part') or None)
    return send_file(os.path.abspath(path), mimetype='application/zip', as_attachment=True,
                     download_name=os.path.basename(path), conditional=True, max_age=0)


# ── Without an export: the run table, and how to cite ────────────────────────

@bp.route('/exports/run-table', methods=['GET'])
@jwt_required_custom
def run_table():
    """
    The run table as a file: format=csv (default) or json. ?runs=41,42,50-53,
    or from / to / run_type / flag; every run otherwise.
    """
    kind = (request.args.get('format') or 'csv').strip().lower()
    if kind not in ('csv', 'json'):
        raise exports.ExportError('format is csv or json.')
    runs = dataset.select_runs(_selection_from_query())
    rows = [dataset.table_row(snapshot) for snapshot in dataset.snapshots(runs)]
    columns, lines = dataset.run_table(rows)
    if kind == 'json':
        import json
        content = json.dumps(dataset.table_json(columns, rows, experiment_info.summary()),
                             indent=2, ensure_ascii=False)
        return Response(content, mimetype='application/json',
                        headers={'Content-Disposition': 'attachment; filename="runs.json"'})
    # With the mark that tells a spreadsheet the file is UTF-8.
    return Response('﻿' + dataset.table_csv(columns, lines), content_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename="runs.csv"'})


@bp.route('/exports/citation', methods=['GET'])
@jwt_required_custom
def cite():
    """How to cite the experiment, or one run of it (?run=41)."""
    experiment = experiment_info.summary()
    text = request.args.get('run')
    if text in (None, ''):
        return jsonify({'citation': citation.for_experiment(experiment), 'doi': experiment.get('DOI'),
                        'identifier': experiment.get('Identifier')})
    numbers = _numbers(text)
    if len(numbers) != 1:
        raise exports.ExportError('run is one run number.')
    snapshot = dataset.snapshots(dataset.select_runs({'runs': numbers}))[0]
    return jsonify({'citation': snapshot.get('Citation'), 'doi': snapshot.get('DOI'),
                    'identifier': snapshot.get('Identifier')})
