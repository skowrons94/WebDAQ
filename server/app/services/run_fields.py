"""
The parameters an experiment records with each run.

What a run needs written next to it depends on the experiment: a terminal and a
probe voltage at an accelerator, a source position or a gas pressure somewhere
else. So the list is the experiment's own — `conf/run_fields.json` in the
measurement directory — and is edited from the page (Settings → Run
parameters). The run name and the run type are not in it: every run has those.

Each parameter is defined, not just named:

    key          what programs call it; never changes once runs carry it
    label        what people call it
    type         number | text | choice
    unit         for a number (kV, mbar, mm …)
    choices      for a choice
    description  what exactly is meant
    term         a URI from a vocabulary, where there is one
    carry_over   offered again, with the last value, for the next run

A value is stored with the definition it was entered under — its label, unit,
description and term — in the run record and in the run directory's
metadata.json. A run therefore still says what its numbers are after the
experiment's list has changed, been renamed or dropped a parameter, and a copy
of the run directory alone is enough to read them (FAIR: the data carry their
own description). Changing the list never rewrites runs already taken.

The same file holds the experiment's **run types** — the kinds of run it
tells apart (a long run, a scan, a background, a calibration; or whatever the
experiment distinguishes). Each has a value, which is what a run records, a
label, and whether the beam is on target in such a run, which the logbook
entry of a run states.

`terminal_voltage` and `probe_voltage` are the two parameters every run had
before the list existed, when the program served one accelerator. An
experiment from that time keeps them as its list (ensure_file decides this
once, when the server first finds an experiment without a list, and writes it
down); a new experiment starts with no parameters and chooses its own, in the
setup guide or under Settings. Where an experiment does record them, their
values are also kept in the two database columns of that name, which runs
from before the list have instead of a recorded definition.
"""

import json
import logging
import math
import os
import re
import tempfile
import threading
from typing import Any, Dict, List, Optional
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
_FILE = os.path.join('conf', 'run_fields.json')
_lock = threading.Lock()

TYPES = ('number', 'text', 'choice')
_KEY = re.compile(r'^[a-z][a-z0-9_]{0,39}$')
MAX_FIELDS = 40
MAX_CHOICES = 50

# Names a parameter cannot take: they are what a run record already has.
RESERVED_KEYS = frozenset({
    'id', 'run_number', 'start_time', 'end_time', 'notes', 'accumulated_charge', 'target_name',
    'run_type', 'flag', 'user_id', 'username', 'board_info', 'software_versions', 'sync_mode',
    'parameters', 'duration', 'has_data', 'run_name', 'name', 'type',
})

# Kept in a database column of the same name as well (see the module comment).
LEGACY_COLUMNS = ('terminal_voltage', 'probe_voltage')

# What every run recorded before the list existed: the list of an experiment
# from that time, and the definition its runs' two columns are read under.
LEGACY_FIELDS: List[Dict[str, Any]] = [
    {'key': 'terminal_voltage', 'label': 'Terminal voltage', 'type': 'number', 'unit': 'kV',
     'description': 'Accelerator terminal voltage during the run', 'carry_over': True},
    {'key': 'probe_voltage', 'label': 'Probe voltage', 'type': 'number', 'unit': 'kV',
     'description': 'Ion source probe (extraction) voltage during the run', 'carry_over': True},
]

# A new experiment: nothing but what every run has, until it says otherwise.
DEFAULT_FIELDS: List[Dict[str, Any]] = []


DEFAULT_RUN_TYPES: List[Dict[str, Any]] = [
    {'value': 'longrun', 'label': 'Long run', 'beam': True},
    {'value': 'scan', 'label': 'Scan', 'beam': True},
    {'value': 'background', 'label': 'Background', 'beam': False},
    {'value': 'calibration', 'label': 'Calibration', 'beam': True},
]
_TYPE_VALUE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')
MAX_RUN_TYPES = 30


class RunFieldError(ValueError):
    """A refusal with a message meant for the person at the screen."""


# ── The experiment's list ────────────────────────────────────────────────────

def _text(value, limit, what) -> str:
    if value is None:
        return ''
    if not isinstance(value, str):
        raise RunFieldError(f'{what} is text.')
    value = value.strip()
    if len(value) > limit:
        raise RunFieldError(f'{what} is at most {limit} characters.')
    return value


def _flag(value, what) -> bool:
    """true or false, and nothing that only looks like one ("false" is a non-empty text)."""
    if not isinstance(value, bool):
        raise RunFieldError(f'{what} is true or false.')
    return value


