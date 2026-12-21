"""
Trips: what WebDAQ does by itself when the vacuum breaks.

A chassis's setup may carry "protect" rules, each a command and the
conditions that fire it:

    "protect": [{"action": "cryo_valve_off",
                 "when": [{"device": "Maxi Gauge", "reading": "p1", "above": 0.01},
                          {"device": "Cryopump", "reading": "t2", "above": 20}],
                 "lost_s": 10, "message": "The cryopump is protected from the beamline."}]

The rule fires when any condition holds, or when one cannot be told (a
gauge silent, off or in error) for `lost_s` seconds. It is checked every
second by the server, page open or not.

Only one way: the command must release a relay (the "off" of an output, or
the "on" of an inverted one), so a trip only ever closes valves and puts
the chassis towards the state it has without power. It is sent once when
the output is not already there, again if the relay is found energised, and
it bypasses the interlocks and the typed confirmation (closing is always
allowed). A read only chassis is not written: the trip is announced.

A trip latches: the output's other commands are refused until a person
acknowledges it, which they may only do once its conditions no longer hold.
Every trip is announced (alerts, the log, the audit log) and shown on the
Interlocks tab.
"""

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import interlocks

logger = logging.getLogger(__name__)

CHECK_S = 1.0           # how often the rules are checked
RESEND_S = 10.0         # a release found undone is sent again after this
DEFAULT_LOST_S = 10.0


