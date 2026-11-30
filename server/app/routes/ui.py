# app/routes/ui.py
"""
The pages, served by the DAQ server itself.

The web interface can run as its own Next.js server, which also launches the
DAQ server in the directory chosen on the page. Or it can be built once into
plain files (`npm run build:static` in frontend/, written to frontend/out/) and
served from here: one process, one port, nothing but Python at run time. That
is what a packaged installation, a service, a container or a Windows computer
runs.

When those files are there (frontend/out/, or the directory WEBDAQ_UI_DIR
names), this blueprint serves them and answers the three addresses the pages
otherwise ask the Next.js server for:

    /api/server-control   is the DAQ server up, and where; its log. It cannot
                          start or stop anything here: this *is* the server,
                          started by whoever runs the computer.
    /api/cache            small per-installation view preferences
    /api/jsroot           the JSROOT library the plots are drawn with

Every address the DAQ's own routes do not claim comes here, and is a page, a
file of the build, or a 404.
"""
import gzip
import json
import logging
import mimetypes
import os
import re
import threading

from flask import Blueprint, Response, jsonify, redirect, request, send_from_directory
from flask_jwt_extended import verify_jwt_in_request
from werkzeug.utils import safe_join

from ..utils import instance

logger = logging.getLogger(__name__)

bp = Blueprint('ui', __name__)

_SERVER_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOG_FILENAME = 'server.log'
LOG_TAIL_BYTES = 256 * 1024

# A year: these file names carry a hash of their content.
_IMMUTABLE = 31536000


def ui_dir():
    """Where the built pages are, or None when this server does not serve them."""
    path = os.environ.get('WEBDAQ_UI_DIR') or os.path.join(os.path.dirname(_SERVER_DIR), 'frontend', 'out')
    return path if os.path.isfile(os.path.join(path, 'index.html')) else None


def _session_account():
    """The account of this request's session, or None. For addresses that are
    public in part (utils/jwt_utils.py lets them through without one)."""
    from .. import db
    from ..models.user import User
    from flask_jwt_extended import get_jwt, get_jwt_identity
    try:
        if verify_jwt_in_request(optional=True) is None:
            return None
        user = db.session.get(User, int(get_jwt_identity()))
    except Exception:
        return None
    if user is None or not user.active or int(get_jwt().get('ver', 0)) != (user.session_version or 0):
        return None
    return user


# ── What the pages ask the web server ────────────────────────────────────────

def _test_mode() -> bool:
    return str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')


def _log_tail():
    path = os.environ.get('WEBDAQ_LOG_FILE') or os.path.join(os.getcwd(), LOG_FILENAME)
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            f.seek(max(0, size - LOG_TAIL_BYTES))
            return f.read().decode('utf-8', 'replace'), size
    except OSError:
        return '', 0


@bp.route('/api/server-control', methods=['GET'])
def server_status():
    """
    Running, and in which directory — nothing an operator at the screen could
    not see, so it needs no session (the login page shows it). The log may hold
    more: it is for an operator.

    `standalone` tells the page that this server was not launched by it, so it
    offers no Start or Stop.
    """
    body = {'running': True, 'currentDirectory': os.getcwd(), 'testMode': _test_mode(),
            'standalone': True}
    if request.args.get('logs') == '1':
        user = _session_account()
        if user is None or not user.has_role('operator'):
            return jsonify({'success': False,
                            'error': 'Log in first: this needs a valid WebDAQ session.'}), 401
        content, size = _log_tail()
        body.update(log=content, logSize=size, truncated=size > LOG_TAIL_BYTES)
    return jsonify(body), 200


@bp.route('/api/server-control', methods=['POST'])
def server_control():
    data = request.get_json(silent=True) or {}
    if data.get('action') == 'start':
        # Asked of a server that answers: it is started.
        return jsonify({'success': True}), 200
    return jsonify({'success': False, 'standalone': True,
                    'error': 'This DAQ server was started on its own, not from this page. Stop or '
                             'restart it where it was started: the terminal, lunadaq, or the '
                             'service manager of the computer.'}), 409


_CACHE_DEFAULTS = {
    'visualization-channels': {'selectedBoardsChannelsPSD': [], 'selectedBoardsChannelsWaveform': []},
    'wave-config': {'selectedWaveform': {}},
    # The directories the page offers to start an experiment in: only a
    # launcher has use for them.
    'working-directories': {'directories': []},
}


