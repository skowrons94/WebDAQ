"""
The accounts of this installation: who may log in, and as what.

They live in their own small database next to the installation
(app/utils/instance.py), not in a measurement directory's app.db. Everything
that changes an account goes through here, so the rules are in one place:

* a username and a password that are worth having;
* there is always at least one active administrator — the last one cannot be
  demoted, deactivated or removed, by anyone, themselves included;
* changing a password ends that account's other sessions.

Before accounts were installation-wide each measurement directory held its own
`user` table, with the one built-in account. The first time the accounts
database is found empty those are taken over as administrators, password and
all, so an installation that is upgraded can still be logged into.
"""

import functools
import hmac
import ipaddress
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime
from typing import List, Optional

from sqlalchemy import func, inspect as sa_inspect, text
from sqlalchemy.schema import CreateColumn

from werkzeug.security import check_password_hash, generate_password_hash

from app import db
from app.models.user import ROLES, User
from app.utils import instance

logger = logging.getLogger(__name__)

BIND = 'accounts'
MIN_PASSWORD_LENGTH = 8
_USERNAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$')

# The account every installation was created with before there was a setup
# step. Its password is in the published source, so a login with it is told to
# change it.
LEGACY_DEFAULT = ('luna', 'assergi')


class AccountError(ValueError):
    """A refusal with a message meant for the person at the screen."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ── Schema ───────────────────────────────────────────────────────────────────

def ensure_ready(app) -> List[str]:
    """
    Create the accounts database, or bring an older one up to the model.

    Called when the app is created. Returns what was done, for the log. Columns
    are only ever added, each with a default, so this needs no migration
    history of its own.
    """
    actions: List[str] = []
    with app.app_context():
        engine = db.engines[BIND]
        metadata = db.metadatas[BIND]
        existing = set(sa_inspect(engine).get_table_names())
        metadata.create_all(engine)
        # Password hashes: nobody else's to read.
        if engine.url.get_backend_name() == 'sqlite' and engine.url.database:
            try:
                os.chmod(engine.url.database, 0o600)
            except OSError:
                pass
        with engine.begin() as con:
            for table in metadata.sorted_tables:
                if table.name not in existing:
                    continue
                have = {c['name'] for c in sa_inspect(engine).get_columns(table.name)}
                for column in table.columns:
                    if column.name in have:
                        continue
                    ddl = CreateColumn(column).compile(dialect=engine.dialect)
                    con.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN {ddl}'))
                    actions.append(f'added {table.name}.{column.name}')
        # Accounts from before sessions carried the account's key get one now
        # (their open sessions end once, at this upgrade).
        import secrets as _secrets
        keyless = User.query.filter((User.key.is_(None)) | (User.key == '')).all()
        for user in keyless:
            user.key = _secrets.token_hex(8)
        if keyless:
            db.session.commit()
        actions += _adopt_legacy_users()
    return actions


def _adopt_legacy_users() -> List[str]:
    """Take over the accounts of a measurement directory made before this."""
    if User.query.count():
        return []
    try:
        engine = db.engine
        if 'user' not in sa_inspect(engine).get_table_names():
            return []
        with engine.connect() as con:
            rows = con.execute(text(
                'SELECT username, email, password_hash FROM "user" ORDER BY id')).fetchall()
    except Exception as e:
        logger.warning(f'Could not look for earlier accounts in the run database: {e}')
        return []

    adopted = []
    for username, email, password_hash in rows:
        if not username or not password_hash:
            continue
        db.session.add(User(username=username, email=email, password_hash=password_hash,
                            role='admin', active=True))
        adopted.append(username)
    if not adopted:
        return []
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        logger.warning(f'Could not take over the earlier accounts: {e}')
        return []
    return [f"took over the account(s) {', '.join(adopted)} from the run database, as administrators"]


# ── Rules ────────────────────────────────────────────────────────────────────

def check_username(username) -> str:
    username = (username or '').strip() if isinstance(username, str) else ''
    if not _USERNAME.match(username):
        raise AccountError('A username is 3 to 64 letters, digits, dots, dashes or underscores, '
                           'starting with a letter or a digit.')
    return username


def check_password(password) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise AccountError(f'A password needs at least {MIN_PASSWORD_LENGTH} characters.')
    if len(password) > 1024:
        raise AccountError('That password is too long.')
    return password


def check_role(role) -> str:
    if role not in ROLES:
        raise AccountError(f"A role is one of: {', '.join(ROLES)}.")
    return role


def find(username: str) -> Optional[User]:
    """By name, whatever the capitals: 'Luna' and 'luna' are one account."""
    if not username:
        return None
    return User.query.filter(func.lower(User.username) == username.strip().lower()).first()


def setup_required() -> bool:
    """Nobody can log in yet: the first administrator still has to be created."""
    return User.query.count() == 0


def _active_admins(excluding: Optional[User] = None) -> int:
    query = User.query.filter_by(role='admin', active=True)
    if excluding is not None:
        query = query.filter(User.id != excluding.id)
    return query.count()


def _refuse_losing_the_last_admin(user: User, what: str) -> None:
    if user.role == 'admin' and user.active and _active_admins(excluding=user) == 0:
        raise AccountError(f'{user.username} is the only administrator: {what} would leave '
                           f'nobody able to manage the accounts. Make someone else an '
                           f'administrator first.', 409)


# ── Changes ──────────────────────────────────────────────────────────────────
# One at a time. The rules above are "look, then change": two administrators
# demoting each other in the same instant would each see the other still there,
# and two first-run setups would each see no account yet.
_changing = threading.RLock()


def _one_at_a_time(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with _changing:
            # What this request read before waiting for its turn may be stale.
            db.session.expire_all()
            return function(*args, **kwargs)
    return wrapper


@_one_at_a_time
def create(username, password, role='operator', email=None) -> User:
    if email is not None and not isinstance(email, str):
        raise AccountError('The e-mail address is text.')
    username = check_username(username)
    check_password(password)
    check_role(role)
    if find(username):
        raise AccountError(f'There is already an account called {username}.', 409)
    user = User(username=username, email=(email or '').strip() or None, role=role, active=True)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


REGISTRATION_POLICIES = ('off', 'approval', 'open')


@_one_at_a_time
def register(username, password, full_name=None, email=None, note=None, policy='approval') -> User:
    """
    An account made by the person themself, from the login page. With the
    installation's registration 'approval' it waits (pending) until an
    administrator approves it, with the role they choose; with 'open' it is a
    viewer at once. Never more than a viewer by itself.
    """
    if policy not in ('approval', 'open'):
        raise AccountError('This installation does not take registrations. Ask an administrator for an account.', 403)
    def text(value, limit, what):
        if value is None:
            return None
        if not isinstance(value, str) or len(value.strip()) > limit:
            raise AccountError(f'{what} is text of at most {limit} characters.')
        return ' '.join(value.split()) or None
    full_name = text(full_name, 80, 'The name')
    note = text(note, 300, 'The note')
    email = text(email, 120, 'The e-mail address')
    if email and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
        raise AccountError('That is not an e-mail address.')
    username = check_username(username)
    check_password(password)
    if find(username):
        raise AccountError(f'There is already an account called {username}. Choose another name.', 409)
    user = User(username=username, email=email, role='viewer', active=True,
                pending=(policy == 'approval'), full_name=full_name, request_note=note)
    if not user.pending:
        user.last_login = datetime.now()     # open registration logs them in
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def approve(user: User, role='viewer') -> User:
    """A registration taken in, with the role it gets."""
    check_role(role)
    if not user.pending:
        raise AccountError(f'{user.username} is not waiting for approval.', 409)
    user.pending = False
    user.role = role
    db.session.commit()
    return user


def pending_password_matches(username, password) -> bool:
    """Whether these credentials are right but the account waits for approval:
    the login page then says so, instead of "wrong password"."""
    user = find(username) if isinstance(username, str) else None
    return bool(user is not None and user.pending and user.active and isinstance(password, str)
                and user.check_password(password))


def switched_off_password_matches(username, password) -> bool:
    """Whether these credentials are right but the account is switched off:
    only then is it said so (a wrong password still gets the usual answer)."""
    user = find(username) if isinstance(username, str) else None
    return bool(user is not None and not user.active and not user.pending and isinstance(password, str)
                and user.check_password(password))


@_one_at_a_time
def create_first_admin(username, password) -> User:
    """The setup step. Only while there is no account at all."""
    if not setup_required():
        raise AccountError('This installation already has accounts. Log in, or ask an '
                           'administrator for one.', 409)
    user = create(username, password, role='admin')
    user.last_login = datetime.now()     # setting up logs them in
    db.session.commit()
    discard_setup_code()
    return user


# ── The setup code ───────────────────────────────────────────────────────────
# Until the first administrator exists, whoever reaches the page first becomes
# it. At the DAQ computer itself that is the person installing it. From
# anywhere else on the network it could be anyone, so from there the setup
# also asks for a code that only someone with access to the computer can read:
# it is in the server log and in the installation's own directory.

def _setup_code_path() -> str:
    return os.path.join(instance.instance_dir(), 'setup.code')


def setup_code() -> str:
    """The code for setting up from another computer; made on first use."""
    path = _setup_code_path()
    try:
        with open(path, 'r', encoding='ascii') as f:
            code = f.read().strip()
        if code:
            return code
    except OSError:
        pass
    code = secrets.token_hex(4).upper()
    code = f'{code[:4]}-{code[4:]}'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as f:
        f.write(code + '\n')
    return code


def setup_code_matches(given) -> bool:
    if not isinstance(given, str) or not given.strip():
        return False
    normalise = lambda text: re.sub(r'[^0-9A-Z]', '', text.upper())
    return hmac.compare_digest(normalise(given), normalise(setup_code()))


def discard_setup_code() -> None:
    try:
        os.remove(_setup_code_path())
    except OSError:
        pass


def behind_proxy() -> bool:
    """WEBDAQ_BEHIND_PROXY=1: a web server (nginx, Caddy) stands in front of this
    one, so every visitor arrives from this computer's own address."""
    return (os.environ.get('WEBDAQ_BEHIND_PROXY') or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _is_loopback(host) -> bool:
    host = (host or '').strip().strip('[]').split('%')[0].lower()
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_this_computer(remote_addr, forwarded_for=None, origin=None, forwarded=None) -> bool:
    """
    Whether a request comes from the computer the server runs on.

    Anything that arrived through a proxy does not count, whatever address it
    shows: behind one, every visitor looks local. A proxy is recognised by
    being declared (WEBDAQ_BEHIND_PROXY), by the headers proxies add, or by a
    browser saying the page it is on was not opened at this computer's own
    address (Origin). One that adds no header, serving a client that sends no
    Origin, cannot be told apart from a local request — which is why an
    installation behind a proxy must declare it.
    """
    if behind_proxy() or forwarded_for or forwarded:
        return False
    if origin:
        from urllib.parse import urlparse
        try:
            if not _is_loopback(urlparse(origin).hostname):
                return False
        except ValueError:
            return False
    return _is_loopback(remote_addr)


def client_address(remote_addr, forwarded_for=None) -> str:
    """Who to count wrong passwords against: behind a declared proxy, the
    address the proxy reports (otherwise everyone would share one count)."""
    if behind_proxy() and forwarded_for:
        # The LAST address in the list is the one our own proxy saw and added;
        # the ones before it are whatever the client chose to send.
        return (forwarded_for.split(',')[-1].strip() or (remote_addr or ''))[:64]
    return remote_addr or ''


@_one_at_a_time
def update(user: User, role=None, active=None, password=None, email=None) -> User:
    """Change what is given; None leaves a field as it is."""
    if role is not None and role != user.role:
        check_role(role)
        if role != 'admin':
            _refuse_losing_the_last_admin(user, 'changing this role')
        user.role = role
    if active is not None and bool(active) != bool(user.active):
        if not active:
            _refuse_losing_the_last_admin(user, 'deactivating this account')
        user.active = bool(active)
    if email is not None:
        user.email = email.strip() or None
    if password is not None:
        set_password(user, password, commit=False)
    db.session.commit()
    return user


@_one_at_a_time
def set_password(user: User, password, commit=True) -> None:
    check_password(password)
    user.set_password(password)
    # Whoever knew the old password is logged out with it.
    user.session_version = (user.session_version or 0) + 1
    if commit:
        db.session.commit()


@_one_at_a_time
def delete(user: User) -> None:
    _refuse_losing_the_last_admin(user, 'removing this account')
    # Its API tokens go with it (services/api_tokens.py).
    from . import api_tokens
    api_tokens.forget_tokens_of(user)
    db.session.delete(user)
    db.session.commit()


def authenticate(username, password) -> Optional[User]:
    """The account these credentials open, or None. Records the login."""
    user = find(username) if isinstance(username, str) else None
    if not isinstance(password, str):
        return None
    if user is None or not user.active or user.pending:
        # Spend the time a real check takes, so that how long the answer took
        # does not say whether the name exists.
        check_password_hash(_DUMMY_HASH, password)
        return None
    if not user.check_password(password):
        return None
    user.last_login = datetime.now()
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
    return user


def run_username(run) -> Optional[str]:
    """
    Who started a run, by name.

    The run carries the name. One recorded before it did only has a user_id,
    and that is an id in the user table this run database used to have — never
    one of today's accounts, whose ids are unrelated.
    """
    if run is None:
        return None
    if getattr(run, 'username', None):
        return run.username
    if run.user_id is None:
        return None
    try:
        with db.engine.connect() as con:
            row = con.execute(text('SELECT username FROM "user" WHERE id = :id'),
                              {'id': int(run.user_id)}).first()
        return row[0] if row else None
    except Exception:
        return None


_DUMMY_HASH = generate_password_hash('no account has this password')


def uses_published_password(username, password) -> bool:
    return (username or '').strip().lower() == LEGACY_DEFAULT[0] and password == LEGACY_DEFAULT[1]


# ── Guessing ─────────────────────────────────────────────────────────────────

class LoginThrottle:
    """
    Slow down password guessing: after MAX_FAILURES wrong passwords for one
    name from one address within WINDOW_S, further attempts are refused until
    the oldest of them is WINDOW_S old.

    Per name and address, so a mistyped password in the control room never
    locks out the same account used from somewhere else. In memory: a restart
    forgets, which is fine for what it is there to do.
    """

    MAX_FAILURES = 8
    WINDOW_S = 300.0

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._failures = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(address, username):
        return (address or '', (username or '').strip().lower() if isinstance(username, str) else '')

    def retry_after(self, address, username) -> int:
        """Seconds to wait before another attempt; 0 when one is allowed."""
        now = self._clock()
        with self._lock:
            times = [t for t in self._failures.get(self._key(address, username), ())
                     if now - t < self.WINDOW_S]
            if len(times) < self.MAX_FAILURES:
                return 0
            return max(1, int(self.WINDOW_S - (now - times[0])) + 1)

    def failed(self, address, username) -> None:
        now = self._clock()
        key = self._key(address, username)
        with self._lock:
            times = [t for t in self._failures.get(key, ()) if now - t < self.WINDOW_S]
            times.append(now)
            self._failures[key] = times
            # Names that were tried once and never again must not pile up.
            if len(self._failures) > 5000:
                for stale in [k for k, v in self._failures.items()
                              if not v or now - v[-1] >= self.WINDOW_S]:
                    del self._failures[stale]

    def succeeded(self, address, username) -> None:
        with self._lock:
            self._failures.pop(self._key(address, username), None)


login_throttle = LoginThrottle()
