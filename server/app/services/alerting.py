"""
AlertManager — what WebDAQ watches, and where it says so.

Board failures used to be the only alert, hard-wired to Telegram. A shift wants
more than that: a board that stops producing data without raising the FAIL flag,
a beam current that drops, an accelerator value leaving its range — and it wants
to choose whether that lands in Telegram or Zulip.

So an alert is a *rule*: what to watch, the threshold, how long the condition has
to hold, and which transports carry it. Rules live in conf/alerts.json and are
edited from Settings -> Notifications.

Two things keep alerts trustworthy rather than noisy:

* **One message per episode.** A rule fires when its condition becomes true and
  stays quiet until it clears again (and then says it cleared, if asked to). A
  beam current sitting just below its threshold is one message, not one a tick.
* **Unknown is not false.** A Graphite server that cannot be reached, or a
  current monitor that is not connected, leaves a rule exactly as it was. An
  outage in the monitoring path must not invent an alert, nor clear a real one.

The watching itself is deliberately dull: one thread, one pass per tick, every
measurement taken through a small set of callables (`AlertSources`) so the whole
engine can be tested without hardware, without Graphite and without a run.

What was added when WebDAQ left its first laboratory, around the same engine:

* a general rule type, ``measurement`` — a source, a condition, how long it
  holds and how it clears, all chosen in the interface (alarm_rules.py);
* every rule has a severity, may repeat while its alarm is on, and a critical
  one may mark or stop the run;
* an alarm is a thing with a state — active, acknowledged, cleared — kept in
  conf/alarms.json (alarms.py) and written to the logbook;
* messages go through alert_delivery.py: routing by severity, quiet hours, a
  mute, a flood guard, and transports that fail without anyone else noticing.

A rule file from before all this loads as it is: what a rule does not say, it
gets the value that makes it behave as it always did.
"""

import json
import logging
import math
import os
import queue
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from . import alarm_rules, alarm_sources
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

_CONFIG_FILE = 'conf/alerts.json'

# How often the watcher looks. A board stall is measured in tens of seconds and a
# beam current changes in seconds, so this is fast enough to matter and slow
# enough to be free. Graphite rules throttle themselves further (poll_seconds).
DEFAULT_TICK_S = 2.0

BOARD_FAILURE = 'board_failure'
RUN_PROBLEM = 'run_problem'       # pushed in by run_records.report_problem()
STALLED_BUFFERS = 'stalled_buffers'
BEAM_CURRENT = 'beam_current'
GRAPHITE_METRIC = 'graphite_metric'
# The general rule: a source, a condition, a duration (alarm_rules.py).
MEASUREMENT = 'measurement'

RULE_TYPES = (BOARD_FAILURE, RUN_PROBLEM, STALLED_BUFFERS, BEAM_CURRENT, GRAPHITE_METRIC, MEASUREMENT)
TRANSPORTS = ('telegram', 'zulip', 'email', 'webhook')
COMPARISONS = ('below', 'above')
SEVERITIES = alarm_rules.SEVERITIES

# What a rule that names no severity is: a board that fails or stops costs
# data, a value out of range is something to look at.
DEFAULT_SEVERITY = {BOARD_FAILURE: 'critical', RUN_PROBLEM: 'critical', STALLED_BUFFERS: 'critical',
                    BEAM_CURRENT: 'warning', GRAPHITE_METRIC: 'warning', MEASUREMENT: 'warning'}

# What a critical alarm may do to the run besides telling people.
ON_CRITICAL = ('none', 'mark_run', 'stop_run')
_MIN_REPEAT_S = 60
_MAX_REPEAT_S = 7 * 24 * 3600

# A rule type's defaults, and what the UI needs to render it.
RULE_DEFAULTS: Dict[str, Dict[str, Any]] = {
    BOARD_FAILURE: {
        'name': 'Board failure',
        'description': 'A board sets its FAIL flag during a run.',
        'params': {},
    },
    RUN_PROBLEM: {
        'name': 'Run problem',
        'description': 'A stop that did not stop the boards, a record not closed, files not written. '
                       'On until acknowledged.',
        'params': {},
    },
    STALLED_BUFFERS: {
        'name': 'Board stopped producing data',
        'description': 'A board reads no new data blocks during a run, without '
                       'necessarily raising the FAIL flag.',
        'params': {'seconds': 60},
    },
    BEAM_CURRENT: {
        'name': 'Beam current',
        'description': 'The beam current read by the current monitor leaves its range.',
        'params': {'comparison': 'below', 'threshold': 1.0, 'seconds': 60,
                   'during_run_only': True},
    },
    GRAPHITE_METRIC: {
        'name': 'Monitored value',
        'description': 'A monitored value (terminal voltage, pressure, …) leaves its range.',
        'params': {'metric': '', 'comparison': 'below', 'threshold': 0.0,
                   'seconds': 60, 'poll_seconds': 30, 'during_run_only': False},
    },
    MEASUREMENT: {
        'name': 'Custom rule',
        'description': 'Anything measurable: a source, a condition, and for how long.',
        'params': dict(alarm_rules.DEFAULT_PARAMS),
    },
}

_MIN_SECONDS = 0
_MIN_POLL_S = 5

# The same subject of the same rule is not announced twice inside this window, so
# a value sitting exactly on its threshold cannot flood the chat or the history.
_MIN_RE_ALERT_S = 60.0

# A current monitor that has produced nothing for this long is treated as unknown
# rather than as reading its last value.
_STALE_AFTER_S = 30.0


class AlertConfigError(ValueError):
    """A rule the operator has to fix. The message is shown verbatim in the UI."""


class AlertSources:
    """Everything the engine measures, as replaceable callables.

    The defaults read the live services; the tests pass their own. Nothing here
    may raise: a source that cannot answer returns None (or an empty mapping),
    which the engine reads as "unknown" and acts on by leaving rules alone.
    """

    def __init__(self,
                 board_diagnostics: Optional[Callable[[], Dict[str, Dict[str, Any]]]] = None,
                 is_running: Optional[Callable[[], bool]] = None,
                 acquiring: Optional[Callable[[], bool]] = None,
                 run_number: Optional[Callable[[], Optional[int]]] = None,
                 beam_current: Optional[Callable[[], Optional[float]]] = None,
                 metric_value: Optional[Callable[[str], Optional[float]]] = None,
                 metric_reading: Optional[Callable[[str], Optional[alarm_rules.Reading]]] = None,
                 rates: Optional[Callable[[], List[Dict[str, Any]]]] = None,
                 run_type: Optional[Callable[[], Optional[str]]] = None,
                 run_started_at: Optional[Callable[[], Optional[float]]] = None,
                 board_connectivity: Optional[Callable[[], Optional[Dict[str, Dict[str, Any]]]]] = None,
                 last_backup_at: Optional[Callable[[], Optional[float]]] = None,
                 disk_free: Optional[Callable[[str, str], Optional[float]]] = None,
                 read: Optional[Callable[[Dict[str, Any], float], Optional[alarm_rules.Reading]]] = None):
        self.board_diagnostics = board_diagnostics or _live_board_diagnostics
        self.is_running = is_running or _live_is_running
        self.acquiring = acquiring or _live_acquiring
        self.run_number = run_number or _live_run_number
        self.beam_current = beam_current or _live_beam_current
        self.metric_value = metric_value or _live_metric_value
        # What the general rule (alarm_rules.py) reads, one callable per kind
        # of source — or `read` for all of them at once, which is what a test
        # with a synthetic series passes.
        self.metric_reading = metric_reading or alarm_sources.live_metric_reading
        self.rates = rates or alarm_sources.live_rates
        self.run_type = run_type or alarm_sources.live_run_type
        self.run_started_at = run_started_at or alarm_sources.live_run_started_at
        self.board_connectivity = board_connectivity or alarm_sources.live_board_connectivity
        self.last_backup_at = last_backup_at or alarm_sources.live_last_backup_at
        self.disk_free = disk_free or alarm_sources.disk_free
        self.event_clock = alarm_sources.EventClock()
        self._read = read

    def read(self, params: Dict[str, Any], now: float) -> Optional[alarm_rules.Reading]:
        """What a measurement rule watches, now; None when it cannot be asked."""
        try:
            if self._read is not None:
                return self._read(params, now)
            return alarm_sources.read(params, now, self)
        except Exception as e:
            logger.debug(f"alerting: {params.get('source')} could not be read: {e}")
            return None


