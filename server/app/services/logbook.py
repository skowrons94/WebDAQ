"""
The logbook: what a shift writes down, next to what the system knows by itself.

Two things make it up:

* **entries** (app/models/log_entry.py) — a note, a problem, a hardware
  change, a shift summary: free text of one of the experiment's own types
  (services/logbook_types.py), optionally about a run, optionally answering
  another entry, with tags and attached files;
* **runs** — each run's start and stop, with its name, type, duration, charge,
  flag and its notes, read from the run records as they are.

`timeline` interleaves the two, newest first, a page at a time. Nothing about
the runs is copied: a run note stays a run note (routes/experiment.py) and is
simply shown in its place.

An entry is never silently rewritten: an edit puts the previous text into the
entry's revisions, and a removed entry is described in the audit trail by the
route that removes it. Attachments are files under
`logbook/attachments/<entry identifier>/` of the experiment directory, so they
travel with it and with its backups (services/backup.py).

All times of entries are UTC. A run's times are stored as local wall-clock
time; they are converted here, so the two can be put in one order.
"""

import json
import logging
import mimetypes
import os
import re
import shutil
import tempfile
import threading
import unicodedata
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, func, or_

from .. import db
from ..models.log_entry import LogEntry
from ..models.run_metadata import RunMetadata
from . import logbook_types

logger = logging.getLogger(__name__)

ATTACHMENTS_DIR = os.path.join('logbook', 'attachments')
MAX_SUBJECT = 200
MAX_TEXT = 50000
MAX_TAGS = 10
MAX_ATTACHMENTS = 20
MAX_NAME = 100
DEFAULT_PAGE = 50
MAX_PAGE = 200

# Shown in the page itself; anything else is only ever downloaded, so an HTML
# or SVG attachment cannot run as a page served by this server.
INLINE_IMAGES = ('image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/bmp')

_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
# A tag is a word or two: it is matched inside the stored list, so nothing
# that would need escaping there.
_TAG = re.compile(r'^[\w .+#-]{1,30}$')
_WINDOWS_RESERVED = re.compile(r'^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$', re.IGNORECASE)

# One change to an entry at a time: revisions and the attachment list are
# read, changed and written back.
_lock = threading.RLock()


class LogbookError(ValueError):
    """A refusal with a message meant for the person at the screen."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ── Times ────────────────────────────────────────────────────────────────────

def _site_name() -> str:
    from . import site
    return site.name()


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso_utc(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat(timespec='seconds') + 'Z' if value else None


def local_to_utc(value: Optional[datetime]) -> Optional[datetime]:
    """A run's time (local wall clock, no zone) as UTC."""
    if value is None:
        return None
    try:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return value


def utc_to_local(value: datetime) -> datetime:
    try:
        return value.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return value


def parse_time(text, what: str, end_of_day: bool = False) -> Optional[datetime]:
    """
    A moment a request names, as UTC: an ISO time with its zone
    (2026-03-14T08:00:00Z), or a bare date or time, read as this computer's
    local time. A bare date given as an end means the end of that day.
    """
    if text is None or text == '':
        return None
    if not isinstance(text, str):
        raise LogbookError(f'{what} is a date (2026-03-14) or a time (2026-03-14T08:00:00Z).')
    text = text.strip()
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            moment = datetime.strptime(text, '%Y-%m-%d')
            if end_of_day:
                moment += timedelta(days=1)
            return local_to_utc(moment)
        moment = datetime.fromisoformat(text.replace('Z', '+00:00').replace('z', '+00:00'))
    except (ValueError, OverflowError):
        raise LogbookError(f'{what} is a date (2026-03-14) or a time (2026-03-14T08:00:00Z).')
    if moment.tzinfo is None:
        return local_to_utc(moment)
    try:
        return moment.astimezone(timezone.utc).replace(tzinfo=None)
    except (OverflowError, ValueError):
        raise LogbookError(f'{what} is a date (2026-03-14) or a time (2026-03-14T08:00:00Z).')


# ── Checking what was written ────────────────────────────────────────────────

def _text(value, limit: int, what: str, keep_lines: bool = False) -> str:
    if value is None:
        return ''
    if not isinstance(value, str):
        raise LogbookError(f'{what} is text.')
    value = value.replace('\r\n', '\n').replace('\r', '\n').replace('\x00', '')
    value = value.strip() if keep_lines else ' '.join(value.split())
    if len(value) > limit:
        raise LogbookError(f'{what} is at most {limit} characters.')
    return value


