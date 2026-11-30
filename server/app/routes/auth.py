# app/routes/auth.py
"""
Logging in, the first-run setup, one's own account, and — for administrators —
everyone else's. The rules themselves are in app/services/accounts.py.
"""
from flask import Blueprint, request, jsonify
from app import db
from app.models.user import ROLES, User
from ..services import accounts
from ..services.accounts import AccountError, login_throttle
from ..utils.jwt_utils import (installation_admin_required, current_account, generate_token,
                               has_experiment_role, jwt_required_custom)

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
    if user is None:
        login_throttle.failed(_client(), username)
        # The same answer for a wrong name, a wrong password and a deactivated
        # account: none of them is anybody else's business.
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

    The web interface's launcher asks before it starts or stops the DAQ server
    (frontend/src/lib/launcher-auth.ts): a viewer must not be able to.
    """
    wanted = request.args.get('role')
    if wanted:
        if wanted not in ROLES:
            return jsonify({'message': f'Unknown role {wanted!r}'}), 400
        # The role in this experiment: the launcher starts and stops the server
        # of the experiment it is running, not the installation.
        if not has_experiment_role(wanted):
            return jsonify({'message': f'This needs the {wanted} role', 'code': 'role'}), 403
    return jsonify({'message': 'This is a protected route'}), 200


@bp.route('/me', methods=['GET'])
@jwt_required_custom
def me():
    """
    The signed-in account's name, and what it is here.

    `role` is the role in this experiment — what the pages decide by — and is
    null for an account that may not open it (`member` false): the page then
    explains, with the experiment's name and whom to ask. `installation_role`
    is the account's own. The name is shown, for example, as the placeholder of
    the quick note's "Your name": the account is often shared by the shift.
    """
    from ..services import experiment_access
    from ..utils.jwt_utils import experiment_role, is_installation_admin
    user = current_account()
    role = experiment_role()
    body = {'id': user.id, 'username': user.username, 'role': role,
            'installation_role': user.role, 'installation_admin': is_installation_admin(),
            'member': role is not None, 'experiment_admin': role == 'admin',
            'experiment': experiment_access.experiment_name()}
    if role is None:
        access = experiment_access.load()
        body['ask'] = experiment_access.experiment_admins(access)
        body['message'] = experiment_access.not_member_message(access)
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


# ── Everyone's (administrators) ──────────────────────────────────────────────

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
