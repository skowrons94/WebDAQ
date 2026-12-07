# app/routes/auth.py
"""
Logging in, the first-run setup, one's own account, and — for administrators —
everyone else's. The rules themselves are in app/services/accounts.py.
"""
import os

from flask import Blueprint, request, jsonify
from app import db
from app.models.user import ROLE_RANK, ROLES, User
from ..services import accounts
from ..services.accounts import AccountError, login_throttle
from ..services import api_tokens
from ..utils.jwt_utils import (installation_admin_required, current_account, current_token,
                               generate_token, has_experiment_role, jwt_required_custom)

from ..utils.times import local_iso

bp = Blueprint('auth', __name__)


@bp.errorhandler(AccountError)
def _account_error(error):
    return jsonify({'message': str(error)}), error.status


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _session(user, **extra):
    return jsonify({'token': generate_token(user), 'username': user.username,
                    'role': user.role, **extra})


# ── Open to anyone ───────────────────────────────────────────────────────────

@bp.route('/auth/status', methods=['GET'])
def status():
    """Whether the first administrator still has to be created (the login page
    asks), and whether doing it from where this request comes needs the code."""
    required = accounts.setup_required()
    return jsonify({'setup_required': required,
                    'setup_code_required': required and not _from_this_computer()}), 200


def _from_this_computer() -> bool:
    headers = request.headers
    return accounts.is_this_computer(
        request.remote_addr,
        forwarded_for=headers.get('X-Forwarded-For') or headers.get('X-Real-IP'),
        origin=headers.get('Origin'), forwarded=headers.get('Forwarded'))


def _client() -> str:
    return accounts.client_address(request.remote_addr, request.headers.get('X-Forwarded-For'))


@bp.route('/auth/setup', methods=['POST'])
def setup():
    """Create the first administrator. Refused once any account exists."""
    data = _body()
    if accounts.setup_required() and not _from_this_computer():
        # Guessing the code is slowed down like guessing a password.
        wait = login_throttle.retry_after(_client(), '<setup>')
        if wait:
            return jsonify({'message': 'Too many wrong codes. Try again in a few minutes.'}), 429
        if not accounts.setup_code_matches(data.get('setup_code')):
            login_throttle.failed(_client(), '<setup>')
            if str(data.get('setup_code') or '').strip():
                return jsonify({'message': 'Wrong setup code. Copy it again from setup.code or the '
                                           'server log on the DAQ computer.', 'code': 'setup_code'}), 403
            return jsonify({'message': 'From another computer the setup needs the setup code. It is '
                                       'in the DAQ server log and in the file setup.code of the '
                                       'installation directory. Or open this page on the DAQ '
                                       'computer itself.', 'code': 'setup_code'}), 403
    user = accounts.create_first_admin(data.get('username'), data.get('password'))
    # A new installation: its administrator is walked through setting it up
    # (services/setup_guide.py). The page goes there when it is told so.
    from ..services import setup_guide
    guide = setup_guide.begin(user.username)
    return _session(user, setup_guide=guide.get('status') == 'pending'), 201


# Registrations from one address: a few, then a pause (a form filled in by a
# script must not fill the accounts list).
_REGISTRATIONS_PER_HOUR = 5
_registrations: dict = {}


@bp.route('/auth/register', methods=['POST'])
def register():
    """
    A person makes their own account, from the login page, where the
    installation allows it (Settings → Installation: registration). With
    'approval' it waits for an administrator; with 'open' it is a viewer at
    once and is logged in.
    """
    import time as _time
    from ..services import site
    policy = site.load().get('registration', 'approval')
    if policy == 'off':
        return jsonify({'message': 'This installation does not take registrations. '
                                   'Ask an administrator for an account.', 'code': 'registration_off'}), 403
    if accounts.setup_required():
        return jsonify({'message': 'Create the first administrator first.'}), 409
    now = _time.time()
    client = _client()
    # Forget addresses whose registrations are all over an hour old, so the
    # table does not grow with every address that ever registered.
    for address in [a for a, times in _registrations.items() if all(now - t >= 3600 for t in times)]:
        _registrations.pop(address, None)
    recent = [t for t in _registrations.get(client, []) if now - t < 3600]
    if len(recent) >= _REGISTRATIONS_PER_HOUR:
        return jsonify({'message': 'Too many registrations from this computer. Try again in an hour.'}), 429
    data = _body()
    user = accounts.register(data.get('username'), data.get('password'), full_name=data.get('full_name'),
                             email=data.get('email'), note=data.get('note'), policy=policy)
    _registrations[client] = recent + [now]
    if user.pending:
        return jsonify({'status': 'pending', 'username': user.username,
                        'message': 'Your account waits for an administrator to approve it.'}), 201
    return _session(user), 201


