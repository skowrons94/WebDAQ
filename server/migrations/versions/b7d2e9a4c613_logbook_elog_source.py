"""Record which ELOG logbook an imported entry came from.

An entry's ELOG number is only unique within one logbook: an import matches
(elog_source, elog_id), so a second logbook's #12 is not taken for the first's.

Revision ID: b7d2e9a4c613
Revises: a5c8e1f04d27
Create Date: 2026-12-07 15:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'b7d2e9a4c613'
down_revision = 'a5c8e1f04d27'
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if 'elog_source' not in {c['name'] for c in inspector.get_columns('log_entry')}:
        with op.batch_alter_table('log_entry', schema=None) as batch_op:
            batch_op.add_column(sa.Column('elog_source', sa.String(length=200), nullable=True))


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if 'elog_source' in {c['name'] for c in inspector.get_columns('log_entry')}:
        with op.batch_alter_table('log_entry', schema=None) as batch_op:
            batch_op.drop_column('elog_source')
