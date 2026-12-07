# app/models/user.py
import secrets
from datetime import datetime

from app import db
from werkzeug.security import generate_password_hash, check_password_hash

# What an account may do, least to most:
#   viewer    sees everything, changes nothing (a colleague following a run)
#   operator  runs the experiment: starts and stops runs, changes settings
#   admin     an operator who also manages the accounts
ROLES = ('viewer', 'operator', 'admin')
ROLE_RANK = {name: rank for rank, name in enumerate(ROLES)}


class User(db.Model):
    # Not in the measurement directory's app.db: accounts belong to the
    # installation, so they are the same for every experiment run with it
    # (app/utils/instance.py).
    __bind_key__ = 'accounts'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), index=True, unique=True, nullable=False)
    email = db.Column(db.String(120))
    password_hash = db.Column(db.String(256))
    role = db.Column(db.String(16), nullable=False, default='operator', server_default='operator')
    active = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    # Carried in every session and compared on every request: raising it ends
    # all of this account's sessions at once (password change, reset).
    session_version = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    # Carried in every session next to the id. SQLite gives a new account the
    # row number of one that was removed, and a session of the removed account
    # must not become a session of the new one.
    key = db.Column(db.String(32), default=lambda: secrets.token_hex(8))
    created_at = db.Column(db.DateTime, default=datetime.now)
    last_login = db.Column(db.DateTime)
    # Registered by the person themself and not yet approved by an
    # administrator: cannot log in until then (services/accounts.register).
    pending = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    full_name = db.Column(db.String(80))
    # What they wrote when registering: who they are, which experiment.
    request_note = db.Column(db.String(300))

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, password)

    def has_role(self, minimum: str) -> bool:
        return ROLE_RANK.get(self.role, -1) >= ROLE_RANK[minimum]

    def to_dict(self):
        return {
            'id': self.id,
            'username': self.username,
            'email': self.email,
            'role': self.role,
            'active': bool(self.active),
            'pending': bool(self.pending),
            'full_name': self.full_name,
            'request_note': self.request_note,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'last_login': self.last_login.isoformat() if self.last_login else None,
        }


class ApiToken(db.Model):
    """
    A credential for a script, a slow-control system or a cron job
    (services/api_tokens.py): it acts as the account that made it, with a role
    no higher than that account's, and can be taken away on its own.

    Only a SHA-256 of the secret is kept. In the accounts database, with the
    accounts: a token is good for every experiment its owner may open.
    """
    __bind_key__ = 'accounts'

    id = db.Column(db.Integer, primary_key=True)
    # The part of the token that is not secret: it finds the row, so that no
    # request ever compares its secret against every token there is.
    token_id = db.Column(db.String(16), unique=True, index=True, nullable=False)
    secret_hash = db.Column(db.String(64), nullable=False)
    # No foreign key: the owner is checked on every request anyway, by id AND
    # by key — SQLite gives a new account the row number of a removed one, and
    # that account must not inherit the tokens.
    user_id = db.Column(db.Integer, index=True, nullable=False)
    user_key = db.Column(db.String(32), nullable=False)
    name = db.Column(db.String(64), nullable=False)
    role = db.Column(db.String(16), nullable=False, default='viewer', server_default='viewer')
    read_only = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    created_at = db.Column(db.DateTime, default=datetime.now)
    expires_at = db.Column(db.DateTime)          # None: never (asked for in so many words)
    revoked_at = db.Column(db.DateTime)
    revoked_by = db.Column(db.String(64))
    last_used_at = db.Column(db.DateTime)
    last_used_address = db.Column(db.String(64))
