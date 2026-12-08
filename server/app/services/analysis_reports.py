"""
Saved analyses ("reports"): a result of the Analysis page kept in the
experiment, for anyone to open later, with its history.

A report has a name, a kind (yield, target scan, efficiency, calibration,
other), a note, and versions. A version is one finished run of a workflow,
frozen: the workflow, the runs and files it read (with their sizes and times),
the run records it used, and everything it computed (tables and plots). Saving
again, after re-running with more runs or a changed workflow, adds a version;
nothing is overwritten. A version is "out of date" when a file it read has
changed or gone since, or a run record it used (the charge) is different.

One JSON file per report, in analysis/reports/ of the experiment directory:
part of the experiment's backups and of what is handed on with it.
"""

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .analysis import AnalysisError
from ..utils.files import replace as replace_file

KINDS = ('yield', 'target_scan', 'efficiency', 'calibration', 'other')
MAX_REPORTS = 500
MAX_VERSIONS = 100
MAX_RESULT_BYTES = 8_000_000

_lock = threading.RLock()
_ID = re.compile(r'^[0-9a-f]{32}$')


def directory() -> Path:
    return Path('analysis') / 'reports'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ReportNotFound(AnalysisError):
    status = 404


def _path(ident: str) -> Path:
    if not isinstance(ident, str) or not _ID.match(ident):
        raise ReportNotFound('No such report.')
    return directory() / f'{ident}.json'


def _read(ident: str) -> Dict[str, Any]:
    path = _path(ident)
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ReportNotFound('No such report.') from None
    except (OSError, ValueError) as exc:
        raise AnalysisError(f'The report {ident} could not be read.') from exc


