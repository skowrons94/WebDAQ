"""
A table of runs for the logbook, in Markdown: one row per run, with what was
recorded about it.

    Run | Start | Duration | Type | Run name | <the experiment's parameters> | Charge (µC, mC or C) | <ROI counts>

The parameters are the experiment's own (Settings → Run parameters), with
their units, as each run recorded them. The ROI columns are the counts at the
end of each run, from its roi_history.csv. A column empty for every run is
left out, so a short table stays short. The text is plain Markdown: the
logbook draws it as a table, and it reads as one in an e-mail or an ELOG.
"""

import re
from typing import Any, Dict, List, Optional

from ..models.run_metadata import RunMetadata
from . import run_fields

MAX_RUNS = 200


class RunSummaryError(ValueError):
    pass


def parse_runs(text: str) -> List[int]:
    """'12, 15-18' → [12, 15, 16, 17, 18], in the order given, each once."""
    numbers: List[int] = []
    for part in re.split(r'[,\s]+', (text or '').strip()):
        if not part:
            continue
        m = re.fullmatch(r'(\d+)(?:-(\d+))?', part)
        if not m:
            raise RunSummaryError(f'"{part}" is not a run number or a range (12, 15-18).')
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        if hi < lo:
            lo, hi = hi, lo
        if hi > 2 ** 31 - 1:
            raise RunSummaryError(f'"{part[:20]}": a run number is at most {2 ** 31 - 1}.')
        if hi - lo + 1 + len(numbers) > MAX_RUNS:
            raise RunSummaryError(f'At most {MAX_RUNS} runs in one table.')
        for n in range(lo, hi + 1):
            if n not in numbers:
                numbers.append(n)
    return numbers


def _cell(value: Any) -> str:
    text = '' if value is None else str(value)
    return text.replace('|', '\\|').replace('\n', ' ').strip()


def _number(value: Optional[float]) -> str:
    if value is None:
        return ''
    a = abs(value)
    if a == 0:
        return '0'
    if a >= 1000:
        return f'{value:.0f}'
    if a >= 100:
        return f'{value:.1f}'
    if a >= 1:
        return f'{value:.2f}'
    return f'{value:.3g}'


def _charge_unit(charges: List[Optional[float]]):
    """One unit for a table's charge column, by its largest value, as the pages
    write a charge (lib/format-charge.ts): µC below 1000 µC, mC, then C."""
    top = max((abs(c) for c in charges if c is not None), default=0)
    if top >= 1e6:
        return 'C', 1e-6, 3
    if top >= 1e3:
        return 'mC', 1e-3, 3
    return 'µC', 1, 2


def _duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return 'running'
    s = int(round(seconds))
    h, m, s = s // 3600, (s % 3600) // 60, s % 60
    return f'{h} h {m:02d} min' if h else (f'{m} min {s:02d} s' if m else f'{s} s')


def _roi_counts(run_number: int) -> Dict[str, float]:
    """ROI label → its counts at the end of the run (the last value written)."""
    from . import roi_history
    try:
        series = roi_history.run_series(run_number)
    except Exception:
        series = None
    if not series:
        return {}
    counts: Dict[str, float] = {}
    for i, column in enumerate(series.get('columns') or []):
        for row in reversed(series.get('points') or []):
            if len(row) > i + 2 and row[i + 2] is not None:
                counts[column['label']] = row[i + 2]
                break
    return counts


def summary(numbers: List[int]) -> Dict[str, Any]:
    runs = {r.run_number: r for r in RunMetadata.query.filter(RunMetadata.run_number.in_(numbers)).all()}
    found = [runs[n] for n in numbers if n in runs]
    missing = [n for n in numbers if n not in runs]
    if not found:
        return {'markdown': '', 'runs': [], 'missing': missing}

    # Columns: fixed ones, the parameters (in the experiment's order, then any
    # a run recorded under a definition since removed), charge, ROIs.
    rows: List[Dict[str, str]] = []
    unit, scale, digits = _charge_unit([r.accumulated_charge for r in found])
    charge_col = f'Charge ({unit})'
    param_cols: List[tuple] = []          # (key, header)
    roi_cols: List[str] = []
    order = [f['key'] for f in run_fields.load()]
    for run in found:
        entries = run_fields.entries(run)
        for key in sorted(entries, key=lambda k: (order.index(k) if k in order else len(order), k)):
            e = entries[key]
            header = f"{e.get('label') or key}" + (f" ({e['unit']})" if e.get('unit') else '')
            if key not in [k for k, _ in param_cols]:
                param_cols.append((key, header))
        counts = _roi_counts(run.run_number)
        for label in counts:
            if label not in roi_cols:
                roi_cols.append(label)
        duration = (run.end_time - run.start_time).total_seconds() if run.end_time and run.start_time else None
        row = {
            'Run': str(run.run_number),
            'Start': run.start_time.strftime('%Y-%m-%d %H:%M') if run.start_time else '',
            'Duration': _duration(duration),
            'Type': run_fields.run_type_label(run.run_type) if run.run_type else '',
            'Run name': run.target_name or '',
            charge_col: ('' if run.accumulated_charge is None
                         else f'{run.accumulated_charge * scale:.{digits}f}'),
            'Flag': run.flag if run.flag in ('good', 'bad') else '',
        }
        for key, header in param_cols:
            e = entries.get(key)
            if e is not None:
                v = e.get('value')
                row[header] = _number(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else ('' if v is None else str(v))
        for label in roi_cols:
            if label in counts:
                row[f'{label} (counts)'] = f'{counts[label]:.0f}'
        rows.append(row)

    headers = ['Run', 'Start', 'Duration', 'Type', 'Run name'] + [h for _, h in param_cols] \
        + [charge_col] + [f'{label} (counts)' for label in roi_cols] + ['Flag']
    headers = [h for h in headers if h in ('Run', 'Start', 'Duration') or any(r.get(h) for r in rows)]
    numeric = {h for h in headers if h not in ('Start', 'Duration', 'Type', 'Run name', 'Flag')
               and all(re.fullmatch(r'-?[\d.]+(e[-+]?\d+)?', r.get(h, '') or '0') for r in rows)}
    lines = ['| ' + ' | '.join(_cell(h) for h in headers) + ' |',
             '|' + '|'.join('---:' if h in numeric else '---' for h in headers) + '|']
    for r in rows:
        lines.append('| ' + ' | '.join(_cell(r.get(h, '')) for h in headers) + ' |')
    return {'markdown': '\n'.join(lines), 'runs': [r.run_number for r in found], 'missing': missing}


def latest_run() -> Optional[int]:
    run = RunMetadata.query.order_by(RunMetadata.run_number.desc()).first()
    return run.run_number if run else None
