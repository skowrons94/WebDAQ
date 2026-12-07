"""
Alarms — what is wrong now, who has seen it, and what was wrong before.

A message says that something happened; it does not say whether it is still
happening, or whether anyone on shift has taken it up. So next to the list of
messages (alert_log.py) each alarm is kept here as a thing with a state:

    active         its rule's condition holds and nobody has answered
    acknowledged   someone on shift has taken it (who, when, an optional
                   comment). The repeats stop; the alarm stays on the page
                   until its condition is gone.
    cleared        over. Kept in the history with when it started, when it
                   ended, and who acknowledged it — or that nobody did.

One JSON file in the experiment (conf/alarms.json), written whole and
atomically, capped at the most recent cleared alarms. It survives a restart of
the server: an alarm that was acknowledged before the restart is still
acknowledged after it, and is not announced a second time.

Nothing here may raise into the watcher: an alarm that cannot be written down
is still raised.
"""

import json
import logging
import os
import threading
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

_FILE = 'conf/alarms.json'

ACTIVE = 'active'
ACKNOWLEDGED = 'acknowledged'
CLEARED = 'cleared'

# Enough for weeks of an ordinary experiment; the oldest go first.
MAX_HISTORY = 300
MAX_COMMENT = 500


def _clock_time(moment: Optional[float], reference: Optional[float] = None) -> str:
    """14:02, with the date when it is not the day of `reference`."""
    if moment is None:
        return ''
    when = datetime.fromtimestamp(float(moment))
    if reference is not None and datetime.fromtimestamp(float(reference)).date() == when.date():
        return when.strftime('%H:%M')
    return when.strftime('%Y-%m-%d %H:%M')


def story(alarm: Dict[str, Any]) -> str:
    """'started 14:02, acknowledged by ana at 14:05, cleared 14:09' — an
    alarm's life in one line."""
    started = alarm.get('started_at')
    # The entry it is written into carries the date; later times get one of
    # their own only when the alarm lasted past midnight.
    parts = [f"started {_clock_time(started, started)}"]
    if alarm.get('acknowledged_by'):
        parts.append(f"acknowledged by {alarm['acknowledged_by']} at "
                     f"{_clock_time(alarm.get('acknowledged_at'), started)}")
    if alarm.get('cleared_at') is not None:
        ended = f"cleared {_clock_time(alarm['cleared_at'], started)}"
        if alarm.get('clear_reason'):
            ended += f" ({alarm['clear_reason']})"
        parts.append(ended)
        if not alarm.get('acknowledged_by'):
            parts.append('not acknowledged by anyone')
    else:
        parts.append('still active')
    if alarm.get('flaps'):
        parts.append(f"came back {alarm['flaps']} time{'s' if alarm['flaps'] != 1 else ''} within minutes of clearing")
    return ', '.join(parts)


def logbook_text(alarm: Dict[str, Any]) -> Tuple[str, str]:
    """(subject, text) of the alarm's logbook entry, as it stands now."""
    subject = f"Alarm: {alarm.get('title') or alarm.get('rule_name') or 'alarm'}"
    lines = [str(line) for line in alarm.get('lines') or [] if line]
    lines.append('')
    # The subject is the entry's title: the story starts without it.
    told = story(alarm)
    lines.append(f"{told[:1].upper()}{told[1:]}.")
    if alarm.get('comment'):
        lines.append(f"Comment: {alarm['comment']}")
    if alarm.get('action'):
        lines.append(alarm['action'])
    run = alarm.get('run_number')
    named = run is not None and f"run {run}" in '\n'.join(lines).lower()
    lines.append(f"Severity: {alarm.get('severity', '')}."
                 + (f" Run {run}." if run is not None and not named else ''))
    return subject, '\n'.join(lines)



# An alarm that comes back this soon after it cleared is the same alarm again.
FLAP_WINDOW_S = 600.0

