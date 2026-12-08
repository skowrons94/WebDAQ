# app/routes/elog.py
"""
REST endpoints for the PSI ELOG logbook.

Reading, searching and posting go through ElogClient, which holds the shared
service account. Entries are attributed to the WebDAQ user who posts them via
the ``Author`` attribute, unless the composer overrides it.
"""

import json
import mimetypes
import os

from flask import Blueprint, request, jsonify, Response, current_app

from ..models.run_metadata import RunMetadata
from ..utils.jwt_utils import jwt_required_custom, get_current_user, current_account, experiment_admin_required
from ..logbook.elog_client import get_elog_client, ElogError
from ..logbook import elog_import, run_report
from ..services import site

bp = Blueprint('elog', __name__)

elog_client = get_elog_client()


def current_username() -> str:
    """The WebDAQ user making the request, used as the default ELOG author."""
    user = current_account()
    return user.username if user else ''


@bp.route('/elog/settings', methods=['GET'])
@jwt_required_custom
def get_settings():
    """ELOG connection settings; the password is returned masked."""
    settings = elog_client.get_settings()
    settings['default_author'] = current_username()
    return jsonify(settings)


@bp.route('/elog/settings', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_settings():
    """Update the connection settings. An empty password keeps the stored one."""
    from ..utils import inputs
    data = inputs.body()
    # All of it checked before anything is kept: a refusal changes nothing.
    values = dict(
        enabled=inputs.boolean(data, 'enabled'),
        url=inputs.text(data, 'url', max_len=500),
        user=inputs.text(data, 'user', max_len=100),
        password=inputs.text(data, 'password', max_len=200, strip=False),
        default_attributes=inputs.mapping(data, 'default_attributes'),
    )
    elog_client.set_settings(**values)
    return jsonify({'message': 'ELOG settings updated', 'settings': elog_client.get_settings()})


@bp.route('/elog/test', methods=['POST'])
@jwt_required_custom
def test_connection():
    """Check the server answers with the configured account."""
    return jsonify(elog_client.test_connection())


@bp.route('/elog/entries', methods=['GET'])
@jwt_required_custom
def list_entries():
    """Recent entries, newest first, or the results of a text search."""
    try:
        limit = max(1, min(int(request.args.get('limit', 20)), 100))
        offset = max(0, int(request.args.get('offset', 0)))
    except ValueError:
        return jsonify({'message': 'limit and offset must be numbers'}), 400

    search = (request.args.get('search') or '').strip()
    try:
        if search:
            return jsonify(elog_client.search_entries(search, limit=limit))
        return jsonify(elog_client.list_entries(limit=limit, offset=offset))
    except ElogError as e:
        return jsonify({'message': str(e)}), 502


@bp.route('/elog/entries/<int:msg_id>', methods=['GET'])
@jwt_required_custom
def read_entry(msg_id):
    """A single entry, with its full text and attachment URLs."""
    try:
        return jsonify(elog_client.read_entry(msg_id))
    except ElogError as e:
        return jsonify({'message': str(e)}), 502


@bp.route('/elog/entries', methods=['POST'])
@jwt_required_custom
def post_entry():
    """
    Submit a new entry, or a reply to an existing one.

    Accepts JSON, or multipart/form-data when there are attachments (attributes
    then arrive as an 'attributes' JSON string alongside the files).
    """
    attachments = []
    if request.files:
        data = request.form.to_dict()
        try:
            data['attributes'] = json.loads(data.get('attributes') or '{}')
        except ValueError:
            return jsonify({'message': 'attributes must be a JSON object'}), 400
        attachments = request.files.getlist('attachments')
    else:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'message': 'The entry is a JSON object.'}), 400

    from ..utils import inputs
    text = inputs.text(data, 'text', default='', max_len=200000, strip=False)
    attributes = dict(inputs.mapping(data, 'attributes', default={}) or {})
    reply_to = data.get('reply_to') or None
    if reply_to is not None:
        reply_to = inputs.index(reply_to, 'reply_to', lo=1)
    # Any case, as the ELOG client takes it.
    encodings = {'plain': 'plain', 'html': 'HTML', 'elcode': 'ELCode'}
    if data.get('encoding') is not None:
        if not isinstance(data['encoding'], str) or data['encoding'].lower() not in encodings:
            return jsonify({'message': 'encoding is plain, HTML or ELCode.'}), 400
        data['encoding'] = encodings[data['encoding'].lower()]
    # Arrives as the string 'true' when the form is multipart.
    suppress = str(data.get('suppress_email', '')).lower() in ('1', 'true', 'yes')

    if not text.strip() and not attachments:
        return jsonify({'message': 'The entry is empty.'}), 400

    # Attribution: the shared account authenticates, the WebDAQ user signs.
    if not attributes.get('Author'):
        attributes['Author'] = current_username() or site.name()

    try:
        msg_id = elog_client.post_entry(
            text=text,
            attributes=attributes,
            reply_to=int(reply_to) if reply_to else None,
            attachments=attachments,
            encoding=data.get('encoding', 'plain'),
            suppress_email=suppress,
        )
    except ElogError as e:
        return jsonify({'message': str(e)}), 502
    except (TypeError, ValueError) as e:
        return jsonify({'message': f'Invalid entry: {e}'}), 400

    return jsonify({'id': msg_id, 'message': f'Posted entry #{msg_id}'}), 201