def clean_field(raw) -> Dict[str, Any]:
    """One definition, checked and reduced to what is kept."""
    if not isinstance(raw, dict):
        raise RunFieldError('A parameter is an object with a key, a label and a type.')
    key = raw.get('key')
    if not isinstance(key, str) or not _KEY.match(key):
        raise RunFieldError(f'{key!r} is not a usable key: lower-case letters, digits and '
                            f'underscores, starting with a letter, at most 40 characters.')
    if key in RESERVED_KEYS:
        raise RunFieldError(f'"{key}" is already something every run records; use another key.')
    label = _text(raw.get('label'), 60, f'The label of {key}') or key
    kind = raw.get('type') or 'number'
    if kind not in TYPES:
        raise RunFieldError(f"The type of {key} is one of: {', '.join(TYPES)}.")
    if key in LEGACY_COLUMNS and kind != 'number':
        raise RunFieldError(f'{key} is also a number column of every run record: it stays a '
                            f'number. Use another key for a {kind} parameter.')

    field: Dict[str, Any] = {'key': key, 'label': label, 'type': kind}
    unit = _text(raw.get('unit'), 20, f'The unit of {key}')
    if unit and kind == 'number':
        field['unit'] = unit
    if kind == 'choice':
        choices = raw.get('choices')
        if not isinstance(choices, list):
            raise RunFieldError(f'{label} is a choice: give the values it can take.')
        if len(choices) > MAX_CHOICES:
            raise RunFieldError(f'{label}: at most {MAX_CHOICES} choices.')
        cleaned = []
        for choice in choices:
            choice = _text(choice, 60, f'A choice of {key}')
            if choice and choice not in cleaned:
                cleaned.append(choice)
        if not cleaned:
            raise RunFieldError(f'{label} is a choice: give the values it can take.')
        field['choices'] = cleaned
    description = _text(raw.get('description'), 300, f'The description of {key}')
    if description:
        field['description'] = description
    term = _text(raw.get('term'), 300, f'The vocabulary term of {key}')
    if term:
        if not re.match(r'^https?://\S+$', term):
            raise RunFieldError(f'The vocabulary term of {key} is a web address (https://…).')
        field['term'] = term
    field['carry_over'] = _flag(raw.get('carry_over', True), f'"carry_over" of {key}')
    return field


def clean_fields(raw) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        raise RunFieldError('The run parameters are a list.')
    if len(raw) > MAX_FIELDS:
        raise RunFieldError(f'At most {MAX_FIELDS} run parameters.')
    fields, seen = [], set()
    for item in raw:
        field = clean_field(item)
        if field['key'] in seen:
            raise RunFieldError(f'Two parameters share the key "{field["key"]}".')
        seen.add(field['key'])
        fields.append(field)
    return fields


def clean_run_types(raw) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        raise RunFieldError('The run types are a list.')
    if not raw:
        raise RunFieldError('An experiment needs at least one run type.')
    if len(raw) > MAX_RUN_TYPES:
        raise RunFieldError(f'At most {MAX_RUN_TYPES} run types.')
    types, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise RunFieldError('A run type is an object with a value and a label.')
        value = item.get('value')
        if not isinstance(value, str) or not _TYPE_VALUE.match(value):
            raise RunFieldError(f'{value!r} is not a usable run type value: lower-case letters, '
                                f'digits, dashes and underscores, at most 32 characters.')
        if value in seen:
            raise RunFieldError(f'Two run types share the value "{value}".')
        seen.add(value)
        types.append({'value': value,
                      'label': _text(item.get('label'), 40, f'The label of {value}') or value,
                      'beam': _flag(item.get('beam', True), f'"beam" of {value}')})
    return types


def load_all() -> Dict[str, List[Dict[str, Any]]]:
    """
    This experiment's run parameters and run types.

    Each falls back to its default on its own: no parameters, and the four
    run types every experiment had before they could be chosen.
    """
    result = {'fields': [dict(f) for f in DEFAULT_FIELDS],
              'run_types': [dict(t) for t in DEFAULT_RUN_TYPES]}
    # Cut short or damaged: set aside (kept, reported) and the last good copy
    # restored, else the defaults (utils/conf_files.py).
    from ..utils import conf_files
    stored = conf_files.load_json(_FILE, None, validate=lambda d: None if isinstance(d, dict) else 'not an object',
                                  what='the run parameters and types')
    if stored is None:
        return result
    for key, clean in (('fields', clean_fields), ('run_types', clean_run_types)):
        if key not in stored:
            continue
        try:
            result[key] = clean(stored[key])
        except RunFieldError as e:
            logger.error(f'{_FILE}: {e} Using the default for {key}.')
    return result


