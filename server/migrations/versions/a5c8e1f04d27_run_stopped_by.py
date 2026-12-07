"""Record who stopped a run, by name, as who started it is.

Revision ID: a5c8e1f04d27
Revises: f4a6d9c3b752
Create Date: 2026-12-07 02:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'a5c8e1f04d27'
down_revision = 'f4a6d9c3b752'
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if 'stopped_by' not in {c['name'] for c in inspector.get_columns('run_metadata')}:
        with op.batch_alter_table('run_metadata', schema=None) as batch_op:
            batch_op.add_column(sa.Column('stopped_by', sa.String(length=64), nullable=True))


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if 'stopped_by' in {c['name'] for c in inspector.get_columns('run_metadata')}:
        with op.batch_alter_table('run_metadata', schema=None) as batch_op:
            batch_op.drop_column('stopped_by')
