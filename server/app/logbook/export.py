"""
The logbook taken out: as data (a JSON file and a zip with the attachments),
as plain text, and an entry copied to the group's external ELOG server.
"""

import json
import os
import shutil
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .. import db
from ..models.log_entry import LogEntry
from ..models.run_metadata import RunMetadata
from ..services import logbook_types
from .entries import (LogbookError, _entry_query, _lock, _run, _run_query, _site_name, attachment_dir,
                      get, iso_utc, safe_name, serialise, utcnow)

# ── Export ───────────────────────────────────────────────────────────────────

EXPORT_FORMAT = 'webdaq-logbook'
EXPORT_VERSION = 1


def export_data(since: Optional[datetime] = None, until: Optional[datetime] = None) -> Dict[str, Any]:
    """Everything in the range (or everything), oldest first, for a file."""
    from ..services import experiment_info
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
