"""
A rule on anything measurable, and the arithmetic of when it fires.

The first alert rules each knew one thing: a board's FAIL flag, a board that
stopped reading, the beam current, one Graphite value. A laboratory installing
WebDAQ has its own list — a pressure, a temperature, the disk of the
acquisition computer, the rate of one detector — and should not need a new
rule type for each. So the general rule (type ``measurement`` in
conf/alerts.json) is three choices made in the interface:

    what is watched     a source (SOURCES): a monitored value, a rate, the
                        beam current, the run, the disk, a board link, …
    when it is wrong    a condition (CONDITIONS): above, below, outside a
                        band, no data for a while, changed by more than X %
                        within a time, equal to a value
    when it counts      for how long it has to hold, how it clears (a margin
                        and a time, so that a value sitting on its limit is
                        one alarm and not fifty), and whether it applies
                        always, only during a run, only outside one, or only
                        in runs of some types

This file holds no clock, no hardware and no network: ``evaluate`` is given a
reading and the time and moves the rule's small state forward. The watcher
(alerting.py) calls it with what it measured; ``preview`` calls it with the
last day of a stored series, which is how the rule builder can say "this rule
would have fired 3 times" before anyone saves it. One function for both, so
the preview cannot disagree with the watcher.
"""

import math
import re
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

SEVERITIES = ('info', 'warning', 'critical')
CONDITIONS = ('above', 'below', 'outside', 'no_data', 'changed', 'equals')
APPLIES = ('always', 'run', 'no_run', 'run_types')

# What evaluate() answers.
FIRE = 'fire'
CLEAR = 'clear'
# The rule stopped applying while it was alarming (the run ended under a rule
# that only watches runs): the alarm ends, but nothing "came back in range".
RETIRE = 'retire'

RATE_KINDS = ('event_rate', 'pileup_rate', 'lost_rate', 'satu_rate')
DISK_MEASURES = ('percent', 'gigabytes')

# A stored point older than this is not the value any more (the same five
# minutes the monitored-value rule has always looked back).
STALE_AFTER_S = 300.0

MAX_SECONDS = 7 * 24 * 3600
MAX_MESSAGE = 500
MAX_NAME = 80


class RuleError(ValueError):
    """A rule the person has to fix. The message is shown as it is."""


class Reading(NamedTuple):
    """What a source said. ``value`` None with a Reading means "asked, and
    there is nothing there"; no Reading at all (None) means "could not ask",
    which no rule may read as good or bad news."""
    value: Optional[float]
    at: Optional[float]


# ── What can be watched ──────────────────────────────────────────────────────
# `needs`: the settings a source takes. `history`: whether its past can be
# read, so that a rule on it can be tried on the last day. `values`: for a
# source that is a state, what its numbers mean.
_VALUE_CONDITIONS = ('above', 'below', 'outside', 'changed', 'equals')

