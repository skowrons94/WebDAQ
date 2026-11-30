"""
The server tests.

Importing this package, before any test module creates an app, points at
scratch copies of what a test run must never touch in the installation it is
run from:

* the installation's own directory — the accounts and the session key
  (app/utils/instance.py);
* the run database, which would otherwise be server/app.db. The scratch one is
  brought to the current schema the way the server does it at startup.
"""
import atexit
import os
import shutil
import tempfile

_home = tempfile.mkdtemp(prefix='webdaq-test-home.')
os.environ['WEBDAQ_HOME'] = _home
os.environ.pop('WEBDAQ_ACCOUNTS_DATABASE_URL', None)
atexit.register(shutil.rmtree, _home, ignore_errors=True)


def _scratch_run_database():
    import logging
    import sys

    server_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if server_dir not in sys.path:
        sys.path.insert(0, server_dir)
    os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(_home, 'app.db')

    from flask import Flask
    from app import db, migrate
    from app.models import log_entry, run_metadata, user  # noqa: F401  (register the tables)
    from app.utils.db_repair import repair_database
    from config import Config

    app = Flask(__name__)
    app.config.from_object(Config)
    db.init_app(app)
    migrate.init_app(app, db)
    root = logging.getLogger()
    level, handlers = root.level, root.handlers[:]
    try:
        repair_database(app, os.path.join(server_dir, 'migrations'))
    finally:
        # Alembic's env.py applies alembic.ini's logging; put it back.
        root.handlers[:] = handlers
        root.setLevel(level)


_scratch_run_database()


def test_account(role='admin', username=None):
    """An account with this role, created on first use. Needs an app context."""
    from app.services import accounts

    username = username or f'test-{role}'
    return accounts.find(username) or accounts.create(username, 'a test password', role=role)
