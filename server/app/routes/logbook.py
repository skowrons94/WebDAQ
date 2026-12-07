# app/routes/logbook.py
"""
The logbook: its timeline, its entries and their attachments, its entry
types, and the export (services/logbook.py, services/logbook_types.py).

Who may do what: everybody who may open the experiment reads (utils/jwt_utils
closes every route to the others, and every changing one to viewers);
operators write entries, edit and attach to their own, and mark problems and
to-dos done; the experiment's administrators edit and remove any entry and
choose the entry types.
"""

import logging
import os
import tempfile
from datetime import datetime

from flask import Blueprint, Response, g, jsonify, request, send_file

from ..services import logbook, logbook_types
from ..services.logbook import LogbookError
from ..utils.jwt_utils import (current_account, experiment_admin_required, experiment_role,
                               jwt_required_custom)

logger = logging.getLogger(__name__)

bp = Blueprint('logbook', __name__)


def _username() -> str:
    user = current_account()
    return user.username if user is not None else ''


def _refused(error: LogbookError):
    return jsonify({'message': str(error)}), error.status


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None


def _shown(entry, revisions: bool = False):
    return logbook.serialise(entry, username=_username(), role=experiment_role(), revisions=revisions)


def _about(entry) -> None:
    """Tell the audit trail which entry this request is about (services/audit.py)."""
    g.audit_extra = {'entry': entry.identifier, 'subject': entry.subject or (entry.text or '')[:60],
                     'author': entry.author, 'run_number': entry.run_number}


def _own_or_admin(entry):
    """None when this account may change the entry, else the refusal."""
    if experiment_role() == 'admin' or logbook.is_author(entry, _username()):
        return None
    return jsonify({'message': f'This entry was written by {entry.author or "someone else"}: only they '
                               f'or an administrator of this experiment can change it.',
                    'code': 'not_yours'}), 403


# ── Entry types ──────────────────────────────────────────────────────────────

def _types_answer(settings):
    return {**settings, 'colors': list(logbook_types.COLORS),
            'can_manage': experiment_role() == 'admin',
            'max_attachment_mb_limit': logbook_types.MAX_ATTACHMENT_MB_LIMIT,
            'max_attachments': logbook.MAX_ATTACHMENTS}


@bp.route('/logbook/types', methods=['GET'])
@jwt_required_custom
def get_types():
    """The experiment's entry types and the largest attachment it accepts."""
    return jsonify(_types_answer(logbook_types.load())), 200


