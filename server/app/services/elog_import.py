"""
Bring the entries of a PSI ELOG logbook into this logbook.

Two sources, one result:

* the logbook's own files: its folder as a .zip (the YYMMDDa.log files and
  the attachments beside them), or .log files on their own;
* the group's ELOG server, as set under Settings → ELOG (services/elog_client).

Each ELOG entry becomes one entry here with its date, author, subject, type,
text and attachments; an answer stays an answer to the same thread. Other
attributes are kept as lines at the top of the text. An entry already here
(same ELOG number and subject, or posted from here) is skipped, so an import
can be repeated after the ELOG has grown.

HTML and ELCode texts are turned into the light Markdown entries are written
in. The import runs on a thread of its own; `status()` says how far it is.
"""

import email.utils
import html
import logging
import mimetypes
import os
import re
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import db
from ..models.log_entry import LogEntry
from ..models.run_metadata import RunMetadata
from . import logbook, logbook_types

logger = logging.getLogger(__name__)

SEPARATOR = re.compile(r'^={20,}\s*$')
MID = re.compile(r'^\$@MID@\$:\s*(\d+)\s*$')
# Attributes that are the entry itself, not something to keep as a line.
OWN = {'$@mid@$', 'date', 'author', 'subject', 'type', 'category', 'encoding', 'attachment',
       'reply to', 'in reply to', 'locked by', 'when'}
RUN_KEY = re.compile(r'^run(\s*(number|no\.?|nr\.?|#))?$', re.IGNORECASE)
# ELOG names a stored attachment "YYMMDD_HHMMSS_name"; the name is what was attached.
STAMP = re.compile(r'^\d{6}_\d{6}_')
MAX_WARNINGS = 50
MAX_LOG_BYTES = 200 * 1024 * 1024


class ImportError_(ValueError):
    """A refusal with a message meant for the person at the screen."""


# ── Reading ELOG's own files ─────────────────────────────────────────────────