class AlarmStore:
    def __init__(self, path: str = _FILE, max_history: int = MAX_HISTORY):
        self.path = path
        self.max_history = max_history
        self._lock = threading.RLock()
        self.open: List[Dict[str, Any]] = []        # active or acknowledged
        self.history: List[Dict[str, Any]] = []     # cleared, oldest first
        self._load()

    # ------------------------------------------------------------------ storage
    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            # Cut short by a crash: set aside, the last good copy restored
            # (utils/conf_files.py), and reported on the System page.
            from ..utils import conf_files
            stored = conf_files.load_json(
                self.path, {'alarms': []}, what='the alarms',
                validate=lambda d: None if isinstance(d, dict) else 'not an object')
            alarms = [a for a in (stored.get('alarms') or []) if isinstance(a, dict) and a.get('id')]
            self.open = [a for a in alarms if a.get('state') in (ACTIVE, ACKNOWLEDGED)]
            self.history = [a for a in alarms if a.get('state') == CLEARED][-self.max_history:]
        except Exception as e:
            # Losing the list of past alarms is not worth losing the watcher.
            logger.error(f'Could not read the alarms ({self.path}): {e}')
            self.open, self.history = [], []

    def _save(self) -> None:
        try:
            from ..utils import conf_files
            conf_files.save_json(self.path, {'alarms': self.history + self.open}, indent=2)
        except Exception as e:
            logger.error(f'Could not save the alarms: {e}')

    # -------------------------------------------------------------------- reads
    def find_open(self, rule_id: str, subject: str = '') -> Optional[Dict[str, Any]]:
        with self._lock:
            for alarm in self.open:
                if alarm['rule_id'] == rule_id and alarm.get('subject', '') == subject:
                    return alarm
        return None

    def get(self, alarm_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            for alarm in self.open + self.history:
                if alarm['id'] == alarm_id:
                    return dict(alarm)
        return None

    def list_open(self) -> List[Dict[str, Any]]:
        """Still on: the gravest first, then the newest."""
        rank = {'critical': 0, 'warning': 1, 'info': 2}
        with self._lock:
            alarms = [dict(a) for a in self.open]
        return sorted(alarms, key=lambda a: (rank.get(a.get('severity'), 3), -float(a.get('started_at') or 0)))

    def list_history(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Over: the most recently ended first."""
        with self._lock:
            return [dict(a) for a in reversed(self.history[-max(1, limit):])]

    # ------------------------------------------------------------------- writes
    def raise_alarm(self, rule: Dict[str, Any], subject: str, title: str, lines: List[str],
                    severity: str, now: float, value: Any = None,
                    run_number: Optional[int] = None, notified: bool = True) -> Dict[str, Any]:
        """A rule's condition holds: a new alarm, or the one already on."""
        with self._lock:
            existing = self.find_open(rule['id'], subject)
            if existing is not None:
                existing.update({'value': value, 'title': title, 'lines': list(lines)})
                self._save()
                return dict(existing)
            # A condition flapping around its threshold comes back within
            # minutes: the same alarm (and its one logbook entry) is reopened
            # and counts the returns, rather than a new one each time.
            recent = next((a for a in reversed(self.history)
                           if a.get('rule_id') == rule['id'] and a.get('subject') == subject), None)
            # Only the same alarm comes back: same run (a new run's alarm must
            # set off its own actions, e.g. stop that run) and same severity.
            if recent is not None and recent.get('cleared_at') is not None \
                    and float(now) - float(recent['cleared_at']) <= FLAP_WINDOW_S \
                    and recent.get('run_number') == run_number and recent.get('severity') == severity:
                self.history.remove(recent)
                recent.update({'value': value, 'title': title, 'lines': list(lines),
                               'state': ACTIVE, 'cleared_at': None, 'clear_reason': '',
                               'acknowledged_at': None, 'acknowledged_by': None,
                               'flaps': int(recent.get('flaps') or 0) + 1,
                               # A reminder counts from this return, not from before it cleared.
                               'last_notified_at': float(now) if notified else recent.get('last_notified_at'),
                               'notifications': int(recent.get('notifications') or 0) + (1 if notified else 0)})
                self.open.append(recent)
                self._save()
                return dict(recent, reopened=True)
            alarm = {
                'id': uuid.uuid4().hex[:12],
                'rule_id': rule['id'], 'rule_type': rule.get('type', ''),
                'rule_name': rule.get('name', ''),
                'subject': subject, 'severity': severity,
                'title': title, 'lines': list(lines), 'value': value,
                'run_number': run_number,
                'state': ACTIVE,
                'started_at': float(now),
                'acknowledged_at': None, 'acknowledged_by': None, 'comment': '',
                'cleared_at': None, 'clear_reason': '',
                'last_notified_at': float(now) if notified else None,
                'notifications': 1 if notified else 0,
                'logbook_entry': None, 'action': '',
            }
            self.open.append(alarm)
            self._save()
            return dict(alarm)

    def update(self, alarm_id: str, **fields) -> Optional[Dict[str, Any]]:
        with self._lock:
            for alarm in self.open + self.history:
                if alarm['id'] == alarm_id:
                    alarm.update(fields)
                    self._save()
                    return dict(alarm)
        return None

    def acknowledge(self, alarm_id: str, by: str, now: float, comment: str = '') -> Optional[Dict[str, Any]]:
        """Someone takes it. Answers the alarm, or None when it is not on any more."""
        with self._lock:
            for alarm in self.open:
                if alarm['id'] != alarm_id:
                    continue
                if alarm['state'] == ACTIVE:
                    alarm.update({'state': ACKNOWLEDGED, 'acknowledged_at': float(now),
                                  'acknowledged_by': by})
                # A second person may add what they know; the first name stays.
                if comment:
                    alarm['comment'] = comment[:MAX_COMMENT]
                self._save()
                return dict(alarm)
        return None

    def clear(self, rule_id: str, subject: str, now: float, reason: str = '') -> Optional[Dict[str, Any]]:
        with self._lock:
            alarm = self.find_open(rule_id, subject)
            if alarm is None:
                return None
            self.open.remove(alarm)
            # Who acknowledged it stays; what it was is now "cleared".
            alarm.update({'state': CLEARED, 'cleared_at': float(now), 'clear_reason': reason})
            self.history.append(alarm)
            if len(self.history) > self.max_history:
                del self.history[:len(self.history) - self.max_history]
            self._save()
            return dict(alarm)

    def clear_history(self) -> int:
        with self._lock:
            removed = len(self.history)
            self.history = []
            self._save()
        return removed
