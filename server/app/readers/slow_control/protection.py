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
UNREAD_REPEAT_S = 600.0  # a chassis that keeps dropping out is said again at most this often
RESEND_S = 10.0         # a release found undone is sent again after this
DEFAULT_LOST_S = 10.0


def safe_actions(outputs: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The command of each output that releases its relay -> the output."""
    return {f"{o['id']}_{'on' if o.get('invert') else 'off'}": o for o in outputs}


def check_protect(raw: Any, outputs: List[Dict[str, Any]], states: set, numbers: set,
                  words: Optional[Dict[str, set]] = None, kept: Optional[set] = None,
                  names: Optional[Dict[str, str]] = None, stored: bool = False) -> List[Dict[str, Any]]:
    """The trips of a chassis, checked and cleaned; ValueError says what is wrong."""
    raw = raw or []
    if not isinstance(raw, list):
        raise ValueError('protect is a list.')
    safe = safe_actions(outputs)
    n = lambda key: (names or {}).get(key, key)
    out = []
    seen = set()
    for r in raw:
        if isinstance(r, dict) and r.get('action') in seen:
            o = safe[r['action']]
            raise ValueError(f'Two trips release {o["label"]}: one trip per output, with all its conditions.')
        if isinstance(r, dict):
            seen.add(r.get('action'))
        if not isinstance(r, dict) or r.get('action') not in safe:
            action = str((r or {}).get('action') if isinstance(r, dict) else r)[:40]
            raise ValueError(f'A trip only releases a relay: "{n(action)}" does not '
                             f'(those that do: {", ".join(n(a) for a in sorted(safe)) or "none"}).')
        if any(isinstance(c, dict) and 'run' in c for c in (r.get('when') or [])):
            raise ValueError(f'the trip of {n(r["action"])}: a trip watches readings, not the run.')
        checked = interlocks.check_requires([{'action': r['action'], 'when': r.get('when'), 'message': r.get('message')}],
                                            {r['action']}, states, numbers, words=words, kept=kept, kind='trip',
                                            names=names, stored=stored)[0]
        lost = r.get('lost_s', DEFAULT_LOST_S)
        if isinstance(lost, bool) or not isinstance(lost, (int, float)) or not (lost == 0 or 1 <= lost <= 600):
            raise ValueError(f'the trip of {n(r["action"])}: the wait for a lost reading is 0 (announced, '
                             f'nothing released) or from 1 to 600 s.')
        out.append(dict(checked, lost_s=float(lost)))
    return out


def merged(raw: List[Any]) -> List[Any]:
    """Trips of one output made one (a setup from before one trip per output):
    every condition kept, the shortest wait for a lost reading, the reasons joined."""
    out: List[Any] = []
    by_action: Dict[str, Dict[str, Any]] = {}
    for r in raw:
        if not isinstance(r, dict) or not isinstance(r.get('when'), list):
            out.append(r)
            continue
        first = by_action.get(r.get('action'))
        if first is None:
            first = by_action[r.get('action')] = dict(r, when=list(r['when']))
            out.append(first)
            continue
        first['when'] += [c for c in r['when'] if c not in first['when']]
        lost = [x for x in (first.get('lost_s', DEFAULT_LOST_S), r.get('lost_s', DEFAULT_LOST_S))
                if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if lost:
            closing = [x for x in lost if x]
            first['lost_s'] = min(closing) if closing else 0
        words = [m for m in (first.get('message'), r.get('message')) if m]
        if words:
            first['message'] = ' '.join(dict.fromkeys(words))[:200]
    return out


class Guard:
    """The trips of every chassis, checked by a thread of the manager.

    A trip is kept by its device and its command (not by its place in the
    list): reordering the rules keeps it. A latched trip is saved with the
    devices (Manager._save) and comes back after a restart."""

    def __init__(self, manager, clock=time.monotonic):
        self.m = manager
        self.clock = clock
        self.lock = threading.RLock()
        # (device id, action) -> what is known of that trip.
        self.state: Dict[Tuple[str, str], Dict[str, Any]] = {}
        # Devices whose trips are not watched (reading off), already told.
        self.unwatched: set = set()
        self.unread_since: Dict[str, float] = {}
        self.unread_told: Dict[str, float] = {}
        self.unread_last: Dict[str, float] = {}
        self.unread_fine_since: Dict[str, float] = {}
        self.unloaded_told = False
        self.stop = threading.Event()
        self.thread: Optional[threading.Thread] = None

    # ── Running ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        if self.thread and self.thread.is_alive() and not self.stop.is_set():
            return
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, args=(self.stop,), name='slowcontrol-guard', daemon=True)
        self.thread.start()

    def halt(self) -> None:
        self.stop.set()

    def _loop(self, stop: threading.Event) -> None:
        while not stop.wait(CHECK_S):
            try:
                self.check_all()
            except Exception:
                # Never the end of the trips: said, and checked again in a second.
                logger.exception('slow control: the trips could not be checked')

    def rules(self, device: Dict[str, Any]) -> List[Dict[str, Any]]:
        return list((device.get('config') or {}).get('protect') or [])

    def check_all(self) -> None:
        with self.m.lock:
            devices = [d for d in self.m.devices if self.rules(d)]
        alive = set()
        now = self.clock()
        for device in devices:
            # Switched on but not read for a while (busy, released, an error):
            # its trips cannot act, whatever they watch. Said once.
            if device['enabled'] and self.m.state_of(device) != 'ok':
                since = self.unread_since.setdefault(device['id'], now)
                told = self.unread_told.get(device['id'])
                # Once per outage; a chassis that flaps (fine for less than a
                # minute between outages) not more than every UNREAD_REPEAT_S.
                if now - since >= DEFAULT_LOST_S and told is None:
                    self.unread_told[device['id']] = now
                    last = self.unread_last.get(device['id'])
                    fine = self.unread_fine_since.get(device['id'])
                    if last is None or now - last >= UNREAD_REPEAT_S or (fine is not None and since - fine >= 60):
                        self.unread_last[device['id']] = now
                        self._announce(device, self.rules(device)[0],
                                       f"{device['label']} is not read ({self.m.state_of(device)}): its trips cannot act")
            else:
                if device['id'] in self.unread_since or device['id'] not in self.unread_fine_since:
                    self.unread_fine_since[device['id']] = now      # read again from now
                self.unread_since.pop(device['id'], None)
                self.unread_told.pop(device['id'], None)
            if not device['enabled']:
                # Its outage starts now, as for a chassis not answering: the lost
                # counts start again when it is read again (if off long enough).
                with self.lock:
                    for rule in self.rules(device):
                        st = self.state.setdefault((device['id'], rule['action']), _fresh())
                        if st.get('own_bad_since') is None:
                            st['own_bad_since'] = now
            if not device['enabled']:
                # Reading off: its relays are not watched. Said once, not silent.
                if device['id'] not in self.unwatched:
                    self.unwatched.add(device['id'])
                    self._announce(device, self.rules(device)[0],
                                   f"{device['label']}: reading is off, its trips are not watched")
            else:
                self.unwatched.discard(device['id'])
            for rule in self.rules(device):
                key = (device['id'], rule['action'])
                alive.add(key)
                if not device['enabled']:
                    continue
                try:
                    self._check(device, key, rule)
                except Exception:
                    # One rule failing does not stop the others.
                    logger.exception(f"slow control: the trip {rule['action']} of {device['label']} could not be checked")
        # A stored device that could not be loaded: its trips do not run. Said
        # once; its latches are kept for when it loads again.
        kept = {str(d.get('id')) for d in self.m.unloaded if isinstance(d, dict)} | set(self.m.retired.values())
        if self.m.unloaded and not self.unloaded_told:
            self.unloaded_told = True
            for d in self.m.unloaded:
                label = str(d.get('label') or d.get('id')) if isinstance(d, dict) else '?'
                self._announce({'label': label}, {'action': '', 'message': self.m.load_error or ''},
                               f'{label} is not loaded: its interlocks and trips do not run; '
                               f'trips of others that read it release after their lost wait')
        with self.lock:
            # A rule removed: its state goes (the removal is in the audit log).
            gone = [k for k in self.state if k not in alive and k[0] not in kept]
            for key in gone:
                del self.state[key]
        if gone:
            self._persist()

    # ── One rule ────────────────────────────────────────────────────────────
    def _check(self, device: Dict[str, Any], key, rule: Dict[str, Any]) -> None:
        now = self.clock()
        own_ok = self.m.state_of(device) == 'ok'
        with self.lock:
            st = self.state.setdefault(key, _fresh())
            if not own_ok and st.get('own_bad_since') is None:
                st['own_bad_since'] = now
            if own_ok and st.get('own_bad_since') is not None:
                # The chassis answers again after an outage as long as the wait
                # for a lost reading (a network back): the lost counts start
                # again, so which came back first decides nothing. A short
                # drop (a read missed, a long command) restarts nothing: a
                # chassis that flaps must not keep a dead gauge from tripping.
                if now - st['own_bad_since'] >= (rule['lost_s'] or DEFAULT_LOST_S):
                    st['unknown_since'] = {}
                st['own_bad_since'] = None
        why, lost = self._danger(device, key, rule, now)
        with self.lock:
            st['now'] = why
            tripped = st['tripped']
            if not why:
                st['cannot_told'] = st['ro_told'] = False
                st['cannot_since'] = None
        if why and not tripped:
            # Its output as last read: none yet (the setup just changed, the
            # chassis silent) waits for a read; it cannot be released before.
            if not self._output_known(device, rule):
                # Said once it lasts (not for the second after a settings save).
                if st.get('cannot_since') is None:
                    st['cannot_since'] = now
                if now - st['cannot_since'] >= DEFAULT_LOST_S and not st.get('cannot_told'):
                    st['cannot_told'] = True
                    self._announce(device, rule, f"{self._target(device, rule)}: {why}, and the chassis is not read "
                                                 f"({self.m.state_of(device)}): the trip cannot act")
                return
            st['cannot_since'] = None
            if self._safe_already(device, rule):
                return                  # nothing to release: not a trip (its commands are refused: blocks)
            if (device.get('config') or {}).get('read_only'):
                # Read only: said, not latched (allowing commands later must not
                # release on an old danger).
                if not st.get('ro_told'):
                    st['ro_told'] = True
                    self._announce(device, rule, f"{self._target(device, rule)} would be released: {why} "
                                                 f"(read only: nothing sent)")
                return
            with self.lock:
                st.update(tripped=True, at=time.time(), why=why, lost=lost, sent_at=None, sent=None,
                          failed=None, confirmed=False, fail_told=False)
            self._persist()
            self._send(device, key, rule)       # first the close, then the telling
            self._announce(device, rule, f"{self._target(device, rule)} tripped: {why}")
            return
        if tripped:
            with self.lock:
                never_sent, was_lost = not st.get('sent'), st.get('lost')
            # Fired on a reading lost (a network), never sent, and back with no
            # danger: nothing was closed and nothing need be.
            if never_sent and was_lost and why is None and self._all_known(device, rule):
                with self.lock:
                    self.state[key] = _fresh()
                self._persist()
                self._announce(device, rule, f"{self._target(device, rule)}: the readings are back, no danger; "
                                             f"the trip is withdrawn")
                return
            self._follow_up(device, key, rule, st, now)

    def _all_known(self, device, rule) -> bool:
        return all(interlocks.holds(self.m, device, c) is not None for c in rule['when'])

    def _danger(self, device, key, rule, now) -> Tuple[Optional[str], bool]:
        """Why the rule fires now (and whether only for a reading lost), or (None, False)."""
        unknown = []                    # conditions that cannot be told now (each as it is written)
        own_silent = not device['enabled'] or self.m.state_of(device) != 'ok'
        for c in rule['when']:
            h = interlocks.holds(self.m, device, c)
            if h is True:
                with self.lock:
                    self.state.setdefault(key, _fresh())['unknown_since'] = {}
                return interlocks._text(self.m, device, c) + f' (now {interlocks._now(self.m, device, c)})', False
            # A reading of the chassis itself while the chassis is not read: it
            # could not be closed anyway; when it answers again its readings say.
            if h is None and not (own_silent and not c.get('device')):
                unknown.append(interlocks.condition_key(rule['action'], c))
        told = None
        with self.lock:
            st = self.state.setdefault(key, _fresh())
            # Each condition's own time unknown: two short gaps of two readings never add up.
            since = {i: t for i, t in (st.get('unknown_since') or {}).items() if i in unknown}
            since.update({i: now for i in unknown if i not in since})
            st['unknown_since'] = since
            if not unknown:
                st['lost_told'] = set()
                return None, False
            keys = list(unknown)            # every condition not told now
            longest = min(keys, key=lambda k: since[k])
            unknown = next(c for c in rule['when'] if interlocks.condition_key(rule['action'], c) == longest)
            waited = now - since[longest]
            if not rule['lost_s']:
                # Lost: each reading announced once (after the usual 10 s), nothing closed.
                said = {k for k in (st.get('lost_told') or set()) if k in since}
                due = [k for k in keys if now - since[k] >= DEFAULT_LOST_S and k not in said]
                told = bool(due)
                if due:
                    unknown = next(c for c in rule['when'] if interlocks.condition_key(rule['action'], c) == due[0])
                    said.add(due[0])
                st['lost_told'] = said
            elif waited < rule['lost_s']:
                return None, False
        if told is not None:
            if told:
                self._announce(device, rule, f"{self._target(device, rule)}: watched reading lost "
                                             f"({interlocks._text(self.m, device, unknown)}): nothing released")
            return None, False
        return (f"{interlocks._text(self.m, device, unknown)}: not known for {rule['lost_s']:g} s "
                f"({interlocks._now(self.m, device, unknown)})"), True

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

    def _output_known(self, device, rule) -> bool:
        o = self._output(device, rule)
        if o is None or self.m.state_of(device) != 'ok':
            return False
        with self.m.lock:
            rt = self.m.runtime.get(device['id'])
            return bool(rt and rt.values.get(o['id']))

    def _safe_already(self, device, rule) -> bool:
        """The output reads as released (switches, relay read back, or the
        release written by this server where it cannot be read back)."""
        o = self._output(device, rule)
        if o is None:
            return False
        with self.m.lock:
            rt = self.m.runtime.get(device['id'])
            v = rt.values.get(o['id']) if rt else None
        if v and v.get('relay_unknown'):
            return False                # a broken switch would read the same: the release is sent
        if v and v.get('not') is not None and v.get('value') is None:
            # A valve with one switch, on its unsafe side: known not there, which
            # is all it can tell of being released.
            return v['not'] != self._safe_word(o)
        return bool(v) and v.get('status') in ('ok', 'set') and str(v.get('value')) == self._safe_word(o)

    def _send(self, device, key, rule) -> None:
        try:
            result = self.m.act(device['id'], rule['action'], {}, who='protection', protective=True)
            ok, message = bool(result.get('ok')), result.get('message') or ''
        except Exception as e:
            ok, message = False, str(e)
        with self.lock:
            st = self.state.setdefault(key, _fresh())
            st['sent_at'] = self.clock()
            if ok and st.get('first_sent_at') is None:
                st['first_sent_at'] = st['sent_at']     # its travel counts from the first send that went
            st['sent'] = ok or bool(st.get('sent'))
            st['message'] = message
            tell = not ok and not st.get('fail_told')
            if tell:
                st['fail_told'] = True          # said once, not at every try
        if tell:
            self._announce(device, rule, f"{self._target(device, rule)}: the trip could not be sent ({message}); "
                                         f"tried again every {RESEND_S:g} s")
        logger.warning(f"slow control: trip {self._target(device, rule)}: {'sent' if ok else 'NOT sent'} ({message})")

    def _follow_up(self, device, key, rule, st, now) -> None:
        o = self._output(device, rule)
        if o is None:
            return
        safe = self._safe_already(device, rule)
        with self.lock:
            sent_at, confirmed, failed, sent = st.get('sent_at'), st.get('confirmed'), st.get('failed'), st.get('sent')
            first = st.get('first_sent_at')
        if safe:
            with self.lock:
                st['confirmed'] = True
            return
        # Not released yet: after the valve's travel it is announced once, and
        # the release sent again every RESEND_S (a relay found energised, or a
        # send that failed, a chassis that was silent).
        travel = float(o.get('travel_s') or 0) + 2 * CHECK_S
        if sent and first is not None and now - first >= travel and not failed and not confirmed:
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

    # ── Kept over a restart ─────────────────────────────────────────────────
    def latched(self) -> Dict[str, Dict[str, Any]]:
        """The latched trips, as saved with the devices: {device id: {action: {at, why}}}."""
        out: Dict[str, Dict[str, Any]] = {}
        with self.lock:
            for (did, action), st in self.state.items():
                if st['tripped']:
                    out.setdefault(did, {})[action] = {'at': st.get('at'), 'why': st.get('why')}
        return out

    def restore(self, saved: Any) -> None:
        """Latches from the file; anything not of their shape is left out (said in
        the log), never a reason for slow control not to start."""
        if not isinstance(saved, dict):
            return
        with self.lock:
            for did, trips in saved.items():
                if not isinstance(trips, dict):
                    logger.warning(f'slow control: a saved trip of {str(did)[:20]} is not readable: left out')
                    continue
                for action, t in trips.items():
                    t = t if isinstance(t, dict) else {}
                    at = t.get('at') if isinstance(t.get('at'), (int, float)) and not isinstance(t.get('at'), bool) else None
                    st = _fresh()
                    st.update(tripped=True, at=at, why=str(t.get('why') or 'before a restart')[:300],
                              sent=True, confirmed=False)
                    self.state[(str(did)[:16], str(action)[:60])] = st

    def _persist(self) -> None:
        try:
            with self.m.lock:
                self.m._save()
        except Exception:
            logger.warning('slow control: the trips could not be saved', exc_info=True)

    # ── What people see and do ──────────────────────────────────────────────
    def blocks(self, device_id: str, action: str) -> Optional[str]:
        """Why a command is refused by a trip of its output, or None: latched,
        or its conditions holding (or not known) now even with the output
        already released. Only the release itself is never refused."""
        device = self.m.get(device_id)
        if device is None:
            return None
        outputs = (device.get('config') or {}).get('outputs') or []
        for rule in self.rules(device):
            o = safe_actions(outputs).get(rule['action'])
            if o is None or action == rule['action'] or action not in {f"{o['id']}_on", f"{o['id']}_off", f"{o['id']}_cycle"}:
                continue
            with self.lock:
                st = self.state.get((device_id, rule['action']))
                if st and st['tripped']:
                    return f"{o['label']} tripped ({st['why']}): acknowledge the trip first."
            for c in rule['when']:
                h = interlocks.holds(self.m, device, c)
                if h is False and interlocks.relay_unknown(self.m, device, c):
                    h = None                # taken as not there for the trip, not trusted to open
                if h is not False:
                    now = interlocks._now(self.m, device, c)
                    return (f"{o['label']} would trip: {interlocks._text(self.m, device, c)} "
                            f"({'now ' + now if h else 'not known: ' + now}).")
        return None

    def dangers(self, device: Dict[str, Any]) -> List[str]:
        """The outputs whose trip's danger is there now (as last checked), with why."""
        out = []
        with self.lock:
            for rule in self.rules(device):
                st = self.state.get((device['id'], rule['action']))
                if st and st.get('now') and not self._safe_already(device, rule):
                    o = self._output(device, rule)
                    out.append(f"{o['label'] if o else rule['action']}: {st['now']}")
        return out

    def describe(self, device: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for n, rule in enumerate(self.rules(device)):
            with self.lock:
                st = dict(self.state.get((device['id'], rule['action'])) or _fresh())
            o = self._output(device, rule)
            out.append({'index': n, 'action': rule['action'], 'target': o['label'] if o else rule['action'],
                        'lost_s': rule['lost_s'], 'message': rule.get('message', ''),
                        'conditions': [{'when': {k: v for k, v in c.items() if v != ''},
                                        'text': interlocks._text(self.m, device, c),
                                        'holds': interlocks.holds(self.m, device, c),
                                        'now': interlocks._now(self.m, device, c)} for c in rule['when']],
                        'tripped': st['tripped'], 'at': st.get('at'), 'why': st.get('why'), 'danger_now': st.get('now'),
                        'sent': st.get('sent'), 'confirmed': st.get('confirmed'), 'failed': st.get('failed'),
                        'released': self._safe_already(device, rule)})
        return out

    def acknowledge(self, device_id: str, index: int) -> Dict[str, Any]:
        from .service import SlowControlError
        device = self.m.get(device_id)
        if device is None:
            raise SlowControlError('No such device.', 404)
        rules = self.rules(device)
        if not 0 <= index < len(rules):
            raise SlowControlError('No such trip.', 404)
        rule = rules[index]
        # Only when every condition is known and none holds: not on a reading lost.
        for c in rule['when']:
            h = interlocks.holds(self.m, device, c)
            if h is not False:
                state = f"now {interlocks._now(self.m, device, c)}" if h else 'not known now'
                raise SlowControlError(f'Still: {interlocks._text(self.m, device, c)} ({state}). The trip stays.',
                                       409, 'tripped')
        with self.lock:
            key = (device_id, rule['action'])
            was = bool(self.state.get(key, {}).get('tripped'))
            self.state[key] = _fresh()
        self._persist()
        return {'acknowledged': was}


def _fresh() -> Dict[str, Any]:
    return {'tripped': False, 'at': None, 'why': None, 'now': None, 'unknown_since': {}, 'lost': False,
            'sent_at': None, 'first_sent_at': None, 'sent': None, 'confirmed': False, 'failed': None,
            'fail_told': False}