def _decode(raw: bytes) -> str:
    for encoding in ('utf-8', 'latin-1'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def parse_log(text: str) -> List[Dict[str, Any]]:
    """The entries of one ELOG .log file: {'mid', 'attributes', 'text'}."""
    entries: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    in_text = False
    for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        found = MID.match(line)
        if found:
            if current is not None:
                entries.append(current)
            current = {'mid': int(found.group(1)), 'attributes': {}, 'lines': []}
            in_text = False
            continue
        if current is None:
            continue
        if in_text:
            current['lines'].append(line)
        elif SEPARATOR.match(line):
            in_text = True
        elif ':' in line:
            key, _, value = line.partition(':')
            current['attributes'][key.strip()] = value.strip()
    if current is not None:
        entries.append(current)
    for entry in entries:
        entry['text'] = '\n'.join(entry.pop('lines')).strip('\n')
    return entries


def _attachment_names(attributes: Dict[str, str]) -> List[str]:
    raw = attributes.get('Attachment') or ''
    return [name.strip() for name in raw.split(',') if name.strip()]


def from_files(paths: List[Tuple[str, str]]) -> Tuple[List[Dict[str, Any]], Callable[[str], Optional[bytes]]]:
    """
    Entries out of uploaded files: (path on disk, name it was sent as). A .zip
    is the logbook folder; .log files are read as they are. Answers the entries
    and a function that gives an attachment's bytes by its stored name.
    """
    entries: List[Dict[str, Any]] = []
    archives: List[zipfile.ZipFile] = []
    loose: Dict[str, str] = {}
    for path, name in paths:
        if name.lower().endswith('.zip') or zipfile.is_zipfile(path):
            try:
                archive = zipfile.ZipFile(path)
            except zipfile.BadZipFile:
                raise ImportError_(f'{name} is not a readable .zip file.')
            archives.append(archive)
            for info in archive.infolist():
                if info.filename.lower().endswith('.log') and not info.is_dir():
                    if info.file_size > MAX_LOG_BYTES:
                        raise ImportError_(f'{info.filename} is larger than an ELOG day file can be.')
                    entries.extend(parse_log(_decode(archive.read(info))))
        elif name.lower().endswith('.log'):
            with open(path, 'rb') as f:
                entries.extend(parse_log(_decode(f.read())))
        else:
            loose[os.path.basename(name)] = path

    index: Dict[str, Tuple[zipfile.ZipFile, zipfile.ZipInfo]] = {}
    for archive in archives:
        for info in archive.infolist():
            if not info.is_dir() and not info.filename.lower().endswith('.log'):
                index.setdefault(os.path.basename(info.filename), (archive, info))

    def attachment(stored: str) -> Optional[bytes]:
        base = os.path.basename(stored)
        if base in index:
            archive, info = index[base]
            # Checked before reading: a .zip can say a file is far larger than it packs.
            if info.file_size > logbook_types.max_attachment_bytes():
                raise ImportError_(f'over the {logbook_types.max_attachment_bytes() // (1024 * 1024)} MB limit')
            return archive.read(info)
        if base in loose:
            with open(loose[base], 'rb') as f:
                return f.read()
        return None

    if not entries:
        raise ImportError_('No ELOG entries found. Give the logbook folder as a .zip, or its .log files.')
    return entries, attachment


def from_server(client, progress: Callable[[int, int], None]) -> Tuple[List[Dict[str, Any]], Callable[[str], Optional[bytes]]]:
    """Entries read one by one from the ELOG server Settings → ELOG names."""
    book = client._get_logbook()
    try:
        ids = sorted(int(i) for i in (book.get_message_ids(timeout=30) or []))
    except Exception as e:
        raise ImportError_(f'Could not list the ELOG logbook: {client._describe(e)}')
    entries = []
    for n, mid in enumerate(ids, 1):
        try:
            read = client.read_entry(mid, use_cache=False)
        except Exception as e:
            entries.append({'mid': mid, 'error': str(e)})
            continue
        attributes = {k: str(v) for k, v in (read.get('attributes') or {}).items()}
        urls = list(read.get('attachments') or [])
        attributes['Attachment'] = ','.join(urls)
        entries.append({'mid': mid, 'attributes': attributes, 'text': read.get('text') or ''})
        progress(n, len(ids))

    def attachment(url: str) -> Optional[bytes]:
        return client.download_attachment(url)

    return entries, attachment


# ── Turning ELOG text into ours ──────────────────────────────────────────────

class _Markdown(HTMLParser):
    """Enough of HTML for an ELOG entry: paragraphs, lists, bold, links, tables."""

    BLOCK = {'p', 'div', 'br', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'table', 'ul', 'ol', 'pre',
             'blockquote', 'hr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: List[str] = []
        self.href: List[Optional[str]] = []
        self.skip = 0
        self.pre = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ('script', 'style', 'head', 'title'):
            self.skip += 1
        elif tag in ('b', 'strong'):
            self.out.append('**')
        elif tag in ('i', 'em'):
            self.out.append('*')
        elif tag == 'li':
            self.out.append('\n- ')
        elif tag in ('td', 'th'):
            self.out.append(' | ')
        elif tag == 'a':
            self.href.append(a.get('href'))
            self.out.append('[')
        elif tag == 'img':
            alt = a.get('alt') or os.path.basename(a.get('src') or '') or 'image'
            self.out.append(f'[{alt}]')
        elif tag == 'pre':
            self.pre += 1
            self.out.append('\n```\n')
        elif tag in self.BLOCK:
            self.out.append('\n')
        if tag in ('h1', 'h2', 'h3'):
            self.out.append('**')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'head', 'title'):
            self.skip = max(0, self.skip - 1)
        elif tag in ('b', 'strong'):
            self.out.append('**')
        elif tag in ('i', 'em'):
            self.out.append('*')
        elif tag == 'a':
            href = self.href.pop() if self.href else None
            self.out.append(f']({href})' if href and not href.startswith('javascript:') else ']')
        elif tag == 'pre':
            self.pre = max(0, self.pre - 1)
            self.out.append('\n```\n')
        elif tag in ('h1', 'h2', 'h3'):
            self.out.append('**\n')
        elif tag in ('p', 'div', 'tr', 'table', 'ul', 'ol', 'blockquote'):
            self.out.append('\n')

    def handle_data(self, data):
        if self.skip:
            return
        self.out.append(data if self.pre else re.sub(r'\s+', ' ', data))


def html_to_text(source: str) -> str:
    parser = _Markdown()
    parser.feed(source or '')
    parser.close()
    text = ''.join(parser.out)
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n[ \t]+', '\n', text)
    text = re.sub(r'\*\*\s*\*\*', '', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


_ELCODE = [
    (re.compile(r'\[(/?)b\]', re.I), '**'),
    (re.compile(r'\[(/?)i\]', re.I), '*'),
    (re.compile(r'\[(/?)code\]', re.I), '\n```\n'),
    (re.compile(r'\[\*\]', re.I), '\n- '),
]


def elcode_to_text(source: str) -> str:
    text = source or ''
    text = re.sub(r'\[url=([^\]]+)\](.*?)\[/url\]', r'[\2](\1)', text, flags=re.I | re.S)
    text = re.sub(r'\[url\](.*?)\[/url\]', r'\1', text, flags=re.I | re.S)
    text = re.sub(r'\[img\](.*?)\[/img\]', lambda m: f'[{os.path.basename(m.group(1))}]', text, flags=re.I | re.S)
    for pattern, replacement in _ELCODE:
        text = pattern.sub(replacement, text)
    # Whatever else ELCode has (colours, sizes, quotes, tables) only dresses text.
    text = re.sub(r'\[/?(?:color|size|font|u|s|quote|center|left|right|list|table|tr|td|th|h\d|line|email|anchor)(?:=[^\]]*)?\]',
                  '', text, flags=re.I)
    return text.strip()


def entry_text(attributes: Dict[str, str], body: str) -> str:
    encoding = (attributes.get('Encoding') or 'plain').strip().lower()
    if encoding == 'html':
        return html_to_text(body)
    if encoding == 'elcode':
        return elcode_to_text(body)
    return html.unescape(body).strip() if '&' in body and ';' in body else body.strip()


def _when(attributes: Dict[str, str]) -> Optional[datetime]:
    raw = attributes.get('Date') or ''
    try:
        moment = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        moment = None
    if moment is None:
        when = attributes.get('When')
        if when and when.isdigit():
            return datetime.fromtimestamp(int(when), timezone.utc).replace(tzinfo=None)
        return None
    if moment.tzinfo is None:
        return logbook.local_to_utc(moment)
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _type(label: str, types: List[Dict[str, Any]]) -> Tuple[str, str]:
    """(value, label) of the entry's type: one of the experiment's when the
    name matches, else ELOG's own name, kept as the entry's label."""
    label = ' '.join((label or '').split())[:40]
    if not label:
        return types[0]['value'], types[0]['label']
    for t in types:
        if label.lower() in (t['label'].lower(), t['value'].lower()):
            return t['value'], t['label']
    return logbook_types.value_from_label(label) or 'elog', label


def _run(attributes: Dict[str, str]) -> Optional[int]:
    for key, value in attributes.items():
        if RUN_KEY.match(key.strip()) and re.fullmatch(r'\s*\d{1,9}\s*', value or ''):
            number = int(value)
            if RunMetadata.query.filter_by(run_number=number).first() is not None:
                return number
    return None


def _display_name(stored: str) -> str:
    base = os.path.basename(stored.split('?')[0])
    return STAMP.sub('', base) or base


# ── The import ───────────────────────────────────────────────────────────────

def import_entries(entries: List[Dict[str, Any]], attachment: Callable[[str], Optional[bytes]],
                   username: str, progress: Callable[[int, int], None] = lambda n, total: None) -> Dict[str, Any]:
    """Write the entries (oldest number first). Answers counts and warnings."""
    types = logbook_types.load_types()
    limit = logbook_types.max_attachment_bytes()
    warnings: List[str] = []

    def warn(text: str) -> None:
        if len(warnings) < MAX_WARNINGS:
            warnings.append(text)

    # The entries already here, by ELOG number: a repeated import skips them.
    known: Dict[int, LogEntry] = {e.elog_id: e for e in LogEntry.query.filter(LogEntry.elog_id.isnot(None)).all()}
    # ELOG number -> the identifier of the first entry of its thread here.
    roots: Dict[int, str] = {mid: (e.reply_to or e.identifier) for mid, e in known.items()}
    imported = skipped = attached = 0
    runs: List[Optional[int]] = []
    ordered = sorted((e for e in entries if isinstance(e.get('mid'), int)), key=lambda e: e['mid'])
    seen = set()
    for n, item in enumerate(ordered, 1):
        progress(n, len(ordered))
        mid = item['mid']
        if mid in seen:
            continue
        seen.add(mid)
        if item.get('error'):
            warn(f"#{mid} not read: {item['error']}")
            continue
        attributes = item.get('attributes') or {}
        subject = ' '.join((attributes.get('Subject') or '').split())[:logbook.MAX_SUBJECT]
        here = known.get(mid)
        if here is not None and (here.subject or '') == subject:
            skipped += 1
            continue

        text = entry_text(attributes, item.get('text') or '')
        extra = [f'{k}: {v}' for k, v in attributes.items()
                 if k.strip().lower() not in OWN and not RUN_KEY.match(k.strip()) and str(v).strip()]
        if extra:
            text = '\n'.join(extra) + ('\n\n' + text if text else '')
        run_number = _run(attributes)
        if not subject and not text:
            subject = f'ELOG #{mid}'
        if len(text) > logbook.MAX_TEXT:
            text = text[:logbook.MAX_TEXT - 40].rstrip() + '\n\n[Cut: longer than an entry may be.]'
            warn(f'#{mid}: text cut to {logbook.MAX_TEXT} characters')
        value, label = _type(attributes.get('Type') or attributes.get('Category') or '', types)
        reply_to = None
        parent = attributes.get('In reply to') or ''
        if parent.strip().isdigit():
            reply_to = roots.get(int(parent))
            if reply_to is None:
                warn(f'#{mid} answers #{parent.strip()}, which is not here: kept as an entry of its own')

        entry = LogEntry(identifier=str(uuid.uuid4()), created_at=_when(attributes) or logbook.utcnow(),
                         author=(attributes.get('Author') or '').strip()[:64] or None,
                         entry_type=value, type_label=label,
                         subject=subject or None, text=text or None,
                         run_number=run_number, reply_to=reply_to, elog_id=mid)
        entry.set_tags(['elog'])
        db.session.add(entry)
        db.session.flush()
        roots[mid] = reply_to or entry.identifier
        runs.append(run_number)

        records = []
        for stored in _attachment_names(attributes)[:logbook.MAX_ATTACHMENTS]:
            try:
                content = attachment(stored)
            except Exception as e:
                content = None
                warn(f'#{mid}: attachment {_display_name(stored)} not read ({str(e)[:120]})')
                continue
            if content is None:
                warn(f'#{mid}: attachment {_display_name(stored)} not found')
                continue
            if len(content) > limit:
                warn(f'#{mid}: attachment {_display_name(stored)} is over the {limit // (1024 * 1024)} MB limit, left out')
                continue
            folder = logbook.attachment_dir(entry.identifier)
            os.makedirs(folder, exist_ok=True)
            name = logbook._free_name(logbook.safe_name(_display_name(stored)), [r['name'] for r in records])
            with open(os.path.join(folder, name), 'wb') as f:
                f.write(content)
            records.append({'name': name, 'size': len(content),
                            'type': mimetypes.guess_type(name)[0] or 'application/octet-stream',
                            'added_at': logbook.iso_utc(entry.created_at), 'added_by': entry.author})
            attached += 1
        entry.set_attachments(records)
        imported += 1
        if imported % 100 == 0:
            db.session.commit()
    db.session.commit()
    logbook.sync_runs(runs)
    return {'imported': imported, 'skipped': skipped, 'attachments': attached, 'warnings': warnings}


# ── One import at a time, on a thread of its own ─────────────────────────────

_lock = threading.Lock()
_state: Dict[str, Any] = {'state': 'idle'}


def status() -> Dict[str, Any]:
    with _lock:
        return dict(_state)


def _set(**values) -> None:
    with _lock:
        _state.update(values)


def start(app, source: str, username: str, files: Optional[List[Tuple[str, str]]] = None,
          client=None) -> Dict[str, Any]:
    """Begin an import; refused while one is going."""
    with _lock:
        if _state.get('state') == 'running':
            raise ImportError_('An import is already going.')
        _state.clear()
        _state.update({'state': 'running', 'source': source, 'done': 0, 'total': 0,
                       'started_by': username, 'message': 'Reading…'})

    def work():
        try:
            with app.app_context():
                if source == 'server':
                    entries, fetch = from_server(client, lambda n, total: _set(done=n, total=total,
                                                                               message='Reading the ELOG…'))
                else:
                    entries, fetch = from_files(files or [])
                _set(done=0, total=len(entries), message='Writing entries…')
                result = import_entries(entries, fetch, username,
                                        lambda n, total: _set(done=n, total=total))
                _set(state='done', message=_summary(result), **result)
                logger.info(f'ELOG import by {username}: {_summary(result)}')
        except ImportError_ as e:
            _set(state='failed', message=str(e))
        except Exception as e:
            logger.exception('ELOG import failed')
            _set(state='failed', message=f'Import failed: {str(e)[:300]}')
            try:
                with app.app_context():
                    db.session.rollback()
            except Exception:
                pass
        finally:
            for path, _ in files or []:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    threading.Thread(target=work, name='elog-import', daemon=True).start()
    return status()


def _summary(result: Dict[str, Any]) -> str:
    def count(n, one, many):
        return f"{n} {one if n == 1 else many}"
    parts = [count(result['imported'], 'entry imported', 'entries imported')]
    if result['skipped']:
        parts.append(f"{result['skipped']} already here")
    if result['attachments']:
        parts.append(count(result['attachments'], 'attachment', 'attachments'))
    return ', '.join(parts) + '.'


def keep_upload(stream, name: str) -> Tuple[str, str]:
    """An uploaded file, kept in a temporary file until the import has read it."""
    fd, path = tempfile.mkstemp(prefix='elog-import-', suffix=os.path.splitext(name)[1][:10])
    with os.fdopen(fd, 'wb') as out:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            out.write(block)
    return path, name
