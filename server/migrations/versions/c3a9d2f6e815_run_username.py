"""Record who started a run by name.

Accounts moved out of the measurement directory's database into one that
belongs to the installation, so a run can no longer point at its account by an
id in this database. It carries the name instead, which also survives the
account being removed. Runs already recorded get theirs from the user table
this database had until now (left in place, no longer used).

Revision ID: c3a9d2f6e815
Revises: b1c4e7a90f31
Create Date: 2026-11-30 15:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c3a9d2f6e815'
down_revision = 'b1c4e7a90f31'
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    # Add only what is missing: the column can be there while the stamp says
    # otherwise (see b1c4e7a90f31).
    if 'username' not in {c['name'] for c in inspector.get_columns('run_metadata')}:
        with op.batch_alter_table('run_metadata', schema=None) as batch_op:
            batch_op.add_column(sa.Column('username', sa.String(length=64), nullable=True))
    if 'user' in inspector.get_table_names():
        op.execute(
            'UPDATE run_metadata SET username = '
            '(SELECT u.username FROM "user" AS u WHERE u.id = run_metadata.user_id) '
            'WHERE username IS NULL AND user_id IS NOT NULL')


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if 'username' in {c['name'] for c in inspector.get_columns('run_metadata')}:
        with op.batch_alter_table('run_metadata', schema=None) as batch_op:
            batch_op.drop_column('username')