@bp.route('/elog/attributes', methods=['GET'])
@jwt_required_custom
def get_attributes():
    """
    The attribute fields this logbook uses, learned from recent entries, plus
    the defaults from settings and the author to pre-fill.
    """
    settings = elog_client.get_settings()
    try:
        names = elog_client.attribute_names()
    except ElogError as e:
        return jsonify({'message': str(e)}), 502
    return jsonify({
        'names': names,
        'defaults': settings.get('default_attributes', {}),
        'author': current_username(),
    })


@bp.route('/elog/fields', methods=['GET'])
@jwt_required_custom
def get_fields():
    """
    The entry form as the logbook itself defines it: every field, its type, the
    values it accepts and whether it is required.

    Any query parameter other than the reserved ones is passed back as the value
    of a conditional attribute, so a logbook whose fields depend on (say)
    Category can be asked what the rest of the form looks like once one is
    chosen.
    """
    condition = {k: v for k, v in request.args.items() if k not in ('limit', 'offset')}
    try:
        described = elog_client.describe_fields(condition or None)
    except ElogError as e:
        return jsonify({'message': str(e)}), 502
    described['author'] = current_username()
    described['defaults'] = elog_client.get_settings().get('default_attributes', {})
    return jsonify(described)


@bp.route('/elog/run_draft/<int:run_number>', methods=['GET'])
@jwt_required_custom
def get_run_draft(run_number):
    """
    A draft entry describing one run, for the operator to edit before posting.

    The logbook's field definitions are fetched first so the draft only fills in
    attributes this logbook actually has. If they cannot be read the body text is
    still produced — it is the useful half — and the attributes come back empty.
    """
    fields = []
    try:
        fields = elog_client.describe_fields().get('fields', [])
    except ElogError:
        pass          # no logbook configured yet; the text alone is still worth having

    try:
        draft = run_report.build_draft(run_number, fields)
    except LookupError as e:
        return jsonify({'message': str(e)}), 404

    if not draft['attributes'].get('Author'):
        draft['attributes']['Author'] = current_username() or site.name()
    return jsonify(draft)


@bp.route('/elog/runs', methods=['GET'])
@jwt_required_custom
def list_runs_for_draft():
    """Runs that can be written up, newest first — the composer's run picker."""
    try:
        limit = max(1, min(int(request.args.get('limit', 50)), 500))
    except ValueError:
        limit = 50
    runs = (RunMetadata.query
            .order_by(RunMetadata.run_number.desc())
            .limit(limit).all())
    return jsonify({'runs': [{
        'run_number': r.run_number,
        'start_time': r.start_time.isoformat() if r.start_time else None,
        'end_time': r.end_time.isoformat() if r.end_time else None,
        'run_type': r.run_type,
        'target_name': r.target_name,
        'accumulated_charge': r.accumulated_charge,
        'flag': r.flag,
        'complete': r.end_time is not None,
    } for r in runs]})


@bp.route('/elog/attachment', methods=['GET'])
@jwt_required_custom
def download_attachment():
    """Proxy an attachment: the browser has no session on the ELOG server."""
    url = request.args.get('url', '')
    try:
        content = elog_client.download_attachment(url)
    except ElogError as e:
        return jsonify({'message': str(e)}), 502

    name = os.path.basename(url.split('?')[0]) or 'attachment'
    content_type = mimetypes.guess_type(name)[0] or 'application/octet-stream'
    # Only pictures and PDFs are shown in place. Anything else is downloaded
    # rather than rendered, so an HTML or SVG attachment cannot run as a page
    # served by this server.
    inline = ((content_type.startswith('image/') and content_type != 'image/svg+xml')
              or content_type == 'application/pdf')
    disposition = 'inline' if inline else 'attachment'
    return Response(content, mimetype=content_type,
                    headers={'Content-Disposition': f'{disposition}; filename="{name}"',
                             'X-Content-Type-Options': 'nosniff'})


# ── Importing an ELOG into the logbook (logbook/elog_import.py) ──────────────

@bp.route('/elog/import', methods=['GET'])
@jwt_required_custom
def import_status():
    """How far the import is: state idle, running, done or failed."""
    return jsonify(elog_import.status())


@bp.route('/elog/import', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def start_import():
    """
    Import an ELOG into the logbook: the logbook folder as a .zip or .log
    files (multipart, field "files"), or {"source": "server"} for the ELOG
    server set under Settings → ELOG. Answers 202 and runs on its own.
    """
    uploads = request.files.getlist('files') if request.files else []
    if uploads:
        kept = []
        try:
            for upload in uploads:
                name = os.path.basename(upload.filename or 'upload')
                if not name.lower().endswith(('.zip', '.log')):
                    raise elog_import.ImportError_(f'{name}: give a .zip of the logbook folder or .log files.')
                kept.append(elog_import.keep_upload(upload.stream, name))
            # Which logbook the files are (optional): by default the .zip's folder.
            state = elog_import.start(current_app._get_current_object(), 'files', current_username(), files=kept,
                                      logbook=str(request.form.get('logbook') or ''))
        except elog_import.ImportError_ as e:
            for path, _ in kept:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            return jsonify({'message': str(e)}), 409 if 'already going' in str(e) else 400
        return jsonify(state), 202
    data = request.get_json(silent=True) or {}
    if data.get('source') != 'server':
        return jsonify({'message': 'Give the ELOG files, or source "server".'}), 400
    if not elog_client.url:
        return jsonify({'message': 'No ELOG server is set. Set it under Settings → ELOG, or import its files.'}), 400
    try:
        state = elog_import.start(current_app._get_current_object(), 'server', current_username(),
                                  client=elog_client)
    except elog_import.ImportError_ as e:
        return jsonify({'message': str(e)}), 409
    return jsonify(state), 202
