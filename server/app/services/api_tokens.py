"""
API tokens: how a script, a slow-control system or a cron job gets in without
a person's password.

A person makes a token under Settings → My account (or an administrator from a
terminal, scripts/users.py). It is sent as

    Authorization: Bearer wdq_<id>_<secret>

on any route, and the request is then the owner's — with the token's role,
which is never higher than the owner's own, and never administrator.

What a token is:

    wdq_           so that it is recognised: by this server (a session is a
                   JWT and never starts like this), and by anyone who finds
                   one in a file or a log
    <id>           12 hex digits, not secret. It finds the token's row, so a
                   request is compared with one stored hash, not with all
    <secret>       64 hex digits from the system's random source: 256 bits

Only the SHA-256 of the secret is stored, so the accounts database (and its
backups) cannot be used to make requests. A fast hash is right here, and a
slow one (what passwords get) would be wrong: a password is slow-hashed
because people choose guessable ones, and the cost per guess is all that
stands between a stolen database and the password. A 256-bit random secret
cannot be guessed at any speed, and the check runs on every request of a
monitoring script, on the computer that is taking the data — a hundred
milliseconds of key stretching each time would buy nothing and cost a core.
The comparison is constant-time.

A token stops working the moment it is revoked or past its date, and when its
owner is deactivated, removed, or no longer has the role the token was given
(`refusal`). It is not ended by a password change: a script's access is taken
away by revoking its token, which is the point of it having one of its own.

What a token can never do, whatever its role, is in utils/jwt_utils.py
(TOKEN_MAY of the accounts' routes, CLOSED_TO_TOKENS): make or revoke tokens,
change a password, manage the accounts, the installation or the backups, or
decide who may open an experiment.
"""

import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import update as sa_update

from app import db
from app.models.user import ROLE_RANK, ApiToken, User

from .accounts import AccountError, _one_at_a_time

logger = logging.getLogger(__name__)

PREFIX = 'wdq_'
_ID_HEX = 12
_SECRET_HEX = 64
_TOKEN = re.compile(r'wdq_([0-9a-f]{%d})_([0-9a-f]{%d})' % (_ID_HEX, _SECRET_HEX))

# What a token may be. Not administrator: everything an administrator can do
# beyond an operator — accounts, the installation, backups, who may open an
# experiment — is closed to tokens anyway, so an "administrator token" would
# be an operator token with a misleading label.
TOKEN_ROLES = ('viewer', 'operator')

DEFAULT_DAYS = 365
MAX_DAYS = 3650
MAX_NAME = 64
# Per account, counting only those that still work. A script that makes itself
# a new token every night is a mistake worth stopping.
MAX_PER_ACCOUNT = 50

# How often "last used" is written down. A monitoring script asks every few
# seconds; a write to the accounts database for each would wear the disk and
# contend with a login for nothing anyone reads to the second.
LAST_USED_EVERY_S = 300
# A new address is news sooner — but two computers sharing a token must not
# make every request a write either.
LAST_USED_NEW_ADDRESS_S = 60

_DUMMY_HASH = hashlib.sha256(b'no token has this secret').hexdigest()


def looks_like_token(text) -> bool:
    """Whether a bearer credential is meant as an API token (well-formed or not)."""
    return isinstance(text, str) and text.startswith(PREFIX)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode('ascii')).hexdigest()


def parse(text) -> Optional[Tuple[str, str]]:
    """(id, secret) of a well-formed token, or None."""
    if not isinstance(text, str) or len(text) > 200:
        return None
    # The whole text and nothing after it (not even a newline, which `$` allows).
    match = _TOKEN.fullmatch(text)
    return (match.group(1), match.group(2)) if match else None


# ── Rules ────────────────────────────────────────────────────────────────────

def check_name(name) -> str:
    if not isinstance(name, str):
        raise AccountError('Give the token a name: what will use it ("night-shift monitor").')
    name = ' '.join(name.split())
    if not 1 <= len(name) <= MAX_NAME or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise AccountError(f'A token name is 1 to {MAX_NAME} characters: what will use it '
                           f'("night-shift monitor").')
    return name


def check_role(role, owner: User) -> str:
    if role not in TOKEN_ROLES:
        raise AccountError('A token is a viewer (reads) or an operator (reads and acts). '
                           'There are no administrator tokens.')
    if ROLE_RANK[role] > ROLE_RANK.get(owner.role, -1):
        raise AccountError(f'{owner.username} is a {owner.role}: its tokens cannot be more.', 403)
    return role


