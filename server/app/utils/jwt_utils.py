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

A request may also carry an API token instead of a session
(services/api_tokens.py: `Authorization: Bearer wdq_...`). It is then the
request of the token's owner, seen by everything after this file as that
account with the token's role (`TokenAccount`) — never an administrator's —
and it is refused by name what no script should do (`TOKEN_MAY`,
`CLOSED_TO_TOKENS`, and both administrator guards).
"""
from functools import wraps

from flask import g, jsonify, request
from flask_jwt_extended import (create_access_token, get_jwt, get_jwt_identity,
                                verify_jwt_in_request)

# Open without a session: logging in, the first-run setup, whether a run is
# going (asked by scripts/lunadaq before it stops the server), and what the
# installation is called.
PUBLIC_ENDPOINTS = frozenset({
    'auth.login',
    # Making one's own account, where the installation allows it.
    'auth.register',
    'auth.status',
    'auth.setup',
    'experiment.run_active',
    # The installation's name and which modules it uses: the login page shows
    # the first, and nothing in either is a secret.
    'site.get_site',
    'site.get_logo',
    # The pages and their files (routes/ui.py): an empty shell until someone
    # logs in. The addresses under /api/ that are public only in part check
    # the session themselves.
    'ui.page',
    # Is the server answering: says nothing else (the supervisor's watchdog).
    'ui.healthz',
    'ui.server_status',
    'ui.server_control',
    'ui.read_cache',
    'ui.write_cache',
    'static',
})

# Not GETs, but nothing a viewer should be kept from: their own password, and
# their own API tokens (which can be no more than viewers themselves).
VIEWER_MAY_POST = frozenset({
    'auth.change_password',
    'auth.create_token',
    'auth.revoke_token',
    # Many reads in one request (routes/live.py); each is checked as a GET.
    'live.live',
    # Fits a peak of the live spectrum and returns it; stores nothing.
    'calib.fit',
    # An offline analysis: it reads converted runs and computes; it changes
    # no record (saving a workflow or a report is an operator's).
    'analysis.execute',
    'analysis.query_runs',
    # A person hiding a warning from themself for a while.
    'snoozes.set_snooze',
    'snoozes.clear_snooze',
})

# What an account that is not a member of a restricted experiment may still do:
# learn that (the page asks /me and explains), and look after its own password.
# Logging out is the page forgetting the session; it asks the server nothing.
NOT_MEMBER_MAY = frozenset({
    'auth.me',
    'auth.change_password',
    # Asking to be let in, and seeing that one has.
    'access.get_my_request',
    'access.ask_to_join',
    'access.withdraw_request',
})

# GETs that change something, for historical reasons. A new route that acts
# should be a POST; these are refused to viewers by name.
# GETs that change something. None any more: every address that acts takes
# POST, PUT or DELETE, so a link followed, a page prefetched or a script that
# only reads cannot act by mistake. Kept, empty, for the checks that use it.
ACTING_GETS: frozenset = frozenset()

_READ_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})

# ── What an API token is kept from, whatever its role ────────────────────────
# A token is a credential that sits in a script or a crontab. If it leaks it
# must not be able to make itself permanent or take the installation over.
#
# Whole blueprints, so that a route added to one later is closed without
# anyone remembering to: the accounts (passwords, users, the tokens
# themselves), the installation's settings and template, the list of
# experiments and switching between them, the backups, the update check.
BLUEPRINTS_CLOSED_TO_TOKENS = frozenset({'auth', 'site', 'experiments', 'backup', 'updates',
                                         # Depositing in a repository, and publishing there, is a
                                         # person's decision (a token may export: routes/exports.py).
                                         'deposits'})
# ...except, of the accounts' routes, asking who one is: a script checks its
# token with it. (Not auth.protected: asking whether a session is good for a
# role is the pages' question.)
TOKEN_MAY = frozenset({'auth.me'})
# And single routes elsewhere: who may open this experiment.
CLOSED_TO_TOKENS = frozenset({'access.set_access'})
# Beyond these lists, both administrator guards below refuse a token, and the
# addresses the pages share with the server's own controls (routes/ui.py: the
# server log, the shared view preferences) only know sessions.


def closed_to_tokens(endpoint) -> bool:
    if not endpoint or endpoint in TOKEN_MAY:
        return False
    return endpoint in CLOSED_TO_TOKENS or endpoint.split('.', 1)[0] in BLUEPRINTS_CLOSED_TO_TOKENS


class TokenAccount:
    """
    The owner of an API token, as the rest of the code sees it during the
    token's request: the same name and id, the token's role. Read-only — no
    route a token can reach changes an account.
    """

    def __init__(self, user, token):
        object.__setattr__(self, '_user', user)
        object.__setattr__(self, 'role', token.role)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, '_user'), name)

    def __setattr__(self, name, value):
        raise AttributeError('An account cannot be changed through an API token.')

    def has_role(self, minimum: str) -> bool:
        from ..models.user import ROLE_RANK
        return ROLE_RANK.get(self.role, -1) >= ROLE_RANK[minimum]

    def to_dict(self):
        return {**self._user.to_dict(), 'role': self.role}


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


def current_token():
    """The API token this request came with (an ApiToken), or None: a session."""
    return getattr(g, 'api_token', None)


def is_installation_admin() -> bool:
    """Whether this request's account administers the installation — more than
    administering the experiment it is looking at. Never through an API token."""
    user = current_account()
    return user is not None and user.role == 'admin' and current_token() is None


def _refuse(message, status, code):
    return jsonify({'message': message, 'code': code}), status


def require_session():
    """before_request: see the module comment."""
    # A CORS preflight carries no token, and an unknown URL is Flask's 404.
    if request.method == 'OPTIONS' or request.endpoint is None:
        return None
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None

    bearer = _bearer()
    from ..services import api_tokens
    token = None
    if api_tokens.looks_like_token(bearer):
        token, refused = _token_owner(bearer)
        if refused is not None:
            return refused
        user = api_tokens.owner_of(token)
        # What the routes see: the owner, with the token's role.
        g.api_token = token
        g.account = TokenAccount(user, token)
        # Routes written for a session ask flask-jwt-extended whose it is.
        g._jwt_extended_jwt = {'sub': str(user.id), 'ver': user.session_version or 0, 'key': user.key}
        g._jwt_extended_jwt_header = {}
        g._jwt_extended_jwt_user = {'loaded_user': None}
        g._jwt_extended_jwt_location = 'headers'
        if closed_to_tokens(request.endpoint):
            return _refuse('An API token cannot do this: it needs a person, logged in.',
                           403, 'token_not_allowed')
    else:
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
    # Who may open the experiment is asked of the account itself: a token gets
    # in where its owner does, and then as no more than the token's role.
    role = experiment_access.role_in_experiment(user, access)
    if token is not None and role is not None:
        from ..models.user import ROLE_RANK
        role = min(role, token.role, key=ROLE_RANK.__getitem__)
    g.experiment_role = role
    if role is None:
        if request.endpoint in NOT_MEMBER_MAY:
            return None
        return _refuse(experiment_access.not_member_message(access), 403, 'not_member')

    acts = (request.method not in _READ_METHODS and request.endpoint not in VIEWER_MAY_POST
            ) or request.endpoint in ACTING_GETS
    if token is not None and acts and (token.read_only or role == 'viewer'):
        return _refuse('This API token only reads. Make one that may act (an operator token '
                       'that is not limited to reading) under Settings, My account.'
                       if token.read_only or token.role == 'viewer' else
                       'In this experiment the account of this API token can look but not '
                       'change anything.', 403, 'read_only')
    if role == 'viewer' and acts:
        return _refuse('This account can look but not change anything. Ask an '
                       'administrator for an operator account.' if user.role == 'viewer' else
                       'In this experiment your account can look but not change anything. '
                       'Ask one of its administrators.', 403, 'read_only')
    return None


def _bearer():
    """What follows "Bearer" in the Authorization header, or None."""
    header = request.headers.get('Authorization') or ''
    scheme, _, rest = header.partition(' ')
    return rest.strip() if scheme.lower() == 'bearer' and rest.strip() else None


def _token_owner(bearer):
    """
    (token, None) for an API token that works, or (None, the refusal).

    Guessing is slowed down as password guessing is (services/accounts.py):
    wrong secrets for one token from one address lock that token from that
    address for a while, and an address that keeps sending strings that are no
    token at all is told to stop.
    """
    from ..services import accounts, api_tokens, audit
    address = accounts.client_address(request.remote_addr, request.headers.get('X-Forwarded-For'))[:64]
    throttle = accounts.login_throttle
    parsed = api_tokens.parse(bearer)
    bucket = f'<token {parsed[0]}>' if parsed else '<token>'

    def too_many(wait):
        response = jsonify({'message': f'Too many wrong API tokens from this address. Try again in '
                                       f'{(wait + 59) // 60} minute(s).', 'code': 'token_throttled'})
        response.headers['Retry-After'] = str(wait)
        return response, 429

    wait = throttle.retry_after(address, bucket) if parsed else 0
    if wait:
        return None, too_many(wait)
    try:
        token = api_tokens.find(bearer)
    except api_tokens.BadToken:
        wait = throttle.retry_after(address, '<token>')
        if wait:
            return None, too_many(wait)
        throttle.failed(address, '<token>')
        if parsed:
            throttle.failed(address, bucket)
        # In the installation's audit trail, like a failed login. Never the
        # string itself: a mistyped token is most of a real one.
        audit.record('auth.token_refused',
                     f"Refused a wrong API token ({api_tokens.PREFIX + parsed[0] if parsed else 'malformed'})",
                     address=address, method=request.method, path=request.path[:300], status=401,
                     kind='accounts', scope='installation')
        return None, _refuse('This is not an API token of this installation.', 401, 'token_invalid')

    why = api_tokens.refusal(token, api_tokens.owner_of(token))
    if why is not None:
        return None, _refuse(why[1], 401, why[0])
    api_tokens.note_use(token, address)
    return token, None


def _token_cannot():
    return _refuse('An API token cannot do this: it needs a person, logged in.', 403, 'token_not_allowed')


def installation_admin_required(view):
    """For what belongs to the installation: the accounts, its settings, the
    backups. An administrator of the experiment alone is refused."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_token() is not None:
            return _token_cannot()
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
        if current_token() is not None:
            return _token_cannot()
        if experiment_role() != 'admin':
            return _refuse('Only an administrator of this experiment can do this.', 403, 'admin_only')
        return view(*args, **kwargs)
    return wrapper


# The name this guard had before experiments had administrators of their own.
# It has always meant the installation's; new code says which it means.
admin_required = installation_admin_required


def jwt_required_custom(view):
    """
    Decorator for protected routes. Kept on the routes that carry it — for a
    session it is what makes get_jwt_identity() available inside them — but
    require_session is what closes the door. A request that came with an API
    token has been through that door already and carries no JWT to verify.
    """
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_token() is None:
            verify_jwt_in_request()
        return view(*args, **kwargs)
    return wrapper