def _cache_path(kind: str) -> str:
    directory = os.path.join(instance.instance_dir(), 'ui-cache')
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, f'{kind}.json')


@bp.route('/api/cache', methods=['GET'])
def read_cache():
    kind = request.args.get('type') or ''
    if kind not in _CACHE_DEFAULTS:
        return jsonify({'success': False, 'error': 'Invalid data type'}), 400
    stored = {}
    try:
        with open(_cache_path(kind), 'r', encoding='utf-8') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        pass
    if not isinstance(stored, dict):
        stored = {}
    return jsonify({'success': True, 'data': {**_CACHE_DEFAULTS[kind], **stored}}), 200


@bp.route('/api/cache', methods=['POST'])
def write_cache():
    if _session_account() is None:
        return jsonify({'success': False, 'error': 'Log in first.'}), 401
    body = request.get_json(silent=True) or {}
    kind, data = body.get('type'), body.get('data')
    if kind not in _CACHE_DEFAULTS or not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Invalid data type'}), 400
    try:
        with open(_cache_path(kind), 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
    except OSError as e:
        logger.error(f'Could not save the {kind} preferences: {e}')
        return jsonify({'success': False, 'error': 'Failed to write cache data'}), 500
    return jsonify({'success': True}), 200


# ── The pages themselves ─────────────────────────────────────────────────────

# Scripts, styles and pages compress five- to tenfold, which is the difference
# between usable and not over a VPN. Compressed once per file and kept: the
# build does not change while the server runs.
_COMPRESSIBLE = ('.js', '.css', '.html', '.txt', '.json', '.svg', 'api/jsroot')
_gzipped = {}
_gzip_lock = threading.Lock()


def _gzip_of(full: str):
    key = (full, os.path.getmtime(full))
    with _gzip_lock:
        body = _gzipped.get(key)
    if body is None:
        with open(full, 'rb') as f:
            body = gzip.compress(f.read(), 6)
        with _gzip_lock:
            _gzipped[key] = body
    return body


def _send(root: str, relative: str, status: int = 200, **kwargs):
    full = safe_join(root, relative)
    if (relative.endswith(_COMPRESSIBLE) and os.path.getsize(full) >= 1024
            and 'gzip' in (request.headers.get('Accept-Encoding') or '').lower()):
        mimetype = kwargs.get('mimetype') or mimetypes.guess_type(relative)[0] or 'application/octet-stream'
        response = Response(_gzip_of(full), mimetype=mimetype)
        response.headers['Content-Encoding'] = 'gzip'
        response.headers['Vary'] = 'Accept-Encoding'
        if kwargs.get('max_age'):
            response.headers['Cache-Control'] = f"public, max-age={kwargs['max_age']}"
    else:
        response = send_from_directory(root, relative, **kwargs)
    response.status_code = status
    if relative.startswith('_next/static/'):
        response.headers['Cache-Control'] = f'public, max-age={_IMMUTABLE}, immutable'
    elif relative.endswith(('.html', '.txt')):
        # A page names the hashed files it needs: an old copy of it after an
        # upgrade would ask for files that are no longer there.
        response.headers['Cache-Control'] = 'no-cache'
    return response


def _not_found(root):
    wants_page = 'text/html' in (request.headers.get('Accept') or '')
    if root and wants_page and os.path.isfile(os.path.join(root, '404.html')):
        return _send(root, '404.html', status=404)
    return jsonify({'message': 'Not found'}), 404


@bp.route('/', defaults={'path': ''}, methods=['GET'])
@bp.route('/<path:path>', methods=['GET'])
def page(path):
    root = ui_dir()
    if root is None:
        return _not_found(None)

    if path == 'api/jsroot':
        return _send(root, 'api/jsroot', mimetype='text/javascript', max_age=86400)

    # A run's page used to be /logbook/<number>; links and bookmarks still are.
    old_run = re.fullmatch(r'logbook/(\d+)/?', path)
    if old_run:
        return redirect(f'/logbook/run?n={old_run.group(1)}', code=302)

    path = path.rstrip('/')
    for candidate in ((path,) if path else ()) + (f'{path}.html' if path else 'index.html',
                                                   f'{path}/index.html' if path else 'index.html'):
        # safe_join refuses anything that would leave the build directory.
        full = safe_join(root, candidate)
        if full is not None and os.path.isfile(full):
            return _send(root, candidate)
    return _not_found(root)