def load() -> List[Dict[str, Any]]:
    """This experiment's parameters; none where none were chosen."""
    return load_all()['fields']


def ensure_file(has_runs) -> Optional[str]:
    """
    Decide, once, what an experiment without a list records with its runs.

    Called when the server opens the experiment. One that already has runs was
    set up when every run had the two voltages: it keeps them. One without
    runs is new and starts with none. Either way the answer is written to
    conf/run_fields.json, so that it is not asked again once a new experiment
    has taken its first run. `has_runs` is None when the database could not
    be asked: nothing is decided then.

    Returns 'legacy' or 'new' when the file was written, None otherwise.
    """
    if has_runs is None or os.path.exists(_FILE):
        return None
    kind = 'legacy' if has_runs else 'new'
    try:
        save(fields=[dict(f) for f in (LEGACY_FIELDS if has_runs else DEFAULT_FIELDS)])
    except (OSError, RunFieldError) as e:
        logger.error(f'{_FILE} could not be written ({e})')
        return None
    return kind


def load_run_types() -> List[Dict[str, Any]]:
    return load_all()['run_types']


def beam_is_on(run_type: Optional[str]) -> bool:
    """Whether a run of this type is taken with beam on target (unknown types: yes)."""
    for item in load_run_types():
        if item['value'] == run_type:
            return item['beam']
    return True


def run_type_label(run_type: Optional[str]) -> str:
    for item in load_run_types():
        if item['value'] == run_type:
            return item['label']
    return run_type or ''


def save(fields=None, run_types=None) -> Dict[str, List[Dict[str, Any]]]:
    """
    Replace the parameters, the run types, or both; what is None stays.
    Runs already taken keep what they recorded.
    """
    with _lock:
        current = load_all()
        content = {'version': SCHEMA_VERSION,
                   'fields': current['fields'] if fields is None else clean_fields(fields),
                   'run_types': current['run_types'] if run_types is None else clean_run_types(run_types)}
        # Whole or not at all, and kept as the last good copy (.bak).
        from ..utils import conf_files
        conf_files.save_json(_FILE, content, indent=4)
    return {'fields': content['fields'], 'run_types': content['run_types']}


# ── Values ───────────────────────────────────────────────────────────────────

# A number as the page reads it (lib/run-parameters.ts): digits with a decimal
# point or comma and an exponent. Python's float() would also take "1_000".
NUMBER_TEXT = re.compile(r'^[-+]?(\d+([.,]\d*)?|[.,]\d+)([eE][-+]?\d+)?$')


def clean_value(field: Dict[str, Any], value):
    """A value as this parameter keeps it; None for "not given"."""
    label = field['label']
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if field['type'] == 'number':
        if isinstance(value, bool):
            raise RunFieldError(f'{label} is a number.')
        # A decimal comma is a decimal point ("10,2" is 10.2), as the page reads it.
        if isinstance(value, str):
            if not NUMBER_TEXT.match(value.strip()):
                raise RunFieldError(f'{label} is a number.')
            value = value.strip().replace(',', '.')
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            raise RunFieldError(f'{label} is a number.')
        if not math.isfinite(number):
            raise RunFieldError(f'{label} is a number.')
        return number
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = f'{value:g}' if isinstance(value, float) else str(value)
    if not isinstance(value, str):
        raise RunFieldError(f'{label} is text.')
    value = value.strip()
    if len(value) > 500:
        raise RunFieldError(f'{label} is at most 500 characters.')
    if field['type'] == 'choice' and value not in field['choices']:
        raise RunFieldError(f"{label} is one of: {', '.join(field['choices'])}.")
    return value


def _entry(field: Dict[str, Any], value) -> Dict[str, Any]:
    """A value together with the definition it was entered under."""
    entry = {'value': value, 'label': field['label'], 'type': field['type']}
    for extra in ('unit', 'description', 'term'):
        if field.get(extra):
            entry[extra] = field[extra]
    return entry


def _stored(run) -> Dict[str, Dict[str, Any]]:
    raw = getattr(run, 'parameters', None)
    if not raw:
        return {}
    try:
        stored = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return {k: v for k, v in stored.items() if isinstance(v, dict) and 'value' in v} \
        if isinstance(stored, dict) else {}


