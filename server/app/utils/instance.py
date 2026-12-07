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
import time

_SERVER_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def instance_dir() -> str:
    """The installation's own directory, created on first use."""
    path = os.environ.get('WEBDAQ_HOME') or os.path.join(_SERVER_DIR, 'instance')
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
        restrict_to_owner(path)
    return path


def restrict_to_owner(path: str) -> bool:
    """
    The installation directory (accounts, the session key, control tokens)
    for its owner only. On POSIX the files are made 0600 as they are written;
    on Windows mode bits do nothing, and a folder under a checkout or a
    shared drive lets every user of the computer read what is in it. So the
    inherited permissions are replaced by: this account, the system and the
    administrators (the installer does the same for its own folder,
    scripts/webdaq_installed.py). True when it was done or not needed.
    """
    if os.name != 'nt':
        try:
            os.chmod(path, 0o700)
        except OSError:
            return False
        return True
    import getpass
    import subprocess
    user = getpass.getuser()
    domain = os.environ.get('USERDOMAIN')
    who = f'{domain}\\{user}' if domain and user and not user.endswith('$') else user
    command = ['icacls', path, '/inheritance:r', '/grant:r',
               f'{who}:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F']
    try:
        return subprocess.run(command, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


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
    def stored():
        try:
            with open(path, 'r', encoding='ascii', errors='replace') as f:
                key = f.read().strip()
        except OSError:
            return None
        # Only what this function writes: anything else is a damaged file.
        return key if len(key) >= 32 and all(c in '0123456789abcdef' for c in key) else None

    key = stored()
    if key:
        return key

    key = secrets.token_hex(32)
    try:
        # Exclusive create, so two servers starting together agree on one key:
        # the loser reads what the winner wrote.
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # The winner may not have written it yet: give it a moment before
            # deciding the file was left empty or damaged by a crash.
            for _ in range(20):
                existing = stored()
                if existing:
                    return existing
                time.sleep(0.05)
            fd = os.open(path, os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='ascii') as f:
            f.write(key + '\n')
    except OSError as e:
        raise RuntimeError(
            f'The session key could not be written to {path} ({e}). The installation directory '
            f'must be writable by the account the server runs as; set WEBDAQ_HOME to choose '
            f'another one.') from e
    return key
