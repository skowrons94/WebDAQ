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
import json
import os
import time
import re
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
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
# All .log text of one import together (a .zip can pack a lot of it).
MAX_LOG_TOTAL = 500 * 1024 * 1024
_YEAR = re.compile(r'^\d{4}$')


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


def logbook_name(log_paths: List[str], upload_name: str = '') -> str:
    """The ELOG logbook a set of .log files belongs to: the folder holding
    them ("Physics/2026/261207a.log" -> Physics; year folders are skipped),
    else the .zip's own name. The source of the import: an entry's number is
    only unique within its logbook."""
    for path in log_paths:
        parts = [p for p in path.replace('\\', '/').split('/')[:-1] if p and not _YEAR.match(p)]
        if parts:
            return parts[-1]
    stem = os.path.splitext(os.path.basename(upload_name or ''))[0]
    return stem


def from_files(paths: List[Tuple[str, str]], name: str = ''):
    """
    Entries out of uploaded files: (path on disk, name it was sent as). A .zip
    holds one ELOG logbook folder or several (logbooks/Target/…, logbooks/Accel/…);
    each folder is a source of its own, since every logbook numbers from #1.
    Loose .log files are one source: `name` when given, else "files".

    Answers the entries (each with its 'source'), a function giving an
    attachment's bytes by (stored name, source), and a function that closes
    the archives.
    """
    entries: List[Dict[str, Any]] = []
    archives: List[zipfile.ZipFile] = []
    loose: Dict[str, str] = {}
    # source -> attachment name -> (archive, member): an attachment is looked
    # for beside its own logbook's .log files first.
    index: Dict[str, Dict[str, Tuple[zipfile.ZipFile, zipfile.ZipInfo]]] = {}
    anywhere: Dict[str, Tuple[zipfile.ZipFile, zipfile.ZipInfo]] = {}
    given_name = ' '.join(str(name or '').split())[:150]
    total = 0

    def close():
        for archive in archives:
            try:
                archive.close()
            except Exception:
                pass

    def count(size: int) -> None:
        nonlocal total
        total += size
        if total > MAX_LOG_TOTAL:
            raise ImportError_(f'The .log files hold more than {MAX_LOG_TOTAL // (1024 * 1024)} MB '
                               f'of text: import the logbook in parts.')

    try:
        for path, given in paths:
            if given.lower().endswith('.zip') or zipfile.is_zipfile(path):
                try:
                    archive = zipfile.ZipFile(path)
                except zipfile.BadZipFile:
                    raise ImportError_(f'{given} is not a readable .zip file.')
                archives.append(archive)
                members = [i for i in archive.infolist() if not i.is_dir()]
                logs = [i for i in members if i.filename.lower().endswith('.log')]
                # The folder of each logbook: where its .log files are.
                folder_of = {}
                for info in logs:
                    folder = logbook_name([info.filename]) or given_name or \
                        os.path.splitext(os.path.basename(given))[0] or 'files'
                    folder_of[os.path.dirname(info.filename)] = folder
                for info in logs:
                    if info.file_size > MAX_LOG_BYTES:
                        raise ImportError_(f'{info.filename} is larger than an ELOG day file can be.')
                    count(info.file_size)
                    source = f'folder:{folder_of[os.path.dirname(info.filename)]}'
                    for entry in parse_log(_decode(archive.read(info))):
                        entry['source'] = source
                        entries.append(entry)
                for info in members:
                    if info.filename.lower().endswith('.log'):
                        continue
                    base = os.path.basename(info.filename)
                    anywhere.setdefault(base, (archive, info))
                    folder = folder_of.get(os.path.dirname(info.filename)) or logbook_name([info.filename])
                    if folder:
                        index.setdefault(f'folder:{folder}', {}).setdefault(base, (archive, info))
            elif given.lower().endswith('.log'):
                count(os.path.getsize(path))
                with open(path, 'rb') as f:
                    for entry in parse_log(_decode(f.read())):
                        entry['source'] = f"folder:{given_name or 'files'}"
                        entries.append(entry)
            else:
                loose[os.path.basename(given)] = path
    except BaseException:
        close()
        raise

    def attachment(stored: str, source: str = '') -> Optional[bytes]:
        base = os.path.basename(stored)
        found = (index.get(source) or {}).get(base) or anywhere.get(base)
        if found:
            archive, info = found
            # Checked before reading: a .zip can say a file is far larger than it packs.
            if info.file_size > logbook_types.max_attachment_bytes():
                raise ImportError_(f'over the {logbook_types.max_attachment_bytes() // (1024 * 1024)} MB limit')
            return archive.read(info)
        if base in loose:
            with open(loose[base], 'rb') as f:
                return f.read()
        return None

    if not entries:
        close()
        raise ImportError_('No ELOG entries found. Give the logbook folder as a .zip, or its .log files.')
    return entries, attachment, close


