"""Manage the accounts of this installation from a terminal.

    python scripts/users.py list
    python scripts/users.py add <name> [--role viewer|operator|admin]
    python scripts/users.py passwd <name>
    python scripts/users.py role <name> <viewer|operator|admin>
    python scripts/users.py deactivate <name>
    python scripts/users.py activate <name>
    python scripts/users.py remove <name>

For what the page cannot do for itself: the first administrator on a machine
without a browser, and an administrator password nobody remembers (`passwd`).
Whoever can run this can already read the accounts database, so it asks for no
login.

Passwords are asked for, never taken from the command line (where they would
end up in the shell history). For a script, pipe one in:  ... passwd ana < file

Builds a bare Flask app with only the accounts database, so it is safe to run
while the DAQ server is taking data: it does not open the digitizers or the
picoammeter as create_app() does.
"""
import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.utils.console import tolerant_output            # noqa: E402
tolerant_output()

from flask import Flask                                  # noqa: E402

from app import db                                       # noqa: E402
from app.models.user import ROLES, User                  # noqa: E402
from app.services import accounts                        # noqa: E402
from app.utils import instance                           # noqa: E402


def _app() -> Flask:
    app = Flask(__name__)
    # The default database is not used here; in memory, so nothing is created.
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    app.config['SQLALCHEMY_BINDS'] = {'accounts': instance.accounts_database_uri()}
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    db.init_app(app)
    accounts.ensure_ready(app)
    return app


def _ask_password() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip('\r\n')
    first = getpass.getpass('Password: ')
    if getpass.getpass('Again: ') != first:
        raise accounts.AccountError('The two passwords differ.')
    return first


def _existing(name: str) -> User:
    user = accounts.find(name)
    if user is None:
        raise accounts.AccountError(f'There is no account called {name}.')
    return user


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='users.py', description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('list', help='show the accounts')
    add = sub.add_parser('add', help='create an account')
    add.add_argument('name')
    add.add_argument('--role', choices=ROLES, default=None,
                     help='default: admin for the first account, operator after that')
    for name, text in (('passwd', 'set a new password'), ('deactivate', 'stop an account logging in'),
                       ('activate', 'let it log in again'), ('remove', 'delete an account')):
        sub.add_parser(name, help=text).add_argument('name')
    role = sub.add_parser('role', help='change what an account may do')
    role.add_argument('name')
    role.add_argument('role', choices=ROLES)
    args = parser.parse_args(argv)

    with _app().app_context():
        try:
            if args.command == 'list':
                users = User.query.order_by(User.username).all()
                if not users:
                    print('No accounts yet. Create the first administrator with:  users.py add <name>')
                for u in users:
                    state = '' if u.active else '  (deactivated)'
                    seen = u.last_login.strftime('%Y-%m-%d %H:%M') if u.last_login else 'never'
                    print(f'{u.username:<24} {u.role:<9} last login {seen}{state}')
            elif args.command == 'add':
                first = accounts.setup_required()
                role_name = args.role or ('admin' if first else 'operator')
                if first and role_name != 'admin':
                    raise accounts.AccountError('The first account of an installation is its '
                                                'administrator: leave out --role, or give admin.')
                accounts.check_username(args.name)
                user = accounts.create(args.name, _ask_password(), role=role_name)
                print(f'Created {user.username} ({user.role}).')
            elif args.command == 'passwd':
                user = _existing(args.name)
                accounts.set_password(user, _ask_password())
                print(f'Password of {user.username} changed; its sessions are ended.')
            elif args.command == 'role':
                user = accounts.update(_existing(args.name), role=args.role)
                print(f'{user.username} is now {user.role}.')
            elif args.command in ('activate', 'deactivate'):
                user = accounts.update(_existing(args.name), active=args.command == 'activate')
                print(f"{user.username} {'can log in again' if user.active else 'can no longer log in'}.")
            elif args.command == 'remove':
                user = _existing(args.name)
                accounts.delete(user)
                print(f'Removed {user.username}.')
        except accounts.AccountError as e:
            print(f'✗ {e}', file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
