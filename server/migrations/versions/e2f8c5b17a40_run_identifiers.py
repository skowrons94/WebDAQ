"""Identifiers for runs.

A run had a number, which means something only inside one measurement
directory. It now also has an identifier that means the same everywhere — a
UUID, written into the run directory as urn:uuid:… — and room for the DOI a
repository gives it once it is deposited. The runs already recorded get their
identifier here, so that they can be referred to like the ones taken from now
on.

Revision ID: e2f8c5b17a40
Revises: d7e1b4a02c96
Create Date: 2026-11-30 18:00:00.000000

"""
import uuid

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e2f8c5b17a40'
down_revision = 'd7e1b4a02c96'
branch_labels = None
depends_on = None

COLUMNS = (('identifier', sa.String(length=36)), ('doi', sa.String(length=255)))


def upgrade():
    bind = op.get_bind()
    columns = {c['name'] for c in sa.inspect(bind).get_columns('run_metadata')}
    missing = [(name, kind) for name, kind in COLUMNS if name not in columns]
    if missing:
        with op.batch_alter_table('run_metadata', schema=None) as batch_op:
            for name, kind in missing:
                batch_op.add_column(sa.Column(name, kind, nullable=True))
    # Only the runs that have none: one that was given an identifier some other
    # way (the server names such runs when they are first read) keeps it.
    rows = bind.execute(sa.text('SELECT id FROM run_metadata WHERE identifier IS NULL')).fetchall()
    for (row_id,) in rows:
        bind.execute(sa.text('UPDATE run_metadata SET identifier = :identifier WHERE id = :id'),
                     {'identifier': str(uuid.uuid4()), 'id': row_id})


def downgrade():
    columns = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('run_metadata')}
    with op.batch_alter_table('run_metadata', schema=None) as batch_op:
        for name, _ in COLUMNS:
            if name in columns:
                batch_op.drop_column(name)
