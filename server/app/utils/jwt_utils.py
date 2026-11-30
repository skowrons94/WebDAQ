# app/utils/jwt_utils.py
"""
Sessions, and who may do what with one.

Every request goes through `require_session` (registered in create_app), so a
route is closed unless it is listed as public here — a new route cannot be left
open by forgetting a decorator. It checks, in this order:

* the token is one this server signed (flask-jwt-extended);
* its account still exists, is active, and has not changed its password since;
* the account may open THIS experiment (services/experiment_access.py): where
  the experiment is for its members only, anyone else is refused everything
  but what they need to understand why and to leave (NOT_MEMBER_MAY);
* a viewer only reads: any request that is not a GET is refused, as is a GET
  that acts (ACTING_GETS). "Viewer" is the role in this experiment.

Two different questions are asked about an account, and the names here keep
them apart:

* what it is in this experiment — `experiment_role()`, `has_experiment_role()`,
  `experiment_admin_required`. Everything about the experiment asks this.
* whether it administers the installation — `is_installation_admin()`,
  `installation_admin_required`. Accounts, the installation's settings and the
  backups ask this; being administrator of an experiment is not enough.

`current_account().role` and `.has_role()` are the account's role in the
installation: right for the second question only.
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

# What an account that is not a member of a restricted experiment may still do:
# learn that (the page asks /me and explains), and look after its own password.
# Logging out is the page forgetting the session; it asks the server nothing.
NOT_MEMBER_MAY = frozenset({
    'auth.me',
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


def experiment_role():
    """What this request's account is in this experiment (viewer, operator,
    admin), or None: no session, or not a member of a restricted experiment."""
    return getattr(g, 'experiment_role', None)


def has_experiment_role(minimum: str) -> bool:
    from ..models.user import ROLE_RANK
    role = experiment_role()
    return role is not None and ROLE_RANK[role] >= ROLE_RANK[minimum]


def is_installation_admin() -> bool:
    """Whether this request's account administers the installation — more than
    administering the experiment it is looking at."""
    user = current_account()
    return user is not None and user.role == 'admin'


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

    from ..services import experiment_access
    access = experiment_access.load()
    role = experiment_access.role_in_experiment(user, access)
    g.experiment_role = role
    if role is None:
        if request.endpoint in NOT_MEMBER_MAY:
            return None
        return _refuse(experiment_access.not_member_message(access), 403, 'not_member')

    if role == 'viewer':
        acts = (request.method not in _READ_METHODS and request.endpoint not in VIEWER_MAY_POST)
        if acts or request.endpoint in ACTING_GETS:
            return _refuse('This account can look but not change anything. Ask an '
                           'administrator for an operator account.' if user.role == 'viewer' else
                           'In this experiment your account can look but not change anything. '
                           'Ask one of its administrators.', 403, 'read_only')
    return None


def installation_admin_required(view):
    """For what belongs to the installation: the accounts, its settings, the
    backups. An administrator of the experiment alone is refused."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not is_installation_admin():
            return _refuse('Only an administrator of the installation can do this.'
                           if experiment_role() == 'admin' else
                           'Only an administrator can manage the accounts.', 403, 'admin_only')
        return view(*args, **kwargs)
    return wrapper


def experiment_admin_required(view):
    """For what belongs to this experiment and is not every operator's to
    change: who may open it. Its administrators, and the installation's."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if experiment_role() != 'admin':
            return _refuse('Only an administrator of this experiment can do this.', 403, 'admin_only')
        return view(*args, **kwargs)
    return wrapper


# The name this guard had before experiments had administrators of their own.
# It has always meant the installation's; new code says which it means.
admin_required = installation_admin_required


# Decorator for protected routes. Kept on the routes that carry it — it is what
# makes get_jwt_identity() available inside them — but require_session is what
# closes the door.
jwt_required_custom = jwt_required()