def clean_tags(raw) -> List[str]:
    """Tags as a list of lower-case words, each once. Accepts "a, b" as well."""
    if raw is None or raw == '':
        return []
    if isinstance(raw, str):
        raw = raw.split(',')
    if not isinstance(raw, list):
        raise LogbookError('The tags are a list of words.')
    tags: List[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise LogbookError('A tag is a word.')
        tag = ' '.join(item.split()).lower()
        if not tag:
            continue
        if not _TAG.match(tag):
            raise LogbookError(f'"{tag[:40]}" is not a usable tag: letters, digits, spaces and '
                               f'. + # - _, at most 30 characters.')
        if tag not in tags:
            tags.append(tag)
    if len(tags) > MAX_TAGS:
        raise LogbookError(f'At most {MAX_TAGS} tags.')
    return tags


def _run_number(value) -> Optional[int]:
    """The run an entry is about: a recorded run, or None for none."""
    if value is None or value == '':
        return None
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise LogbookError('The run must be a whole number, 0 or more.')
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        raise LogbookError('The run must be a whole number, 0 or more.')
    if not 0 <= number < 2 ** 31:
        raise LogbookError('The run must be a whole number, 0 or more.')
    if RunMetadata.query.filter_by(run_number=number).first() is None:
        raise LogbookError(f'Run {number} is not in the logbook.')
    return number


def is_identifier(text) -> bool:
    return isinstance(text, str) and bool(_UUID.match(text))


def get(identifier) -> Optional[LogEntry]:
    if not is_identifier(identifier):
        return None
    return LogEntry.query.filter_by(identifier=identifier).first()


def _type(value, types: List[Dict[str, Any]]) -> Dict[str, Any]:
    if value is None or value == '':
        return types[0]
    found = logbook_types.find(value, types) if isinstance(value, str) else None
    if found is None:
        raise LogbookError(f"The type is one of: {', '.join(t['label'] for t in types)}.")
    return found


# ── Entries ──────────────────────────────────────────────────────────────────

def create(data: Dict[str, Any], username: str) -> LogEntry:
    """Write a new entry (committed). `data`: type, subject, text, run_number, reply_to, tags, signed."""
    if not isinstance(data, dict):
        raise LogbookError('An entry is an object with a text.')
    types = logbook_types.load_types()
    kind = _type(data.get('type'), types)
    subject = _text(data.get('subject'), MAX_SUBJECT, 'The subject')
    text = _text(data.get('text'), MAX_TEXT, 'The text', keep_lines=True)
    if not subject and not text:
        raise LogbookError('The entry is empty: give it a subject or a text.')
    tags = clean_tags(data.get('tags'))
    run_number = _run_number(data.get('run_number'))
    reply_to = None
    if data.get('reply_to') not in (None, ''):
        parent = get(data.get('reply_to'))
        if parent is None:
            raise LogbookError('The entry this one answers does not exist (any more).', 404)
        # A thread is one level deep: an answer to an answer joins the thread
        # of the first entry, so a thread is found with one question.
        reply_to = parent.reply_to or parent.identifier
        if run_number is None and 'run_number' not in data:
            run_number = parent.run_number
    entry = LogEntry(identifier=str(uuid.uuid4()), created_at=utcnow(), author=username or None,
                     signed=_text(data.get('signed'), 40, 'The name') or None,
                     entry_type=kind['value'], type_label=kind['label'],
                     subject=subject or None, text=text or None,
                     run_number=run_number, reply_to=reply_to)
    entry.set_tags(tags)
    db.session.add(entry)
    db.session.commit()
    sync_runs([run_number])
    return entry


# ── Entries the program writes itself ────────────────────────────────────────

AUTOMATIC_AUTHOR = 'WebDAQ'


def automatic_entry(identifier: Optional[str], type_value: str, type_label: str, subject: str,
                    text: str, run_number: Optional[int] = None,
                    tags: Optional[List[str]] = None) -> str:
    """
    An entry written by the program — an alarm that started, with the line
    that says how it ended added later — created, or brought up to date when
    `identifier` names one. Answers the entry's identifier.

    It differs from an entry a person writes in two ways. Its type need not
    be one of the experiment's own (an entry keeps the label it was written
    under, so it reads "Alarm" whether or not the experiment lists that
    type), and bringing it up to date adds no revision: the program
    finishing its own sentence is not an edit anyone would ask about.
    """
    subject = ' '.join(str(subject or '').split())[:MAX_SUBJECT]
    text = str(text or '').replace('\x00', '').strip()[:MAX_TEXT]
    with _lock:
        entry = get(identifier) if identifier else None
        if entry is not None:
            entry.subject, entry.text = subject or None, text or None
            db.session.commit()
            sync_runs([entry.run_number])
            return entry.identifier
        kind = logbook_types.find(type_value, logbook_types.load_types())
        # A run that saved no data has no record to hang the entry on; the
        # entry is written all the same, and its text names the run.
        if run_number is not None and RunMetadata.query.filter_by(run_number=run_number).first() is None:
            run_number = None
        entry = LogEntry(identifier=str(uuid.uuid4()), created_at=utcnow(), author=AUTOMATIC_AUTHOR,
                         entry_type=type_value, type_label=(kind or {}).get('label') or type_label,
                         subject=subject or None, text=text or None, run_number=run_number)
        try:
            entry.set_tags(clean_tags([t for t in (tags or []) if t]))
        except LogbookError:
            entry.set_tags([])
        db.session.add(entry)
        db.session.commit()
        sync_runs([run_number])
        return entry.identifier


def _revision(entry: LogEntry) -> Dict[str, Any]:
    return {'at': iso_utc(entry.edited_at or entry.created_at),
            'by': entry.edited_by or entry.author,
            'subject': entry.subject or '', 'text': entry.text or '',
            'entry_type': entry.entry_type, 'type_label': entry.type_label,
            'run_number': entry.run_number, 'tags': entry.get_tags()}


def update(identifier: str, data: Dict[str, Any], username: str) -> LogEntry:
    """
    Change what is given (type, subject, text, run_number, tags); the rest
    stays. What the entry said before is added to its revisions.
    """
    if not isinstance(data, dict):
        raise LogbookError('Give what to change: type, subject, text, run_number or tags.')
    known = {'type', 'subject', 'text', 'run_number', 'tags'}
    if not known & set(data):
        raise LogbookError('Give what to change: type, subject, text, run_number or tags.')
    with _lock:
        entry = get(identifier)
        if entry is None:
            raise LogbookError('This entry does not exist (any more).', 404)
        before = _revision(entry)
        old_run = entry.run_number
        try:
            if 'type' in data:
                kind = _type(data.get('type'), logbook_types.load_types())
                # The same type keeps the label the entry was written under.
                if kind['value'] != entry.entry_type:
                    entry.entry_type, entry.type_label = kind['value'], kind['label']
                    if not kind['trackable']:
                        entry.resolved_at = entry.resolved_by = None
            if 'subject' in data:
                entry.subject = _text(data.get('subject'), MAX_SUBJECT, 'The subject') or None
            if 'text' in data:
                entry.text = _text(data.get('text'), MAX_TEXT, 'The text', keep_lines=True) or None
            if not entry.subject and not entry.text:
                raise LogbookError('The entry would be empty: give it a subject or a text.')
            if 'run_number' in data:
                # The run it already names may stay even if its record is gone.
                given = data.get('run_number')
                if not (isinstance(given, int) and not isinstance(given, bool) and given == old_run):
                    entry.run_number = _run_number(given)
            if 'tags' in data:
                entry.set_tags(clean_tags(data.get('tags')))
        except LogbookError:
            # Nothing of a refused edit stays, not even its first half.
            db.session.rollback()
            raise
        after = _revision(entry)
        changed = any(before[k] != after[k] for k in ('subject', 'text', 'entry_type', 'run_number', 'tags'))
        if changed:
            entry.set_revisions(entry.get_revisions() + [before])
            entry.edited_at = utcnow()
            entry.edited_by = username or None
        db.session.commit()
        sync_runs([old_run, entry.run_number])
        return entry


def set_resolved(identifier: str, resolved, username: str) -> LogEntry:
    """Mark a problem solved or a to-do done, or open it again."""
    if not isinstance(resolved, bool):
        raise LogbookError('resolved is true or false.')
    with _lock:
        entry = get(identifier)
        if entry is None:
            raise LogbookError('This entry does not exist (any more).', 404)
        kind = logbook_types.find(entry.entry_type)
        if kind is None or not kind['trackable']:
            raise LogbookError(f'Entries of type {entry.type_label or entry.entry_type} are not '
                               f'marked done. (Which types are is chosen under Settings → Entry types.)')
        if resolved and entry.resolved_at is None:
            entry.resolved_at, entry.resolved_by = utcnow(), username or None
        elif not resolved:
            entry.resolved_at = entry.resolved_by = None
        db.session.commit()
        sync_runs([entry.run_number])
        return entry


def delete(identifier: str) -> Dict[str, Any]:
    """
    Remove an entry with its files. Returns what it was, for the audit trail.
    The answers to it stay, as entries of their own.
    """
    with _lock:
        entry = get(identifier)
        if entry is None:
            raise LogbookError('This entry does not exist (any more).', 404)
        was = {'identifier': entry.identifier, 'subject': entry.subject or '', 'author': entry.author or '',
               'type': entry.type_label or entry.entry_type or '', 'run_number': entry.run_number,
               'created': iso_utc(entry.created_at), 'text': entry.text or '',
               'attachments': [a['name'] for a in entry.get_attachments()]}
        run_number = entry.run_number
        LogEntry.query.filter_by(reply_to=entry.identifier).update({'reply_to': None})
        db.session.delete(entry)
        db.session.commit()
        shutil.rmtree(attachment_dir(was['identifier']), ignore_errors=True)
        sync_runs([run_number])
        return was


def is_author(entry: LogEntry, username: Optional[str]) -> bool:
    return bool(username) and bool(entry.author) and entry.author.lower() == username.lower()


def serialise(entry: LogEntry, types: Optional[List[Dict[str, Any]]] = None,
              username: Optional[str] = None, role: Optional[str] = None,
              revisions: bool = False) -> Dict[str, Any]:
    """An entry as the pages and the exports read it."""
    types = logbook_types.load_types() if types is None else types
    kind = logbook_types.find(entry.entry_type, types)
    out = {
        'id': entry.identifier,
        'created': iso_utc(entry.created_at),
        'author': entry.author,
        'signed': entry.signed,
        'type': entry.entry_type,
        # As the experiment calls the type today; as it was called when the
        # entry was written, once the type is gone.
        'type_label': (kind or {}).get('label') or entry.type_label or entry.entry_type or '',
        'color': (kind or {}).get('color', 'slate'),
        'type_exists': kind is not None,
        'trackable': bool(kind and kind['trackable']),
        'subject': entry.subject or '',
        'text': entry.text or '',
        'run_number': entry.run_number,
        'reply_to': entry.reply_to,
        'tags': entry.get_tags(),
        'edited': iso_utc(entry.edited_at),
        'edited_by': entry.edited_by,
        'revision_count': len(entry.get_revisions()),
        'resolved': iso_utc(entry.resolved_at),
        'resolved_by': entry.resolved_by,
        'attachments': [{'name': a['name'], 'size': a.get('size'), 'type': a.get('type'),
                         'image': a.get('type') in INLINE_IMAGES,
                         'added': a.get('added_at'), 'added_by': a.get('added_by')}
                        for a in entry.get_attachments()],
        'elog_id': entry.elog_id,
    }
    if revisions:
        out['revisions'] = entry.get_revisions()
    if role is not None:
        mine = is_author(entry, username)
        out['can_edit'] = role == 'admin' or (role == 'operator' and mine)
        out['can_delete'] = role == 'admin'
        out['can_resolve'] = role in ('operator', 'admin') and out['trackable']
    return out


def thread(identifier: str) -> List[LogEntry]:
    """The first entry of the thread this one is in, and the answers, oldest first."""
    entry = get(identifier)
    if entry is None:
        raise LogbookError('This entry does not exist (any more).', 404)
    root_id = entry.reply_to or entry.identifier
    root = get(root_id)
    answers = (LogEntry.query.filter_by(reply_to=root_id)
               .order_by(LogEntry.created_at.asc(), LogEntry.id.asc()).all())
    return ([root] if root is not None else []) + answers


# ── Attachments ──────────────────────────────────────────────────────────────

def attachment_dir(identifier: str) -> str:
    if not is_identifier(identifier):
        raise LogbookError('Not an entry.', 404)
    return os.path.join(ATTACHMENTS_DIR, identifier)


def safe_name(filename) -> str:
    """
    A file name that can be kept on any system, from whatever the browser
    sent: no directories, no control characters, nothing Windows refuses.
    """
    name = unicodedata.normalize('NFC', str(filename or ''))
    name = name.replace('\\', '/').split('/')[-1]
    name = ''.join('_' if (ch in '<>:"|?*' or unicodedata.category(ch).startswith('C')) else ch
                   for ch in name)
    name = re.sub(r'[^\w .()+,=@\[\]-]', '_', name)
    name = re.sub(r'\s+', ' ', name).strip(' .')
    if not name or not re.search(r'\w', name):
        name = 'attachment'
    if _WINDOWS_RESERVED.match(name):
        name = '_' + name
    if len(name) > MAX_NAME:
        stem, ext = os.path.splitext(name)
        ext = ext[:20]
        name = stem[:MAX_NAME - len(ext)].rstrip(' .') + ext
    return name


def _free_name(name: str, taken: Iterable[str]) -> str:
    taken = {t.lower() for t in taken}
    if name.lower() not in taken:
        return name
    stem, ext = os.path.splitext(name)
    for n in range(2, 1000):
        candidate = f'{stem[:MAX_NAME - len(ext) - 6]} ({n}){ext}'
        if candidate.lower() not in taken:
            return candidate
    raise LogbookError('Too many attachments with the same name.')


def add_attachment(identifier: str, stream, filename, username: str,
                   limit: Optional[int] = None) -> Dict[str, Any]:
    """Keep one uploaded file with an entry. Refused, and nothing kept, past the size limit."""
    limit = logbook_types.max_attachment_bytes() if limit is None else limit
    with _lock:
        entry = get(identifier)
        if entry is None:
            raise LogbookError('This entry does not exist (any more).', 404)
        attached = entry.get_attachments()
        if len(attached) >= MAX_ATTACHMENTS:
            raise LogbookError(f'An entry holds at most {MAX_ATTACHMENTS} attachments.')
        folder = attachment_dir(entry.identifier)
        name = _free_name(safe_name(filename), [a['name'] for a in attached])
        try:
            os.makedirs(folder, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix='.upload.', suffix='.tmp', dir=folder)
        except OSError as e:
            raise LogbookError(f'The attachment could not be stored: {e}', 500)
        size = 0
        try:
            with os.fdopen(fd, 'wb') as out:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    size += len(block)
                    if size > limit:
                        raise LogbookError(
                            f'{name} is larger than the {limit // (1024 * 1024)} MB an attachment may '
                            f'be here. (The limit is set under Settings → Entry types.)', 413)
                    out.write(block)
            if size == 0:
                raise LogbookError(f'{name} is empty.')
            from ..utils.board_files import _umask
            from ..utils.files import replace as replace_file
            os.chmod(temp, 0o666 & ~_umask())
            replace_file(temp, os.path.join(folder, name))
        except OSError as e:
            raise LogbookError(f'The attachment could not be stored: {e}', 500)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
            try:
                os.rmdir(folder)             # only if nothing was kept in it
            except OSError:
                pass
        record = {'name': name, 'size': size,
                  'type': mimetypes.guess_type(name)[0] or 'application/octet-stream',
                  'added_at': iso_utc(utcnow()), 'added_by': username or None}
        entry.set_attachments(attached + [record])
        db.session.commit()
        sync_runs([entry.run_number])
        return record


def find_attachment(entry: LogEntry, name) -> Tuple[Dict[str, Any], str]:
    """The record and the path of an attachment of this entry, by its stored name only."""
    for record in entry.get_attachments():
        if record['name'] == name:
            # The name comes from the entry's own list, never from the address.
            path = os.path.join(attachment_dir(entry.identifier), safe_name(record['name']))
            if os.path.isfile(path):
                return record, path
            break
    raise LogbookError('This entry has no such attachment.', 404)


def remove_attachment(identifier: str, name) -> Dict[str, Any]:
    with _lock:
        entry = get(identifier)
        if entry is None:
            raise LogbookError('This entry does not exist (any more).', 404)
        attached = entry.get_attachments()
        record = next((a for a in attached if a['name'] == name), None)
        if record is None:
            raise LogbookError('This entry has no such attachment.', 404)
        folder = attachment_dir(entry.identifier)
        try:
            os.unlink(os.path.join(folder, safe_name(record['name'])))
        except FileNotFoundError:
            pass
        except OSError as e:
            raise LogbookError(f'The attachment could not be removed: {e}', 500)
        try:
            os.rmdir(folder)
        except OSError:
            pass
        entry.set_attachments([a for a in attached if a['name'] != name])
        db.session.commit()
        sync_runs([entry.run_number])
        return record


# ── Runs, as the timeline shows them ─────────────────────────────────────────

def _run(run: RunMetadata) -> Dict[str, Any]:
    from . import accounts, run_fields
    duration = None
    if run.start_time and run.end_time:
        duration = round((run.end_time - run.start_time).total_seconds())
    try:
        username = accounts.run_username(run)
    except Exception:
        username = run.username
    return {
        'run_number': run.run_number,
        'name': run.target_name or '',
        'run_type': run.run_type or '',
        'run_type_label': run_fields.run_type_label(run.run_type),
        'username': username,
        'stopped_by': run.stopped_by,
        'start': iso_utc(local_to_utc(run.start_time)),
        'end': iso_utc(local_to_utc(run.end_time)),
        'duration_s': duration,
        'charge': run.accumulated_charge,
        'flag': run.flag or 'unknown',
        'notes': run.notes or '',
    }


# ── The timeline ─────────────────────────────────────────────────────────────

# Within one instant: an entry before a stop before a start (newest first, so
# a run that starts the second another stops is read in the right order).
_RANK = {'run_start': 0, 'run_stop': 1, 'entry': 2}


def _like(term: str) -> str:
    return '%' + term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def parse_filters(args) -> Dict[str, Any]:
    """The filters of a request, checked. Unknown names are ignored."""
    def words(name):
        return [w for w in (args.get(name) or '').split(',') if w.strip()]

    filters: Dict[str, Any] = {
        'types': [w.strip() for w in words('type')][:30],
        'author': ' '.join((args.get('author') or '').split())[:64],
        'tag': ' '.join((args.get('tag') or '').split()).lower()[:30],
        'query': ' '.join((args.get('q') or '').split())[:200],
        'since': parse_time(args.get('from'), 'from'),
        'until': parse_time(args.get('to'), 'to', end_of_day=True),
        'run': None,
        'show': (args.get('show') or 'all').strip().lower(),
        'open': (args.get('open') or '').strip().lower() in ('1', 'true', 'yes'),
    }
    if filters['show'] not in ('all', 'entries', 'runs'):
        raise LogbookError('show is all, entries or runs.')
    run = (args.get('run') or '').strip()
    if run:
        if not run.isdigit() or int(run) >= 2 ** 31:
            raise LogbookError('run must be a whole number, 0 or more.')
        filters['run'] = int(run)
    if filters['since'] and filters['until'] and filters['since'] > filters['until']:
        raise LogbookError('The range ends before it starts.')
    return filters


def _entry_query(filters: Dict[str, Any]):
    query = LogEntry.query
    if filters.get('types'):
        query = query.filter(LogEntry.entry_type.in_(filters['types']))
    if filters.get('author'):
        who = filters['author'].lower()
        query = query.filter(or_(func.lower(LogEntry.author) == who, func.lower(LogEntry.signed) == who))
    if filters.get('tag'):
        # Stored as a JSON list of lower-case words without quotes in them.
        query = query.filter(LogEntry.tags.like(_like(json.dumps(filters['tag'], ensure_ascii=False)),
                                                escape='\\'))
    if filters.get('run') is not None:
        query = query.filter(LogEntry.run_number == filters['run'])
    if filters.get('since'):
        query = query.filter(LogEntry.created_at >= filters['since'])
    if filters.get('until'):
        query = query.filter(LogEntry.created_at < filters['until'])
    if filters.get('open'):
        trackable = [t['value'] for t in logbook_types.load_types() if t['trackable']]
        query = query.filter(LogEntry.entry_type.in_(trackable), LogEntry.resolved_at.is_(None))
    # Every word must be somewhere in the entry. (SQLite compares ASCII
    # letters without regard to case; accented ones as written.)
    for word in (filters.get('query') or '').split():
        pattern = _like(word)
        query = query.filter(or_(*(column.like(pattern, escape='\\') for column in
                                   (LogEntry.subject, LogEntry.text, LogEntry.tags, LogEntry.signed,
                                    LogEntry.author, LogEntry.type_label))))
    return query


def _runs_shown(filters: Dict[str, Any]) -> bool:
    """Runs have no type, tag or open state: a filter on one of those leaves them out."""
    return (filters.get('show', 'all') != 'entries' and not filters.get('types')
            and not filters.get('tag') and not filters.get('open'))


def _run_query(filters: Dict[str, Any], column):
    """Runs whose start (or stop: `column`) is in the range and that match."""
    query = RunMetadata.query.filter(column.isnot(None))
    if filters.get('author'):
        query = query.filter(func.lower(RunMetadata.username) == filters['author'].lower())
    if filters.get('run') is not None:
        query = query.filter(RunMetadata.run_number == filters['run'])
    if filters.get('since'):
        query = query.filter(column >= utc_to_local(filters['since']))
    if filters.get('until'):
        query = query.filter(column < utc_to_local(filters['until']))
    for word in (filters.get('query') or '').split():
        pattern = _like(word)
        conditions = [c.like(pattern, escape='\\') for c in
                      (RunMetadata.notes, RunMetadata.target_name, RunMetadata.run_type, RunMetadata.username)]
        if word.isdigit():
            conditions.append(RunMetadata.run_number == int(word[:9]))
        query = query.filter(or_(*conditions))
    return query


def encode_cursor(at: datetime, rank: int, ident: int) -> str:
    return f'{at.isoformat(timespec="microseconds")}~{rank}~{ident}'


def parse_cursor(text) -> Optional[Tuple[datetime, int, int]]:
    if text is None or text == '':
        return None
    try:
        at, rank, ident = str(text).split('~')
        cursor = (datetime.fromisoformat(at), int(rank), int(ident))
        if cursor[0].tzinfo is not None or cursor[1] not in (0, 1, 2) or cursor[2] < 0:
            raise ValueError
        return cursor
    except (ValueError, OverflowError):
        raise LogbookError('The page asked for is not one this logbook handed out.')


def parse_limit(text, default: int = DEFAULT_PAGE) -> int:
    if text is None or text == '':
        return default
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise LogbookError('limit is a number.')
    return max(1, min(value, MAX_PAGE))


def _before(query, column, ident_column, rank: int, cursor, local: bool):
    """Only what comes after the cursor in the newest-first order (at, rank, id)."""
    if cursor is None:
        return query
    at, cursor_rank, ident = cursor
    at = utc_to_local(at) if local else at
    if rank < cursor_rank:
        same_instant = column == at
    elif rank == cursor_rank:
        same_instant = and_(column == at, ident_column < ident)
    else:
        return query.filter(column < at)
    return query.filter(or_(column < at, same_instant))


def timeline(filters: Dict[str, Any], cursor=None, limit: int = DEFAULT_PAGE,
             username: Optional[str] = None, role: Optional[str] = None) -> Dict[str, Any]:
    """
    One page of the logbook, newest first: entries, run starts and run stops
    in one order. `next` is what to ask the following page with, or None.
    """
    types = logbook_types.load_types()
    found: List[Tuple[Tuple[datetime, int, int], str, Any]] = []

    if filters.get('show', 'all') != 'runs':
        query = _before(_entry_query(filters), LogEntry.created_at, LogEntry.id, _RANK['entry'], cursor, False)
        for entry in query.order_by(LogEntry.created_at.desc(), LogEntry.id.desc()).limit(limit + 1):
            found.append(((entry.created_at, _RANK['entry'], entry.id), 'entry', entry))
    if _runs_shown(filters):
        for kind, column in (('run_start', RunMetadata.start_time), ('run_stop', RunMetadata.end_time)):
            query = _before(_run_query(filters, column), column, RunMetadata.run_number, _RANK[kind], cursor, True)
            for run in query.order_by(column.desc(), RunMetadata.run_number.desc()).limit(limit + 1):
                at = local_to_utc(run.start_time if kind == 'run_start' else run.end_time)
                found.append(((at, _RANK[kind], run.run_number), kind, run))

    found.sort(key=lambda item: item[0], reverse=True)
    page, more = found[:limit], len(found) > limit

    entries = [item for _, kind, item in page if kind == 'entry']
    answers = _answer_counts([e.identifier for e in entries if not e.reply_to])
    parents = _subjects({e.reply_to for e in entries if e.reply_to})
    runs: Dict[int, Dict[str, Any]] = {}
    items = []
    for key, kind, item in page:
        if kind == 'entry':
            entry = serialise(item, types, username, role)
            entry['replies'] = answers.get(item.identifier, 0)
            if item.reply_to:
                entry['reply_to_subject'] = parents.get(item.reply_to)
            items.append({'kind': 'entry', 'at': iso_utc(key[0]), 'entry': entry})
        else:
            if item.run_number not in runs:
                runs[item.run_number] = _run(item)
            items.append({'kind': kind, 'at': iso_utc(key[0]), 'run': runs[item.run_number]})
    return {'items': items,
            'next': encode_cursor(*page[-1][0]) if more and page else None}


def _answer_counts(identifiers: List[str]) -> Dict[str, int]:
    if not identifiers:
        return {}
    rows = (db.session.query(LogEntry.reply_to, func.count(LogEntry.id))
            .filter(LogEntry.reply_to.in_(identifiers)).group_by(LogEntry.reply_to).all())
    return {identifier: count for identifier, count in rows}


def _subjects(identifiers) -> Dict[str, str]:
    identifiers = [i for i in identifiers if i]
    if not identifiers:
        return {}
    rows = LogEntry.query.filter(LogEntry.identifier.in_(identifiers)).all()
    return {e.identifier: e.subject or (e.text or '').strip().splitlines()[0][:80] if (e.subject or e.text) else ''
            for e in rows}


def open_entries(username: Optional[str] = None, role: Optional[str] = None,
                 limit: int = 100) -> List[Dict[str, Any]]:
    """The problems not yet solved and the things still to do, newest first."""
    types = logbook_types.load_types()
    trackable = [t['value'] for t in types if t['trackable']]
    if not trackable:
        return []
    entries = (LogEntry.query.filter(LogEntry.entry_type.in_(trackable), LogEntry.resolved_at.is_(None))
               .order_by(LogEntry.created_at.desc(), LogEntry.id.desc()).limit(limit).all())
    return [serialise(e, types, username, role) for e in entries]


def facets() -> Dict[str, List[str]]:
    """What the filters can offer: who wrote, and which tags are in use."""
    authors = set()
    for (name,) in db.session.query(LogEntry.author).distinct():
        if name:
            authors.add(name)
    for (name,) in db.session.query(LogEntry.signed).distinct():
        if name:
            authors.add(name)
    for (name,) in db.session.query(RunMetadata.username).distinct():
        if name:
            authors.add(name)
    tags = set()
    for (raw,) in db.session.query(LogEntry.tags).filter(LogEntry.tags.isnot(None)).distinct():
        tags.update(t for t in LogEntry._list(raw) if isinstance(t, str))
    return {'authors': sorted(authors, key=str.lower), 'tags': sorted(tags)}


# ── A run's own record ───────────────────────────────────────────────────────

def entries_for_run(run_number: int) -> List[Dict[str, Any]]:
    """The entries about a run, oldest first, as its metadata.json lists them."""
    types = logbook_types.load_types()
    entries = (LogEntry.query.filter_by(run_number=run_number)
               .order_by(LogEntry.created_at.asc(), LogEntry.id.asc()).all())
    out = []
    for entry in entries:
        s = serialise(entry, types)
        item = {'Identifier': f"urn:uuid:{s['id']}", 'Time': s['created'], 'Author': s['signed'] or s['author'],
                'Account': s['author'], 'Type': s['type_label'], 'Subject': s['subject'], 'Text': s['text']}
        if s['tags']:
            item['Tags'] = s['tags']
        if s['reply_to']:
            item['In Reply To'] = f"urn:uuid:{s['reply_to']}"
        if s['edited']:
            item['Edited'] = s['edited']
        if s['trackable']:
            item['Resolved'] = s['resolved']
        if s['attachments']:
            item['Attachments'] = [a['name'] for a in s['attachments']]
        out.append(item)
    return out


def sync_runs(run_numbers: Iterable[Optional[int]]) -> None:
    """Rewrite the metadata.json of the runs whose entries changed. Never raises."""
    for number in {n for n in run_numbers if n is not None}:
        try:
            from .run_metadata_snapshot import sync_run_metadata_file
            from ..runs import files as run_files
            run = RunMetadata.query.filter_by(run_number=number).first()
            if run is not None and os.path.isdir(run_files.run_dir(number)):
                sync_run_metadata_file(run)
        except Exception:
            logger.exception('The record of run %s could not be updated with its logbook entries', number)


# ── Export ───────────────────────────────────────────────────────────────────

EXPORT_FORMAT = 'webdaq-logbook'
EXPORT_VERSION = 1


def export_data(since: Optional[datetime] = None, until: Optional[datetime] = None) -> Dict[str, Any]:
    """Everything in the range (or everything), oldest first, for a file."""
    from . import experiment_info
    filters = {'since': since, 'until': until}
    types = logbook_types.load_types()
    entries = _entry_query(filters).order_by(LogEntry.created_at.asc(), LogEntry.id.asc()).all()
    started = _run_query(filters, RunMetadata.start_time).all()
    stopped = _run_query(filters, RunMetadata.end_time).all()
    runs = {r.run_number: r for r in started + stopped}
    try:
        experiment = experiment_info.summary()
    except Exception:
        experiment = {}
    return {
        'format': EXPORT_FORMAT,
        'version': EXPORT_VERSION,
        'exported': iso_utc(utcnow()),
        'times': 'UTC (ISO 8601)',
        'experiment': experiment,
        'range': {'from': iso_utc(since), 'to': iso_utc(until)},
        'types': types,
        'entries': [serialise(e, types, revisions=True) for e in entries],
        'runs': [_run(runs[n]) for n in sorted(runs)],
    }


def _local(text: Optional[str]) -> str:
    """A UTC time of the export as this computer's clock showed it."""
    if not text:
        return ''
    try:
        moment = datetime.fromisoformat(text.replace('Z', '+00:00')).astimezone()
    except ValueError:
        return text
    return moment.strftime('%Y-%m-%d %H:%M')


def _duration(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return ''
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours} h {minutes:02d} min'
    return f'{minutes} min {secs:02d} s' if minutes else f'{secs} s'


def _charge(micro_coulombs: float) -> str:
    """A run's charge as the pages write it (lib/format-charge.ts)."""
    value = float(micro_coulombs)
    if abs(value) >= 1e6:
        return f'{value / 1e6:.3f} C'
    if abs(value) >= 1e3:
        return f'{value / 1e3:.3f} mC'
    return f'{value:.2f} µC'


def _indented(text: str) -> List[str]:
    return [('    ' + line).rstrip() for line in (text or '').splitlines()]



def _count(n, one, many):
    return f"{n} {one if n == 1 else many}"

def export_text(data: Dict[str, Any]) -> str:
    """
    The same as a file a person reads: day by day, oldest first, entries and
    runs in the order they happened. Plain text (Markdown headings).
    """
    experiment = data.get('experiment') or {}
    title = experiment.get('Title') or experiment.get('title') or ''
    lines = [f"# Logbook{' — ' + title if title else ''}", '']
    span = data.get('range') or {}
    if span.get('from') or span.get('to'):
        lines.append(f"From {_local(span.get('from')) or 'the beginning'} to {_local(span.get('to')) or 'now'}.")
    offset = datetime.now().astimezone().strftime('%z')
    lines += [f"Exported {_local(data.get('exported'))}. {_count(len(data['entries']), 'entry', 'entries')}, {_count(len(data['runs']), 'run', 'runs')}.",
              f"Times are the local time of the acquisition computer (UTC{offset[:3]}:{offset[3:]} when "
              f"exported); the JSON export has them in UTC.", '']

    events: List[Tuple[str, int, List[str]]] = []
    subjects = {e['id']: (e.get('subject') or e.get('type_label') or '') for e in data['entries']}
    for entry in data['entries']:
        who = entry.get('signed') or entry.get('author') or 'unknown'
        if entry.get('signed') and entry.get('author') and entry['signed'] != entry['author']:
            who += f" (account {entry['author']})"
        subject, label = entry.get('subject') or '', entry['type_label'] or ''
        # An automatic entry's subject often names its type already ("Alarm: Beam high").
        if label and subject.lower().startswith(label.lower() + ':'):
            label = ''
        head = f"### {_local(entry['created'])[11:]}  " + ': '.join(filter(None, [label, subject]))
        if entry.get('trackable'):
            head += '  [done]' if entry.get('resolved') else '  [open]'
        about = [f'By {who}']
        if entry.get('run_number') is not None:
            about.append(f"run {entry['run_number']}")
        if entry.get('tags'):
            about.append('tags: ' + ', '.join(entry['tags']))
        if entry.get('reply_to'):
            # The subject it answers, as a reader knows it; the identifier when
            # that entry is not in this export.
            answered = subjects.get(entry['reply_to'])
            about.append(f"in reply to “{answered}”" if answered else f"in reply to {entry['reply_to']}")
        block = [head, ' · '.join(about), f"Identifier: urn:uuid:{entry['id']}"]
        if entry.get('resolved'):
            block.append(f"Marked done {_local(entry['resolved'])} by {entry.get('resolved_by') or 'unknown'}")
        if entry.get('edited'):
            block.append(f"Edited {_local(entry['edited'])} by {entry.get('edited_by') or 'unknown'} "
                         f"({entry.get('revision_count', 0)} earlier version(s) in the JSON export)")
        if entry.get('attachments'):
            block.append('Attachments: ' + ', '.join(
                f"attachments/{entry['id']}/{a['name']}" for a in entry['attachments']))
        if entry.get('text'):
            block += [''] + _indented(entry['text'])
        events.append((entry['created'], 2, block + ['']))
    for run in data['runs']:
        label = f"Run {run['run_number']}"
        name = ' '.join(filter(None, [run.get('name'), f"({run['run_type_label']})" if run.get('run_type_label') else '']))
        if run.get('start'):
            head = f"### {_local(run['start'])[11:]}  {label} started"
            block = [head, ' · '.join(filter(None, [name, f"by {run['username']}" if run.get('username') else '']))]
            if not run.get('end') and run.get('notes'):
                block += ['Notes:'] + _indented(run['notes'])
            events.append((run['start'], 0, [line for line in block if line] + ['']))
        if run.get('end'):
            facts = [name, _duration(run.get('duration_s'))]
            if run.get('charge') is not None:
                facts.append(_charge(run['charge']))
            flag = run.get('flag')
            facts.append(f"flag: {flag}" if flag and flag != 'unknown' else "not flagged")
            if run.get('stopped_by'):
                facts.append(f"by {run['stopped_by']}")
            block = [f"### {_local(run['end'])[11:]}  {label} stopped", ' · '.join(filter(None, facts))]
            if run.get('notes'):
                block += ['Notes:'] + _indented(run['notes'])
            events.append((run['end'], 1, block + ['']))

    events.sort(key=lambda e: (e[0], e[1]))
    day = None
    for at, _, block in events:
        this_day = _local(at)[:10]
        if this_day != day:
            day = this_day
            try:
                heading = datetime.strptime(day, '%Y-%m-%d').strftime('%A %d %B %Y')
            except ValueError:
                heading = day
            lines += [f'## {heading}', '']
        lines += block
    if not events:
        lines.append('Nothing was written in this range.')
    return '\n'.join(lines).rstrip() + '\n'


def export_zip(data: Dict[str, Any], target) -> None:
    """logbook.md, logbook.json and every attachment of the entries, into `target` (a file object)."""
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('logbook.md', export_text(data))
        archive.writestr('logbook.json', json.dumps(data, indent=2, ensure_ascii=False))
        for entry in data['entries']:
            for attachment in entry.get('attachments') or []:
                path = os.path.join(attachment_dir(entry['id']), safe_name(attachment['name']))
                if os.path.isfile(path):
                    archive.write(path, f"attachments/{entry['id']}/{safe_name(attachment['name'])}")


# ── The external ELOG ────────────────────────────────────────────────────────

class _StoredUpload:
    """An attachment on disk, in the shape the ELOG client takes uploads in."""

    def __init__(self, path: str, filename: str):
        self.path, self.filename = path, filename

    def save(self, destination: str) -> None:
        shutil.copyfile(self.path, destination)


def post_to_elog(identifier: str, client) -> int:
    """Copy an entry to the group's ELOG server; remembers the number it got there."""
    entry = get(identifier)
    if entry is None:
        raise LogbookError('This entry does not exist (any more).', 404)
    if entry.elog_id:
        raise LogbookError(f'This entry is already in the ELOG, as #{entry.elog_id}.', 409)
    s = serialise(entry)
    attributes = {'Author': s['signed'] or s['author'] or _site_name()}
    if s['subject']:
        attributes['Subject'] = s['subject']
    if s['type_label']:
        attributes['Type'] = s['type_label']
    text = s['text'] or s['subject']
    if s['run_number'] is not None:
        text = f"Run {s['run_number']}\n\n{text}"
    uploads = []
    for attachment in s['attachments']:
        path = os.path.join(attachment_dir(entry.identifier), safe_name(attachment['name']))
        if os.path.isfile(path):
            uploads.append(_StoredUpload(path, attachment['name']))
    number = client.post_entry(text=text, attributes=attributes, attachments=uploads)
    with _lock:
        entry = get(identifier)
        if entry is not None:
            entry.elog_id = int(number)
            db.session.commit()
    return int(number)
