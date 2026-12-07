"""
Delivery — which alarm goes where, when, and what happens when it cannot.

A rule decides that something is wrong. Getting that to people is a second
question with its own answers, and they are the experiment's, kept in
conf/alert_delivery.json and edited under Settings → Notifications:

* **Routing.** Each transport (Telegram, Zulip, e-mail, webhook) takes the
  severities it is given: the chat can have everything, the mail only the
  critical ones.
* **Quiet hours.** Per transport, a time of day in which it stays silent —
  with critical alarms let through unless that, too, is switched off.
* **Mute.** One switch for "I know, I am working on it": for an hour, or until
  the run ends. It names who muted, and says so on every page. Alarms are
  still raised, shown and recorded while it is on; only the messages wait.
* **A flood guard.** A rule gone wrong can raise an alarm a minute. Past a
  number of messages per hour a transport gets no more, and then one line:
  "N more alarms were not sent".
* **Failures are shown, not thrown.** A transport that fails is counted; after
  a few failures in a row it is amber on the Alerts page with the reason.
  Nothing here raises into whoever asked for a message to be sent.

And the part that protects the acquisition: sending happens on a thread per
transport, fed through a bounded queue. The watcher that evaluates the rules
hands a message over and goes on; a mail server that takes fifteen seconds to
refuse a connection delays the next mail, not the next look at the boards.
(The tests, and anything else that hands this class its transports, send in
line so that what was sent can be asserted on the next line.)
"""

import json
import math
import logging
import os
import queue
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

_FILE = 'conf/alert_delivery.json'

SEVERITIES = ('info', 'warning', 'critical')
DEFAULT_MAX_PER_HOUR = 30
MAX_MAX_PER_HOUR = 1000
# In a row, before a transport is shown as failing.
DEFAULT_FAILURE_THRESHOLD = 3
MAX_MUTE_MINUTES = 7 * 24 * 60
_QUEUE_SIZE = 200
_HOUR = 3600.0

# Why a message was not handed to a transport, as the history shows it.
SKIP_MUTED = 'muted'
SKIP_QUIET = 'quiet hours'
SKIP_SEVERITY = 'not for this severity'
SKIP_FLOOD = 'too many messages this hour'
SKIP_OFF = 'switched off or not set up'
SKIP_NOBODY = 'nobody set for this severity'



def _clean_mute(raw: Any) -> Optional[Dict[str, Any]]:
    """A stored mute as the code expects it, or None (logged) when it is not one:
    a hand-edited file must not take every alarm page down."""
    if raw is None:
        return None
    try:
        if not isinstance(raw, dict):
            raise ValueError('not an object')
        until = raw.get('until')
        if until is not None:
            if isinstance(until, bool) or not isinstance(until, (int, float)) or not math.isfinite(until):
                raise ValueError(f'until is {until!r}')
            until = float(until)
        until_run_end = raw.get('until_run_end') is True
        if until is None and not until_run_end:
            raise ValueError('neither until nor until_run_end')
        run = raw.get('run_number')
        if run is not None and (isinstance(run, bool) or not isinstance(run, int)):
            run = None
        at = raw.get('at')
        return {'by': str(raw.get('by') or '')[:64],
                'at': float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
                'until': until, 'until_run_end': until_run_end,
                'run_number': run if until_run_end else None,
                'reason': ' '.join(str(raw.get('reason') or '').split())[:200]}
    except ValueError as e:
        logger.warning(f'Ignoring the stored mute ({e})')
        return None

class DeliveryError(ValueError):
    """A setting the person has to fix. The message is shown as it is."""


def _default_route() -> Dict[str, Any]:
    return {'severities': list(SEVERITIES),
            'quiet': {'enabled': False, 'start': '22:00', 'end': '07:00', 'except_critical': True},
            'max_per_hour': DEFAULT_MAX_PER_HOUR}


def parse_clock(text: Any, what: str) -> int:
    """'22:30' as minutes after midnight."""
    try:
        hours, minutes = str(text).strip().split(':')
        hours, minutes = int(hours), int(minutes)
    except (TypeError, ValueError):
        raise DeliveryError(f'{what} is a time of day, like 22:00.')
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise DeliveryError(f'{what} is a time of day, like 22:00.')
    return hours * 60 + minutes


