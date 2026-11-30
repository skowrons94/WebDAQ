"""Run parameters chosen by the experiment.

What a run records next to its data used to be fixed: a terminal and a probe
voltage. It is now the experiment's own list (conf/run_fields.json), and the
values are kept as JSON together with the definition they were entered under —
label, unit, description, vocabulary term — so a run record stays readable
after the list changes. The two voltage columns stay, and stay filled.

Revision ID: d7e1b4a02c96
Revises: c3a9d2f6e815
Create Date: 2026-11-30 16:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd7e1b4a02c96'
down_revision = 'c3a9d2f6e815'
branch_labels = None
depends_on = None


def upgrade():
    columns = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('run_metadata')}
    if 'parameters' not in columns:
        with op.batch_alter_table('run_metadata', schema=None) as batch_op:
            batch_op.add_column(sa.Column('parameters', sa.Text(), nullable=True))


def downgrade():
    columns = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('run_metadata')}
    if 'parameters' in columns:
        with op.batch_alter_table('run_metadata', schema=None) as batch_op:
            batch_op.drop_column('parameters')
