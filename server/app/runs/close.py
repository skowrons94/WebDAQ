"""
The one place a run record is closed: its end time, who or what stopped it,
the notes that say why, then the commit and its metadata.json. Used by every
stop (runs/controller.py) and by the startup recovery (runs/recovery.py).
"""
import logging
from datetime import datetime

logger = logging.getLogger(__name__)


def append_note(row, note: str) -> None:
    """A note added below the run's notes (once)."""
    if not note or note in (row.notes or ''):
        return
    row.notes = f"{row.notes.rstrip()}\n\n{note}\n" if row.notes else f"{note}\n"


def data_stopped_note(data_stopped_at) -> str:
    return (f'[Its data stopped being written at '
            f'{datetime.fromtimestamp(data_stopped_at).strftime("%Y-%m-%d %H:%M:%S")} '
            f'(the data file could not be written: a full disk?). The charge is that of '
            f'the whole run, also the time with no data.]')


def close_record(row, *, end_time, stopped_by, note=None, flag=None, data_stopped_at=None) -> None:
    """Close a run record and write its metadata.json. Needs an application
    context; the caller holds no notes lock (this takes it)."""
    from app import db
    from . import records
    from ..services.run_metadata_snapshot import sync_run_metadata_file
    with records.lock:
        row.end_time = end_time
        row.stopped_by = stopped_by
        append_note(row, note)
        if data_stopped_at:
            append_note(row, data_stopped_note(data_stopped_at))
        if flag:
            row.flag = flag
        db.session.commit()
    sync_run_metadata_file(row)
