"""
The metrics an experiment pins to the top of the Stats page.

The Stats page used to open with three cards for one accelerator's terminal
voltage, extraction voltage and column current. Which readings matter most is
the experiment's choice, so they are now picked from the metrics it already
monitors (the ``paths`` of ``conf/stats.json``, added on the Stats page):

    "pinned": [{"path": "accelerator.terminal_voltage", "decimals": 1}, ...]

A pin is only a reference. Its label and unit are the monitored metric's own
name and unit, so they are typed once and cannot disagree between the two
cards; ``decimals`` is how many digits after the point the big number shows
(null: chosen from the size of the value).

A new experiment pins nothing. One that was set up before this list existed
keeps the three cards it was used to, but only if it monitors those metrics —
see ``seed``. The list is part of ``conf/stats.json``, so the experiment
template carries it to new experiments like the rest of the monitoring set-up.
"""

from typing import Any, Dict, List, Optional

# What the Stats page showed before the choice was the experiment's.
LEGACY_PINNED = (
    'accelerator.terminal_voltage',
    'accelerator.extraction_voltage',
    'accelerator.upcharge_current',
)

# A row of cards above the others, not a second page.
MAX_PINNED = 12
MAX_DECIMALS = 9


class PinnedMetricError(ValueError):
    """A refusal with a message meant for the person at the screen."""


def _monitored(paths: Any) -> Dict[str, Dict[str, Any]]:
    """path -> its entry, for the monitored metrics that are usable."""
    found: Dict[str, Dict[str, Any]] = {}
    for entry in paths if isinstance(paths, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get('path'), str):
            found.setdefault(entry['path'], entry)
    return found


def _decimals(value: Any, where: str) -> Optional[int]:
    if value is None or value == '':
        return None
    # True is an int in Python; nobody means "one decimal" by it.
    if isinstance(value, bool) or not isinstance(value, int):
        raise PinnedMetricError(
            f'The decimals of {where} are a whole number from 0 to {MAX_DECIMALS}, or left empty.')
    if not 0 <= value <= MAX_DECIMALS:
        raise PinnedMetricError(
            f'The decimals of {where} are from 0 to {MAX_DECIMALS}.')
    return value


def clean(raw: Any, paths: Any) -> List[Dict[str, Any]]:
    """What may be stored, from what a page sent; raises PinnedMetricError.

    An item is a metric path, or {"path", "decimals"}. Every path has to be a
    monitored one: that is where its name and unit come from, and what makes
    the server read it.
    """
    if not isinstance(raw, list):
        raise PinnedMetricError('The pinned metrics are a list.')
    if len(raw) > MAX_PINNED:
        raise PinnedMetricError(f'At most {MAX_PINNED} metrics can be pinned.')
    monitored = _monitored(paths)
    cleaned: List[Dict[str, Any]] = []
    seen = set()
    for item in raw:
        if isinstance(item, str):
            item = {'path': item}
        if not isinstance(item, dict) or not isinstance(item.get('path'), str):
            raise PinnedMetricError('A pinned metric is given by its path.')
        path = item['path'].strip()
        if path not in monitored:
            raise PinnedMetricError(
                f'{path or "(empty)"} is not among the monitored metrics: add it on the Stats page first.')
        if path in seen:
            raise PinnedMetricError(f'{path} is pinned twice.')
        seen.add(path)
        cleaned.append({'path': path, 'decimals': _decimals(item.get('decimals'), path)})
    return cleaned


def tolerant(stored: Any, paths: Any) -> List[Dict[str, Any]]:
    """The stored list as far as it can be used.

    Reading is forgiving where saving is strict: a file edited by hand, or a
    pin whose metric was since removed, drops that pin rather than the page.
    """
    monitored = _monitored(paths)
    kept: List[Dict[str, Any]] = []
    seen = set()
    for item in stored if isinstance(stored, list) else []:
        if isinstance(item, str):
            item = {'path': item}
        if not isinstance(item, dict):
            continue
        path = item.get('path')
        if not isinstance(path, str) or path not in monitored or path in seen:
            continue
        try:
            decimals = _decimals(item.get('decimals'), path)
        except PinnedMetricError:
            decimals = None
        seen.add(path)
        kept.append({'path': path, 'decimals': decimals})
    return kept[:MAX_PINNED]


def seed(paths: Any) -> List[Dict[str, Any]]:
    """The pins of an experiment whose settings predate the list.

    Only what it already monitors: an experiment that never looked at these
    metrics must not grow three empty cards named after somebody's accelerator.
    """
    monitored = _monitored(paths)
    return [{'path': path, 'decimals': None} for path in LEGACY_PINNED if path in monitored]


def resolve(stored: Any, paths: Any) -> List[Dict[str, Any]]:
    """The cards to draw: each pin with the name and unit of its metric."""
    monitored = _monitored(paths)
    cards = []
    for pin in tolerant(stored, paths):
        entry = monitored[pin['path']]
        cards.append({
            'path': pin['path'],
            'label': str(entry.get('alias') or pin['path']),
            'unit': str(entry.get('unit') or ''),
            'decimals': pin['decimals'],
            # A metric that is switched off is not read; the card says so
            # instead of showing an old value.
            'enabled': bool(entry.get('enabled', True)),
        })
    return cards
