"""
Where this installation keeps what belongs to it rather than to one measurement.

A measurement directory has its own app.db, conf/ and data/, and the server is
pointed at a different one for each experiment. The accounts and the key that
signs the sessions must not follow it around: someone who can log in for one
experiment can log in for the next, and a session stays good when the server is
restarted in another directory.

That place is server/instance/ by default. Set WEBDAQ_HOME to put it elsewhere
(a packaged or read-only installation, or one shared by several checkouts).
"""

import os
import secrets

_SERVER_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def instance_dir() -> str:
    """The installation's own directory, created on first use."""
    path = os.environ.get('WEBDAQ_HOME') or os.path.join(_SERVER_DIR, 'instance')
    path = os.path.abspath(os.path.expanduser(path))
    os.makedirs(path, exist_ok=True)
    return path


def accounts_database_uri() -> str:
    explicit = os.environ.get('WEBDAQ_ACCOUNTS_DATABASE_URL')
    if explicit:
        return explicit
    return 'sqlite:///' + os.path.join(instance_dir(), 'accounts.db')


def secret_key() -> str:
    """
    The key that signs sessions: generated once, then read back.

    Nothing is built into the source any more. A key published with the code
    lets anyone who has read the repository write themselves a valid session.
    """
    path = os.path.join(instance_dir(), 'secret.key')
    try:
        with open(path, 'r', encoding='ascii') as f:
            key = f.read().strip()
        if len(key) >= 32:
            return key
    except OSError:
        pass

    key = secrets.token_hex(32)
    # Exclusive create, so two servers starting together agree on one key: the
    # loser reads what the winner wrote.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        with open(path, 'r', encoding='ascii') as f:
            existing = f.read().strip()
        if len(existing) >= 32:
            return existing
        # Left empty or cut short by a crash: replace it.
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as f:
        f.write(key + '\n')
    return key