# --- the live sources, each importing lazily so this module stays importable ---

def _live_board_diagnostics() -> Dict[str, Dict[str, Any]]:
    try:
        from .. import boards as board_domain
        return board_domain.get_acquisition().board_diagnostics()
    except Exception as e:
        logger.debug(f"alerting: no board diagnostics: {e}")
        return {}


def _live_is_running() -> bool:
    try:
        from .. import boards as board_domain
        return bool(board_domain.get_manager().is_running())
    except Exception:
        return False


def _live_acquiring() -> bool:
    """Boards still acquiring with no run (a Stop that did not stop them)."""
    try:
        from ..boards.settings import still_acquiring
        return still_acquiring()
    except Exception:
        return False


def _live_run_number() -> Optional[int]:
    try:
        from .. import boards as board_domain
        return board_domain.get_manager().get_run_number()
    except Exception:
        return None


def max_sample_age(controller: Any) -> float:
    """How old this source's newest sample may be before it stops being news.

    Hardware on the target answers immediately, so _STALE_AFTER_S is right for
    it. A source whose samples come from somewhere else — a metric published on
    its own cadence and served by an archive — knows better, and says so.
    """
    try:
        reported = controller.max_sample_age()
        if reported and reported > 0:
            return float(reported)
    except (AttributeError, TypeError, ValueError):
        pass
    return _STALE_AFTER_S


def _live_beam_current() -> Optional[float]:
    """The latest beam current in µA, or None when there is nothing to read.

    "Nothing to read" covers the case that matters during a campaign: a monitor
    that is still *connected* but has stopped producing samples — a dead reader
    thread, an instrument left in a menu, a Graphite metric that stopped arriving.
    Its last reading would otherwise sit there looking like a measurement, and a
    beam-current rule would happily keep quiet (or stay latched) on a number from
    an hour ago. A timestamped sample is used when the controller offers one, so
    silence reads as unknown rather than as good news.

    The current module can be swapped at runtime, so the controller is looked up
    through the module rather than held.
    """
    try:
        from .. import readers
        controller = readers.charge_source()
        if controller is None or not controller.is_connected():
            return None
        value = None
        history = None
        if hasattr(controller, 'get_history'):
            history = controller.get_history(since=time.time() - max_sample_age(controller),
                                             max_points=64)
            if history:
                value = history[-1][1]
        if value is None:
            if history is not None:
                return None          # connected, but nothing recent to report
            data = controller.get_data()
            if isinstance(data, dict):  # multi-channel (TetrAMM): charge channel
                data = data.get(str(controller.get_charge_channel()))
            value = data
        value = float(value)
    except Exception as e:
        logger.debug(f"alerting: no beam current: {e}")
        return None
    if value != value:              # NaN
        return None
    return value


def _live_metric_value(metric: str) -> Optional[float]:
    """The latest value of one metric, from wherever the experiment keeps its
    series (the built-in store or Graphite), or None if it cannot be read."""
    if not metric:
        return None
    try:
        from . import graphite_reader
        series = graphite_reader.fetch_series(metric, '-5min', 'now')
    except Exception as e:
        logger.debug(f"alerting: metric {metric} failed: {e}")
        return None
    for _, value in reversed(series or []):
        if value is not None:
            return float(value)
    return None


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


_experiment_title_cache: Dict[str, Any] = {'at': 0.0, 'title': ''}


def _experiment_title() -> str:
    """What the experiment is called, so that a message says where it is from
    (a laboratory may run several installations into one chat)."""
    now = time.monotonic()
    if now - _experiment_title_cache['at'] > 60.0 or not _experiment_title_cache['at']:
        title = ''
        try:
            from . import experiment_info
            title = str(experiment_info.load(create=False).get('title') or '')[:80]
        except Exception:
            title = ''
        _experiment_title_cache.update({'at': now, 'title': title})
    return _experiment_title_cache['title']


def _flask_app():
    from .. import boards as board_domain
    return board_domain.get_manager().flask_app


def _live_logbook(alarm: Dict[str, Any]) -> Optional[str]:
    """Write the alarm into the logbook, or bring its entry up to date.
    Answers the entry's identifier."""
    app = _flask_app()
    if app is None:
        return None
    from .. import logbook
    from .alarms import logbook_text
    subject, text = logbook_text(alarm)
    with app.app_context():
        return logbook.automatic_entry(
            alarm.get('logbook_entry'), 'alarm', 'Alarm', subject, text,
            run_number=alarm.get('run_number'), tags=['alarm', str(alarm.get('severity') or '')])


def _live_run_action(action: str, alarm: Dict[str, Any]) -> str:
    """What a critical alarm does to the run. Answers what was done, in words
    for the alarm's record."""
    app = _flask_app()
    if app is None:
        return ''
    run = alarm.get('run_number')
    if action == 'mark_run':
        if run is None:
            return ''
        with app.app_context():
            from .. import db
            from ..models.run_metadata import RunMetadata
            from .run_metadata_snapshot import sync_run_metadata_file
            record = RunMetadata.query.filter_by(run_number=run).first()
            if record is None:
                return f'Run {run} has no record to mark (it saves no data).'
            # Someone's own judgement of the run is not overwritten.
            if record.flag not in (None, '', 'unknown'):
                return f'Run {run} was already flagged {record.flag}.'
            record.flag = 'bad'
            db.session.commit()
            try:
                sync_run_metadata_file(record)
            except Exception as e:
                logger.debug(f'run {run} metadata file not updated: {e}')
        return f'Run {run} was flagged bad.'
    if action == 'stop_run':
        from ..runs import controller as run_controller, state as run_state
        with run_state.run_lock(), app.app_context():
            daq = run_state.daq()
            # The alarm belongs to a run: never stop a later one in its name.
            if not daq.is_running() or (run is not None and daq.get_run_number() != run):
                return ''
            run_controller.stop('alarm', by='server')
        return f'Run {run} was stopped.' if run is not None else 'The run was stopped.'
    return ''


class _Aside:
    """Things an alarm sets off that are not the alarm: the logbook entry, the
    stop of a run. Done in order on one thread of their own, so that a
    database that is busy for a moment does not hold the watcher."""

    def __init__(self, inline: bool):
        self.inline = inline
        self._jobs: 'queue.Queue' = queue.Queue(maxsize=500)
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def _run(self) -> None:
        while True:
            job, args = self._jobs.get()
            try:
                job(*args)
            except Exception as e:
                logger.error(f'An alarm follow-up failed: {e}')
            finally:
                self._jobs.task_done()

    def submit(self, job: Callable, *args) -> None:
        if self.inline:
            try:
                job(*args)
            except Exception as e:
                logger.error(f'An alarm follow-up failed: {e}')
            return
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name='alarm-follow-up', daemon=True)
                self._thread.start()
        try:
            self._jobs.put_nowait((job, args))
        except queue.Full:
            logger.error('Too many alarm follow-ups are waiting; one was dropped')

    def wait_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._jobs.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return False