SOURCES: Dict[str, Dict[str, Any]] = {
    'metric': {
        'label': 'A monitored value',
        'description': 'Any value kept with the rates and trends: a pressure, a temperature, '
                       'a voltage, a rate.',
        'needs': ['metric'], 'unit': '', 'history': True, 'conditions': list(CONDITIONS),
    },
    'slow_control': {
        'label': 'A slow-control reading',
        'description': 'A pressure, speed or temperature read from a gauge or pump '
                       '(Slow control page). Nothing is known while the device does not answer.',
        'needs': ['metric'], 'unit': '', 'history': True, 'conditions': list(CONDITIONS),
    },
    'current_monitor': {
        'label': 'Another current monitor',
        'description': 'A labelled current monitor besides the one used for the charge '
                       '(Settings, Current monitors). Nothing is known while it does not answer.',
        'needs': ['monitor'], 'unit': 'µA', 'history': False,
        'conditions': list(_VALUE_CONDITIONS),
    },
    'board_rate': {
        'label': 'Counting rate of a board',
        'description': 'The sum over the channels of one board, or of every board.',
        'needs': ['board', 'rate'], 'unit': 'counts/s', 'history': False,
        'conditions': list(_VALUE_CONDITIONS),
    },
    'channel_rate': {
        'label': 'Counting rate of a channel',
        'description': 'One channel of one board.',
        'needs': ['board', 'channel', 'rate'], 'unit': 'counts/s', 'history': False,
        'conditions': list(_VALUE_CONDITIONS),
    },
    'beam_current': {
        'label': 'Beam current',
        'description': 'What the current monitor reads.',
        'needs': [], 'unit': 'µA', 'history': True, 'conditions': list(CONDITIONS),
    },
    'run_state': {
        'label': 'Run state',
        'description': 'Whether a run is going.',
        'needs': [], 'unit': '', 'history': True, 'conditions': ['equals'],
        'values': [{'value': 1, 'label': 'a run is going'}, {'value': 0, 'label': 'no run is going'}],
    },
    'run_duration': {
        'label': 'Length of the current run',
        'description': 'How long the run has been going, in minutes.',
        'needs': [], 'unit': 'min', 'history': True, 'conditions': ['above'],
    },
    'disk_free': {
        'label': 'Free disk space',
        'description': 'Where the data are written, or another folder.',
        'needs': ['measure', 'path'], 'unit': '%', 'history': False,
        'conditions': ['below', 'above', 'changed'],
    },
    'since_last_event': {
        'label': 'Time since the last event',
        'description': 'Seconds since any board last read data, during a run.',
        'needs': [], 'unit': 's', 'history': False, 'conditions': ['above'],
    },
    'since_last_backup': {
        'label': 'Time since the last backup',
        'description': 'Hours since the newest backup of this experiment was made.',
        'needs': [], 'unit': 'h', 'history': False, 'conditions': ['above'],
    },
    'board_link': {
        'label': 'Boards not connected',
        'description': 'How many boards are not connected: one board, or all of them.',
        'needs': ['board'], 'unit': 'board(s)', 'history': False, 'conditions': ['above', 'equals'],
    },
}

DEFAULT_PARAMS: Dict[str, Any] = {
    'source': 'metric',
    'metric': '', 'monitor': '', 'board': '', 'channel': None, 'rate': 'event_rate',
    # A slow-control reading by its device and reading ids (kept through renames).
    'device': '', 'reading': '',
    'measure': 'percent', 'path': '',
    'condition': 'above',
    'threshold': 0.0, 'low': 0.0, 'high': 0.0,
    'no_data_seconds': 300, 'percent': 20.0, 'within_seconds': 60, 'equals': 0.0,
    'seconds': 60,
    'hysteresis': 0.0, 'clear_seconds': 0,
    'applies': 'always', 'run_types': [],
    'message': '', 'unit': '',
    'poll_seconds': 10,
}


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool):
        raise RuleError(f'{what} has to be a number.')
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise RuleError(f'{what} has to be a number.')
    if math.isnan(number) or math.isinf(number):
        raise RuleError(f'{what} has to be a number.')
    return number


def _seconds(value: Any, what: str, minimum: int = 0) -> int:
    number = _number(value, what)
    if number < minimum or number > MAX_SECONDS:
        raise RuleError(f'{what} is between {minimum} seconds and a week.')
    return int(number)


