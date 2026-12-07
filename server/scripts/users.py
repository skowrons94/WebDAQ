"""Manage the accounts of this installation from a terminal.

    python scripts/users.py list
    python scripts/users.py add <name> [--role viewer|operator|admin]
    python scripts/users.py passwd <name>
    python scripts/users.py role <name> <viewer|operator|admin>
    python scripts/users.py deactivate <name>
    python scripts/users.py activate <name>
    python scripts/users.py remove <name>
    python scripts/users.py token list [<name>]
    python scripts/users.py token create <name> <token name> [--role viewer|operator]
                                         [--days N | --never] [--read-only]
    python scripts/users.py token revoke <name> <token name>

For what the page cannot do for itself: the first administrator on a machine
without a browser, and an administrator password nobody remembers (`passwd`).
Whoever can run this can already read the accounts database, so it asks for no
login.

Passwords are asked for, never taken from the command line (where they would
end up in the shell history). For a script, pipe one in:  ... passwd ana < file

`token` manages the API tokens scripts and other systems use instead of a
password (doc/api.md). `token create` prints the token once; it cannot be shown
again.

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
from app.services import accounts, api_tokens            # noqa: E402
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


def _token(args) -> None:
    if args.token_command == 'list':
        if args.name:
            owner = _existing(args.name)
            rows = [(t, owner) for t in api_tokens.tokens_of(owner)]
        else:
            rows = api_tokens.all_tokens()
        if not rows:
            print('No API tokens.')
        for token, owner in rows:
            ends = token.expires_at.strftime('%Y-%m-%d') if token.expires_at else 'never'
            used = token.last_used_at.strftime('%Y-%m-%d %H:%M') if token.last_used_at else 'never'
            if token.last_used_at and token.last_used_address:
                used += f' from {token.last_used_address}'
            state = api_tokens.state(token, owner)
            what = token.role + (', read-only' if token.read_only else '')
            print(f"{(owner.username if owner else '(removed)'):<20} {token.name:<28} {what:<20} "
                  f"expires {ends:<10}  last used {used}"
                  f"{'' if state == 'active' else f'  ({state}: opens nothing)'}")
    elif args.token_command == 'create':
        owner = _existing(args.name)
        token, text = api_tokens.create(owner, args.token_name, role=args.role, expires_in_days=args.days,
                                        never_expires=True if args.never else None,
                                        read_only=args.read_only)
        ends = f'until {token.expires_at:%Y-%m-%d}' if token.expires_at else 'with no end date'
        # The explanation on stderr, the token alone on stdout: a script that
        # makes one can capture it.
        print(f'Token "{token.name}" of {owner.username} ({token.role}'
              f"{', read-only' if token.read_only else ''}), good {ends}.\n"
              f'It is shown this once and cannot be shown again:', file=sys.stderr)
        print(text)
    elif args.token_command == 'revoke':
        owner = _existing(args.name)
        wanted = ' '.join(args.token_name.split()).lower()
        found = [t for t in api_tokens.tokens_of(owner) if t.name.lower() == wanted]
        if not found:
            raise accounts.AccountError(f'{owner.username} has no token called {args.token_name}.')
        for token in found:
            api_tokens.revoke(token, by='the users.py command')
        print(f'Revoked the token "{found[0].name}" of {owner.username}: it no longer works.')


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
    token = sub.add_parser('token', help='API tokens for scripts: list, create, revoke')
    token_sub = token.add_subparsers(dest='token_command', required=True)
    token_list = token_sub.add_parser('list', help="show the tokens (everyone's, or one account's)")
    token_list.add_argument('name', nargs='?')
    token_create = token_sub.add_parser('create', help='make a token for an account; printed once')
    token_create.add_argument('name', help='the account the token acts as')
    token_create.add_argument('token_name', help='what will use it, e.g. "night-shift monitor"')
    token_create.add_argument('--role', choices=api_tokens.TOKEN_ROLES, default='viewer',
                              help='default viewer; never higher than the account itself')
    ends = token_create.add_mutually_exclusive_group()
    ends.add_argument('--days', type=int, default=None,
                      help=f'how long it works (default {api_tokens.DEFAULT_DAYS})')
    ends.add_argument('--never', action='store_true', help='it never expires')
    token_create.add_argument('--read-only', action='store_true',
                              help='it never changes anything, whatever its role')
    token_revoke = token_sub.add_parser('revoke', help='take a token away, at once')
    token_revoke.add_argument('name', help='the account it belongs to')
    token_revoke.add_argument('token_name')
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
            elif args.command == 'token':
                _token(args)
        except accounts.AccountError as e:
            print(f'✗ {e}', file=sys.stderr)
            return 1
    return 0


def _give_back_to_owner() -> None:
    """Run as root (sudo webdaq users add …), this made the accounts
    database as root, and the server's own account could then not open it.
    Whatever root made in the installation directory goes to the account
    that owns that directory, or else to whoever called sudo."""
    if not hasattr(os, 'geteuid') or os.geteuid() != 0:
        return
    try:
        import pwd
        top = instance.instance_dir()
        uid = os.stat(top).st_uid
        gid = os.stat(top).st_gid
        if uid == 0 and os.environ.get('SUDO_USER'):
            account = pwd.getpwnam(os.environ['SUDO_USER'])
            uid, gid = account.pw_uid, account.pw_gid
        if uid == 0:
            return
        for folder, _dirs, files in os.walk(top):
            for path in [folder] + [os.path.join(folder, f) for f in files]:
                if os.lstat(path).st_uid == 0:
                    os.chown(path, uid, gid, follow_symlinks=False)
    except (ImportError, KeyError, OSError) as e:
        print(f'Note: the installation directory could not be given back to its owner ({e}).', file=sys.stderr)


if __name__ == '__main__':
    try:
        code = main()
    finally:
        _give_back_to_owner()
    sys.exit(code)
