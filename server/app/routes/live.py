"""
POST /live: many live-data GETs in one request.

A page with sixty spectra used to make sixty requests every refresh, each
with its own headers and login check, six at a time (the browser's limit per
server). Here the browser sends the list once:

    {"items": [{"path": "/histograms/0/3", "params": {"width": 640}, "have": "9f3a…"}, …]}

and gets the answers in the same order:

    {"items": [{"v": "9f3a…", "same": true},
               {"v": "41c0…", "status": 200, "data": {…}}, …]}

``v`` is a fingerprint of the answer. ``have`` is the fingerprint of what the
browser already holds: when nothing changed (a stopped run, a quiet channel)
only the fingerprint comes back. Each item goes through the server as a GET
of its own, with the caller's login, so it is answered and refused exactly as
it would be alone. Only the read-only live-data paths below are accepted.
"""

import hashlib
import json
import re

from flask import Blueprint, current_app, jsonify, request

bp = Blueprint('live', __name__)

MAX_ITEMS = 256

# Read-only paths whose answers change while a run goes on. Not every GET:
# the beam-current module's own reads ask the device (/current/get/...).
ALLOWED = re.compile(
    r'^/(?:'
    r'histograms/[^/]+/\d+(?:/(?:energy|qlong|qshort|interval))?'
    r'|histograms/roi_integrals'
    r'|experiment/stats|experiment/rate_history'
    r'|waveforms/(?:1|2|probe1|probe2)/[^/]+/\d+'
    r'|(?:psd|qlong|qshort)/[^/]+/\d+'
    r'|coincidences/status'
    r'|coincidences/[^/]+/(?:spectrum/[^/]+/\d+|dt/[^/]+/[^/]+/[^/]+|sum|matrix)'
    r'|current/(?:data|history|accumulated|total_accumulated|status|is_connected)'
    # The run state and the status lines that every page polls.
    r'|experiment/(?:get_run_status|get_start_time|get_run_number|get_save_data'
    r'|get_board_status|file_bandwidth)'
    # The dashboard's configuration, and its revision, asked every few seconds.
    r'|histograms/config(?:/revision)?|waveforms/status_per_board|stats/run/status|digitizer/connectivity'
    r')$'
)


def fingerprint(status: int, body: bytes) -> str:
    return hashlib.blake2b(b'%d:' % status + body, digest_size=8).hexdigest()


def _answer(client, item, headers):
    if not isinstance(item, dict) or not isinstance(item.get('path'), str):
        return {'status': 400, 'data': {'error': 'Each item needs a path.', 'message': 'Each item needs a path.'}}
    path = item['path']
    if not ALLOWED.match(path):
        return {'status': 400, 'data': {'error': f'{path} cannot be fetched through /live.', 'message': f'{path} cannot be fetched through /live.'}}
    params = item.get('params') if isinstance(item.get('params'), dict) else {}
    params = {str(k): str(v) for k, v in params.items() if v is not None}
    resp = client.get(path, query_string=params, headers=headers,
                      environ_base={'REMOTE_ADDR': request.remote_addr or '127.0.0.1'})
    body = resp.get_data()
    status = resp.status_code
    v = fingerprint(status, body)
    if item.get('have') == v:
        return {'v': v, 'same': True}
    try:
        data = json.loads(body) if body.strip() else ''
    except ValueError:
        data = body.decode('utf-8', 'replace')
    return {'v': v, 'status': status, 'data': data}


@bp.route('/live', methods=['POST'])
def live():
    # The login is checked by require_session, as for any route; each item
    # is checked again on its own path.
    payload = request.get_json(silent=True) or {}
    items = payload.get('items', [])
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        return jsonify({'error': f'Send "items", a list of at most {MAX_ITEMS}.', 'message': f'Send "items", a list of at most {MAX_ITEMS}.'}), 400
    headers = {k: v for k, v in request.headers.items()
               if k.lower() in ('authorization', 'x-forwarded-for')}
    client = current_app.test_client(use_cookies=False)
    return jsonify({'items': [_answer(client, item, headers) for item in items]})