def _write(report: Dict[str, Any]) -> None:
    path = _path(report['id'])
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f'.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps(report, allow_nan=False, indent=1), encoding='utf-8')
        replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _clean_meta(body: Dict[str, Any], partial: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if 'name' in body or not partial:
        name = body.get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
            raise AnalysisError('Give the report a name (1–120 characters).')
        out['name'] = name.strip()
    if 'kind' in body or not partial:
        kind = body.get('kind') or 'other'
        if kind not in KINDS:
            raise AnalysisError(f"The kind is one of: {', '.join(KINDS)}.")
        out['kind'] = kind
    if 'note' in body or not partial:
        note = body.get('note') or ''
        if not isinstance(note, str) or len(note) > 5000:
            raise AnalysisError('The note is text of at most 5000 characters.')
        out['note'] = note.strip()
    return out


def _runs_of(result: Dict[str, Any]) -> List[int]:
    return sorted(int(r) for r in (result.get('provenance') or {}) if str(r).lstrip('-').isdigit())


def _version(result: Dict[str, Any], author: str, note: str, number: int) -> Dict[str, Any]:
    if not isinstance(result, dict) or 'workflow' not in result:
        raise AnalysisError('Only a finished analysis can be saved.')
    if not isinstance(note, str) or len(note) > 2000:
        raise AnalysisError('The note of a version is text of at most 2000 characters.')
    size = len(json.dumps(result, allow_nan=False))
    if size > MAX_RESULT_BYTES:
        raise AnalysisError(f'This result is {size / 1e6:.1f} MB; a report keeps at most '
                            f'{MAX_RESULT_BYTES / 1e6:.0f} MB. Use fewer runs or coarser bins.')
    return {'version': number, 'created_at': _now(), 'author': author, 'note': note.strip(),
            'runs': _runs_of(result), 'result': result}


def _summary(report: Dict[str, Any]) -> Dict[str, Any]:
    latest = report['versions'][-1]
    return {k: report[k] for k in ('id', 'name', 'kind', 'note', 'created_at', 'updated_at', 'author')} | {
        'versions': len(report['versions']), 'latest': latest['version'], 'runs': latest['runs'],
        'latest_author': latest['author'], 'latest_at': latest['created_at']}


def create(body: Dict[str, Any], result: Dict[str, Any], author: str) -> Dict[str, Any]:
    meta = _clean_meta(body)
    with _lock:
        directory().mkdir(parents=True, exist_ok=True)
        paths = list(directory().glob('*.json'))
        if len(paths) >= MAX_REPORTS:
            raise AnalysisError(f'This experiment already keeps {MAX_REPORTS} reports.')
        # The same result under the same name is a copy nobody wants: say where it is.
        stored = json.loads(json.dumps(result))
        for path in paths:
            try:
                other = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if other.get('name') == meta.get('name') and other.get('versions') \
                    and other['versions'][-1].get('result') == stored:
                error = AnalysisError(f"Same as the report “{other['name']}”, version {other['versions'][-1]['version']}.")
                error.status = 409
                raise error
        now = _now()
        report = {'id': uuid.uuid4().hex, **meta, 'created_at': now, 'updated_at': now, 'author': author,
                  'versions': [_version(result, author, body.get('version_note') or '', 1)]}
        _write(report)
    return report


def add_version(ident: str, result: Dict[str, Any], author: str, note: str = '') -> Dict[str, Any]:
    with _lock:
        report = _read(ident)
        if len(report['versions']) >= MAX_VERSIONS:
            raise AnalysisError(f'A report keeps at most {MAX_VERSIONS} versions. Start a new report.')
        latest = report['versions'][-1]
        # As stored: a round trip through JSON (tuples become lists).
        if latest['result'] == json.loads(json.dumps(result)):
            error = AnalysisError(f"Nothing changed since version {latest['version']}.")
            error.status = 409
            raise error
        report['versions'].append(_version(result, author, note, report['versions'][-1]['version'] + 1))
        report['updated_at'] = _now()
        _write(report)
    return report


def update(ident: str, body: Dict[str, Any]) -> Dict[str, Any]:
    meta = _clean_meta(body, partial=True)
    with _lock:
        report = _read(ident)
        report.update(meta)
        report['updated_at'] = _now()
        _write(report)
    return report


def delete(ident: str) -> None:
    with _lock:
        path = _path(ident)
        if not path.exists():
            raise ReportNotFound('No such report.')
        path.unlink()


def listing() -> List[Dict[str, Any]]:
    out = []
    for path in sorted(directory().glob('*.json')) if directory().is_dir() else []:
        try:
            out.append(_summary(json.loads(path.read_text(encoding='utf-8'))))
        except (OSError, ValueError, KeyError, IndexError):
            continue
    return sorted(out, key=lambda r: r['updated_at'], reverse=True)


def get(ident: str, version: Optional[int] = None) -> Dict[str, Any]:
    """The report with one version's result in full (the latest by default);
    the other versions listed without their results."""
    report = _read(ident)
    versions = report['versions']
    chosen = versions[-1] if version is None else next((v for v in versions if v['version'] == version), None)
    if chosen is None:
        raise ReportNotFound(f'This report has no version {version}.')
    return {**_summary(report),
            'history': [{k: v[k] for k in ('version', 'created_at', 'author', 'note', 'runs')} for v in versions],
            'version': {**chosen, 'out_of_date': out_of_date(chosen['result'])}}


def out_of_date(result: Dict[str, Any]) -> List[str]:
    """Why this result no longer matches the data: files changed or gone, run
    records changed. Empty when it still does."""
    from ..runs import files as run_files
    from ..models.run_metadata import RunMetadata
    reasons: List[str] = []
    for run, source in (result.get('provenance') or {}).items():
        try:
            folder = Path(run_files.run_dir(int(run)))
        except (TypeError, ValueError):
            continue
        for f in source.get('files') or []:
            path = folder / str(f.get('name'))
            try:
                stat = path.stat()
            except OSError:
                reasons.append(f'Run {run}: {f.get("name")} is gone.')
                continue
            if stat.st_size != f.get('bytes') or stat.st_mtime_ns != f.get('mtime_ns'):
                reasons.append(f'Run {run}: {f.get("name")} changed (converted again?).')
        used = (source.get('metadata') or {})
        record = RunMetadata.query.filter_by(run_number=int(run)).first()
        if record is None:
            reasons.append(f'Run {run}: no longer in the run list.')
        else:
            from . import run_fields
            if 'charge_uC' in used and _differs(used.get('charge_uC'), record.accumulated_charge):
                reasons.append(f'Run {run}: its charge changed.')
            if 'parameters' in used and used.get('parameters') != run_fields.values(record):
                reasons.append(f'Run {run}: its run parameters changed.')
    return reasons


def _differs(a, b) -> bool:
    if a is None or b is None:
        return a is not b
    try:
        return abs(float(a) - float(b)) > 1e-9 * max(1.0, abs(float(a)))
    except (TypeError, ValueError):
        return a != b
