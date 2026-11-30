# run.py
from app import create_app, db
from app.models.user import User
from app.models.run_metadata import RunMetadata


app = create_app()

@app.cli.command("create-user")
def create_user():
    """Create a new account (see also scripts/users.py, which does not open the hardware)."""
    import getpass
    from app.services import accounts

    username = input("Enter username: ")
    password = getpass.getpass("Enter password: ")
    role = 'admin' if accounts.setup_required() else 'operator'
    try:
        user = accounts.create(username, password, role=role)
    except accounts.AccountError as e:
        raise SystemExit(f"✗ {e}")
    print(f"User {user.username} created successfully ({user.role}).")

@app.shell_context_processor
def make_shell_context():
    return {'db': db, 'User': User, 'RunMetadata': RunMetadata}

if __name__ == '__main__':
    app.run(debug=True)