@bp.route('/logbook/types', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def set_types():
    """Replace `types`, `max_attachment_mb`, or both. Entries already written keep theirs."""
    data = _body()
    if data is None or not ({'types', 'max_attachment_mb'} & set(data)):
        return jsonify({'message': 'Give types, max_attachment_mb, or both.'}), 400
    try:
        saved = logbook_types.save(types=data.get('types'), max_attachment_mb=data.get('max_attachment_mb'))
    except logbook_types.LogbookTypeError as e:
        return jsonify({'message': str(e)}), 400
    except OSError as e:
        return jsonify({'message': f'The entry types could not be saved: {e}'}), 500
    return jsonify(_types_answer(saved)), 200


# ── Reading ──────────────────────────────────────────────────────────────────

@bp.route('/logbook/timeline', methods=['GET'])
@jwt_required_custom
def get_timeline():
    """
    One page of the logbook, newest first. Filters: type (comma-separated),
    author, run, tag, from, to, q (words), show=all|entries|runs, open=1.
    `before` is the `next` of the page before; `limit` the page size.
    """
    try:
        filters = logbook.parse_filters(request.args)
        page = logbook.timeline(filters, cursor=logbook.parse_cursor(request.args.get('before')),
                                limit=logbook.parse_limit(request.args.get('limit')),
                                username=_username(), role=experiment_role())
    except LogbookError as e:
        return _refused(e)
    return jsonify(page), 200


@bp.route('/logbook/open', methods=['GET'])
@jwt_required_custom
def get_open():
    """The problems not yet solved and the to-dos not yet done."""
    return jsonify({'entries': logbook.open_entries(_username(), experiment_role())}), 200


@bp.route('/logbook/run_summary', methods=['GET'])
@jwt_required_custom
def get_run_summary():
    """
    A Markdown table of runs for an entry: ?runs=12,15-18 (the latest run
    without). {"markdown", "runs" (those found), "missing"}.
    """
    from ..services import run_summary
    text = request.args.get('runs', '').strip()
    try:
        numbers = run_summary.parse_runs(text) if text else []
    except run_summary.RunSummaryError as e:
        return jsonify({'error': str(e), 'message': str(e)}), 400
    if not text:
        latest = run_summary.latest_run()
        numbers = [latest] if latest is not None else []
    return jsonify(run_summary.summary(numbers)), 200


@bp.route('/logbook/facets', methods=['GET'])
@jwt_required_custom
def get_facets():
    """The authors and tags the filters can offer."""
    return jsonify(logbook.facets()), 200


@bp.route('/logbook/entries/<identifier>', methods=['GET'])
@jwt_required_custom
def get_entry(identifier):
    """One entry with the text before each edit, and the thread it is in."""
    entry = logbook.get(identifier)
    if entry is None:
        return jsonify({'message': 'This entry does not exist (any more).'}), 404
    shown = _shown(entry, revisions=True)
    shown['thread'] = [_shown(e) for e in logbook.thread(identifier)]
    return jsonify(shown), 200


# ── Writing ──────────────────────────────────────────────────────────────────

@bp.route('/logbook/entries', methods=['POST'])
@jwt_required_custom
def create_entry():
    """Write an entry: type, subject, text, run_number, reply_to, tags, signed."""
    data = _body()
    if data is None:
        return jsonify({'message': 'An entry is a JSON object with a subject or a text.'}), 400
    try:
        entry = logbook.create(data, _username())
    except LogbookError as e:
        return _refused(e)
    _about(entry)
    return jsonify(_shown(entry)), 201


@bp.route('/logbook/entries/<identifier>', methods=['PUT'])
@jwt_required_custom
def update_entry(identifier):
    """Change an entry's type, subject, text, run or tags. What it said before is kept."""
    entry = logbook.get(identifier)
    if entry is None:
        return jsonify({'message': 'This entry does not exist (any more).'}), 404
    _about(entry)
    refusal = _own_or_admin(entry)
    if refusal:
        return refusal
    try:
        entry = logbook.update(identifier, _body(), _username())
    except LogbookError as e:
        return _refused(e)
    return jsonify(_shown(entry, revisions=True)), 200


@bp.route('/logbook/entries/<identifier>', methods=['DELETE'])
@jwt_required_custom
@experiment_admin_required
def delete_entry(identifier):
    """Remove an entry and its attachments. The audit trail keeps what it was."""
    try:
        was = logbook.delete(identifier)
    except LogbookError as e:
        return _refused(e)
    # The whole of what was removed, as far as the trail keeps texts: after
    # this, the trail is the only place that says the entry existed.
    g.audit_extra = {'entry': was['identifier'], 'subject': was['subject'] or was['text'][:60],
                     'author': was['author'], 'run_number': was['run_number'], 'type': was['type'],
                     'written': was['created'], 'text': was['text'],
                     'attachments': ', '.join(was['attachments'])}
    return jsonify({'message': 'Entry deleted.'}), 200


@bp.route('/logbook/entries/<identifier>/resolve', methods=['POST'])
@jwt_required_custom
def resolve_entry(identifier):
    """Mark a problem solved or a to-do done ({"resolved": true}), or open it again (false)."""
    entry = logbook.get(identifier)
    if entry is None:
        return jsonify({'message': 'This entry does not exist (any more).'}), 404
    _about(entry)
    data = _body() or {}
    try:
        entry = logbook.set_resolved(identifier, data.get('resolved', True), _username())
    except LogbookError as e:
        return _refused(e)
    return jsonify(_shown(entry)), 200


# ── Attachments ──────────────────────────────────────────────────────────────

@bp.route('/logbook/entries/<identifier>/attachments', methods=['POST'])
@jwt_required_custom
def add_attachment(identifier):
    """Attach files (multipart/form-data, field `file`, one or several) to an entry."""
    entry = logbook.get(identifier)
    if entry is None:
        return jsonify({'message': 'This entry does not exist (any more).'}), 404
    _about(entry)
    refusal = _own_or_admin(entry)
    if refusal:
        return refusal
    uploads = [u for u in request.files.getlist('file') if u is not None]
    if not uploads:
        return jsonify({'message': 'Send the file as multipart/form-data, in a field called "file".'}), 400
    limit = logbook_types.max_attachment_bytes()
    stored, problems = [], []
    for upload in uploads:
        try:
            stored.append(logbook.add_attachment(identifier, upload.stream, upload.filename, _username(), limit))
        except LogbookError as e:
            problems.append((e.status, str(e)))
    entry = logbook.get(identifier)
    if problems and not stored:
        return jsonify({'message': ' '.join(text for _, text in problems)}), problems[0][0]
    answer = _shown(entry)
    answer['stored'] = [record['name'] for record in stored]
    if problems:
        # Some were kept: said, so the page can show which were not.
        answer['problems'] = [text for _, text in problems]
    return jsonify(answer), 201


@bp.route('/logbook/entries/<identifier>/attachments/<path:name>', methods=['GET'])
@jwt_required_custom
def get_attachment(identifier, name):
    """One attached file. Pictures and PDFs can be shown in place; the rest is a download."""
    entry = logbook.get(identifier)
    if entry is None:
        return jsonify({'message': 'This entry does not exist (any more).'}), 404
    try:
        record, path = logbook.find_attachment(entry, name)
    except LogbookError as e:
        return _refused(e)
    kind = record.get('type') or 'application/octet-stream'
    inline = kind in logbook.INLINE_IMAGES or kind == 'application/pdf'
    response = send_file(os.path.abspath(path), mimetype=kind if inline else 'application/octet-stream',
                         as_attachment=not inline, download_name=record['name'], max_age=0)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    # Whatever the file is, it is never a page of this server.
    response.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response


@bp.route('/logbook/entries/<identifier>/attachments/<path:name>', methods=['DELETE'])
@jwt_required_custom
def delete_attachment(identifier, name):
    entry = logbook.get(identifier)
    if entry is None:
        return jsonify({'message': 'This entry does not exist (any more).'}), 404
    _about(entry)
    refusal = _own_or_admin(entry)
    if refusal:
        return refusal
    try:
        logbook.remove_attachment(identifier, name)
    except LogbookError as e:
        return _refused(e)
    return jsonify(_shown(logbook.get(identifier))), 200


# ── Export ───────────────────────────────────────────────────────────────────

@bp.route('/logbook/export', methods=['GET'])
@jwt_required_custom
def export():
    """
    The logbook as a file: format=text (to read), json (for a program) or zip
    (both, with the attachments). from / to limit it to a range.
    """
    kind = (request.args.get('format') or 'text').strip().lower()
    if kind not in ('text', 'json', 'zip'):
        return jsonify({'message': 'format is text, json or zip.'}), 400
    try:
        since = logbook.parse_time(request.args.get('from'), 'from')
        until = logbook.parse_time(request.args.get('to'), 'to', end_of_day=True)
        if since and until and since > until:
            raise LogbookError('The range ends before it starts.')
        data = logbook.export_data(since, until)
    except LogbookError as e:
        return _refused(e)
    name = f"logbook-{datetime.now():%Y%m%d-%H%M}"
    if kind == 'json':
        import json
        return Response(json.dumps(data, indent=2, ensure_ascii=False), mimetype='application/json',
                        headers={'Content-Disposition': f'attachment; filename="{name}.json"'})
    if kind == 'text':
        return Response(logbook.export_text(data), content_type='text/markdown; charset=utf-8',
                        headers={'Content-Disposition': f'attachment; filename="{name}.md"'})
    # Attachments can be large: on disk past a few megabytes, not in memory.
    archive = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        logbook.export_zip(data, archive)
    except OSError as e:
        archive.close()
        return jsonify({'message': f'The export could not be written: {e}'}), 500
    archive.seek(0)
    return send_file(archive, mimetype='application/zip', as_attachment=True,
                     download_name=f'{name}.zip', max_age=0)


# ── The external ELOG ────────────────────────────────────────────────────────

@bp.route('/logbook/entries/<identifier>/elog', methods=['POST'])
@jwt_required_custom
def post_entry_to_elog(identifier):
    """Copy an entry, with its attachments, to the group's ELOG server (where that module is used)."""
    entry = logbook.get(identifier)
    if entry is None:
        return jsonify({'message': 'This entry does not exist (any more).'}), 404
    _about(entry)
    from ..services import site
    if not site.load()['modules'].get('elog', True):
        return jsonify({'message': 'This installation does not use an ELOG server.'}), 409
    from ..services.elog_client import ElogError, get_elog_client
    try:
        number = logbook.post_to_elog(identifier, get_elog_client())
    except LogbookError as e:
        return _refused(e)
    except ElogError as e:
        return jsonify({'message': str(e)}), 502
    return jsonify({**_shown(logbook.get(identifier)), 'message': f'Posted to the ELOG as #{number}'}), 200
