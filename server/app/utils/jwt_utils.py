# app/utils/jwt_utils.py
"""
Sessions, and who may do what with one.

Every request goes through `require_session` (registered in create_app), so a
route is closed unless it is listed as public here — a new route cannot be left
open by forgetting a decorator. It checks, in this order:

* the token is one this server signed (flask-jwt-extended);
* its account still exists, is active, and has not changed its password since;
* a viewer only reads: any request that is not a GET is refused, as is a GET
  that acts (ACTING_GETS).
"""
from functools import wraps

from flask import g, jsonify, request
from flask_jwt_extended import (create_access_token, get_jwt, get_jwt_identity, jwt_required,
                                verify_jwt_in_request)

# Open without a session: logging in, the first-run setup, whether a run is
# going (asked by scripts/lunadaq before it stops the server), and what the
# installation is called.
PUBLIC_ENDPOINTS = frozenset({
    'auth.login',
    'auth.status',
    'auth.setup',
    'experiment.run_active',
    # The installation's name and which modules it uses: the login page shows
    # the first, and nothing in either is a secret.
    'site.get_site',
    # The pages and their files (routes/ui.py): an empty shell until someone
    # logs in. The addresses under /api/ that are public only in part check
    # the session themselves.
    'ui.page',
    'ui.server_status',
    'ui.server_control',
    'ui.read_cache',
    'ui.write_cache',
    'static',
})

# Not GETs, but nothing a viewer should be kept from: their own password.
VIEWER_MAY_POST = frozenset({
    'auth.change_password',
})

# GETs that change something, for historical reasons. A new route that acts
# should be a POST; these are refused to viewers by name.
ACTING_GETS = frozenset({
    'current.set_ip_port',
    'current.connect',
    'current.start_acquisition',
    'current.set_setting',
    'digitizer.update',
    'digitizer.set_polarity',
    'digitizer.set_channel_enable',
    'digitizer.set_setting',
})

_READ_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})


def generate_token(user):
    """A session for this account (a User, or the id of one)."""
    from ..models.user import User

    if not isinstance(user, User):
        from .. import db
        found = db.session.get(User, int(user))
        if found is None:
            # PyJWT >= 2.10 requires the "sub" claim to be a string.
            return create_access_token(identity=str(user))
        user = found
    return create_access_token(identity=str(user.id),
                               additional_claims={'ver': user.session_version or 0, 'key': user.key})


def get_current_user():
    # Identity is stored as a string in the token; cast back to int for callers.
    identity = get_jwt_identity()
    return int(identity) if identity is not None else None


def session_matches(user, claims) -> bool:
    """Whether a token's claims are a live session of this account: issued for
    this very account (not an earlier one with the same row number) and not
    ended since by a password change."""
    try:
        version = int(claims.get('ver', 0))
    except (TypeError, ValueError):
        return False
    return bool(user.key) and claims.get('key') == user.key and version == (user.session_version or 0)


def current_account():
    """The User making this request (set by require_session), or None."""
    return getattr(g, 'account', None)


def _refuse(message, status, code):
    return jsonify({'message': message, 'code': code}), status


def require_session():
    """before_request: see the module comment."""
    # A CORS preflight carries no token, and an unknown URL is Flask's 404.
    if request.method == 'OPTIONS' or request.endpoint is None:
        return None
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None

    # Missing, expired or malformed: flask-jwt-extended answers 401/422 itself.
    verify_jwt_in_request()

    from .. import db
    from ..models.user import User

    try:
        user = db.session.get(User, int(get_jwt_identity()))
    except (TypeError, ValueError):
        user = None
    if user is None or not user.active:
        return _refuse('This account is no longer active. Log in again.', 401, 'account_inactive')
    if not session_matches(user, get_jwt()):
        return _refuse('This session has ended (the password was changed, or the account '
                       'replaced). Log in again.', 401, 'session_ended')
    g.account = user

    if user.role == 'viewer':
        acts = (request.method not in _READ_METHODS and request.endpoint not in VIEWER_MAY_POST)
        if acts or request.endpoint in ACTING_GETS:
            return _refuse('This account can look but not change anything. Ask an '
                           'administrator for an operator account.', 403, 'read_only')
    return None


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_account()
        if user is None or not user.has_role('admin'):
            return _refuse('Only an administrator can manage the accounts.', 403, 'admin_only')
        return view(*args, **kwargs)
    return wrapper


# Decorator for protected routes. Kept on the routes that carry it — it is what
# makes get_jwt_identity() available inside them — but require_session is what
# closes the door.
jwt_required_custom = jwt_required()
