"""
The kinds of logbook entry an experiment tells apart.

A note, a shift summary, a problem, a hardware change: which kinds are worth
telling apart is the experiment's own choice, so the list is its own —
`conf/logbook.json` in the measurement directory, edited under Settings →
Logbook entries, and part of the experiment template (services/site.py) so a
laboratory sets it once.

    value      what an entry records; never changes once entries carry it
    label      what people call it (can be renamed: entries follow)
    color      one of COLORS, for the badge in the timeline
    trackable  entries of this type can be marked done, and the ones still
               open are listed at the top of the logbook (a problem, a to-do)

An entry stores the value and the label it was written under, so it still says
what it is after its type was renamed or removed. Removing a type never
touches the entries already written.

The same file holds the largest size of one attachment.
"""

import json
import logging
import os
import re
import tempfile
import threading
from typing import Any, Dict, List, Optional

from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
_FILE = os.path.join('conf', 'logbook.json')
_lock = threading.Lock()

# Names, not colour codes: the pages draw each in a way that reads in the
# light and the dark theme.
COLORS = ('slate', 'blue', 'teal', 'green', 'amber', 'orange', 'red', 'purple', 'pink')

DEFAULT_TYPES: List[Dict[str, Any]] = [
    {'value': 'note', 'label': 'Note', 'color': 'slate', 'trackable': False},
    {'value': 'shift_summary', 'label': 'Shift summary', 'color': 'blue', 'trackable': False},
    {'value': 'problem', 'label': 'Problem', 'color': 'red', 'trackable': True},
    {'value': 'hardware', 'label': 'Hardware change', 'color': 'orange', 'trackable': False},
    {'value': 'calibration', 'label': 'Calibration', 'color': 'green', 'trackable': False},
    {'value': 'beam_tuning', 'label': 'Beam tuning', 'color': 'purple', 'trackable': False},
    {'value': 'todo', 'label': 'To do', 'color': 'amber', 'trackable': True},
]
_VALUE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')
MAX_TYPES = 30

DEFAULT_MAX_ATTACHMENT_MB = 20
MAX_ATTACHMENT_MB_LIMIT = 500


class LogbookTypeError(ValueError):
    """A refusal with a message meant for the person at the screen."""


def value_from_label(label: str) -> str:
    """A usable value for a type that was only given a name."""
    value = re.sub(r'[^a-z0-9]+', '_', label.lower()).strip('_')[:32]
    return value if _VALUE.match(value) else ''


def clean_types(raw) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        raise LogbookTypeError('The entry types are a list.')
    if not raw:
        raise LogbookTypeError('A logbook needs at least one entry type.')
    if len(raw) > MAX_TYPES:
        raise LogbookTypeError(f'At most {MAX_TYPES} entry types.')
    types, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise LogbookTypeError('An entry type is an object with a value and a label.')
        label = item.get('label')
        if label is not None and not isinstance(label, str):
            raise LogbookTypeError('The label of an entry type is text.')
        label = ' '.join((label or '').split())
        if len(label) > 40:
            raise LogbookTypeError('The label of an entry type is at most 40 characters.')
        value = item.get('value')
        if value in (None, '') and label:
            value = value_from_label(label)
        if not isinstance(value, str) or not _VALUE.match(value):
            raise LogbookTypeError(f'{value!r} is not a usable entry type value: lower-case letters, '
                                   f'digits, dashes and underscores, at most 32 characters.')
        if value in seen:
            raise LogbookTypeError(f'Two entry types share the value "{value}".')
        seen.add(value)
        color = item.get('color', 'slate')
        if color not in COLORS:
            raise LogbookTypeError(f"The colour of {value} is one of: {', '.join(COLORS)}.")
        trackable = item.get('trackable', False)
        if not isinstance(trackable, bool):
            raise LogbookTypeError(f'"trackable" of {value} is true or false.')
        types.append({'value': value, 'label': label or value, 'color': color, 'trackable': trackable})
    return types


def clean_max_attachment_mb(raw) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw != raw \
            or not 1 <= raw <= MAX_ATTACHMENT_MB_LIMIT or int(raw) != raw:
        raise LogbookTypeError(f'The largest attachment is a whole number of megabytes, '
                               f'1 to {MAX_ATTACHMENT_MB_LIMIT}.')
    return int(raw)


def load() -> Dict[str, Any]:
    """This experiment's entry types and attachment limit; each falls back to its default on its own."""
    result = {'types': [dict(t) for t in DEFAULT_TYPES], 'max_attachment_mb': DEFAULT_MAX_ATTACHMENT_MB}
    try:
        # utf-8-sig: the file may have been edited by hand on Windows.
        with open(_FILE, 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
        if not isinstance(stored, dict):
            raise ValueError('not an object')
    except FileNotFoundError:
        return result
    except (OSError, ValueError) as e:
        logger.error(f'{_FILE} could not be used ({e}); using the default entry types')
        return result
    for key, clean in (('types', clean_types), ('max_attachment_mb', clean_max_attachment_mb)):
        if key not in stored:
            continue
        try:
            result[key] = clean(stored[key])
        except LogbookTypeError as e:
            logger.error(f'{_FILE}: {e} Using the default for {key}.')
    return result


def load_types() -> List[Dict[str, Any]]:
    return load()['types']


def find(value: Optional[str], types: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    for item in (load_types() if types is None else types):
        if item['value'] == value:
            return item
    return None


def max_attachment_bytes() -> int:
    return load()['max_attachment_mb'] * 1024 * 1024


def save(types=None, max_attachment_mb=None) -> Dict[str, Any]:
    """Replace the types, the attachment limit, or both; what is None stays."""
    with _lock:
        current = load()
        content = {'version': SCHEMA_VERSION,
                   'types': current['types'] if types is None else clean_types(types),
                   'max_attachment_mb': current['max_attachment_mb'] if max_attachment_mb is None
                   else clean_max_attachment_mb(max_attachment_mb)}
        directory = os.path.dirname(_FILE)
        os.makedirs(directory, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.logbook.', suffix='.tmp', dir=directory)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(content, f, indent=4, ensure_ascii=False)
                f.write('\n')
            from ..utils.board_files import _umask
            os.chmod(temp, 0o666 & ~_umask())
            replace_file(temp, _FILE)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
    return {'types': content['types'], 'max_attachment_mb': content['max_attachment_mb']}
