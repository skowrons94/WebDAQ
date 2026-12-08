# app/models/log_entry.py
"""
A logbook entry that is not a run.

What a shift writes down between and about its runs: a note, a problem, a
hardware change, the summary of a shift. The runs keep their own record
(RunMetadata, with its notes); the logbook page shows both in one timeline
(app/logbook/entries.py).
"""
import json
from datetime import datetime

from app import db


class LogEntry(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    # What the entry is called everywhere: a UUID made with it, never changed.
    # Attachments are kept under it, exports and run directories refer to it.
    identifier = db.Column(db.String(36), unique=True, index=True, nullable=False)
    # UTC. (A run's times are local wall-clock time, for historical reasons;
    # the timeline converts them.)
    created_at = db.Column(db.DateTime, index=True, nullable=False, default=datetime.utcnow)
    # The account that wrote it, by name: accounts belong to the installation
    # and can be removed while the entry stays (as RunMetadata.username).
    author = db.Column(db.String(64))
    # The name the person signed with, where the account is shared by a shift.
    signed = db.Column(db.String(40))

    # The type's value in conf/logbook.json, and the label it had when the
    # entry was written — so an entry still says what it is after the
    # experiment renamed or removed the type.
    entry_type = db.Column(db.String(32), index=True)
    type_label = db.Column(db.String(40))
    subject = db.Column(db.String(200))
    text = db.Column(db.Text)
    # The run it is about, if any, and the entry it answers (the first entry
    # of the thread), by identifier.
    run_number = db.Column(db.Integer, index=True)
    reply_to = db.Column(db.String(36), index=True)
    tags = db.Column(db.Text)            # JSON list of words

    # An edit never loses what was written: the text before each one is kept
    # in `revisions` — a JSON list, oldest first, of {at, by, subject, text,
    # entry_type, type_label, run_number, tags}.
    edited_at = db.Column(db.DateTime)
    edited_by = db.Column(db.String(64))
    revisions = db.Column(db.Text)

    # For the types that can be marked done (a problem, a to-do).
    resolved_at = db.Column(db.DateTime)
    resolved_by = db.Column(db.String(64))

    # JSON list of {name, size, type, added_at, added_by}; the files are in
    # logbook/attachments/<identifier>/ of the experiment directory.
    attachments = db.Column(db.Text)
    # The message number the external ELOG gave it, where it was posted there
    # or imported from; and which ELOG logbook that number belongs to
    # (logbook/elog_import.py: the server's address, or the imported
    # folder's name). Posted entries leave the source empty: they belong to
    # the configured server.
    elog_id = db.Column(db.Integer)
    elog_source = db.Column(db.String(200))

    @staticmethod
    def _list(raw):
        if not raw:
            return []
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            return []
        return value if isinstance(value, list) else []

    def get_tags(self):
        return [t for t in self._list(self.tags) if isinstance(t, str)]

    def set_tags(self, tags):
        self.tags = json.dumps(list(tags), ensure_ascii=False) if tags else None

    def get_revisions(self):
        return [r for r in self._list(self.revisions) if isinstance(r, dict)]

    def set_revisions(self, revisions):
        self.revisions = json.dumps(list(revisions), ensure_ascii=False) if revisions else None

    def get_attachments(self):
        return [a for a in self._list(self.attachments) if isinstance(a, dict) and a.get('name')]

    def set_attachments(self, attachments):
        self.attachments = json.dumps(list(attachments), ensure_ascii=False) if attachments else None