class AlertManager:
    def __init__(self, sources: Optional[AlertSources] = None,
                 transports: Optional[Dict[str, Any]] = None,
                 clock: Callable[[], float] = time.time,
                 logbook: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None,
                 run_action: Optional[Callable[[str, Dict[str, Any]], str]] = None):
        self.logger = logging.getLogger(__name__ + '.AlertManager')
        self.sources = sources or AlertSources()
        self._transports = transports          # None -> resolved lazily (real ones)
        self.clock = clock
        # The live manager (no transports handed in) writes alarms to the
        # logbook and can touch the run; one built by a test does neither
        # unless it is given the means.
        live = transports is None
        self._logbook = logbook if logbook is not None else (_live_logbook if live else None)
        self._run_action = run_action if run_action is not None else (_live_run_action if live else None)
        from .alarms import AlarmStore
        from .alert_delivery import Delivery
        self.alarms = AlarmStore()
        # In line when the transports were handed in, so that what was sent
        # can be looked at on the next line; otherwise on its own threads.
        self.delivery = Delivery(self.transports, clock=clock, inline=not live)
        # How many destinations the last message was given to (see _notify).
        self._handed_over = 0
        self._aside = _Aside(inline=not live)
        self.rules: List[Dict[str, Any]] = []
        # Rules the file held but that could not be understood, and why — shown on
        # the settings page instead of disappearing.
        self.rejected_rules: List[Dict[str, Any]] = []
        self.load_error = ''
        self.notify_recovery = True
        # Rule state, keyed by (rule id, subject): subject is a board id for
        # board-scoped rules and '' for the rest.
        self.state: Dict[str, Dict[str, Any]] = {}
        # Reentrant: the rule state is written by the watcher thread and by the
        # board monitor, and read by every settings request. Held only for the
        # dictionary work — never across a network send.
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._load()
        self._restore_latches()

    # ---------------------------------------------------------------- transports
    def transports(self) -> Dict[str, Any]:
        if self._transports is None:
            from .. import boards as board_domain
            from .zulip_notifier import get_zulip_notifier
            from .email_notifier import get_email_notifier
            from .webhook_notifier import get_webhook_notifier
            self._transports = {
                'telegram': board_domain.get_manager().telegram,
                'zulip': get_zulip_notifier(),
                'email': get_email_notifier(),
                'webhook': get_webhook_notifier(),
            }
        return self._transports

    # ------------------------------------------------------------------- config
    def _load(self) -> None:
        from ..utils import conf_files

        def check(data):
            if not isinstance(data, dict):
                return 'not an object'
            if not isinstance(data.get('rules', []), list):
                return 'its rules are not a list'
            return None

        had_file = os.path.exists(_CONFIG_FILE) or os.path.exists(_CONFIG_FILE + '.bak')
        before = len(conf_files.problems())
        # Cut short or damaged: set aside (kept, reported on System status) and
        # the last good copy restored (utils/conf_files.py).
        conf = conf_files.load_json(_CONFIG_FILE, None, validate=check, what='the alert rules') \
            if had_file else None
        if conf is not None:
            # One unreadable rule must not cost the others: keep every rule
            # that makes sense and report the rest, rather than silently
            # falling back to the defaults and losing a shift's work.
            self.rules, self.rejected_rules = [], []
            for raw in conf.get('rules', []):
                try:
                    self.rules.append(self._normalise(raw))
                except AlertConfigError as e:
                    self.rejected_rules.append({'rule': raw, 'reason': str(e)})
                    self.logger.error(f"Ignoring an alert rule: {e}")
                except Exception as e:  # not even shaped like a rule
                    self.rejected_rules.append({'rule': raw, 'reason': 'Not a rule.'})
                    self.logger.error(f"Ignoring an alert rule that is not one: {e!r}")
            # Said until someone edits the rules, not only on the start that
            # found the problem.
            self.load_error = str(conf.get('load_error') or '')
            if len(conf_files.problems()) > before:
                self.load_error = ('The alert rules file was damaged: the last good copy was restored. '
                                   'The damaged file is kept (System status).')
            self.notify_recovery = bool(conf.get('notify_recovery', True))
            self._add_run_problem_rule()        # in memory: kept with the next edit
            if self.load_error and not conf.get('load_error'):
                self._save()        # said again after a restart, until the rules are edited
            self.logger.info(f"Loaded {len(self.rules)} alert rule(s)"
                             + (f", {len(self.rejected_rules)} ignored" if self.rejected_rules else ""))
            return
        if had_file:
            # Damaged with no good copy: kept aside (never overwritten), and said.
            self.load_error = ('The alert rules could not be read and were replaced by the default rule. '
                               'The damaged file is kept (System status).')
        # First start: keep doing what WebDAQ did before rules existed — tell
        # Telegram about board failures — so an upgrade changes nothing silently.
        self.rules = [self._normalise({
            'type': BOARD_FAILURE, 'enabled': True, 'transports': ['telegram']})]
        self._add_run_problem_rule()
        self.notify_recovery = True
        self._save()

    def _add_run_problem_rule(self) -> bool:
        """Rules saved before the Run problem rule get one, sent where the
        board failures go; always the same id, so its alarms are its own after
        a restart. It cannot be deleted (delete_rule)."""
        if any(rule['type'] == RUN_PROBLEM for rule in self.rules):
            return False
        board = next((rule for rule in self.rules if rule['type'] == BOARD_FAILURE), {})
        self.rules.append(self._normalise({'id': RUN_PROBLEM, 'type': RUN_PROBLEM,
                                           'enabled': board.get('enabled', True),
                                           'transports': board.get('transports', ['telegram']),
                                           'repeat_seconds': board.get('repeat_seconds', 0)}))
        return True

    def _save(self, edited: bool = False) -> None:
        """Write the rules. Rules that could not be read are written back as
        they were (still ignored), so an edit of another rule does not lose
        them; `edited`: a person changed the rules, which ends the load warning."""
        if edited:
            self.load_error = ''
        try:
            from ..utils import conf_files
            stored = {'notify_recovery': self.notify_recovery,
                      'rules': self.rules + [r['rule'] for r in self.rejected_rules]}
            if self.load_error:
                stored['load_error'] = self.load_error
            # Whole or not at all, and kept as the last good copy (.bak).
            conf_files.save_json(_CONFIG_FILE, stored, indent=4)
        except Exception as e:
            self.logger.error(f"Error saving alert rules: {e}")

    def _normalise(self, rule: Dict[str, Any]) -> Dict[str, Any]:
        """Validate and complete one rule. Raises AlertConfigError on nonsense."""
        kind = str(rule.get('type', '')).strip()
        if kind not in RULE_TYPES:
            raise AlertConfigError(
                f"Unknown alert type {kind!r}. Known types: {', '.join(RULE_TYPES)}.")
        defaults = RULE_DEFAULTS[kind]

        transports = rule.get('transports')
        if transports is None:
            transports = ['telegram']
        if isinstance(transports, str):
            transports = [transports]
        unknown = [t for t in transports if t not in TRANSPORTS]
        if unknown:
            raise AlertConfigError(
                f"Unknown destination {unknown[0]!r}. Known: {', '.join(TRANSPORTS)}.")

        out: Dict[str, Any] = {
            'id': str(rule.get('id') or uuid.uuid4().hex[:12]),
            'type': kind,
            'name': str(rule.get('name') or defaults['name']).strip(),
            'enabled': bool(rule.get('enabled', True)),
            'transports': list(dict.fromkeys(transports)),   # de-duplicated, ordered
        }
        if len(out['name']) > alarm_rules.MAX_NAME:
            raise AlertConfigError(f"A rule's name is at most {alarm_rules.MAX_NAME} characters.")

        # What every rule has since alarms have a state. A rule written before
        # says none of it and gets what it always did: its type's severity, no
        # repeats, nothing done to the run.
        severity = rule.get('severity') or DEFAULT_SEVERITY[kind]
        if severity not in SEVERITIES:
            raise AlertConfigError(f"The severity is one of: {', '.join(SEVERITIES)}.")
        out['severity'] = severity
        repeat = rule.get('repeat_seconds') or 0
        if isinstance(repeat, bool) or not isinstance(repeat, (int, float)) or repeat < 0 \
                or repeat > _MAX_REPEAT_S:
            raise AlertConfigError("How often an alarm repeats is a number of seconds, at most a week "
                                   "(0: it is said once).")
        out['repeat_seconds'] = 0 if not repeat else max(_MIN_REPEAT_S, int(repeat))
        on_critical = rule.get('on_critical') or 'none'
        if on_critical not in ON_CRITICAL:
            raise AlertConfigError(f"What a critical alarm does is one of: {', '.join(ON_CRITICAL)}.")
        # Only a critical alarm may touch the run, whatever the file says.
        out['on_critical'] = on_critical if severity == 'critical' else 'none'

        if kind == MEASUREMENT:
            try:
                out['params'] = alarm_rules.clean_params(rule.get('params'))
            except alarm_rules.RuleError as e:
                raise AlertConfigError(str(e))
            if not rule.get('name'):
                out['name'] = _capital(alarm_rules.source_label(out['params']))[:alarm_rules.MAX_NAME]
            return out

        params = dict(defaults['params'])
        given = rule.get('params') or {}
        unknown_params = [k for k in given if k not in defaults['params']]
        if unknown_params:
            # Silently dropping these let a rule be "saved" with a threshold the
            # operator never chose.
            raise AlertConfigError(
                f"{RULE_DEFAULTS[kind]['name']} has no setting called "
                f"'{unknown_params[0]}'. It takes: "
                f"{', '.join(sorted(defaults['params'])) or 'no settings'}.")
        params.update({k: v for k, v in given.items() if k in defaults['params']})

        if 'comparison' in params:
            if params['comparison'] not in COMPARISONS:
                raise AlertConfigError(
                    f"Comparison must be one of {', '.join(COMPARISONS)}.")
        if 'threshold' in params:
            try:
                if isinstance(params['threshold'], bool):
                    raise ValueError
                params['threshold'] = float(params['threshold'])
                if not math.isfinite(params['threshold']):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                raise AlertConfigError("The threshold has to be a number.")
            if kind == BEAM_CURRENT and params['threshold'] < 0:
                raise AlertConfigError("A beam current threshold is 0 or more.")
        for key, minimum in (('seconds', _MIN_SECONDS), ('poll_seconds', _MIN_POLL_S)):
            if key in params:
                try:
                    value = int(params[key])
                except (TypeError, ValueError, OverflowError):
                    raise AlertConfigError(f"'{key}' has to be a whole number of seconds.")
                if value < 0:
                    raise AlertConfigError(f"'{key}' cannot be negative.")
                params[key] = max(minimum, value)
        if 'during_run_only' in params:
            params['during_run_only'] = bool(params['during_run_only'])
        if kind == GRAPHITE_METRIC:
            params['metric'] = str(params.get('metric') or '').strip()
            if not params['metric']:
                raise AlertConfigError("A monitored-value alert needs a metric path.")

        out['params'] = params
        return out

    # -------------------------------------------------------------- rules (CRUD)
    def get_rules(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r, params=dict(r['params'])) for r in self.rules]

    def get_rule_types(self) -> List[Dict[str, Any]]:
        """What the settings page needs to offer the rule types."""
        return [{'type': kind, 'name': d['name'], 'description': d['description'],
                 'params': dict(d['params'])} for kind, d in RULE_DEFAULTS.items()]

    def add_rule(self, rule: Dict[str, Any]) -> Dict[str, Any]:
        prepared = self._normalise(dict(rule, id=None))
        with self._lock:
            self.rules.append(prepared)
            self._save(edited=True)
        return dict(prepared)

    def update_rule(self, rule_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for index, existing in enumerate(self.rules):
                if existing['id'] != rule_id:
                    continue
                merged = dict(existing)
                merged.update({k: v for k, v in changes.items() if k != 'id'})
                if 'params' in changes:
                    merged['params'] = dict(existing['params'],
                                            **(changes.get('params') or {}))
                prepared = self._normalise(dict(merged, id=rule_id))
                self.rules[index] = prepared
                # The rule now watches something else; its old verdict does not apply.
                self._forget(rule_id)
                self._save(edited=True)
                return dict(prepared)
        raise AlertConfigError(f"No alert rule with id {rule_id!r}.")

    def delete_rule(self, rule_id: str) -> None:
        with self._lock:
            if any(r['id'] == rule_id and r['type'] == RUN_PROBLEM for r in self.rules):
                raise AlertConfigError('The Run problem rule cannot be deleted: switch it off instead.')
            before = len(self.rules)
            self.rules = [r for r in self.rules if r['id'] != rule_id]
            if len(self.rules) == before:
                raise AlertConfigError(f"No alert rule with id {rule_id!r}.")
            self._forget(rule_id)
            self._save(edited=True)

    def set_notify_recovery(self, enabled: bool) -> None:
        with self._lock:
            self.notify_recovery = bool(enabled)
            self._save(edited=True)

    def _forget(self, rule_id: str) -> None:
        with self._lock:
            for key in [k for k in self.state if k.startswith(f"{rule_id}:")]:
                del self.state[key]

    # -------------------------------------------------------------------- status
    def ready_transports(self) -> Dict[str, bool]:
        """Which transports could actually deliver right now (on and configured)."""
        ready = {}
        for name, transport in self.transports().items():
            try:
                ready[name] = bool(getattr(transport, 'enabled', False)) and \
                    bool(transport.is_configured())
            except Exception:
                ready[name] = False
        return ready

    def configured_transports(self) -> set:
        """The transports that are set up (configured), switched on or not."""
        out = set()
        for name, transport in self.transports().items():
            try:
                if transport.is_configured():
                    out.add(name)
            except Exception:
                pass
        return out

    def delivering_transports(self) -> set:
        """The transports that are set up and switched on."""
        return {name for name, ready in self.ready_transports().items() if ready}

    def route_orphans_to(self, name: str, configured_before: Optional[set] = None,
                         delivering_before: Optional[set] = None) -> List[str]:
        """A destination starts delivering (set up and switched on; the page
        saves it first and switches it on in a second request): the enabled
        rules that name destinations, none of them set up at all (the built-in
        board-failure rule on a new installation names Telegram), are sent
        there too. Answers the names of those rules.

        Not on a save of a destination that was already delivering, not for a
        rule with no destination (page only, on purpose), and not for a rule
        whose destination is set up but switched off for a while."""
        if name not in TRANSPORTS or not self.ready_transports().get(name):
            return []
        # Without a snapshot from before the change: as if it had just started.
        before = set(configured_before) if configured_before is not None else self.configured_transports() - {name}
        delivering = (set(delivering_before) if delivering_before is not None
                      else self.delivering_transports() - {name})
        if name in delivering:
            return []
        before.discard(name)
        routed = []
        with self._lock:
            for rule in self.rules:
                named = list(rule.get('transports') or [])
                if rule.get('enabled') and named and name not in named and not any(t in before for t in named):
                    rule['transports'] = list(dict.fromkeys(named + [name]))
                    routed.append(rule['name'])
            if routed:
                self._save(edited=False)
        if routed:
            self.logger.info(f"Alert rules that reached nobody now go to {name}: {', '.join(routed)}")
        return routed

    def get_status(self) -> Dict[str, Any]:
        """What each rule currently thinks, for the settings page."""
        ready = self.ready_transports()
        with self._lock:
            rules = []
            for rule in self.rules:
                subjects = {k.split(':', 1)[1]: dict(v) for k, v in self.state.items()
                            if k.startswith(f"{rule['id']}:")}
                unmeasured = [s.get('unmeasured_since') for s in subjects.values()
                              if s.get('unmeasured_since')]
                rules.append({
                    'id': rule['id'],
                    'severity': rule.get('severity'),
                    'alerting': any(s.get('latched') for s in subjects.values()),
                    # True when every subject of this rule has had nothing to
                    # measure: an unreachable Graphite, a monitor that stopped, a
                    # counter this caendaq build does not report.
                    'unmeasured': bool(unmeasured) and len(unmeasured) == len(subjects),
                    'unmeasured_for': (int(self.clock() - min(unmeasured))
                                       if unmeasured else None),
                    # An enabled rule whose destinations are all off or
                    # unconfigured watches faithfully and tells nobody.
                    'deliverable': any(ready.get(t) for t in rule['transports']),
                    'transports_not_ready': [t for t in rule['transports']
                                             if not ready.get(t)],
                    'subjects': {name: {'latched': bool(s.get('latched')),
                                        'value': s.get('value'),
                                        'last_fired': s.get('last_fired')}
                                 for name, s in subjects.items()},
                })
            return {'rules': rules, 'notify_recovery': self.notify_recovery,
                    'watching': self.is_watching(),
                    'transports_ready': ready,
                    'transports_health': self.delivery.health(),
                    'mute': self.mute_state(),
                    # Rules the file held that could not be understood, so they do
                    # not simply vanish from the page.
                    'rejected_rules': list(self.rejected_rules),
                    'load_error': self.load_error}

    # What a new run invalidates: these watch counters that restart with the run.
    RUN_SCOPED_TYPES = (BOARD_FAILURE, STALLED_BUFFERS)

    def reset_run_state(self) -> None:
        """Forget the verdicts that belong to the previous run.

        Board counters restart with the run, so a failure or a stall from the last
        run must not keep the next one's alert suppressed. A beam current or a
        Graphite value knows nothing about runs: clearing those as well sent one
        duplicate message per run all night, which is how a channel gets ignored.
        """
        with self._lock:
            run_scoped = {rule['id'] for rule in self.rules
                          if rule['type'] in self.RUN_SCOPED_TYPES}
            for key in [k for k in self.state if k.split(':', 1)[0] in run_scoped]:
                del self.state[key]

    # ------------------------------------------------------------------ delivery
    def _run_now(self) -> Optional[int]:
        try:
            return self.sources.run_number() if self.sources.is_running() else None
        except Exception:
            return None

    def _notify(self, rule: Dict[str, Any], kind: str, subject: str, title: str,
                lines: List[str], value: Any = None, alarm: Optional[Dict[str, Any]] = None,
                record_as: Optional[str] = 'alert', about: Optional[int] = None) -> Dict[str, bool]:
        """Tell the rule's destinations, and keep the event.

        `kind` is what the message is: 'alarm', 'cleared' or 'repeat'.
        `record_as` is how the history keeps it ('alert', 'recovery'); None for
        a repeat, which is the same alarm said again and would bury the
        history under itself. `about`: the run it is about, when not the one going.
        """
        severity = rule.get('severity') or DEFAULT_SEVERITY.get(rule.get('type'), 'warning')
        run = self._run_now()
        running = run is not None
        alert = {'kind': kind, 'severity': severity, 'title': title, 'lines': list(lines),
                 'rule_name': rule.get('name', ''), 'subject': subject, 'run_number': run if about is None else about,
                 'value': value, 'at': self.clock(), 'alarm_id': (alarm or {}).get('id'),
                 'experiment': _experiment_title()}
        event_id = None
        if record_as:
            event = self._record_event(record_as, title, lines, rule_id=rule['id'],
                                       rule_type=rule['type'], subject=subject, results={},
                                       severity=severity, alarm_id=alert['alarm_id'], run=alert['run_number'])
            event_id = (event or {}).get('id')

        def done(name: str, ok: Optional[bool]) -> None:
            # From a delivery thread, once the attempt is over.
            if event_id and ok is not None:
                self._set_deliveries(event_id, {name: bool(ok)}, None)

        try:
            muted = self.delivery.mute_state(running, run) is not None
            results, skipped = self.delivery.send(
                rule['transports'], alert, None if self.delivery.inline else done, muted)
        except Exception as e:
            # Nothing about telling people may reach the watcher.
            self.logger.error(f"Alert '{title}' could not be handed over: {e}")
            results, skipped = {}, {name: 'error' for name in rule.get('transports') or []}
        if event_id:
            self._set_deliveries(event_id, results, skipped)
        # Destinations the message was given to (sent, or queued to be sent):
        # what an alarm may call "sent".
        self._handed_over = sum(1 for name in rule.get('transports') or []
                                if name not in skipped and results.get(name, True) is not False
                                and name in self._known_transports())
        if self.delivery.inline and not any(results.values()):
            self.logger.warning(f"Alert '{title}' reached nobody (destinations: "
                                f"{', '.join(rule['transports']) or 'none'})")
        return results

    def _known_transports(self) -> set:
        try:
            return set(self.delivery._transports().keys())
        except Exception:
            return set()

    def _set_deliveries(self, event_id: str, results: Dict[str, bool],
                        skipped: Optional[Dict[str, str]]) -> None:
        try:
            from .alert_log import get_alert_log
            get_alert_log().set_deliveries(event_id, results, skipped)
        except Exception as e:
            self.logger.error(f"Could not note how an alert was delivered: {e}")

    def _record(self, kind: str, rule: Dict[str, Any], subject: str, title: str,
                lines: List[str], results: Dict[str, bool]) -> None:
        """Keep the event, so a shift arriving later can read what happened."""
        self._record_event(kind, title, lines, rule_id=rule['id'],
                           rule_type=rule['type'], subject=subject, results=results)

    def _record_event(self, kind: str, title: str, lines: List[str], rule_id: str,
                      rule_type: str, subject: str, results: Dict[str, bool],
                      severity: str = '', alarm_id: Optional[str] = None,
                      run: Optional[int] = None) -> Optional[Dict[str, Any]]:
        try:
            from .alert_log import get_alert_log
            return get_alert_log().record(kind, title, lines, rule_id=rule_id,
                                          rule_type=rule_type, subject=subject,
                                          run_number=self._run_now() if run is None else run, deliveries=results,
                                          at=self.clock(), severity=severity, alarm_id=alarm_id)
        except Exception as e:
            # Recording must never cost an alert.
            self.logger.error(f"Could not log the alert '{title}': {e}")
            return None

    # -------------------------------------------------------------------- alarms
    def _restore_latches(self) -> None:
        """After a restart: an alarm that was on is still on. Its rule starts
        latched, so it is neither announced a second time nor forgotten — it
        clears, with its message, when its condition is seen to be gone."""
        with self._lock:
            known = {rule['id'] for rule in self.rules}
            for alarm in self.alarms.list_open():
                if alarm['rule_id'] not in known:
                    continue
                self.state[f"{alarm['rule_id']}:{alarm.get('subject', '')}"] = {
                    'latched': True, 'since': alarm.get('started_at'),
                    'value': alarm.get('value'), 'last_fired': alarm.get('started_at')}

    def _raise_alarm(self, rule: Dict[str, Any], subject: str, title: str, lines: List[str],
                     now: float, value: Any, notified: bool, run: Optional[int] = None) -> Optional[Dict[str, Any]]:
        try:
            severity = rule.get('severity') or DEFAULT_SEVERITY.get(rule['type'], 'warning')
            new = self.alarms.find_open(rule['id'], subject) is None
            alarm = self.alarms.raise_alarm(rule, subject, title, lines, severity, now, value=value,
                                            run_number=self._run_now() if run is None else run, notified=notified)
            if new and alarm.get('reopened'):
                # The same alarm back: its logbook entry is brought up to date;
                # its one-off actions (stop the run, flag it) are not repeated.
                self._aside.submit(self._write_logbook, dict(alarm))
            elif new:
                self._aside.submit(self._follow_up, dict(alarm), rule.get('on_critical', 'none'))
            return alarm
        except Exception as e:
            self.logger.error(f"Could not keep the alarm '{title}': {e}")
            return None

    def _follow_up(self, alarm: Dict[str, Any], on_critical: str) -> None:
        """What a new alarm sets off besides its message."""
        if alarm.get('severity') == 'critical' and on_critical != 'none' and self._run_action is not None \
                and alarm.get('run_number') is not None:
            try:
                done = self._run_action(on_critical, alarm)
            except Exception as e:
                self.logger.error(f"The alarm '{alarm['title']}' could not {on_critical}: {e}")
                done = f"It was meant to {'stop' if on_critical == 'stop_run' else 'mark'} the run, " \
                       f"and could not ({str(e)[:120]})."
            if done:
                alarm = self.alarms.update(alarm['id'], action=done) or alarm
                self._record_event('info', done, [f"Because of the critical alarm: {alarm['title']}"],
                                   rule_id=alarm['rule_id'], rule_type=alarm.get('rule_type', ''),
                                   subject=alarm.get('subject', ''), results={},
                                   severity='critical', alarm_id=alarm['id'])
        self._write_logbook(alarm)

    def _write_logbook(self, alarm: Optional[Dict[str, Any]]) -> None:
        """Create the alarm's logbook entry, or bring it up to date."""
        if not alarm or self._logbook is None or not self.delivery.logbook:
            return
        # An informative alarm is not worth a line in the experiment's record.
        if alarm.get('severity') == 'info':
            return
        try:
            current = self.alarms.get(alarm['id']) or alarm
            identifier = self._logbook(current)
            if identifier and identifier != current.get('logbook_entry'):
                self.alarms.update(alarm['id'], logbook_entry=identifier)
        except Exception as e:
            self.logger.error(f"The alarm '{alarm.get('title')}' could not be written to the logbook: {e}")

    def _end_alarm(self, rule_id: str, subject: str, now: float, reason: str = '') -> None:
        try:
            ended = self.alarms.clear(rule_id, subject, now, reason)
            if ended:
                self._aside.submit(self._write_logbook, ended)
        except Exception as e:
            self.logger.error(f"Could not close an alarm: {e}")

    def _reconcile(self, now: float, running: bool) -> None:
        """Close the alarms whose rule no longer holds them up.

        A rule's latch is dropped in several quiet ways — the run ended under a
        rule that only watches runs, a new run began, the rule was edited,
        switched off or deleted. None of these sends a message, and each must
        still end the alarm, so it is done here, in one place, on every pass.
        """
        from .alarms import ACKNOWLEDGED
        open_alarms = self.alarms.list_open()
        if not open_alarms:
            return
        with self._lock:
            rules = {rule['id']: rule for rule in self.rules}
            latched = {key for key, state in self.state.items() if state.get('latched')}
        for alarm in open_alarms:
            rule = rules.get(alarm['rule_id'])
            key = f"{alarm['rule_id']}:{alarm.get('subject', '')}"
            if rule is None:
                reason = 'its rule was deleted'
            elif not rule.get('enabled'):
                reason = 'its rule was switched off'
                self._forget(rule['id'])
            elif key not in latched:
                reason = 'it no longer applies'
            elif rule['type'] == BOARD_FAILURE and not running and not self.sources.acquiring():
                # The flag belongs to the run that raised it (the latch stays,
                # so the same board is not announced again in the same run);
                # boards still acquiring after it are not an ended run.
                reason = 'the run ended'
            elif rule['type'] == RUN_PROBLEM and alarm.get('state') == ACKNOWLEDGED:
                # Nothing measures it going away: taken, it is over (and can come again).
                reason = 'acknowledged'
                with self._lock:
                    self.state.pop(key, None)
            else:
                continue
            self._end_alarm(alarm['rule_id'], alarm.get('subject', ''), now, reason)

    def _repeat(self, now: float) -> None:
        """Say an alarm again while it is on and nobody has taken it."""
        from .alarms import ACTIVE
        with self._lock:
            rules = {rule['id']: rule for rule in self.rules}
        for alarm in self.alarms.list_open():
            rule = rules.get(alarm['rule_id'])
            if alarm['state'] != ACTIVE or rule is None or not rule.get('repeat_seconds'):
                continue
            last = alarm.get('last_notified_at') or alarm['started_at']
            if now - float(last) < rule['repeat_seconds']:
                continue
            self.alarms.update(alarm['id'], last_notified_at=now)
            lines = list(alarm.get('lines') or []) + [
                f"Still active after {alarm_rules.format_duration(now - float(alarm['started_at']))}; "
                f"nobody has acknowledged it."]
            results = self._notify(rule, 'repeat', alarm.get('subject', ''), f"{alarm['title']} (still active)",
                                   lines, alarm.get('value'), alarm, record_as=None)
            if self._handed_over:
                # Counted only when it went somewhere.
                self.alarms.update(alarm['id'], notifications=int(alarm.get('notifications') or 0) + 1)

    def list_alarms(self, history: int = 100) -> Dict[str, Any]:
        active = self.alarms.list_open()
        with self._lock:
            rules = {rule['id']: rule for rule in self.rules}
            states = {key: dict(value) for key, value in self.state.items()}
        for alarm in active:
            # The value at the start is in the alarm's text; how it stands now
            # is what the shift needs to judge it.
            state = states.get(f"{alarm['rule_id']}:{alarm.get('subject', '')}") or {}
            rule = rules.get(alarm['rule_id']) or {}
            value = state.get('value')
            alarm['current_value'] = float(value) if isinstance(value, (int, float)) \
                and not isinstance(value, bool) else None
            alarm['current_at'] = state.get('measured_at')
            try:
                alarm['current_unit'] = alarm_rules.unit_of(rule['params']) if rule.get('params') else ''
            except Exception:
                alarm['current_unit'] = ''
        return {'active': active, 'history': self.alarms.list_history(history)}

    def acknowledge(self, alarm_id: str, by: str, comment: str = '') -> Optional[Dict[str, Any]]:
        """Someone on shift takes the alarm: its repeats stop, its record goes on."""
        alarm = self.alarms.acknowledge(alarm_id, by, self.clock(), comment)
        if alarm:
            self._aside.submit(self._write_logbook, alarm)
        return alarm

    def mute(self, by: str, minutes: Optional[float] = None, until_run_end: bool = False,
             reason: str = '') -> Dict[str, Any]:
        from .alert_delivery import DeliveryError
        run = self._run_now()
        if until_run_end and run is None:
            raise DeliveryError('No run is going, so there is no run to wait for. Mute for a time instead.')
        return self.delivery.set_mute(by, minutes=minutes, until_run_end=until_run_end,
                                      run_number=run, reason=reason)

    def mute_state(self) -> Optional[Dict[str, Any]]:
        run = self._run_now()
        return self.delivery.mute_state(run is not None, run)

    def summary(self) -> Dict[str, Any]:
        """What every page's header asks for: what is on, and whether messages are muted."""
        active = self.alarms.list_open()
        return {'active': active,
                'counts': {severity: sum(1 for a in active if a.get('severity') == severity)
                           for severity in SEVERITIES},
                'unacknowledged': sum(1 for a in active if a.get('state') == 'active'),
                'mute': self.mute_state(),
                'failing_transports': [name for name, health in self.delivery.health().items()
                                       if health['failing']]}

    def preview(self, rule: Dict[str, Any], hours: float = 24.0,
                runs: Optional[List[Dict[str, Any]]] = None,
                series: Optional[List[List[float]]] = None) -> Dict[str, Any]:
        """How often this rule would have fired over the last `hours`, from
        what is stored. Raises AlertConfigError for a rule that is wrong and
        alarm_sources.NoHistory where there is no past to read."""
        prepared = self._normalise(dict(rule, id=rule.get('id') or 'preview'))
        if prepared['type'] != MEASUREMENT:
            raise alarm_sources.NoHistory('Only rules made with the rule builder can be tried on the past.')
        end = self.clock()
        start = end - hours * 3600.0
        params = prepared['params']
        if series is None:
            series = alarm_sources.history(params, start, end)
        if runs is None:
            runs = []
        result = alarm_rules.preview(params, series, start, end, runs)
        result['hours'] = hours
        return result

    # ---------------------------------------------------------------- evaluation
    def evaluate(self) -> List[Dict[str, Any]]:
        """One pass over every enabled rule. Returns the alerts sent, for tests."""
        now = self.clock()
        running = bool(self.sources.is_running())
        sent: List[Dict[str, Any]] = []
        with self._lock:
            rules = list(self.rules)
        # Local measurements first. A Graphite query can take its whole 10 s
        # deadline, and the pass is one thread: putting the remote rules last
        # keeps a sick Graphite from delaying a board-stall alert by that much.
        rules.sort(key=lambda r: r['type'] == GRAPHITE_METRIC
                   or (r['type'] == MEASUREMENT and r['params'].get('source') == 'metric'))
        for rule in rules:
            if not rule.get('enabled'):
                continue
            try:
                sent.extend(self._evaluate_rule(rule, now, running))
            except Exception as e:
                self.logger.error(f"Alert rule {rule.get('id')} failed: {e}")
        # The alarms themselves: end those nothing holds up any more, say again
        # those nobody has taken, and let a transport that was spared a flood
        # know by how much. None of it may cost the next pass.
        for step in (lambda: self._reconcile(now, running), lambda: self._repeat(now),
                     self.delivery.tick):
            try:
                step()
            except Exception as e:
                self.logger.error(f"Alarm housekeeping failed: {e}")
        return sent

    def _evaluate_rule(self, rule: Dict[str, Any], now: float,
                       running: bool) -> List[Dict[str, Any]]:
        kind = rule['type']
        if kind == BOARD_FAILURE:
            # Pushed in by the board monitor (see board_failure()), which owns the
            # OK -> failed edge because it also drives the auto-restart. Polling for
            # it here as well would alert twice for one failure.
            return []
        if kind == STALLED_BUFFERS:
            return self._evaluate_stall(rule, now, running)
        if kind == BEAM_CURRENT:
            return self._evaluate_threshold(
                rule, now, running, self.sources.beam_current(), 'Beam current', 'µA')
        if kind == GRAPHITE_METRIC:
            metric = rule['params']['metric']
            if not self._due(rule, now):
                return []
            return self._evaluate_threshold(
                rule, now, running, self.sources.metric_value(metric), metric, '')
        if kind == MEASUREMENT:
            return self._evaluate_measurement(rule, now, running)
        return []

    # --- the general rule: a source, a condition, a duration --------------------
    def _evaluate_measurement(self, rule, now, running) -> List[Dict[str, Any]]:
        params = rule['params']
        if not self._due(rule, now):
            return []
        state = self._state_for(rule, '')
        run = self.sources.run_number() if running else None
        context = {'running': running, 'run_number': run,
                   'run_type': self.sources.run_type()
                   if running and params['applies'] == 'run_types' else None}
        reading = self.sources.read(params, now) if alarm_rules.applies(params, context) else None
        verdict = alarm_rules.evaluate(params, state, reading, now, context)
        value = state.get('value')
        if verdict == alarm_rules.FIRE:
            held_for = now - float(state.get('since') or now)
            if params['message']:
                lines = [alarm_rules.render_message(params['message'], alarm_rules.message_fields(
                    rule['name'], rule['severity'], params, value, run, held_for))]
            else:
                lines = alarm_rules.default_lines(params, value, held_for)
            run_line = self._run_line(running)
            # A message that names the run already ("… during run 7.") needs
            # no second line saying so.
            if run_line.lower() not in ' '.join(lines).lower():
                lines.append(run_line)
            alert = self._fire(rule, '', rule['name'], lines, now, value)
            return [alert] if alert else []
        if verdict == alarm_rules.CLEAR:
            state['latched'] = True      # _clear announces only what was on
            unit = alarm_rules.unit_of(params)
            label = _capital(alarm_rules.source_label(params))
            if params['condition'] == 'no_data':
                first = f"{label} is sending data again"
            elif alarm_rules.SOURCES[params['source']].get('values'):
                first = f"{label}: {alarm_rules.format_value(value, params)}"
            else:
                first = f"{label} is {alarm_rules.format_value(value, params)}{' ' + unit if unit else ''}"
            return self._clear(rule, '', f"{rule['name']}: back to normal",
                               [first, self._run_line(running)], now, value)
        # RETIRE (the rule stopped applying) ends the alarm without a message:
        # _reconcile sees the latch gone.
        return []

    def _due(self, rule: Dict[str, Any], now: float) -> bool:
        """Throttle a rule that costs a network round trip to read."""
        every = rule['params'].get('poll_seconds') or _MIN_POLL_S
        state = self._state_for(rule, '')
        if now - float(state.get('polled_at') or 0.0) < every:
            return False
        state['polled_at'] = now
        return True

    def _state_for(self, rule: Dict[str, Any], subject: str) -> Dict[str, Any]:
        with self._lock:
            return self.state.setdefault(f"{rule['id']}:{subject}",
                                         {'latched': False, 'since': None, 'value': None,
                                          'last_fired': None})

    def _subject_states(self, rule_id: str) -> List[Dict[str, Any]]:
        """The state entries of one rule, as a snapshot safe to walk."""
        with self._lock:
            return [v for k, v in self.state.items() if k.startswith(f"{rule_id}:")]

    def _run_line(self, running: bool) -> str:
        run = self.sources.run_number()
        if running and run is not None:
            # Read later, when the run may have ended: say when, not what is.
            return f"During run {run}"
        return 'No run was going'

    def _fire(self, rule: Dict[str, Any], subject: str, title: str, lines: List[str], now: float,
              value: Any = None, run: Optional[int] = None) -> Optional[Dict[str, Any]]:
        state = self._state_for(rule, subject)
        last = state.get('last_fired')
        if last is not None and (now - float(last)) < _MIN_RE_ALERT_S:
            # A condition flapping around its threshold would otherwise send a
            # message every tick and roll the night's history out of the log.
            state.update({'latched': True, 'value': value})
            self.logger.info(f"Alert '{title}' held back: the same subject alerted "
                             f"{int(now - float(last))} s ago")
            # On again all the same: the alarm is shown, only its message waits.
            self._raise_alarm(rule, subject, title, lines, now, value, notified=False, run=run)
            return None
        state.update({'latched': True, 'last_fired': now, 'value': value})
        alarm = self._raise_alarm(rule, subject, title, lines, now, value, notified=True, run=run)
        results = self._notify(rule, 'alarm', subject, title, lines, value, alarm, record_as='alert', about=run)
        if alarm and not self._handed_over:
            # Due, but there was nowhere to send it (no destination, or muted):
            # the alarm does not say "sent".
            self.alarms.update(alarm['id'], notifications=0)
        return {'rule': rule['id'], 'type': rule['type'], 'subject': subject,
                'title': title, 'lines': lines, 'recovery': False, 'results': results,
                'severity': rule.get('severity'), 'alarm': (alarm or {}).get('id')}

    def _clear(self, rule: Dict[str, Any], subject: str, title: str,
               lines: List[str], now: float, value: Any = None) -> List[Dict[str, Any]]:
        state = self._state_for(rule, subject)
        was_latched = bool(state.get('latched'))
        state.update({'latched': False, 'since': None, 'value': value})
        if was_latched:
            self._end_alarm(rule['id'], subject, now)
        if not (was_latched and self.notify_recovery):
            return []
        results = self._notify(rule, 'cleared', subject, title, lines, value, None,
                               record_as='recovery')
        return [{'rule': rule['id'], 'type': rule['type'], 'subject': subject,
                 'title': title, 'lines': lines, 'recovery': True, 'results': results,
                 'severity': rule.get('severity')}]

    # --- board failure (pushed in by the board monitor), run problems -----------
    def board_failure(self, board_id: str, failure_type: str,
                      run_number: Optional[int] = None,
                      extra_lines: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """A board raised its FAIL flag: tell whoever asked to hear about it.

        Called by the board monitor on the OK -> failed edge. Each rule fires once
        per board per run (the latch is cleared by reset_run_state at run start).
        """
        lines = [f"Board {board_id}: {failure_type}", self._run_line_of(run_number),
                 'The data from that point may be incomplete.'] + list(extra_lines or [])
        # Nobody asked to be told: a board raising its FAIL flag is the event
        # this whole system exists for, and the history keeps it all the same.
        return self._pushed(BOARD_FAILURE, str(board_id), lines, failure_type, 'Board failure', run_number)

    def run_problem(self, subject: str, text: str, run_number: Optional[int] = None,
                    extra_lines: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Something left a run or the boards in a state nobody chose (a stop
        that did not stop them, files not written): under the Run problem
        rules, the problem in the message, once per subject until acknowledged."""
        lines = [subject, text, self._run_line_of(run_number)] + list(extra_lines or [])
        return self._pushed(RUN_PROBLEM, subject, lines, text, subject, run_number)

    def _run_line_of(self, run_number: Optional[int]) -> str:
        return (f"During run {run_number}" if run_number is not None
                else self._run_line(bool(self.sources.is_running())))

    def _pushed(self, kind: str, subject: str, lines: List[str], value: Any, unheard: str,
                run: Optional[int]) -> List[Dict[str, Any]]:
        now = self.clock()
        with self._lock:
            rules = [r for r in self.rules if r['enabled'] and r['type'] == kind]
        sent = []
        for rule in rules:
            if not self._state_for(rule, subject)['latched']:
                alert = self._fire(rule, subject, rule['name'], lines, now, value, run)
                if alert:
                    sent.append(alert)
        if not rules:
            self._record_event('alert', f"{unheard} (no alert configured)", lines,
                               rule_id='', rule_type=kind, subject=subject, results={}, run=run)
        return sent

    def has_enabled_rule(self, kind: str) -> bool:
        with self._lock:
            return any(r['enabled'] and r['type'] == kind for r in self.rules)

    # --- a board that stops producing data ------------------------------------
    def _evaluate_stall(self, rule, now, running) -> List[Dict[str, Any]]:
        seconds = rule['params']['seconds']
        if not running:
            # Between runs there is nothing to produce: forget the watch, quietly.
            for state in self._subject_states(rule['id']):
                state.update({'latched': False, 'since': None, 'seen': None})
            return []
        diagnostics = self.sources.board_diagnostics() or {}
        sent = []
        if not diagnostics:
            # The run is active and the acquisition reports no board at all: the
            # whole readout has gone, not one board.
            state = self._state_for(rule, '')
            state['since'] = state.get('since') or now
            missing_for = now - float(state['since'])
            if missing_for >= seconds and not state['latched']:
                alert = self._fire(
                    rule, '', 'No board is producing data',
                    [f"A run is active but no board has reported a counter for "
                     f"{int(missing_for)} s",
                     self._run_line(running),
                     'The acquisition may have stopped without stopping the run — '
                     'check the DAQ and server.log.'],
                    now, None)
                if alert:
                    sent.append(alert)
            return sent
        # The readout is back: clear the "no board at all" verdict.
        whole = self._state_for(rule, '')
        if whole.get('latched'):
            sent.extend(self._clear(
                rule, '', 'Boards are reporting again',
                ['The acquisition is reporting board counters again',
                 self._run_line(running)], now, None))
        else:
            whole['since'] = None
        for board_id, diag in diagnostics.items():
            buffers = diag.get('buffers_read')
            if buffers is None:
                # This caendaq build does not report the counter: say so rather
                # than leaving the board looking watched.
                state = self._state_for(rule, board_id)
                state['unmeasured_since'] = state.get('unmeasured_since') or now
                continue
            state = self._state_for(rule, board_id)
            state['value'] = buffers
            state['measured_at'] = now
            state['unmeasured_since'] = None
            if state.get('seen') != buffers:
                # Progress: note the new count and the moment we saw it move.
                previous = state.get('seen')
                state.update({'seen': buffers, 'since': now})
                if previous is not None and state['latched']:
                    sent.extend(self._clear(
                        rule, board_id, 'Board is producing data again',
                        [f"Board {board_id} is reading data blocks again "
                         f"({buffers} this run)", self._run_line(running)],
                        now, buffers))
                continue
            stalled_for = now - float(state.get('since') or now)
            if stalled_for >= seconds and not state['latched']:
                alert = self._fire(
                    rule, board_id, 'Board stopped producing data',
                    [f"Board {board_id} has read no new data block for "
                     f"{int(stalled_for)} s",
                     f"Data blocks this run: {buffers}",
                     self._run_line(running),
                     'The FAIL flag was not raised — check the board, the link '
                     'and the trigger.'],
                    now, buffers)
                if alert:
                    sent.append(alert)
        return sent

    # --- a value against a threshold ------------------------------------------
    def _evaluate_threshold(self, rule, now, running, value, label,
                            unit) -> List[Dict[str, Any]]:
        params = rule['params']
        if params.get('during_run_only') and not running:
            state = self._state_for(rule, '')
            state.update({'latched': False, 'since': None})
            return []
        if value is None:
            # Unknown: leave the verdict alone, but remember that we could not
            # measure, so the settings page can say "nothing to measure" instead
            # of showing this rule as healthy.
            state = self._state_for(rule, '')
            state['unmeasured_since'] = state.get('unmeasured_since') or now
            return []
        state = self._state_for(rule, '')
        state['value'] = value
        state['measured_at'] = now
        state['unmeasured_since'] = None
        threshold, comparison = params['threshold'], params['comparison']
        breached = value < threshold if comparison == 'below' else value > threshold
        shown = f"{value:g}{(' ' + unit) if unit else ''}"
        limit = f"{threshold:g}{(' ' + unit) if unit else ''}"

        if not breached:
            return self._clear(
                rule, '', f"{rule['name']} is back in range",
                [f"{label} is {shown} ({'above' if comparison == 'below' else 'below'} "
                 f"{limit} again)", self._run_line(running)], now, value)
        if state['since'] is None:
            state['since'] = now
        held_for = now - float(state['since'])
        if held_for < params['seconds'] or state['latched']:
            return []
        lines = [f"{label} is {shown}, {comparison} {limit}"]
        if params['seconds']:
            lines.append(f"It has been {comparison} the limit for {int(held_for)} s")
        lines.append(self._run_line(running))
        alert = self._fire(rule, '', rule['name'], lines, now, value)
        return [alert] if alert else []

    # ------------------------------------------------------------------- watcher
    def is_watching(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, interval: float = DEFAULT_TICK_S) -> None:
        # A thread that is still alive but told to stop is not watching: starting
        # used to no-op here and report success, leaving nothing evaluating rules.
        if self.is_watching() and not self._stop.is_set():
            return
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                self.logger.warning("The previous alert watcher is still finishing a "
                                    "pass; starting a new one alongside it")
        # A new event for the new thread: an old one still finishing a pass
        # keeps its own (set) event and ends, rather than seeing a cleared
        # shared one and watching on beside the new thread.
        self._stop.set()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch, args=(interval, self._stop),
                                       name='alert-watcher', daemon=True)
        self._thread.start()
        self.logger.info(f"Alert watcher started ({len(self.rules)} rule(s))")

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                # Say so: a pass stuck in a 10 s send is not "stopped".
                self.logger.warning("The alert watcher is still finishing a pass; it "
                                    "will stop when that returns")
                return
        self.logger.info("Alert watcher stopped")

    def _watch(self, interval: float, stop: Optional[threading.Event] = None) -> None:
        stop = stop or self._stop
        while not stop.is_set():
            try:
                self.evaluate()
            except Exception as e:
                self.logger.error(f"Alert watcher pass failed: {e}")
            if stop.wait(interval):
                break


_manager: Optional[AlertManager] = None


def get_alert_manager() -> AlertManager:
    """Get or create the process-wide alert manager."""
    global _manager
    if _manager is None:
        _manager = AlertManager()
    return _manager