@bp.route('/login', methods=['POST'])
def login():
    data = _body()
    username, password = data.get('username'), data.get('password')
    if not username or not password:
        return jsonify({'message': 'Username and password are required'}), 400

    wait = login_throttle.retry_after(_client(), username)
    if wait:
        response = jsonify({'message': f'Too many wrong passwords. Try again in '
                                       f'{(wait + 59) // 60} minute(s).'})
        response.headers['Retry-After'] = str(wait)
        return response, 429

    user = accounts.authenticate(username, password)
    if user is None and accounts.pending_password_matches(username, password):
        return jsonify({'message': 'Your account waits for an administrator to approve it. '
                                   'You can log in once that is done.', 'code': 'pending'}), 403
    if user is None and accounts.switched_off_password_matches(username, password):
        # The right password: the person is who they say, and may know why.
        return jsonify({'message': 'This account is switched off. Ask an administrator.',
                        'code': 'inactive'}), 403
    if user is None:
        login_throttle.failed(_client(), username)
        # The same answer for a wrong name and a wrong password: neither is
        # anybody else's business.
        return jsonify({'message': 'Invalid username or password'}), 401
    login_throttle.succeeded(_client(), username)
    # default_password: this is the account and password every installation
    # used to be created with — the page asks for it to be changed.
    return _session(user, default_password=accounts.uses_published_password(username, password)), 200


# ── One's own account ────────────────────────────────────────────────────────

@bp.route('/protected', methods=['GET'])
@jwt_required_custom
def protected():
    """
    Is this session good — and, with ?role=operator|admin, good for that?

    For whatever stands in front of the server and must decide by the role
    before passing something on.
    """
    wanted = request.args.get('role')
    if wanted:
        if wanted not in ROLES:
            return jsonify({'message': f'Unknown role {wanted!r}'}), 400
        # The role in this experiment, not the one in the installation.
        if not has_experiment_role(wanted):
            return jsonify({'message': f'This needs the {wanted} role', 'code': 'role'}), 403
    return jsonify({'message': 'This is a protected route'}), 200


@bp.route('/me', methods=['GET'])
@jwt_required_custom
def me():
    """
    The signed-in account's name, and what it is here.

    `role` is what it may do (its token's role where that is lower);
    `installation_role` the account's own. The name is shown, for example, as
    the placeholder of the quick note's "Your name": the account is often
    shared by the shift.
    """
    from ..services import experiment_info
    from ..utils.jwt_utils import experiment_role, is_installation_admin
    user = current_account()
    role = experiment_role()
    try:
        title = experiment_info.load(create=False).get('title') or ''
    except Exception:
        title = ''
    body = {'id': user.id, 'username': user.username, 'role': role,
            'installation_role': user.role, 'installation_admin': is_installation_admin(),
            'experiment_admin': role == 'admin',
            'experiment': {'title': title, 'directory': os.path.basename(os.getcwd().rstrip('/\\')) or os.getcwd()}}
    token = current_token()
    if token is not None:
        # A script asking what its token is: `role` above is what it may do here.
        body['token'] = {'name': token.name, 'role': token.role, 'read_only': bool(token.read_only),
                         'expires_at': local_iso(token.expires_at, 'seconds')}
    return jsonify(body), 200


@bp.route('/me/password', methods=['POST'])
@jwt_required_custom
def change_password():
    """Change one's own password. Ends this account's other sessions; this one
    carries on with the token returned."""
    data = _body()
    user = current_account()
    current = data.get('current_password')
    if not isinstance(current, str) or not user.check_password(current):
        return jsonify({'message': 'The current password is not right.'}), 403
    accounts.set_password(user, data.get('new_password'))
    return _session(user), 200


# ── One's own API tokens ─────────────────────────────────────────────────────
# For scripts and other systems (services/api_tokens.py). All of these need a
# person, logged in: a token cannot list, make or revoke tokens
# (utils/jwt_utils.py closes the accounts' routes to them).

def _token_limits() -> dict:
    return {'roles': [r for r in api_tokens.TOKEN_ROLES
                      if ROLE_RANK[r] <= ROLE_RANK.get(current_account().role, -1)],
            'default_days': api_tokens.DEFAULT_DAYS, 'max_days': api_tokens.MAX_DAYS}