def clean_params(given: Any) -> Dict[str, Any]:
    """The settings of a measurement rule, complete and checked."""
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise RuleError("The rule's settings are an object.")
    unknown = [k for k in given if k not in DEFAULT_PARAMS]
    if unknown:
        raise RuleError(f"A rule has no setting called '{unknown[0]}'.")
    p = dict(DEFAULT_PARAMS)
    p.update(given)

    source = p['source']
    if source not in SOURCES:
        raise RuleError(f"Choose what to watch: {', '.join(SOURCES)}.")
    spec = SOURCES[source]
    if p['condition'] not in CONDITIONS:
        raise RuleError(f"The condition is one of: {', '.join(CONDITIONS)}.")
    if p['condition'] not in spec['conditions']:
        raise RuleError(f"{spec['label']} cannot be watched with the condition "
                        f"'{p['condition']}'. It takes: {', '.join(spec['conditions'])}.")

    p['metric'] = str(p.get('metric') or '').strip()
    if source == 'slow_control':
        p['device'] = str(p.get('device') or '').strip()[:16]
        p['reading'] = str(p.get('reading') or '').strip()[:32]
        # Kept by its ids: renaming the device or the reading changes the
        # stored name, not what the rule watches. A rule written before
        # (by name only) takes the ids of the reading that has that name.
        found = _slow_control_found(p)
        if found:
            p['device'], p['reading'], p['metric'] = found['device'], found['reading'], found['metric']
        elif p['device'] and p['reading'] and not p['metric']:
            p['metric'] = f"slowcontrol.{p['device']}.{p['reading']}"
    else:
        p['device'] = p['reading'] = ''
    if source in ('metric', 'slow_control'):
        if not p['metric']:
            raise RuleError('Choose the value to watch.')
        if len(p['metric']) > 300 or any(c.isspace() for c in p['metric']):
            raise RuleError('The name of the value cannot contain spaces.')
    else:
        p['metric'] = ''
    p['board'] = str(p.get('board') if p.get('board') is not None else '').strip()[:32] \
        if 'board' in spec['needs'] else ''
    if source == 'channel_rate':
        if not p['board']:
            raise RuleError('Choose the board of the channel.')
        channel = p.get('channel')
        if isinstance(channel, bool) or not isinstance(channel, (int, float)) or int(channel) != channel \
                or not 0 <= channel < 1024:
            raise RuleError('Choose the channel (a whole number, from 0).')
        p['channel'] = int(channel)
    elif source == 'current_monitor' and p.get('channel') is not None:
        # One channel of a monitor that has several; none means their sum.
        channel = p.get('channel')
        if isinstance(channel, bool) or not isinstance(channel, (int, float)) or int(channel) != channel \
                or not 0 <= channel < 16:
            raise RuleError('The channel is a whole number from 0, or none for the sum.')
        p['channel'] = int(channel)
    else:
        p['channel'] = None
    p['monitor'] = str(p.get('monitor') or '').strip()[:32] if source == 'current_monitor' else ''
    if source == 'current_monitor' and not p['monitor']:
        raise RuleError('Choose the current monitor.')
    if p['rate'] not in RATE_KINDS:
        raise RuleError(f"The rate is one of: {', '.join(RATE_KINDS)}.")
    if p['measure'] not in DISK_MEASURES:
        raise RuleError(f"Free space is measured in: {', '.join(DISK_MEASURES)}.")
    p['path'] = str(p.get('path') or '').strip()[:500] if source == 'disk_free' else ''

    for key, what in (('threshold', 'The limit'), ('low', 'The lower limit'), ('high', 'The upper limit'),
                      ('percent', 'The change in percent'), ('equals', 'The value'),
                      ('hysteresis', 'The margin')):
        p[key] = _number(p[key], what)
    if p['condition'] == 'outside' and not p['low'] < p['high']:
        raise RuleError('The lower limit has to be below the upper limit.')
    if p['condition'] == 'changed' and p['percent'] <= 0:
        raise RuleError('The change has to be more than 0 percent.')
    if p['hysteresis'] < 0:
        raise RuleError('The margin cannot be negative.')
    if p['condition'] == 'outside' and 2 * p['hysteresis'] >= p['high'] - p['low']:
        raise RuleError('The margin is wider than the band itself: the alarm could never clear.')
    if p['condition'] in ('no_data', 'changed', 'equals'):
        # A margin means nothing for these; kept at zero so that a rule
        # changed from "above" does not carry one along unseen.
        p['hysteresis'] = 0.0
    values = spec.get('values')
    if values and p['condition'] == 'equals' and p['equals'] not in [v['value'] for v in values]:
        raise RuleError(f"{spec['label']} is one of: {', '.join(v['label'] for v in values)}.")

    p['seconds'] = _seconds(p['seconds'], 'How long it has to hold')
    p['clear_seconds'] = _seconds(p['clear_seconds'], 'How long it has to be back')
    p['no_data_seconds'] = _seconds(p['no_data_seconds'], 'The time without data', minimum=5)
    p['within_seconds'] = _seconds(p['within_seconds'], 'The time of the change', minimum=5)
    p['poll_seconds'] = max(2, _seconds(p['poll_seconds'], 'How often it is looked at'))

    if p['applies'] not in APPLIES:
        raise RuleError(f"When it applies is one of: {', '.join(APPLIES)}.")
    run_types = p.get('run_types') or []
    if isinstance(run_types, str):
        run_types = [run_types]
    if not isinstance(run_types, list) or not all(isinstance(t, str) for t in run_types):
        raise RuleError('The run types are a list of names.')
    p['run_types'] = list(dict.fromkeys(t.strip()[:64] for t in run_types if t.strip()))[:30]
    if p['applies'] == 'run_types' and not p['run_types']:
        raise RuleError('Choose at least one run type, or let the rule apply during every run.')
    if p['applies'] != 'run_types':
        p['run_types'] = []

    if not isinstance(p.get('message') or '', str) or not isinstance(p.get('unit') or '', str):
        raise RuleError('The message and the unit are text.')
    p['message'] = (p.get('message') or '').strip()
    if len(p['message']) > MAX_MESSAGE:
        raise RuleError(f'The message is at most {MAX_MESSAGE} characters.')
    p['unit'] = (p.get('unit') or '').strip()[:16]
    return p


