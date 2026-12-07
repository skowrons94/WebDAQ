# app/routes/ui.py
"""
The pages, served by the DAQ server itself.

The web interface is built once into plain files (`npm run build:static` in
frontend/, written to frontend/out/) and served from here: one process, one
port, nothing but Python at run time. That is what an installation, a service,
a container or a Windows computer runs. (A developer can run the Next.js
development server next to it instead; it then answers /api/cache and
/api/jsroot itself.)

When those files are there (frontend/out/, or the directory WEBDAQ_UI_DIR
names), this blueprint serves them. With or without them it answers:

    /healthz              200 and nothing else: is the server answering. What
                          the supervisor's watchdog and a container's health
                          check ask.
    /api/server-control   GET: the server is up, and in which directory; its
                          log for operators. POST: a clean stop, for this
                          computer only, with the control token (the service
                          being stopped, `standalone.py stop`). The pages
                          neither start nor stop the server: it runs as a
                          service. Restarting it is on the System page
                          (routes/diagnostics.py).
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
import secrets
import threading
import time

from flask import Blueprint, Response, jsonify, redirect, request, send_from_directory
from flask_jwt_extended import verify_jwt_in_request
from werkzeug.utils import safe_join

from ..utils import instance
from ..utils.files import replace as replace_file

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
    from ..utils.jwt_utils import session_matches
    try:
        if verify_jwt_in_request(optional=True) is None:
            return None
        user = db.session.get(User, int(get_jwt_identity()))
        if user is None or not user.active or not session_matches(user, get_jwt()):
            return None
    except Exception:
        return None
    return user


def _operates(user) -> bool:
    """Whether this account may change things: an operator or an administrator."""
    from ..models.user import ROLE_RANK
    return user is not None and ROLE_RANK.get(user.role, -1) >= ROLE_RANK['operator']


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


# Changes when the server is started again and says nothing else: a page that
# lost the server for a moment uses it to tell "the same server is back" (it
# carries on as it was) from "another one" (it loads everything afresh).
_INSTANCE = secrets.token_hex(8)


@bp.route('/healthz', methods=['GET'])
def healthz():
    """Is the server answering. Says nothing about it, needs no session and
    touches nothing — neither the database nor the hardware — so that it
    answers for as long as the web server itself does."""
    return Response('ok\n', mimetype='text/plain', headers={'Cache-Control': 'no-store'})


def _version() -> str:
    # Public like the rest of this answer: the pages show it in their footer,
    # and the supervisor that installed an update reads here whether the
    # version it started is the one that answers (server/update_engine.py).
    try:
        from ..services import updates
        return updates.running_version()
    except Exception:
        return 'unknown'


@bp.route('/api/server-control', methods=['GET'])
def server_status():
    """
    Running, and in which directory — nothing an operator at the screen could
    not see, so it needs no session (the login page shows it). The log may hold
    more: it is for an operator.
    """
    body = {'running': True, 'currentDirectory': os.getcwd(), 'testMode': _test_mode(),
            'instance': _INSTANCE, 'version': _version()}
    if request.args.get('logs') == '1':
        user = _session_account()
        if not _operates(user):
            return jsonify({'success': False,
                            'error': 'Log in first: this needs a valid WebDAQ session.'}), 401
        content, size = _log_tail()
        body.update(log=content, logSize=size, truncated=size > LOG_TAIL_BYTES)
    return jsonify(body), 200


# Set by main.py to its clean shutdown (stop the run, release the hardware).
shutdown = None


def _stop_from_this_computer() -> bool:
    """
    A stop that needs no session: sent from the computer the server runs on,
    with the token the server wrote to its private file at start
    (utils/control_token.py). Both, always — the token alone is not enough
    from another address or through a proxy, where it could only have leaked.

    "This computer" is the loopback address, and for a server that listens on
    one address only (--host 192.168.1.5), that address: it is the only one
    such a server can be reached at, also from the computer it runs on.
    """
    from ..services import accounts
    from ..utils import control_token
    headers = request.headers
    given = headers.get(control_token.HEADER)
    if not given:
        return False
    forwarded_for = headers.get('X-Forwarded-For') or headers.get('X-Real-IP')
    if not accounts.is_this_computer(
            request.remote_addr, forwarded_for=forwarded_for,
            origin=headers.get('Origin'), forwarded=headers.get('Forwarded')):
        # A browser never sends this request (Origin), and nothing that came
        # through a proxy counts, exactly as for the loopback address.
        if (accounts.behind_proxy() or forwarded_for or headers.get('Forwarded') or headers.get('Origin')
                or not control_token.from_own_address(request.remote_addr)):
            return False
    return control_token.matches(given)


@bp.route('/api/server-control', methods=['POST'])
def server_control():
    """
    stop: for this computer itself, showing the server's control token. The
    server stops the way Ctrl+C would, closing a run in progress, and stays
    stopped (exit code 0) until its service is started again.

    Nobody stops the server from a page: it runs as a service, and a page that
    could stop it could not start it again. An administrator can restart it
    from the System page.
    """
    data = request.get_json(silent=True)
    action = data.get('action') if isinstance(data, dict) else None
    if action != 'stop':
        return jsonify({'success': False, 'error': 'Unknown action.'}), 400
    if not _stop_from_this_computer():
        return jsonify({'success': False,
                        'error': 'The DAQ server is stopped on the DAQ computer (its service, or '
                                 'standalone.py stop), not from a page.'}), 401
    if shutdown is None:
        return jsonify({'success': False, 'error': 'This server cannot be stopped this way.'}), 409
    logger.warning('The DAQ server is being stopped from this computer (the stop command)')

    def later():
        time.sleep(0.5)          # let this answer reach the caller first
        shutdown()
    threading.Thread(target=later, name='stop-command', daemon=True).start()
    return jsonify({'success': True}), 200


_CACHE_DEFAULTS = {
    'visualization-channels': {'selectedBoardsChannelsPSD': [], 'selectedBoardsChannelsWaveform': []},
    'wave-config': {'selectedWaveform': {}},
}


def _cache_path(kind: str) -> str:
    directory = os.path.join(instance.instance_dir(), 'ui-cache')
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, f'{kind}.json')


@bp.route('/api/cache', methods=['GET'])
def read_cache():
    # Like every other route: these are the experiment's view choices, for
    # those who may open it.
    if _session_account() is None:
        return jsonify({'success': False, 'error': 'Log in first.', 'message': 'Log in first.'}), 401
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
    # Shared by everyone who opens the pages: not for an account that only looks.
    user = _session_account()
    if user is None:
        return jsonify({'success': False, 'error': 'Log in first.'}), 401
    if not _operates(user):
        return jsonify({'success': False, 'error': 'This account can look but not change anything.',
                        'code': 'read_only'}), 403
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    kind, data = body.get('type'), body.get('data')
    if not isinstance(kind, str) or kind not in _CACHE_DEFAULTS or not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Invalid data type'}), 400
    text = json.dumps(data, indent=2)
    if len(text) > 256 * 1024:
        return jsonify({'success': False, 'error': 'Too large'}), 413
    try:
        path = _cache_path(kind)
        # One temporary file per write: two pages saving at once must not
        # share one (the second rename then found it gone).
        temporary = f'{path}.{os.getpid()}.{threading.get_ident()}.{time.monotonic_ns()}.tmp'
        try:
            with open(temporary, 'w', encoding='utf-8') as f:
                f.write(text)
            replace_file(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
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
        if not os.path.isfile(os.path.join(root, 'api', 'jsroot')):
            return _not_found(root)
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