@bp.route('/me/tokens', methods=['GET'])
@jwt_required_custom
def list_tokens():
    user = current_account()
    return jsonify({'tokens': [api_tokens.describe(t, user) for t in api_tokens.tokens_of(user)],
                    **_token_limits()}), 200


@bp.route('/me/tokens', methods=['POST'])
@jwt_required_custom
def create_token():
    """
    Make a token. The answer carries it (`token`) — once: only its hash is
    kept, so it cannot be shown again.

    name              what will use it
    role              viewer or operator, no higher than one's own (default viewer)
    read_only         true: it never changes anything, whatever its role
    expires_in_days   default 365; or "never_expires": true, in so many words
    """
    data = _body()
    token, text = api_tokens.create(
        current_account(), data.get('name'), role=data.get('role', 'viewer'),
        expires_in_days=data.get('expires_in_days'), never_expires=data.get('never_expires'),
        read_only=data.get('read_only', False))
    return jsonify({'token': text, 'details': api_tokens.describe(token, current_account())}), 201


def _token_or_404(token_row_id):
    token = api_tokens.get(token_row_id)
    if token is None or token.revoked_at is not None:
        raise AccountError('No such token.', 404)
    return token


@bp.route('/me/tokens/<int:token_row_id>', methods=['DELETE'])
@jwt_required_custom
def revoke_token(token_row_id):
    """Revoke one of one's own tokens: it stops working at once."""
    token = _token_or_404(token_row_id)
    user = current_account()
    if token.user_id != user.id or token.user_key != user.key:
        # Somebody else's is "no such token" too: whether it exists is theirs to know.
        raise AccountError('No such token.', 404)
    api_tokens.revoke(token, by=user.username)
    return jsonify({'message': f'Token {token.name} revoked'}), 200


# ── Everyone's (administrators) ──────────────────────────────────────────────

@bp.route('/tokens', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def list_all_tokens():
    """Every token of the installation, with its owner: to see what can get in
    without a password, and to take away what should not."""
    return jsonify({'tokens': [api_tokens.describe(token, owner, with_owner=True)
                               for token, owner in api_tokens.all_tokens()]}), 200


@bp.route('/tokens/<int:token_row_id>', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def revoke_any_token(token_row_id):
    token = _token_or_404(token_row_id)
    api_tokens.revoke(token, by=current_account().username)
    return jsonify({'message': f'Token {token.name} revoked'}), 200


@bp.route('/users', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def list_users():
    users = User.query.order_by(User.username.collate('NOCASE')).all()
    return jsonify({'users': [u.to_dict() for u in users], 'roles': list(ROLES),
                    'min_password_length': accounts.MIN_PASSWORD_LENGTH}), 200


@bp.route('/users', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def create_user():
    data = _body()
    user = accounts.create(data.get('username'), data.get('password'),
                           role=data.get('role') or 'operator', email=data.get('email'))
    return jsonify({'user': user.to_dict()}), 201


def _user_or_404(user_id):
    # A number SQLite cannot hold is no account's id.
    user = db.session.get(User, user_id) if user_id < 2 ** 63 else None
    if user is None:
        raise AccountError('No such account.', 404)
    return user


@bp.route('/users/<int:user_id>', methods=['PATCH'])
@jwt_required_custom
@installation_admin_required
def update_user(user_id):
    """Change a role, (de)activate, or set a new password for someone who lost theirs."""
    data = _body()
    user = _user_or_404(user_id)
    active = data.get('active')
    if active is not None and not isinstance(active, bool):
        raise AccountError("'active' is true or false.")
    email = data.get('email')
    if email is not None and not isinstance(email, str):
        raise AccountError("'email' is text.")
    accounts.update(user, role=data.get('role'), active=active,
                    password=data.get('password'), email=email)
    return jsonify({'user': user.to_dict()}), 200


@bp.route('/users/<int:user_id>/approve', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def approve_user(user_id):
    """Take in a registration: {"role": "viewer" | "operator" | "admin"}.
    Refusing one is removing the account (DELETE /users/<id>)."""
    user = _user_or_404(user_id)
    accounts.approve(user, _body().get('role') or 'viewer')
    return jsonify({'user': user.to_dict()}), 200


@bp.route('/users/<int:user_id>', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def delete_user(user_id):
    """Remove an account. The runs it started keep its name."""
    user = _user_or_404(user_id)
    if user.id == current_account().id:
        raise AccountError('This is the account you are logged in with. Ask another '
                           'administrator to remove it.', 409)
    accounts.delete(user)
    return jsonify({'message': f'{user.username} removed'}), 200