def _monitor_label(monitor_id: str) -> str:
    """A current monitor's label, by its id (Settings, Current monitors)."""
    try:
        from ..routes import current as current_routes
        config = current_routes.monitors.get(monitor_id)
        if config:
            return config.get('label') or monitor_id
    except Exception:
        pass
    return f'current monitor {monitor_id}' if monitor_id else 'a current monitor'


def _slow_control_found(params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The slow-control reading a rule watches (its label, unit and current
    stored name): by its ids, else by the name it was stored under."""
    try:
        from .slow_control import get_manager
        manager = get_manager()
        if params.get('device') and params.get('reading'):
            found = manager.reading_by_id(params['device'], params['reading'])
            if found:
                return found
        return manager.reading_for(params.get('metric') or '') if params.get('metric') else None
    except Exception:
        return None


def _slow_control_reading(metric: str) -> Optional[Dict[str, Any]]:
    """The slow-control reading stored under this name (its label and unit), if any."""
    return _slow_control_found({'metric': metric})


def unit_of(params: Dict[str, Any]) -> str:
    if params.get('unit'):
        return params['unit']
    if params.get('source') == 'disk_free':
        return '%' if params.get('measure') == 'percent' else 'GB'
    if params.get('source') == 'slow_control':
        found = _slow_control_found(params)
        return found['unit'] if found else ''
    return SOURCES.get(params.get('source'), {}).get('unit', '')


def source_label(params: Dict[str, Any]) -> str:
    """What the rule watches, in words: for messages and the rule list."""
    source = params.get('source')
    if source == 'metric':
        return params.get('metric') or 'a monitored value'
    if source == 'slow_control':
        found = _slow_control_found(params)
        return found['label'] if found else (params.get('metric') or 'a slow-control reading')
    if source == 'current_monitor':
        channel = params.get('channel')
        return _monitor_label(params.get('monitor') or '') + (f' channel {channel}' if channel is not None else '')
    rate = {'event_rate': 'rate', 'pileup_rate': 'pile-up rate', 'lost_rate': 'lost rate',
            'satu_rate': 'saturation rate'}.get(params.get('rate'), 'rate')
    if source == 'board_rate':
        return f"{rate} of board {params['board']}" if params.get('board') else f'total {rate}'
    if source == 'channel_rate':
        return f"{rate} of board {params.get('board')} channel {params.get('channel')}"
    if source == 'disk_free':
        return f"free space on {params['path']}" if params.get('path') else 'free disk space'
    if source == 'board_link':
        return f"link of board {params['board']}" if params.get('board') else 'boards not connected'
    return SOURCES.get(source, {}).get('label', str(source)).lower()


def format_value(value: Any, params: Optional[Dict[str, Any]] = None) -> str:
    if value is None:
        return 'no value'
    values = SOURCES.get((params or {}).get('source'), {}).get('values')
    if values:
        for item in values:
            if item['value'] == value:
                return item['label']
    try:
        return f'{float(value):.4g}'
    except (TypeError, ValueError):
        return str(value)


def format_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 120:
        return f'{seconds} s'
    if seconds < 7200:
        return f'{seconds // 60} min'
    if seconds < 48 * 3600:
        return f'{seconds / 3600:.3g} h'
    return f'{seconds // 86400} d'


def condition_text(params: Dict[str, Any]) -> str:
    """'above 5 mbar', 'outside 1 to 2 V', 'no data for 5 min' …"""
    unit = unit_of(params)
    with_unit = lambda number: f"{format_value(number)}{' ' + unit if unit else ''}"   # noqa: E731
    condition = params['condition']
    if condition == 'above':
        return f"above {with_unit(params['threshold'])}"
    if condition == 'below':
        return f"below {with_unit(params['threshold'])}"
    if condition == 'outside':
        return f"outside {format_value(params['low'])} to {with_unit(params['high'])}"
    if condition == 'no_data':
        return f"without data for {format_duration(params['no_data_seconds'])}"
    if condition == 'changed':
        return f"changed by more than {format_value(params['percent'])} % within " \
               f"{format_duration(params['within_seconds'])}"
    return f"{format_value(params['equals'], params)}" if SOURCES[params['source']].get('values') \
        else f"equal to {with_unit(params['equals'])}"


_PLACEHOLDER = re.compile(r'\{([a-z_]+)\}')


def render_message(template: str, fields: Dict[str, Any]) -> str:
    """Fill {value}, {run}, … in a person's own sentence. A name that is not a
    field stays as it was written, braces and all: a typing mistake shows in
    the message instead of failing it."""
    def put(match):
        key = match.group(1)
        return str(fields[key]) if key in fields and fields[key] is not None else match.group(0)
    return _PLACEHOLDER.sub(put, template or '')


MESSAGE_FIELDS = (
    ('value', 'the value now'), ('unit', 'its unit'), ('run', 'the run number'),
    ('name', "the rule's name"), ('source', 'what is watched'), ('condition', 'the condition'),
    ('severity', 'info, warning or critical'), ('duration', 'for how long it has held'),
)


def message_fields(name: str, severity: str, params: Dict[str, Any], value: Any,
                   run_number: Optional[int], held_for: float) -> Dict[str, Any]:
    return {
        'value': format_value(value, params) if params['condition'] != 'no_data'
        else format_duration(value or 0),
        'unit': unit_of(params), 'run': run_number if run_number is not None else 'none',
        'name': name, 'source': source_label(params), 'condition': condition_text(params),
        'severity': severity, 'duration': format_duration(held_for),
    }


def default_lines(params: Dict[str, Any], value: Any, held_for: float) -> List[str]:
    """What an alarm says when the rule has no message of its own."""
    unit = unit_of(params)
    label = source_label(params)
    label = label[:1].upper() + label[1:]
    if params['condition'] == 'no_data':
        lines = [f"{label} has sent no data for {format_duration(value or 0)}"]
    elif SOURCES[params['source']].get('values'):
        lines = [f"{label}: {format_value(value, params)}"]
    else:
        lines = [f"{label} is {format_value(value, params)}{' ' + unit if unit else ''}, "
                 f"{condition_text(params)}"]
    if params['seconds'] and held_for >= 1:
        lines.append(f"It has been so for {format_duration(held_for)}")
    return lines


# ── When a rule applies ──────────────────────────────────────────────────────

def applies(params: Dict[str, Any], context: Dict[str, Any]) -> bool:
    when = params.get('applies', 'always')
    running = bool(context.get('running'))
    if when == 'run':
        return running
    if when == 'no_run':
        return not running
    if when == 'run_types':
        return running and context.get('run_type') in params.get('run_types', [])
    return True


# ── The condition itself ─────────────────────────────────────────────────────

def _change_percent(window: List[List[float]], value: float) -> float:
    """The largest change of `value` against any earlier value in the window."""
    largest = 0.0
    for _, earlier in window:
        if earlier == value:
            continue
        if earlier == 0:
            return math.inf
        largest = max(largest, abs(value - earlier) / abs(earlier) * 100.0)
    return largest


def _judge(params: Dict[str, Any], value: float, state: Dict[str, Any], now: float) -> Tuple[bool, bool]:
    """(the condition is met, the value is far enough back for the alarm to
    clear). Between the two lies the margin, where nothing changes."""
    condition, margin = params['condition'], params['hysteresis']
    if condition == 'above':
        return value > params['threshold'], value <= params['threshold'] - margin
    if condition == 'below':
        return value < params['threshold'], value >= params['threshold'] + margin
    if condition == 'outside':
        low, high = params['low'], params['high']
        return (value < low or value > high), (low + margin <= value <= high - margin)
    if condition == 'equals':
        met = math.isclose(value, params['equals'], rel_tol=1e-9, abs_tol=1e-9)
        return met, not met
    if condition == 'changed':
        window = [point for point in state.get('window') or []
                  if now - point[0] <= params['within_seconds']]
        change = _change_percent(window, value)
        window.append([now, value])
        # Bounded whatever the cadence: the extremes are what decide.
        if len(window) > 600:
            window = window[-600:]
        state['window'] = window
        state['change'] = None if math.isinf(change) else round(change, 3)
        met = change > params['percent']
        return met, not met
    return False, True


def evaluate(params: Dict[str, Any], state: Dict[str, Any], reading: Optional[Reading],
             now: float, context: Dict[str, Any]) -> Optional[str]:
    """
    Move one rule one step: FIRE when its alarm starts, CLEAR when it ends,
    RETIRE when it ends because the rule stopped applying, None otherwise.

    `state` is the rule's own dictionary, changed in place: `latched` (the
    alarm is on), `since` (when the condition was first met), `ok_since`
    (when it was first back), `value`, `unmeasured_since`.
    """
    if not applies(params, context):
        was = bool(state.get('latched'))
        state.update({'latched': False, 'since': None, 'ok_since': None, 'window': [],
                      'last_seen': None, 'missing_since': None, 'unmeasured_since': None})
        return RETIRE if was else None

    if reading is None:
        # Could not ask: leave the verdict alone, but remember it.
        if state.get('unmeasured_since') is None:
            state['unmeasured_since'] = now
        return None

    if params['condition'] == 'no_data':
        if reading.value is not None and reading.at is not None:
            state['last_seen'] = max(reading.at, state.get('last_seen') or reading.at)
            state['missing_since'] = None
        if state.get('last_seen') is not None:
            silent_for = now - state['last_seen']
        else:
            # Never seen since the rule began to watch: count from then.
            if state.get('missing_since') is None:
                state['missing_since'] = now
            silent_for = now - state['missing_since']
        silent_for = max(0.0, silent_for)
        state.update({'value': round(silent_for, 1), 'measured_at': now, 'unmeasured_since': None})
        met = silent_for >= params['no_data_seconds']
        back = not met
    else:
        if reading.value is None:
            if state.get('unmeasured_since') is None:
                state['unmeasured_since'] = now
            return None
        value = float(reading.value)
        if math.isnan(value):
            return None
        state.update({'value': value, 'measured_at': now, 'unmeasured_since': None})
        met, back = _judge(params, value, state, now)

    if not state.get('latched'):
        state['ok_since'] = None
        if not met:
            state['since'] = None
            return None
        if state.get('since') is None:
            state['since'] = now
        if now - state['since'] >= params['seconds']:
            state['latched'] = True
            return FIRE
        return None

    if not back:
        state['ok_since'] = None
        return None
    if state.get('ok_since') is None:
        state['ok_since'] = now
    if now - state['ok_since'] >= params['clear_seconds']:
        state.update({'latched': False, 'since': None, 'ok_since': None})
        return CLEAR
    return None


# ── Trying a rule on the past ────────────────────────────────────────────────

def _context_at(runs: Sequence[Dict[str, Any]], moment: float) -> Dict[str, Any]:
    for run in runs:
        end = run.get('end')
        if run['start'] <= moment and (end is None or moment < end):
            return {'running': True, 'run_number': run.get('run_number'),
                    'run_type': run.get('run_type'), 'run_start': run['start']}
    return {'running': False, 'run_number': None, 'run_type': None, 'run_start': None}


def preview(params: Dict[str, Any], series: Optional[Iterable[Sequence[float]]],
            start: float, end: float, runs: Sequence[Dict[str, Any]] = (),
            step: Optional[float] = None, max_episodes: int = 50) -> Dict[str, Any]:
    """
    How often the rule would have fired between `start` and `end`.

    series: ``[(epoch seconds, value), ...]`` of what the rule watches; None
    for the sources that are the run itself (run state, run length), which
    are read off `runs`: ``[{'start', 'end' or None, 'run_number',
    'run_type'}]``.

    The rule is walked through the period at the times of the points and, in
    between, every `step` seconds, so that "for 2 minutes" and "no data for 5
    minutes" are judged as the watcher would have judged them.
    """
    points = sorted((float(t), float(v)) for t, v in (series or [])
                    if v is not None and start <= float(t) <= end)
    hold = max(1, params['seconds'] or 0, params['clear_seconds'] or 0)
    if step is None:
        step = min(60.0, max(5.0, hold / 2.0))
        if params['condition'] == 'no_data':
            step = min(step, max(5.0, params['no_data_seconds'] / 4.0))
    # A day at five seconds is 17 000 steps: cheap, but not unbounded.
    step = max(step, (end - start) / 20000.0)

    moments = {t for t, _ in points}
    tick = start
    while tick <= end:
        moments.add(tick)
        tick += step

    own_source = params['source'] in ('run_state', 'run_duration')
    state: Dict[str, Any] = {}
    episodes: List[Dict[str, Any]] = []
    index = -1
    for moment in sorted(moments):
        while index + 1 < len(points) and points[index + 1][0] <= moment:
            index += 1
        context = _context_at(runs, moment)
        if params['source'] == 'run_state':
            reading: Optional[Reading] = Reading(1.0 if context['running'] else 0.0, moment)
        elif params['source'] == 'run_duration':
            reading = Reading((moment - context['run_start']) / 60.0 if context['running'] else 0.0,
                              moment)
        elif index >= 0 and moment - points[index][0] <= STALE_AFTER_S:
            reading = Reading(points[index][1], points[index][0])
        else:
            reading = Reading(None, None)
        verdict = evaluate(params, state, reading, moment, context)
        if verdict == FIRE:
            episodes.append({'start': moment, 'end': None, 'value': state.get('value')})
        elif verdict in (CLEAR, RETIRE) and episodes and episodes[-1]['end'] is None:
            episodes[-1]['end'] = moment
    return {
        'fired': len(episodes),
        'episodes': episodes[-max_episodes:],
        'points': len(points) if not own_source else None,
        'active_at_end': bool(episodes and episodes[-1]['end'] is None),
        'from': start, 'until': end,
    }


# ── Ready-made rules for a new experiment ────────────────────────────────────
# Each is a whole rule as the builder would save it; the person looks at it,
# changes a number, and saves.
TEMPLATES: List[Dict[str, Any]] = [
    {
        'key': 'rate_zero',
        'title': 'Rate dropped to zero during a run',
        'description': 'The boards are read but count nothing for a minute.',
        'rule': {'name': 'No counts', 'severity': 'critical', 'repeat_seconds': 900,
                 'params': {'source': 'board_rate', 'board': '', 'rate': 'event_rate',
                            'condition': 'below', 'threshold': 0.5, 'seconds': 60,
                            'hysteresis': 0.5, 'clear_seconds': 10, 'applies': 'run',
                            'message': 'The total rate is {value} counts/s during run {run}.'}},
    },
    {
        'key': 'disk_full',
        'title': 'Disk nearly full',
        'description': 'Less than a tenth of the data disk is free.',
        'rule': {'name': 'Disk nearly full', 'severity': 'warning', 'repeat_seconds': 3600,
                 'params': {'source': 'disk_free', 'measure': 'percent', 'condition': 'below',
                            'threshold': 10, 'seconds': 60, 'hysteresis': 2, 'applies': 'always',
                            'poll_seconds': 60,
                            'message': 'Only {value} % of the data disk is free.'}},
    },
    {
        'key': 'no_beam',
        'title': 'No beam current during a run',
        'description': 'The beam current stays below a small value for two minutes.',
        'rule': {'name': 'No beam', 'severity': 'warning', 'repeat_seconds': 600,
                 'params': {'source': 'beam_current', 'condition': 'below', 'threshold': 0.1,
                            'seconds': 120, 'hysteresis': 0.05, 'clear_seconds': 10,
                            'applies': 'run',
                            'message': 'The beam current is {value} µA during run {run}.'}},
    },
    {
        'key': 'board_disconnected',
        'title': 'Board disconnected',
        'description': 'One or more boards are not connected.',
        'rule': {'name': 'Board disconnected', 'severity': 'critical', 'repeat_seconds': 600,
                 'params': {'source': 'board_link', 'board': '', 'condition': 'above',
                            'threshold': 0, 'seconds': 20, 'applies': 'always',
                            'message': '{value} board(s) are not connected.'}},
    },
    {
        'key': 'long_run',
        'title': 'Run longer than planned',
        'description': 'A run has been going for more than two hours.',
        'rule': {'name': 'Long run', 'severity': 'info', 'repeat_seconds': 0,
                 'params': {'source': 'run_duration', 'condition': 'above', 'threshold': 120,
                            'seconds': 0, 'applies': 'run',
                            'message': 'Run {run} has been going for {value} minutes.'}},
    },
]