def server_source(url: str) -> str:
    """The source of entries read from, or posted to, an ELOG server."""
    return 'server:' + str(url or '').strip().rstrip('/').lower()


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

    def attachment(url: str, source: str = '') -> Optional[bytes]:
        return client.download_attachment(url)

    return entries, attachment


# ── Turning ELOG text into ours ──────────────────────────────────────────────

class _Markdown(HTMLParser):
    """Enough of HTML for an ELOG entry: paragraphs, lists, bold, links, and
    tables as Markdown tables (a header row, then the rest)."""

    BLOCK = {'p', 'div', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'pre',
             'blockquote', 'hr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: List[str] = []
        self.href: List[Optional[str]] = []
        self.skip = 0
        self.pre = 0
        # The table being read: rows of cells, each cell a list of strings.
        # A table inside a table is read as the text of its cell.
        self.tables = 0
        self.rows: List[List[List[str]]] = []
        self.cell: Optional[List[str]] = None

    def _emit(self, text: str) -> None:
        (self.cell if self.cell is not None else self.out).append(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ('script', 'style', 'head', 'title'):
            self.skip += 1
        elif tag == 'table':
            self.tables += 1
            if self.tables == 1:
                self.rows, self.cell = [], None
        elif tag == 'tr' and self.tables == 1:
            self.rows.append([])
            self.cell = None
        elif tag in ('td', 'th') and self.tables == 1:
            if not self.rows:
                self.rows.append([])
            self.cell = []
            self.rows[-1].append(self.cell)
        elif tag in ('b', 'strong'):
            self._emit('**')
        elif tag in ('i', 'em'):
            self._emit('*')
        elif tag == 'li':
            self._emit('\n- ')
        elif tag == 'a':
            self.href.append(a.get('href'))
            self._emit('[')
        elif tag == 'img':
            alt = a.get('alt') or _display_name(a.get('src') or '') or 'image'
            self._emit(f'[{alt}]')
        elif tag == 'pre':
            self.pre += 1
            self._emit('\n```\n')
        elif tag in self.BLOCK:
            self._emit(' ' if self.cell is not None else '\n')
        if tag in ('h1', 'h2', 'h3'):
            self._emit('**')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'head', 'title'):
            self.skip = max(0, self.skip - 1)
        elif tag == 'table':
            self.tables = max(0, self.tables - 1)
            if self.tables == 0:
                self.cell = None
                self.out.append(self._table())
        elif tag in ('td', 'th') and self.tables == 1:
            self.cell = None
        elif tag in ('b', 'strong'):
            self._emit('**')
        elif tag in ('i', 'em'):
            self._emit('*')
        elif tag == 'a':
            href = self.href.pop() if self.href else None
            self._emit(f']({href})' if href and not href.lower().startswith('javascript:') else ']')
        elif tag == 'pre':
            self.pre = max(0, self.pre - 1)
            self._emit('\n```\n')
        elif tag in ('h1', 'h2', 'h3'):
            self._emit('**' if self.cell is not None else '**\n')
        elif tag in ('p', 'div', 'ul', 'ol', 'blockquote'):
            self._emit(' ' if self.cell is not None else '\n')

    def handle_data(self, data):
        if self.skip:
            return
        if self.tables and self.cell is None:
            return                      # between cells: white space only
        self._emit(data if self.pre else re.sub(r'\s+', ' ', data))

    def _table(self) -> str:
        rows = [[' '.join(''.join(c).split()).replace('|', '\\|') for c in row] for row in self.rows]
        rows = [r for r in rows if any(r)]
        self.rows = []
        if not rows:
            return '\n'
        width = max(len(r) for r in rows)
        rows = [r + [''] * (width - len(r)) for r in rows]
        lines = ['| ' + ' | '.join(rows[0]) + ' |', '|' + ' --- |' * width]
        lines += ['| ' + ' | '.join(r) + ' |' for r in rows[1:]]
        return '\n\n' + '\n'.join(lines) + '\n\n'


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
    text = re.sub(r'\[img\](.*?)\[/img\]', lambda m: f'[{_display_name(m.group(1))}]', text, flags=re.I | re.S)
    # A list is a block of its own: what follows [/list] is a new paragraph,
    # not part of the last item.
    text = re.sub(r'\[list(?:=[^\]]*)?\]', '\n', text, flags=re.I)
    text = re.sub(r'\[/list\]', '\n\n', text, flags=re.I)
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


# How far outside a run's start..stop an entry may be written and still be
# about it: notes are often written just before a run or the morning after.
RUN_MARGIN = timedelta(hours=12)


def _run(attributes: Dict[str, str], when: Optional[datetime]) -> Tuple[Optional[int], Optional[str]]:
    """(run linked, line kept in the text). A Run attribute links the entry
    to the run of that number recorded here only when the entry was written
    while that run was going (± RUN_MARGIN): an old ELOG's run 12 is not
    today's run 12. Otherwise the attribute stays a line of the text."""
    for key, value in attributes.items():
        if not RUN_KEY.match(key.strip()) or not str(value).strip():
            continue
        line = f'{key.strip()}: {str(value).strip()}'
        if not re.fullmatch(r'\s*\d{1,9}\s*', value or '') or when is None:
            return None, line
        run = RunMetadata.query.filter_by(run_number=int(value)).first()
        if run is None or run.start_time is None:
            return None, line
        start = logbook.local_to_utc(run.start_time)
        stop = logbook.local_to_utc(run.end_time) if run.end_time else start
        if start - RUN_MARGIN <= when <= stop + RUN_MARGIN:
            return int(value), None
        return None, line
    return None, None


def _display_name(stored: str) -> str:
    base = os.path.basename(stored.split('?')[0])
    return STAMP.sub('', base) or base


# ── The import ───────────────────────────────────────────────────────────────

def import_entries(entries: List[Dict[str, Any]], attachment: Callable[..., Optional[bytes]],
                   username: str, progress: Callable[[int, int], None] = lambda n, total: None,
                   source: str = 'folder:files', configured_server: str = '') -> Dict[str, Any]:
    """Write the entries (oldest number first, logbook by logbook). Answers
    counts and warnings.

    Each entry's 'source' names its logbook (server_source() or
    "folder:<name>"; `source` for entries without one). An entry of that
    logbook already here, by its number, is skipped, whatever its subject has
    become here. Entries posted from here to the configured server
    (`configured_server`) carry no source: they count as that server's, and
    for a folder import as the same entry when number and subject both match
    (the folder may be that server's)."""
    types = logbook_types.load_types()
    trackable = {t['value'] for t in types if t.get('trackable')}
    limit = logbook_types.max_attachment_bytes()
    warnings: List[str] = []
    # Problems and to-dos from before today are history, not open items: they
    # come in marked done, on their own date (doc/elog.md).
    today = logbook.local_to_utc(datetime.combine(datetime.now().date(), datetime.min.time()))

    def warn(text: str) -> None:
        if len(warnings) < MAX_WARNINGS:
            warnings.append(text)

    # (logbook, ELOG number) -> the entry here.
    known: Dict[Tuple[str, int], LogEntry] = {}
    posted: Dict[int, LogEntry] = {}
    for e in LogEntry.query.filter(LogEntry.elog_id.isnot(None)).all():
        if e.elog_source:
            known[(e.elog_source, e.elog_id)] = e
        else:
            # Posted from here: the configured server's.
            known.setdefault((configured_server, e.elog_id), e)
            posted[e.elog_id] = e
    # (logbook, ELOG number) -> the identifier of the first entry of its thread here.
    roots: Dict[Tuple[str, int], str] = {key: (e.reply_to or e.identifier) for key, e in known.items()}
    imported = skipped = attached = 0
    runs: List[Optional[int]] = []
    ordered = sorted((e for e in entries if isinstance(e.get('mid'), int)),
                     key=lambda e: (e.get('source') or source, e['mid']))
    seen = set()
    for n, item in enumerate(ordered, 1):
        progress(n, len(ordered))
        mid = item['mid']
        origin = item.get('source') or source
        key = (origin, mid)
        if key in seen:
            continue
        seen.add(key)
        if item.get('error'):
            warn(f"#{mid} not read: {item['error']}")
            continue
        attributes = item.get('attributes') or {}
        subject = ' '.join((attributes.get('Subject') or '').split())[:logbook.MAX_SUBJECT]
        if key in known:
            skipped += 1
            continue
        here = posted.get(mid) if origin != configured_server else None
        if here is not None and (here.subject or '') == subject:
            roots[key] = here.reply_to or here.identifier
            skipped += 1
            continue

        when = _when(attributes)
        text = entry_text(attributes, item.get('text') or '')
        type_name = attributes.get('Type') or attributes.get('Category') or ''
        run_number, run_line = _run(attributes, when)
        extra = []
        for k, v in attributes.items():
            name = k.strip().lower()
            if not str(v).strip():
                continue
            if name == 'category' and attributes.get('Type'):
                extra.append(f'{k}: {v}')          # the type is Type: Category stays a line
            elif name not in OWN and not RUN_KEY.match(k.strip()):
                extra.append(f'{k}: {v}')
        if run_line:
            extra.append(run_line)                 # a run not recorded here, or of another time
        if extra:
            text = '\n'.join(extra) + ('\n\n' + text if text else '')
        if not subject and not text:
            subject = f'ELOG #{mid}'
        if len(text) > logbook.MAX_TEXT:
            text = text[:logbook.MAX_TEXT - 40].rstrip() + '\n\n[Cut: longer than an entry may be.]'
            warn(f'#{mid}: text cut to {logbook.MAX_TEXT} characters')
        value, label = _type(type_name, types)
        reply_to = None
        parent = attributes.get('In reply to') or ''
        if parent.strip().isdigit():
            reply_to = roots.get((origin, int(parent)))
            if reply_to is None:
                warn(f'#{mid} answers #{parent.strip()}, which is not here: kept as an entry of its own')

        created = when or logbook.utcnow()
        entry = LogEntry(identifier=str(uuid.uuid4()), created_at=created,
                         author=(attributes.get('Author') or '').strip()[:64] or None,
                         entry_type=value, type_label=label,
                         subject=subject or None, text=text or None,
                         run_number=run_number, reply_to=reply_to, elog_id=mid,
                         elog_source=origin)
        if value in trackable and created < today:
            entry.resolved_at, entry.resolved_by = created, 'ELOG import'
        entry.set_tags(['elog'])
        db.session.add(entry)
        db.session.flush()
        roots[key] = reply_to or entry.identifier
        runs.append(run_number)

        records = []
        for stored in _attachment_names(attributes)[:logbook.MAX_ATTACHMENTS]:
            try:
                content = attachment(stored, origin)
            except Exception as e:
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
            # What is really in the logbook, for an import cut short.
            _set(saved=imported)
    db.session.commit()
    _set(saved=imported)
    logbook.sync_runs(runs)
    return {'imported': imported, 'skipped': skipped, 'attachments': attached, 'warnings': warnings}


# ── One import at a time, on a thread of its own ─────────────────────────────

_lock = threading.Lock()
_state: Dict[str, Any] = {'state': 'idle'}
# How far an import got, on disk: a server stopped mid-import (a restart, a
# crash) is then said ("interrupted at N of M") instead of a quiet "idle".
STATE_FILE = os.path.join('conf', 'elog_import_state.json')
_last_written = [0.0]


def _persist(force: bool = False) -> None:
    now = time.monotonic()
    if not force and now - _last_written[0] < 2.0:
        return
    _last_written[0] = now
    try:
        from ..utils.files import replace as replace_file
        os.makedirs(os.path.dirname(STATE_FILE) or '.', exist_ok=True)
        temp = f'{STATE_FILE}.{os.getpid()}.tmp'
        with open(temp, 'w', encoding='utf-8') as f:
            json.dump({k: v for k, v in _state.items() if k != 'warnings'}, f)
        replace_file(temp, STATE_FILE)
    except (OSError, TypeError, ValueError) as e:
        logger.debug(f'ELOG import state not written: {e}')


def status() -> Dict[str, Any]:
    with _lock:
        if _state.get('state') == 'idle':
            # A fresh server: what the last one was doing, if it was importing.
            try:
                with open(STATE_FILE, 'r', encoding='utf-8') as f:
                    last = json.load(f)
            except (OSError, ValueError):
                last = None
            if isinstance(last, dict) and last.get('state') == 'running':
                done, total = last.get('done') or 0, last.get('total') or 0
                saved = last.get('saved')
                # The entries really written (saved in hundreds), not how far
                # the reading had come.
                where = (f' with {saved} of {total} entries saved' if saved is not None and total
                         else f' at {done} of {total}' if total else '')
                _state.clear()
                _state.update({'state': 'failed', 'source': last.get('source'), 'done': done, 'total': total,
                               'message': f'The import was interrupted{where} by a server restart. '
                                          'Import again to finish: entries already here are skipped.'})
                _persist(force=True)
        return dict(_state)


def _set(**values) -> None:
    with _lock:
        _state.update(values)
        _persist(force=values.get('state') in ('done', 'failed'))


def start(app, source: str, username: str, files: Optional[List[Tuple[str, str]]] = None,
          client=None, logbook: str = '') -> Dict[str, Any]:
    """Begin an import; refused while one is going."""
    with _lock:
        if _state.get('state') == 'running':
            raise ImportError_('An import is already going.')
        _state.clear()
        _state.update({'state': 'running', 'source': source, 'done': 0, 'total': 0,
                       'started_by': username, 'message': 'Reading…'})
        _persist(force=True)

    def work():
        close = None
        try:
            with app.app_context():
                configured = server_source(getattr(client, 'url', '') or _configured_url())
                if source == 'server':
                    entries, fetch = from_server(client, lambda n, total: _set(done=n, total=total,
                                                                               message='Reading the ELOG…'))
                    for entry in entries:
                        entry['source'] = configured
                else:
                    entries, fetch, close = from_files(files or [], logbook)
                _set(done=0, total=len(entries), message='Writing entries…')
                result = import_entries(entries, fetch, username,
                                        lambda n, total: _set(done=n, total=total),
                                        configured_server=configured)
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
            if close is not None:
                close()
            for path, _ in files or []:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    threading.Thread(target=work, name='elog-import', daemon=True).start()
    return status()


def _configured_url() -> str:
    try:
        from .elog_client import get_elog_client
        return get_elog_client().url or ''
    except Exception:
        return ''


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