def in_quiet_hours(quiet: Dict[str, Any], moment: float) -> bool:
    """Whether this moment (epoch seconds, read in the server's local time)
    lies in the quiet period. A period can pass midnight (22:00 to 07:00)."""
    if not quiet or not quiet.get('enabled'):
        return False
    try:
        start = parse_clock(quiet.get('start'), 'start')
        end = parse_clock(quiet.get('end'), 'end')
    except DeliveryError:
        return False
    local = datetime.fromtimestamp(moment)
    minute = local.hour * 60 + local.minute
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def clean_route(raw: Any, before: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    route = _default_route() if before is None else json.loads(json.dumps(before))
    if raw is None:
        return route
    if not isinstance(raw, dict):
        raise DeliveryError('The routing of a transport is an object.')
    if 'severities' in raw:
        chosen = raw['severities']
        if not isinstance(chosen, list) or any(s not in SEVERITIES for s in chosen):
            raise DeliveryError(f"The severities are a list of: {', '.join(SEVERITIES)}.")
        route['severities'] = [s for s in SEVERITIES if s in chosen]
    if 'quiet' in raw:
        quiet = raw['quiet']
        if not isinstance(quiet, dict):
            raise DeliveryError('The quiet hours are an object with a start and an end.')
        merged = dict(route['quiet'], **{k: quiet[k] for k in ('enabled', 'start', 'end', 'except_critical')
                                         if k in quiet})
        start = parse_clock(merged['start'], 'The start of the quiet hours')
        end = parse_clock(merged['end'], 'The end of the quiet hours')
        route['quiet'] = {'enabled': bool(merged['enabled']),
                          'start': f'{start // 60:02d}:{start % 60:02d}',
                          'end': f'{end // 60:02d}:{end % 60:02d}',
                          'except_critical': bool(merged['except_critical'])}
    if 'max_per_hour' in raw:
        value = raw['max_per_hour']
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value \
                or not 1 <= value <= MAX_MAX_PER_HOUR:
            raise DeliveryError(f'The most messages per hour is a whole number, 1 to {MAX_MAX_PER_HOUR}.')
        route['max_per_hour'] = int(value)
    return route


class Delivery:
    def __init__(self, transports: Callable[[], Dict[str, Any]], clock: Callable[[], float] = time.time,
                 path: str = _FILE, inline: bool = False):
        self._transports = transports
        self.clock = clock
        self.path = path
        self.inline = inline
        self._lock = threading.RLock()
        self.routes: Dict[str, Dict[str, Any]] = {}
        self.mute: Optional[Dict[str, Any]] = None
        self.logbook = True
        self.failure_threshold = DEFAULT_FAILURE_THRESHOLD
        # Per transport: when messages went out (for the flood guard), how
        # many were held back, and how the last attempts went.
        self._sent_at: Dict[str, List[float]] = {}
        self._suppressed: Dict[str, int] = {}
        self._health: Dict[str, Dict[str, Any]] = {}
        self._queues: Dict[str, 'queue.Queue'] = {}
        self._load()

    # ------------------------------------------------------------------ settings
    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            # Cut short by a crash: set aside, the last good copy restored
            # (utils/conf_files.py), and reported on the System page.
            from ..utils import conf_files
            stored = conf_files.load_json(
                self.path, {}, what='the alert routing and mute',
                validate=lambda d: None if isinstance(d, dict) else 'not an object')
            for name, raw in (stored.get('transports') or {}).items():
                try:
                    self.routes[str(name)] = clean_route(raw)
                except Exception as e:  # one odd route must not cost the others
                    logger.error(f'Ignoring the routing of {name}: {e}')
            self.mute = _clean_mute(stored.get('mute'))
            self.logbook = stored.get('logbook', True) is not False
            try:
                self.failure_threshold = max(1, int(stored.get('failure_threshold', DEFAULT_FAILURE_THRESHOLD)))
            except (TypeError, ValueError):
                self.failure_threshold = DEFAULT_FAILURE_THRESHOLD
        except Exception as e:
            logger.error(f'Error loading the delivery settings: {e}')

    def _save(self) -> None:
        try:
            from ..utils import conf_files
            conf_files.save_json(self.path, {'transports': self.routes, 'mute': self.mute, 'logbook': self.logbook,
                                             'failure_threshold': self.failure_threshold}, indent=4)
        except Exception as e:
            logger.error(f'Error saving the delivery settings: {e}')

    def route(self, name: str) -> Dict[str, Any]:
        with self._lock:
            return self.routes.get(name) or _default_route()

    def get_settings(self) -> Dict[str, Any]:
        with self._lock:
            names = list(self._transports().keys())
            return {'transports': {name: self.route(name) for name in names},
                    'logbook': self.logbook, 'failure_threshold': self.failure_threshold}

    def set_settings(self, data: Dict[str, Any]) -> None:
        with self._lock:
            routes = dict(self.routes)
            if data.get('transports') is not None:
                if not isinstance(data['transports'], dict):
                    raise DeliveryError('The routing is given per transport.')
                known = self._transports()
                for name, raw in data['transports'].items():
                    if name not in known:
                        raise DeliveryError(f"Unknown transport {str(name)[:40]!r}. Known: {', '.join(known)}.")
                    routes[name] = clean_route(raw, routes.get(name))
            logbook = self.logbook
            if data.get('logbook') is not None:
                if not isinstance(data['logbook'], bool):
                    raise DeliveryError('"logbook" is true or false.')
                logbook = data['logbook']
            self.routes, self.logbook = routes, logbook
            self._save()

    # ---------------------------------------------------------------------- mute
    def set_mute(self, by: str, minutes: Optional[float] = None, until_run_end: bool = False,
                 run_number: Optional[int] = None, reason: str = '') -> Dict[str, Any]:
        now = self.clock()
        if until_run_end:
            until = None
        else:
            if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) \
                    or not 1 <= minutes <= MAX_MUTE_MINUTES:
                raise DeliveryError('Mute for a number of minutes (at most a week), or until the run ends.')
            until = now + float(minutes) * 60.0
        with self._lock:
            self.mute = {'by': by, 'at': now, 'until': until, 'until_run_end': bool(until_run_end),
                         'run_number': run_number if until_run_end else None,
                         'reason': ' '.join(str(reason or '').split())[:200]}
            self._save()
            return dict(self.mute)

    def unmute(self) -> bool:
        with self._lock:
            was = self.mute is not None
            self.mute = None
            if was:
                self._save()
            return was

    def mute_state(self, running: Optional[bool] = None, run_number: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The mute, or None; ended here when its time is up or its run is over."""
        with self._lock:
            mute = self.mute
            if mute is None:
                return None
            over = False
            if mute.get('until') is not None:
                over = self.clock() >= float(mute['until'])
            elif mute.get('until_run_end') and running is not None:
                over = (not running) or (mute.get('run_number') is not None and run_number is not None
                                         and run_number != mute['run_number'])
            if over:
                self.mute = None
                self._save()
                logger.info('The mute of the alarm messages has ended')
                return None
            return dict(mute)

    # ------------------------------------------------------------------- health
    def _health_of(self, name: str) -> Dict[str, Any]:
        return self._health.setdefault(name, {'failures': 0, 'last_error': '', 'last_failure_at': None,
                                              'last_success_at': None, 'total_failures': 0})

    def note(self, name: str, ok: bool, error: str = '') -> None:
        """How an attempt went (also called for "send a test")."""
        with self._lock:
            health = self._health_of(name)
            if ok:
                health.update({'failures': 0, 'last_error': '', 'last_success_at': self.clock()})
            else:
                health['failures'] += 1
                health['total_failures'] += 1
                health.update({'last_error': error or 'the message was not delivered',
                               'last_failure_at': self.clock()})

    def health(self) -> Dict[str, Dict[str, Any]]:
        now = self.clock()
        with self._lock:
            out = {}
            for name in self._transports():
                health = dict(self._health_of(name))
                health['failing'] = health['failures'] >= self.failure_threshold
                health['sent_last_hour'] = len([t for t in self._sent_at.get(name, []) if now - t < _HOUR])
                health['suppressed'] = self._suppressed.get(name, 0)
                waiting = self._queues.get(name)
                health['waiting'] = waiting.qsize() if waiting is not None else 0
                out[name] = health
            return out

    # ----------------------------------------------------------------- deciding
    @staticmethod
    def _ready(transport: Any) -> bool:
        if getattr(transport, 'enabled', True) is False:
            return False
        configured = getattr(transport, 'is_configured', None)
        try:
            return True if configured is None else bool(configured())
        except Exception:
            return False

    def _budget_left(self, name: str, now: float) -> bool:
        sent = [t for t in self._sent_at.get(name, []) if now - t < _HOUR]
        self._sent_at[name] = sent
        return len(sent) < self.route(name)['max_per_hour']

    def decide(self, name: str, transport: Any, severity: str, now: float, muted: bool) -> Optional[str]:
        """Why this message does not go to this transport, or None when it does."""
        if not self._ready(transport):
            return SKIP_OFF
        route = self.route(name)
        if severity not in route['severities']:
            return SKIP_SEVERITY
        if muted:
            return SKIP_MUTED
        if in_quiet_hours(route['quiet'], now) and not (severity == 'critical'
                                                         and route['quiet'].get('except_critical', True)):
            return SKIP_QUIET
        with self._lock:
            if not self._budget_left(name, now):
                self._suppressed[name] = self._suppressed.get(name, 0) + 1
                return SKIP_FLOOD
            self._sent_at[name].append(now)
        return None

    # ------------------------------------------------------------------ sending
    def _call(self, name: str, transport: Any, alert: Dict[str, Any]) -> Optional[bool]:
        """Hand one message to one transport. Never raises."""
        try:
            if hasattr(transport, 'send_alert'):
                result = transport.send_alert(alert)
            else:
                if hasattr(transport, 'format'):
                    message = transport.format(alert['title'], alert.get('lines') or [])
                else:
                    message = alert['title'] + '\n\n' + '\n'.join(alert.get('lines') or [])
                result = bool(transport.send_message(message))
            error = '' if result else str(getattr(transport, 'last_error', '') or '')
        except Exception as e:
            logger.error(f'Alert via {name} failed: {e}')
            result, error = False, str(e)[:300]
        if result is None:
            return None
        self.note(name, bool(result), error)
        return bool(result)

    def _worker(self, name: str, jobs: 'queue.Queue') -> None:
        while True:
            transport, alert, done = jobs.get()
            try:
                result = self._call(name, transport, alert)
                if done is not None:
                    done(name, result)
            except Exception as e:      # the thread must outlive any one message
                logger.error(f'Delivery through {name} failed: {e}')
            finally:
                jobs.task_done()

    def _queue(self, name: str) -> 'queue.Queue':
        with self._lock:
            jobs = self._queues.get(name)
            if jobs is None:
                jobs = self._queues[name] = queue.Queue(maxsize=_QUEUE_SIZE)
                threading.Thread(target=self._worker, args=(name, jobs),
                                 name=f'alert-delivery-{name}', daemon=True).start()
            return jobs

    def _hand_over(self, name: str, transport: Any, alert: Dict[str, Any],
                   done: Optional[Callable[[str, Optional[bool]], None]]) -> Optional[bool]:
        if self.inline:
            result = self._call(name, transport, alert)
            if done is not None:
                done(name, result)
            return result
        try:
            self._queue(name).put_nowait((transport, alert, done))
        except queue.Full:
            # The transport is far behind (a mail server timing out on every
            # message): say so once per message instead of growing without end.
            self.note(name, False, 'too many messages are waiting to be sent')
            if done is not None:
                done(name, False)
            return False
        return None

    def send(self, names: List[str], alert: Dict[str, Any],
             done: Optional[Callable[[str, Optional[bool]], None]] = None,
             muted: bool = False) -> Tuple[Dict[str, bool], Dict[str, str]]:
        """
        Send one message to these transports, each according to its routing.

        Answers (results, skipped): `results` is what is known already — in
        line, everything; with the queues, only what was refused outright —
        and `skipped` the reason for each transport that was not asked.
        `done(name, ok)` is called once per transport that was asked, from
        its thread, when the attempt (retries included) is over.
        """
        now = self.clock()
        severity = alert.get('severity') if alert.get('severity') in SEVERITIES else 'critical'
        transports = self._transports()
        results: Dict[str, bool] = {}
        skipped: Dict[str, str] = {}
        for name in names:
            transport = transports.get(name)
            if transport is None:
                continue
            try:
                reason = self.decide(name, transport, severity, now, muted)
                if reason is not None:
                    skipped[name] = reason
                    if reason == SKIP_OFF:
                        # As before routing existed: a destination that is off
                        # is a destination the alarm did not reach.
                        results[name] = False
                    continue
                result = self._hand_over(name, transport, alert, done)
                if result is not None:
                    results[name] = result
                elif self.inline:
                    skipped[name] = SKIP_NOBODY
            except Exception as e:
                logger.error(f'Alert via {name} failed: {e}')
                results[name] = False
        return results, skipped

    def tick(self) -> None:
        """Called by the watcher on every pass: once a transport may send
        again, tell it how much it was spared."""
        now = self.clock()
        with self._lock:
            pending = {name: count for name, count in self._suppressed.items() if count}
        if not pending:
            return
        transports = self._transports()
        for name, count in pending.items():
            transport = transports.get(name)
            if transport is None or not self._ready(transport):
                with self._lock:
                    self._suppressed[name] = 0
                continue
            with self._lock:
                if not self._budget_left(name, now):
                    continue
                self._sent_at[name].append(now)
                self._suppressed[name] = 0
            limit = self.route(name)['max_per_hour']
            self._hand_over(name, transport, {
                'kind': 'notice', 'severity': 'warning', 'at': now,
                'title': f"{count} more alarm{'' if count == 1 else 's'} not sent",
                'lines': [f"More than {limit} messages in an hour were due here, so {count} "
                          f"{'was' if count == 1 else 'were'} held back.",
                          'They are all in the history on the Alerts page.'],
            }, None)

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """For tests and shutdown: until the queues are empty."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                queues = list(self._queues.values())
            if all(q.unfinished_tasks == 0 for q in queues):
                return True
            time.sleep(0.01)
        return False