def check_expiry(days, never, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the token ends. None — never — only where `never` is exactly true."""
    if never is not None and not isinstance(never, bool):
        raise AccountError("'never_expires' is true or false.")
    if never:
        if days is not None:
            raise AccountError('Either a number of days, or never: not both.')
        return None
    if days is None:
        days = DEFAULT_DAYS
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise AccountError(f"'expires_in_days' is a whole number of days, 1 to {MAX_DAYS}. For a token "
                           f"that never expires send \"never_expires\": true instead.")
    return (now or datetime.now()) + timedelta(days=days)


# ── Making and revoking ──────────────────────────────────────────────────────

def _live(query, now: Optional[datetime] = None):
    now = now or datetime.now()
    return query.filter(ApiToken.revoked_at.is_(None),
                        (ApiToken.expires_at.is_(None)) | (ApiToken.expires_at > now))


@_one_at_a_time
def create(owner: User, name, role='viewer', expires_in_days=None, never_expires=None,
           read_only=False) -> Tuple[ApiToken, str]:
    """
    A new token of this account. Returns it and the token text — the only time
    the text exists outside whoever is given it.
    """
    if owner is None or not owner.active:
        raise AccountError('That account is not active.', 403)
    name = check_name(name)
    role = check_role(role, owner)
    if not isinstance(read_only, bool):
        raise AccountError("'read_only' is true or false.")
    expires_at = check_expiry(expires_in_days, never_expires)
    mine = _live(ApiToken.query.filter_by(user_id=owner.id, user_key=owner.key))
    if mine.count() >= MAX_PER_ACCOUNT:
        raise AccountError(f'{owner.username} already has {MAX_PER_ACCOUNT} tokens. Revoke the ones '
                           f'that are no longer used.', 409)
    if mine.filter(db.func.lower(ApiToken.name) == name.lower()).first() is not None:
        raise AccountError(f'{owner.username} already has a token called {name}. Revoke it first, '
                           f'or choose another name.', 409)
    secret = secrets.token_hex(_SECRET_HEX // 2)
    token = ApiToken(token_id=secrets.token_hex(_ID_HEX // 2), secret_hash=_hash(secret),
                     user_id=owner.id, user_key=owner.key, name=name, role=role,
                     read_only=read_only, expires_at=expires_at)
    db.session.add(token)
    db.session.commit()
    return token, f'{PREFIX}{token.token_id}_{secret}'


@_one_at_a_time
def revoke(token: ApiToken, by: Optional[str] = None) -> ApiToken:
    """Take a token away, at once and for good. Its row stays: the audit trail
    and "who revoked it" outlive it."""
    if token.revoked_at is None:
        token.revoked_at = datetime.now()
        token.revoked_by = (by or '')[:64] or None
        db.session.commit()
    return token


def forget_tokens_of(user: User) -> int:
    """The account is being removed: its tokens go with it. (They would open
    nothing anyway — see `refusal` — but nothing should be left to wonder about.)"""
    return ApiToken.query.filter_by(user_id=user.id).delete()


def get(row_id) -> Optional[ApiToken]:
    if isinstance(row_id, bool) or not isinstance(row_id, int) or not 0 < row_id < 2 ** 63:
        return None
    return db.session.get(ApiToken, row_id)


def owner_of(token: ApiToken) -> Optional[User]:
    """The account a token acts as — None when it is gone, or when the row
    number now belongs to another account."""
    user = db.session.get(User, token.user_id)
    if user is None or not user.key or user.key != token.user_key:
        return None
    return user


def tokens_of(user: User) -> List[ApiToken]:
    return (ApiToken.query.filter_by(user_id=user.id, user_key=user.key)
            .filter(ApiToken.revoked_at.is_(None))
            .order_by(ApiToken.created_at.desc(), ApiToken.id.desc()).all())


def all_tokens() -> List[Tuple[ApiToken, Optional[User]]]:
    """Every token that has not been revoked, with its owner (None: the
    account is gone and the token opens nothing)."""
    rows = (ApiToken.query.filter(ApiToken.revoked_at.is_(None))
            .order_by(ApiToken.created_at.desc(), ApiToken.id.desc()).all())
    return [(token, owner_of(token)) for token in rows]


# ── Whether one still works ──────────────────────────────────────────────────

def refusal(token: ApiToken, owner: Optional[User], now: Optional[datetime] = None) -> Optional[Tuple[str, str]]:
    """(code, sentence) for why this token opens nothing, or None when it does."""
    if token.revoked_at is not None:
        return 'token_revoked', 'This API token was revoked.'
    if token.expires_at is not None and token.expires_at <= (now or datetime.now()):
        return 'token_expired', (f'This API token expired on {token.expires_at:%Y-%m-%d}. '
                                 f'Make a new one under Settings, My account.')
    if owner is None:
        return 'token_owner', 'The account this API token belonged to no longer exists.'
    if not owner.active:
        return 'token_owner', f'The account this API token belongs to ({owner.username}) is deactivated.'
    if token.role not in TOKEN_ROLES or ROLE_RANK[token.role] > ROLE_RANK.get(owner.role, -1):
        return 'token_role', (f'This API token was made as {token.role}, and its account '
                              f'({owner.username}) is now a {owner.role}. Make a new token.')
    return None


def state(token: ApiToken, owner: Optional[User], now: Optional[datetime] = None) -> str:
    """One word for the lists: active, or why not."""
    why = refusal(token, owner, now)
    return 'active' if why is None else why[0].replace('token_', '')


class BadToken(Exception):
    """Not a token of this installation: malformed, unknown, or the wrong
    secret. `token_id` is what guesses are counted against (None: malformed)."""

    def __init__(self, token_id: Optional[str] = None):
        super().__init__('bad token')
        self.token_id = token_id


def find(text) -> ApiToken:
    """
    The token this text is, or BadToken. Says nothing about whether it still
    works (`refusal`).
    """
    parsed = parse(text)
    if parsed is None:
        raise BadToken()
    token_id, secret = parsed
    token = ApiToken.query.filter_by(token_id=token_id).first()
    # Hash and compare even where there is no such token, so that how long the
    # answer took does not say which ids exist.
    matches = hmac.compare_digest(_hash(secret), token.secret_hash if token is not None else _DUMMY_HASH)
    if token is None or not matches:
        raise BadToken(token_id)
    return token


def note_use(token: ApiToken, address: str, now: Optional[datetime] = None) -> bool:
    """
    Remember when and from where the token was last used — but not on every
    request (LAST_USED_EVERY_S). True when it was written down.
    """
    now = now or datetime.now()
    address = (address or '')[:64]
    last = token.last_used_at
    if last is not None:
        age = (now - last).total_seconds()
        # age < 0: the clock was set back; write, so the time is not stuck in the future.
        fresh_enough = 0 <= age < LAST_USED_EVERY_S
        same_place = address == (token.last_used_address or '')
        if fresh_enough and (same_place or age < LAST_USED_NEW_ADDRESS_S):
            return False
    try:
        # A statement of its own, not a change to the object: whatever the
        # request goes on to do with the session, this is neither lost in a
        # rollback nor made part of somebody else's commit.
        with db.engines['accounts'].begin() as con:
            con.execute(sa_update(ApiToken.__table__).where(ApiToken.__table__.c.id == token.id)
                        .values(last_used_at=now, last_used_address=address))
        db.session.expire(token, ['last_used_at', 'last_used_address'])
        return True
    except Exception as e:
        # The accounts database busy or read-only: the request is still good.
        logger.debug(f'last use of token {token.token_id} not recorded: {e}')
        return False


# ── For the pages ────────────────────────────────────────────────────────────

def _iso(when: Optional[datetime]) -> Optional[str]:
    # Kept as the server's local time; sent with its offset (utils/times.py).
    from ..utils.times import local_iso
    return local_iso(when, 'seconds')


def describe(token: ApiToken, owner: Optional[User] = None, with_owner: bool = False) -> Dict[str, Any]:
    """What may be shown of a token: everything but its secret (which is not
    known here either)."""
    owner = owner if owner is not None else owner_of(token)
    body = {
        'id': token.id,
        'name': token.name,
        # Enough to tell which token a string found in a script is.
        'prefix': f'{PREFIX}{token.token_id}',
        'role': token.role,
        'read_only': bool(token.read_only),
        'created_at': _iso(token.created_at),
        'expires_at': _iso(token.expires_at),
        'last_used_at': _iso(token.last_used_at),
        'last_used_address': token.last_used_address,
        'state': state(token, owner),
    }
    if with_owner:
        body['owner'] = owner.username if owner is not None else None
    return body