def safe_actions(outputs: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The command of each output that releases its relay -> the output."""
    return {f"{o['id']}_{'on' if o.get('invert') else 'off'}": o for o in outputs}


def check_protect(raw: Any, outputs: List[Dict[str, Any]], states: set, numbers: set) -> List[Dict[str, Any]]:
    """The trips of a chassis, checked and cleaned; ValueError says what is wrong."""
    raw = raw or []
    if not isinstance(raw, list):
        raise ValueError('protect is a list.')
    safe = safe_actions(outputs)
    out = []
    for r in raw:
        if not isinstance(r, dict) or r.get('action') not in safe:
            action = str((r or {}).get('action') if isinstance(r, dict) else r)[:40]
            raise ValueError(f'protect: "{action}" is not a command that releases a relay '
                             f'(one of {", ".join(sorted(safe)) or "none"}): a trip only closes.')
        if any(isinstance(c, dict) and 'run' in c for c in (r.get('when') or [])):
            raise ValueError(f'protect of {r["action"]}: a trip watches readings, not the run.')
        checked = interlocks.check_requires([{'action': r['action'], 'when': r.get('when'), 'message': r.get('message')}],
                                            {r['action']}, states, numbers)[0]
        lost = r.get('lost_s', DEFAULT_LOST_S)
        if isinstance(lost, bool) or not isinstance(lost, (int, float)) or not (lost == 0 or 1 <= lost <= 600):
            raise ValueError(f'protect of {r["action"]}: lost_s is 0 (a lost reading is announced, nothing '
                             f'closed) or from 1 to 600 seconds.')
        out.append(dict(checked, lost_s=float(lost)))
    return out


class Guard:
    """The trips of every chassis, checked by a thread of the manager."""

    def __init__(self, manager, clock=time.monotonic):
        self.m = manager
        self.clock = clock
        self.lock = threading.RLock()
        # (device id, rule index, action) -> what is known of that trip.
        self.state: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
        self.stop = threading.Event()
        self.thread: Optional[threading.Thread] = None

    # ── Running ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name='slowcontrol-guard', daemon=True)
        self.thread.start()

    def halt(self) -> None:
        self.stop.set()

    def _loop(self) -> None:
        while not self.stop.wait(CHECK_S):
            try:
                self.check_all()
            except Exception:
                logger.exception('slow control: the trips could not be checked')

    def rules(self, device: Dict[str, Any]) -> List[Dict[str, Any]]:
        return list((device.get('config') or {}).get('protect') or [])

    def check_all(self) -> None:
        with self.m.lock:
            devices = [d for d in self.m.devices if self.rules(d)]
        alive = set()
        for device in devices:
            for n, rule in enumerate(self.rules(device)):
                key = (device['id'], n, rule['action'])
                alive.add(key)
                if device['enabled']:
                    self._check(device, key, rule)
        with self.lock:
            # A rule removed or changed leaves its old state behind: forgotten.
            for key in [k for k in self.state if k not in alive]:
                del self.state[key]

    # ── One rule ────────────────────────────────────────────────────────────
    def _check(self, device: Dict[str, Any], key, rule: Dict[str, Any]) -> None:
        now = self.clock()
        why = self._danger(device, key, rule, now)
        with self.lock:
            st = self.state.setdefault(key, _fresh())
            st['now'] = why
            tripped = st['tripped']
        if why and not tripped:
            if self._safe_already(device, rule):
                return                  # nothing to close: not a trip
            with self.lock:
                st.update(tripped=True, at=time.time(), why=why, sent_at=None, failed=None, confirmed=False)
            self._announce(device, rule, f"{self._target(device, rule)} tripped: {why}")
            self._send(device, key, rule)
            return
        if tripped:
            self._follow_up(device, key, rule, st, now)

    def _danger(self, device, key, rule, now) -> Optional[str]:
        """Why the rule fires now, or None."""
        unknown = None
        for c in rule['when']:
            h = interlocks.holds(self.m, device, c)
            if h is True:
                with self.lock:
                    self.state.setdefault(key, _fresh())['unknown_since'] = None
                return interlocks._text(self.m, device, c) + f' (now {interlocks._now(self.m, device, c)})'
            if h is None and unknown is None:
                unknown = c
        with self.lock:
            st = self.state.setdefault(key, _fresh())
            if unknown is None:
                st['unknown_since'] = None
                st['lost_told'] = False
                return None
            if st['unknown_since'] is None:
                st['unknown_since'] = now
            waited = now - st['unknown_since']
            if not rule['lost_s']:
                # Lost: announced once (after the usual 10 s), nothing closed.
                if waited >= DEFAULT_LOST_S and not st.get('lost_told'):
                    st['lost_told'] = True
                    told = True
                else:
                    told = False
            elif waited < rule['lost_s']:
                return None
            else:
                told = None
        if told is not None:
            if told:
                self._announce(device, rule, f"{self._target(device, rule)}: watched reading lost "
                                             f"({interlocks._text(self.m, device, unknown)}): nothing closed")
            return None
        return (f"{interlocks._text(self.m, device, unknown)}: not known for {rule['lost_s']:g} s "
                f"({interlocks._now(self.m, device, unknown)})")

    def _output(self, device, rule) -> Optional[Dict[str, Any]]:
        outputs = (device.get('config') or {}).get('outputs') or []
        return safe_actions(outputs).get(rule['action'])

    def _target(self, device, rule) -> str:
        o = self._output(device, rule)
        return f"{device['label']}: {o['label'] if o else rule['action']}"

    def _safe_word(self, o: Dict[str, Any]) -> str:
        """What the output reads once released: "Closed" for a valve with switches."""
        from .ni_cdaq import _state_word
        released_is_on = bool(o.get('invert'))
        if o.get('feedback'):
            return 'Open' if released_is_on else 'Closed'
        return _state_word(o['on'] if released_is_on else o['off'])

    def _safe_already(self, device, rule) -> bool:
        """The output reads as released (switches or relay read back)."""
        o = self._output(device, rule)
        if o is None:
            return False
        with self.m.lock:
            rt = self.m.runtime.get(device['id'])
            v = rt.values.get(o['id']) if rt else None
        return bool(v) and v.get('status') == 'ok' and str(v.get('value')) == self._safe_word(o)

    def _send(self, device, key, rule) -> None:
        o = self._output(device, rule)
        try:
            result = self.m.act(device['id'], rule['action'], {}, who='protection', protective=True)
            ok, message = bool(result.get('ok')), result.get('message') or ''
        except Exception as e:
            ok, message = False, str(e)
        with self.lock:
            st = self.state.setdefault(key, _fresh())
            st['sent_at'] = self.clock()
            st['sent'] = ok
            st['message'] = message
        if not ok:
            self._announce(device, rule, f"{self._target(device, rule)}: the trip could not be sent ({message})")
        logger.warning(f"slow control: trip {self._target(device, rule)}: {'sent' if ok else 'NOT sent'} ({message})")

    def _follow_up(self, device, key, rule, st, now) -> None:
        o = self._output(device, rule)
        if o is None:
            return
        safe = self._safe_already(device, rule)
        with self.lock:
            sent_at, confirmed, failed = st.get('sent_at'), st.get('confirmed'), st.get('failed')
        if safe:
            with self.lock:
                st['confirmed'] = True
            return
        # Not released yet: after the valve's travel it is announced once, and
        # the release sent again every RESEND_S (a relay found energised, or a
        # send that failed, a chassis that was silent).
        travel = float(o.get('travel_s') or 0) + 2 * CHECK_S
        if sent_at is not None and now - sent_at >= travel and not failed and not confirmed:
            with self.lock:
                st['failed'] = time.time()
            self._announce(device, rule, f"{self._target(device, rule)} did not reach {self._safe_word(o).lower()} "
                                         f"after the trip.")
        if sent_at is None or now - sent_at >= RESEND_S:
            self._send(device, key, rule)

    def _announce(self, device, rule, text: str) -> None:
        logger.error(f'slow control: {text}')
        lines = [rule['message']] if rule.get('message') else []
        try:
            from ...services import audit
            audit.record('slow_control.trip', text, user='protection', kind='settings',
                         details={'device': device['label'], 'action': rule['action']})
        except Exception:
            logger.warning('slow control: the trip is not in the audit log', exc_info=True)
        try:
            # Through the alerts' own delivery (alerting.py is not grown for it):
            # every destination that can deliver now, kept in the alert history.
            from ...services.alerting import get_alert_manager
            alerts = get_alert_manager()
            rule_like = {'id': 'slow_control_trip', 'type': 'slow_control_trip', 'name': 'Slow-control trip',
                         'severity': 'critical',
                         'transports': [n for n, ok in alerts.ready_transports().items() if ok]}
            alerts._notify(rule_like, 'alarm', device['label'], text, lines)
        except Exception:
            logger.warning('slow control: the trip was not sent as an alert', exc_info=True)

    # ── What people see and do ──────────────────────────────────────────────
    def blocks(self, device_id: str, action: str) -> Optional[str]:
        """Why a command is refused by a trip that holds its output, or None."""
        device = self.m.get(device_id)
        if device is None:
            return None
        with self.lock:
            for (did, n, safe_action), st in self.state.items():
                if did != device_id or not st['tripped']:
                    continue
                o = self._output(device, {'action': safe_action})
                if o and action.startswith(o['id'] + '_') and action != safe_action:
                    return f"{o['label']} tripped ({st['why']}): acknowledge the trip first."
        return None

    def describe(self, device: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for n, rule in enumerate(self.rules(device)):
            with self.lock:
                st = dict(self.state.get((device['id'], n, rule['action'])) or _fresh())
            o = self._output(device, rule)
            out.append({'index': n, 'action': rule['action'], 'target': o['label'] if o else rule['action'],
                        'lost_s': rule['lost_s'], 'message': rule.get('message', ''),
                        'conditions': [{'when': {k: v for k, v in c.items() if v != ''},
                                        'text': interlocks._text(self.m, device, c),
                                        'holds': interlocks.holds(self.m, device, c),
                                        'now': interlocks._now(self.m, device, c)} for c in rule['when']],
                        'tripped': st['tripped'], 'at': st.get('at'), 'why': st.get('why'), 'danger_now': st.get('now'),
                        'sent': st.get('sent'), 'confirmed': st.get('confirmed'), 'failed': st.get('failed')})
        return out

    def acknowledge(self, device_id: str, index: int) -> Dict[str, Any]:
        from .service import SlowControlError
        device = self.m.get(device_id)
        if device is None:
            raise SlowControlError('No such device.', 404)
        rules = self.rules(device)
        if not 0 <= index < len(rules):
            raise SlowControlError('No such trip.', 404)
        key = (device_id, index, rules[index]['action'])
        why = self._danger(device, key, rules[index], self.clock())
        with self.lock:
            st = self.state.setdefault(key, _fresh())
            if why:
                raise SlowControlError(f'Still: {why}. The trip stays.', 409, 'tripped')
            was = st['tripped']
            self.state[key] = _fresh()
        return {'acknowledged': was}


def _fresh() -> Dict[str, Any]:
    return {'tripped': False, 'at': None, 'why': None, 'now': None, 'unknown_since': None,
            'sent_at': None, 'sent': None, 'confirmed': False, 'failed': None}
