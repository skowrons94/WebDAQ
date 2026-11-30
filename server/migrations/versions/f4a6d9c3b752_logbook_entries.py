"""Logbook entries that are not runs.

The logbook was the list of runs, each with one notes field. It now also keeps
what a shift writes between and about them — notes, problems, hardware
changes, shift summaries — as entries of their own (app/models/log_entry.py),
with threads, tags, attachments and the text before every edit.

Revision ID: f4a6d9c3b752
Revises: e2f8c5b17a40
Create Date: 2026-11-30 21:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f4a6d9c3b752'
down_revision = 'e2f8c5b17a40'
branch_labels = None
depends_on = None

INDEXES = (('ix_log_entry_identifier', ['identifier'], True),
           ('ix_log_entry_created_at', ['created_at'], False),
           ('ix_log_entry_entry_type', ['entry_type'], False),
           ('ix_log_entry_run_number', ['run_number'], False),
           ('ix_log_entry_reply_to', ['reply_to'], False))


def upgrade():
    # A database repaired to the models before this ran already has the table
    # (app/utils/db_repair.py): nothing to do then.
    if 'log_entry' in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        'log_entry',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('identifier', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('author', sa.String(length=64), nullable=True),
        sa.Column('signed', sa.String(length=40), nullable=True),
        sa.Column('entry_type', sa.String(length=32), nullable=True),
        sa.Column('type_label', sa.String(length=40), nullable=True),
        sa.Column('subject', sa.String(length=200), nullable=True),
        sa.Column('text', sa.Text(), nullable=True),
        sa.Column('run_number', sa.Integer(), nullable=True),
        sa.Column('reply_to', sa.String(length=36), nullable=True),
        sa.Column('tags', sa.Text(), nullable=True),
        sa.Column('edited_at', sa.DateTime(), nullable=True),
        sa.Column('edited_by', sa.String(length=64), nullable=True),
        sa.Column('revisions', sa.Text(), nullable=True),
        sa.Column('resolved_at', sa.DateTime(), nullable=True),
        sa.Column('resolved_by', sa.String(length=64), nullable=True),
        sa.Column('attachments', sa.Text(), nullable=True),
        sa.Column('elog_id', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    for name, columns, unique in INDEXES:
        op.create_index(name, 'log_entry', columns, unique=unique)


def downgrade():
    if 'log_entry' in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table('log_entry')