def entries(run) -> Dict[str, Dict[str, Any]]:
    """
    Everything this run recorded: {key: {value, label, type, unit?, …}}.

    As recorded, not as the experiment's list reads today. A run from before
    the list existed has only its two voltage columns; they are reported under
    the definition those columns always had.
    """
    result = _stored(run)
    defaults = {f['key']: f for f in LEGACY_FIELDS}
    for key in LEGACY_COLUMNS:
        value = getattr(run, key, None)
        if key not in result and value is not None:
            result[key] = _entry(defaults[key], value)
    return result


def values(run) -> Dict[str, Any]:
    return {key: entry['value'] for key, entry in entries(run).items()}


def apply(run, given: Dict[str, Any], fields: Optional[List[Dict[str, Any]]] = None) -> None:
    """
    Set the parameters named in `given` on a run (not committed).

    Only parameters of the experiment's list can be set; one this run recorded
    under an earlier list stays as it is. A value of None, or '', clears it.
    """
    if not isinstance(given, dict):
        raise RunFieldError('The run parameters are an object of key and value.')
    fields = load() if fields is None else fields
    by_key = {f['key']: f for f in fields}
    unknown = sorted(set(given) - set(by_key))
    if unknown:
        raise RunFieldError(f"Not a run parameter of this experiment: {', '.join(unknown)}. "
                            f"Add it under Settings → Run parameters first.")
    # Checked as a whole before anything is changed: a refused value must not
    # leave the run with half of the request, or its columns ahead of its JSON.
    cleaned = {key: clean_value(by_key[key], raw) for key, raw in given.items()}
    stored = _stored(run)
    for key, value in cleaned.items():
        if value is None:
            stored.pop(key, None)
        else:
            stored[key] = _entry(by_key[key], value)
        if key in LEGACY_COLUMNS:
            setattr(run, key, value)
    run.parameters = json.dumps(stored, ensure_ascii=False) if stored else None


def apply_valid(run, given: Dict[str, Any], fields: Optional[List[Dict[str, Any]]] = None) -> Dict[str, str]:
    """Like apply, but a refused value does not take the others with it: the
    valid ones are set, and the refused ones are answered as {key: why}."""
    if not isinstance(given, dict):
        raise RunFieldError('The run parameters are an object of key and value.')
    fields = load() if fields is None else fields
    by_key = {f['key']: f for f in fields}
    unknown = sorted(set(given) - set(by_key))
    if unknown:
        # A key the experiment does not have is a script's mistake, not a typo.
        raise RunFieldError(f"Not a run parameter of this experiment: {', '.join(unknown)}. "
                            f"Add it under Settings → Run parameters first.")
    refused: Dict[str, str] = {}
    good: Dict[str, Any] = {}
    for key, raw in given.items():
        try:
            clean_value(by_key[key], raw)
            good[key] = raw
        except RunFieldError as e:
            refused[key] = str(e)
    if good:
        apply(run, good, fields)
    return refused


def clear(run) -> None:
    """Forget every parameter of a run (its number is being reused)."""
    run.parameters = None
    for key in LEGACY_COLUMNS:
        setattr(run, key, None)


def carried_over(run, fields: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """What the run continuing this one starts with: the carry-over parameters."""
    fields = load() if fields is None else fields
    recorded = entries(run)
    carried = {}
    for field in fields:
        entry = recorded.get(field['key'])
        if not field.get('carry_over') or entry is None:
            continue
        # Only a value that still means the same: one recorded as 350 kV must
        # not go on as 350 of whatever the unit has been changed to since.
        if entry.get('type') != field['type'] or (entry.get('unit') or '') != (field.get('unit') or ''):
            continue
        try:
            carried[field['key']] = clean_value(field, entry['value'])
        except RunFieldError:
            continue                 # no longer one of the choices, for instance
    return carried


def describe(entry: Dict[str, Any]) -> str:
    """A value as a person reads it: with its unit."""
    value = entry.get('value')
    if isinstance(value, float):
        value = f'{value:g}'
    return f"{value} {entry['unit']}" if entry.get('unit') else str(value)


def short_reason(label: str, why: str) -> str:
    """A refusal said after its field's name: "Beam energy is a number." ->
    "must be a number" (no repeated name, no doubled full stop)."""
    text = str(why or '').strip().rstrip('.')
    if label and text.startswith(label + ' '):
        text = text[len(label) + 1:]
    if text.startswith('is '):
        text = 'must be ' + text[3:]
    return text
