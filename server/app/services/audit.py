"""
The audit trail — who did what, and when.

The server log says what the DAQ did; it does not say who asked. A laboratory
running shifts needs "who changed the threshold on Tuesday night?" and "who
stopped run 412?" answered by name, months later. So every request that changes
something is written down here: the time, the account, where it came from, what
was asked for (without anything secret) and how the server answered.

Two files, because two different things are being looked after:

* the experiment's, conf/audit.jsonl in the working directory — runs, boards,
  calibrations, settings. It travels with the experiment and its backups;
* the installation's, audit.jsonl in the installation directory — accounts,
  logins, the installation's own settings and the backups. It stays with the
  accounts it speaks of, and is readable by the server's account only.

One JSON object per line, appended. A file that grows past MAX_BYTES becomes
".1" (and ".1" becomes ".2", up to GENERATIONS), so the record is bounded and
the oldest entries are the ones that go.

One hook (`init_app`) records every request that is not a read, so a route
added later is recorded without anyone remembering to. What is left out is
listed by name in NOT_RECORDED, each with its reason. Nothing here may raise
into the request: a record that cannot be written is said once in the server
log, and the request carries on.
"""

import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, Iterator, List, Optional

from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

EXPERIMENT_FILE = 'conf/audit.jsonl'
INSTALLATION_FILE = 'audit.jsonl'

# An entry is a few hundred bytes, so a file holds some ten thousand of them:
# with the generations, tens of thousands of actions — years of shifts — in at
# most ~24 MB. Small enough to read whole when someone asks a question.
MAX_BYTES = 4 * 1024 * 1024
GENERATIONS = 5

# What stands where a secret was.
REDACTED = '[removed]'

# How much of a request is kept. The trail says what was asked for, it is not a
# copy of it: a note's full text is in the run, a board's full configuration in
# its register file.
MAX_TEXT = 200
MAX_ITEMS = 20
MAX_DEPTH = 6
MAX_DETAIL_BYTES = 4000
MAX_NAME_SHOWN = 64

# Blueprints whose requests are about the installation, not this experiment.
INSTALLATION_BLUEPRINTS = frozenset({'auth', 'site', 'backup', 'updates', 'experiments'})

_READ_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})


# ── Left out, by name ────────────────────────────────────────────────────────
# Requests that are not GETs and still change nothing anyone would ask about.
# Kept short on purpose: when in doubt, a request is recorded.
NOT_RECORDED = {
    'analysis.query_runs': 'a search (which runs match these fields) sent as a POST; changes nothing',
    'calib.solve': 'arithmetic on the points sent with it; stores nothing',
    'calib.fit': 'fits a peak of the live spectrum and returns it; the calibration is '
                 'only stored by calib.put_channel, which is recorded',
    'sis3316.probe': 'asks a board at an address what it is, without adding it',
    'daq.probe': 'asks a driver what is at an address, without adding the board',
    'daq.scan': 'asks a driver which boards it can find, without adding any',
    'elog.test_connection': 'checks that the logbook server answers; changes nothing',
    'grafana.test_connection': 'checks that Grafana answers; changes nothing',
    'ui.write_cache': "a page's own view preferences (which channels are shown), "
                      'written on every click',
    'histograms.set_dashboard_zoom': "a viewer's zoom on a plot, saved on every zoom "
                                     'gesture; a view preference, not a setting',
    'notifications.mark_events_seen': 'marks alerts as read when the bell or the '
                                      'history is opened; says who looked, not who acted',
    'notifications.preview_rule': 'tries a rule on the stored values of the last day and '
                                  'answers how often it would have fired; saves nothing',
    'metrics.push': 'readings sent by a script, every few seconds for as long as it runs: '
                    'measurements, not actions (they are kept in the metric store itself)',
    'exports.estimate': 'works out how large an export would be, as the dialog is filled in; '
                        'writes nothing (the export itself is exports.create_export, which is recorded)',
    'snoozes.set_snooze': "a person hiding a warning from their own pages for a while; changes "
                           'nothing for anyone else and stops no alert',
    'snoozes.clear_snooze': 'a person showing a warning they had hidden again',
    'live.live': 'several live-data reads (spectra, rates) in one request, sent as a POST; '
                 'each is a GET from a fixed list of read-only paths',
    'deposits.prefill_deposit': 'fills in the form of a deposit from the experiment description; '
                                'sends nothing to the repository and stores nothing',
}


def _is_noop(endpoint: str, body) -> bool:
    """Requests to a recorded endpoint that ask for nothing: an action the
    server's control address does not have."""
    if endpoint == 'ui.server_control':
        return not (isinstance(body, dict) and body.get('action') == 'stop')
    return False


# ── Secrets ──────────────────────────────────────────────────────────────────
# By the name of the field, however it is spelled: bot_token, apiKey,
# "New Password", X-Api-Key. `key` only as a whole word — "keyboard" and
# "monkey" are not secrets, "api key" and "key" are.
_SECRET_PARTS = ('password', 'passwd', 'passphrase', 'token', 'secret', 'apikey',
                 'authorization', 'setupcode')
_SECRET_WORDS = frozenset({'key', 'pwd', 'auth', 'credentials'})
_CAMEL = re.compile(r'(?<=[a-z0-9])(?=[A-Z])')
_WORDS = re.compile(r'[^a-z0-9]+')

# Secrets that sit inside a text rather than under a name: a pasted header, a
# web address with ?password=…, a session token.
_IN_TEXT = (
    (re.compile(r'(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}'), r'\1 ' + REDACTED),
    (re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*'), REDACTED),
    (re.compile(r'(?i)((?:password|passwd|pwd|token|secret|api[_-]?key|(?<![A-Za-z0-9])key|'
                r'authorization)\s*[=:]\s*)[^\s&;,"\']+'), r'\1' + REDACTED),
    (re.compile(r'(?i)(://[^/\s:@]+:)[^@\s/]+@'), r'\1' + REDACTED + '@'),
)


def is_secret_name(name) -> bool:
    if not isinstance(name, str):
        return False
    words = [w for w in _WORDS.split(_CAMEL.sub('_', name).lower()) if w]
    joined = ''.join(words)
    return any(part in joined for part in _SECRET_PARTS) or any(w in _SECRET_WORDS for w in words)


def _clean_text(text: str) -> str:
    for pattern, replacement in _IN_TEXT:
        text = pattern.sub(replacement, text)
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f'… ({len(text)} characters)'
    return text


def sanitise(value, depth: int = 0, removed: Optional[List[str]] = None):
    """A copy that can be kept: secrets replaced, long values cut. `removed`
    collects the secrets taken out, so that an answer which repeats one ("'…'
    is not a whole number") can be cleaned of it too."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _clean_text(value)
    if depth >= MAX_DEPTH:
        return '…'
    if isinstance(value, dict):
        cleaned = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ITEMS:
                cleaned['…'] = f'{len(value) - MAX_ITEMS} more'
                break
            key = _clean_text(str(key))[:80]
            # true/false and null are never the secret itself ("clear_api_key":
            # true says what was asked, and is worth keeping).
            if is_secret_name(key) and not (item is None or isinstance(item, bool)):
                cleaned[key] = REDACTED
                _note_removed(item, removed)
            else:
                cleaned[key] = sanitise(item, depth + 1, removed)
        return cleaned
    if isinstance(value, (list, tuple)):
        cleaned = [sanitise(item, depth + 1, removed) for item in value[:MAX_ITEMS]]
        if len(value) > MAX_ITEMS:
            cleaned.append(f'… {len(value) - MAX_ITEMS} more')
        return cleaned
    return _clean_text(str(value))


def _note_removed(value, removed: Optional[List[str]], depth: int = 0) -> None:
    if removed is None or depth > MAX_DEPTH or len(removed) >= 50:
        return
    if isinstance(value, dict):
        for item in list(value.values())[:MAX_ITEMS]:
            _note_removed(item, removed, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value[:MAX_ITEMS]:
            _note_removed(item, removed, depth + 1)
    elif value is not None and not isinstance(value, bool):
        text = str(value)
        # Shorter than this is not a secret worth the name, and removing "1"
        # from every sentence would leave none readable.
        if len(text) >= 4:
            removed.append(text)


def without(text: str, removed: Optional[List[str]]) -> str:
    """The text with every secret that was taken out of the request taken out
    of it as well."""
    for secret in sorted(removed or (), key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    return text


def bounded(details: Dict[str, Any]) -> Dict[str, Any]:
    """The details, or — when they are still too much — the start of them."""
    try:
        text = json.dumps(details, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return {'unreadable': True}
    if len(text.encode('utf-8')) <= MAX_DETAIL_BYTES:
        return details
    return {'truncated': True, 'start': text[:MAX_DETAIL_BYTES // 4]}


# ── The files ────────────────────────────────────────────────────────────────

class AuditFile:
    """One append-only JSON Lines file and its rotated generations."""

    def __init__(self, path: Callable[[], str], private: bool = False,
                 max_bytes: int = MAX_BYTES, generations: int = GENERATIONS):
        # A function, not a string: the working directory and the installation
        # directory are whatever they are when the entry is written.
        self._path = path
        self.private = private
        self.max_bytes = max_bytes
        self.generations = generations
        self._lock = threading.Lock()
        self._failing = False

    @property
    def path(self) -> str:
        return self._path()

    def paths(self) -> List[str]:
        """The current file, then the generations, newest first."""
        path = self.path
        return [path] + [f'{path}.{n}' for n in range(1, self.generations + 1)]

    def append(self, entry: Dict[str, Any]) -> bool:
        """Write one entry as one whole line. Never raises."""
        try:
            line = json.dumps(entry, ensure_ascii=False, separators=(',', ':'), default=str)
            # A line break inside a line would make two half-entries of it.
            line = line.replace('\r', ' ').replace('\n', ' ') + '\n'
            with self._lock:
                path = self.path
                directory = os.path.dirname(path)
                if directory:
                    os.makedirs(directory, exist_ok=True)
                self._rotate_if_full(path)
                # One write of the whole line, under the lock: ten request
                # threads never interleave. Mode 0600 for the installation's
                # file (it names accounts and addresses); Windows ignores it.
                fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                             0o600 if self.private else 0o644)
                with os.fdopen(fd, 'wb') as f:
                    f.write(line.encode('utf-8'))
            self._failing = False
            return True
        except Exception as e:
            # Once, not on every request while the disk stays full.
            if not self._failing:
                self._failing = True
                logger.error(f'The audit trail could not be written ({self._describe()}): {e}. '
                             f'Requests carry on, unrecorded, until it can be.')
            return False

    def _describe(self) -> str:
        try:
            return self.path
        except Exception:
            return 'its file'

    def _rotate_if_full(self, path: str) -> None:
        try:
            if os.path.getsize(path) < self.max_bytes:
                return
        except OSError:
            return
        for n in range(self.generations, 0, -1):
            source = path if n == 1 else f'{path}.{n - 1}'
            if os.path.exists(source):
                # Moves over the older generation; the oldest is dropped.
                replace_file(source, f'{path}.{n}')

    def entries(self) -> Iterator[Dict[str, Any]]:
        """Every entry, newest first, across the generations."""
        seen = set()
        for path in self.paths():
            # Each file is read in one go under the lock, so a line is never
            # seen half-written. A rotation between two files shows one of them
            # twice: `seen` drops the repeats.
            try:
                with self._lock:
                    with open(path, 'rb') as f:
                        lines = f.read().split(b'\n')
            except OSError:
                continue
            for raw in reversed(lines):
                if not raw.strip():
                    continue
                try:
                    entry = json.loads(raw.decode('utf-8', errors='replace'))
                except ValueError:
                    continue          # a damaged line is not worth the rest
                if not isinstance(entry, dict):
                    continue
                ident = entry.get('id')
                if ident in seen:
                    continue
                seen.add(ident)
                yield entry


def _installation_path() -> str:
    from ..utils import instance
    return os.path.join(instance.instance_dir(), INSTALLATION_FILE)


experiment_log = AuditFile(lambda: EXPERIMENT_FILE)
installation_log = AuditFile(_installation_path, private=True)


def log_for(scope: str) -> AuditFile:
    return installation_log if scope == 'installation' else experiment_log


# ── Writing an entry ─────────────────────────────────────────────────────────

def _now(at: Optional[float] = None):
    ts = time.time() if at is None else float(at)
    # Local time with its offset: what the shift's clock said, and unambiguous.
    return round(ts, 3), datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


def record(action: str, summary: str, *, user: Optional[str] = None, role: Optional[str] = None,
           address: str = '', method: str = '', path: str = '', status: Optional[int] = None,
           run: Optional[int] = None, details: Optional[Dict[str, Any]] = None,
           message: str = '', kind: str = '', scope: str = 'experiment',
           at: Optional[float] = None, cleaned: bool = False,
           via: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Write one entry. `scope` is 'experiment', 'installation' or 'both'.
    Returns the entry, or None when it could not be made. Never raises.
    `cleaned`: the details have been through `sanitise` already.
    `via`: the name of the API token the request was made with ("ana via token
    night-shift monitor"); the entry's `user` stays the account, so that a
    search for what ana did finds what her scripts did too.
    """
    try:
        ts, iso = _now(at)
        entry = {
            'id': uuid.uuid4().hex[:16],
            'at': iso,
            'ts': ts,
            'user': user,
            'role': role,
            'address': address or '',
            'action': action,
            'kind': kind or kind_of(action),
            'summary': _clean_text(str(summary)),
            'method': method,
            'path': path,
            'status': status,
            'run': run,
            'details': bounded((details or {}) if cleaned else sanitise(details or {})),
        }
        if message:
            entry['message'] = _clean_text(str(message))
        if via:
            entry['via'] = f'token {str(via)[:MAX_NAME_SHOWN]}'
        if scope in ('experiment', 'both'):
            experiment_log.append(entry)
        if scope in ('installation', 'both'):
            installation_log.append(entry)
        return entry
    except Exception as e:
        logger.debug(f'audit entry not made: {e}')
        return None


def record_server_event(action: str, summary: str, **details) -> None:
    """The server itself starting or stopping (main.py): in both files, since
    it is news for the experiment and for the installation."""
    record(action, summary, details=details or None, kind='server', scope='both')


# ── What an entry is about ───────────────────────────────────────────────────
# A coarse grouping for the page's "kind of action" filter.
_KIND_BY_BLUEPRINT = {
    'auth': 'accounts', 'site': 'installation', 'experiments': 'installation', 'backup': 'backup',
    'digitizer': 'boards', 'sis3316': 'boards', 'daq': 'boards', 'autotune': 'boards', 'current': 'current',
    'calib': 'calibration', 'histograms': 'histograms', 'coincidences': 'histograms',
    'stats': 'settings', 'elog': 'settings', 'grafana': 'settings', 'slow_control': 'settings',
    'notifications': 'settings', 'monitoring': 'settings',
    'analysis': 'analysis', 'data': 'analysis', 'ui': 'server', 'server': 'server',
    'logbook': 'logbook', 'exports': 'export', 'deposits': 'export',
}
_RUN_ENDPOINTS = frozenset({
    'experiment.start_run', 'experiment.stop_run', 'experiment.reset', 'experiment.add_note',
    'experiment.append_run_note', 'experiment.update_run_notes', 'experiment.update_run_flag',
    'experiment.add_run_metadata', 'experiment.set_run_number', 'experiment.update_save_data',
    'experiment.update_limit_size', 'experiment.update_file_size_limit',
    'experiment.set_auto_restart', 'stats.start_stats_run', 'stats.stop_stats_run',
    'histograms.write_roi_snapshot', 'elog.post_entry',
})
_BOARD_ENDPOINTS = frozenset({
    'experiment.add_caen', 'experiment.remove_caen', 'experiment.refresh_board_connections',
    'experiment.reset_board', 'experiment.confirm_boards',
})
KINDS = ('run', 'logbook', 'boards', 'current', 'calibration', 'histograms', 'settings', 'analysis',
         'export', 'accounts', 'installation', 'backup', 'server')


def kind_of(endpoint: str) -> str:
    if endpoint in _RUN_ENDPOINTS:
        return 'run'
    if endpoint in _BOARD_ENDPOINTS:
        return 'boards'
    return _KIND_BY_BLUEPRINT.get(endpoint.split('.', 1)[0], 'settings')


# ── The sentence ─────────────────────────────────────────────────────────────
# From the endpoint to what a person would say was done. A template is filled
# from the address's own parts and the top-level fields of the body ("{id}",
# "{value}"); a function gets the whole picture. Written in the past tense as
# what was asked: whether it was done is the entry's outcome.

class _Asked:
    """What a sentence can be built from: only what has already been cleaned."""

    def __init__(self, endpoint, status, args, body, extra):
        self.endpoint = endpoint
        self.status = status
        self.ok = status is not None and 200 <= status < 300
        self.args = args if isinstance(args, dict) else {}
        self.body = body if isinstance(body, dict) else {}
        self.extra = extra or {}

    def get(self, name, default='?'):
        for source in (self.extra, self.args, self.body):
            value = source.get(name)
            if value is not None and not isinstance(value, (dict, list)):
                text = str(value)
                return text if len(text) <= 60 else text[:60] + '…'
        return default

    def has(self, name) -> bool:
        return self.get(name, None) is not None


class _Fields(dict):
    def __init__(self, asked):
        super().__init__()
        self.asked = asked

    def __missing__(self, name):
        return self.asked.get(name)


def _on_off(asked, name='value') -> str:
    value = asked.body.get(name, asked.args.get(name))
    if isinstance(value, str):
        value = value.strip().lower() in ('1', 'true', 'yes', 'on')
    return 'on' if value else 'off'


def _login(a):
    if a.ok:
        return 'Logged in'
    if a.status == 429:
        return f"Login as '{a.get('username')}' refused: too many wrong passwords"
    return f"Failed login as '{a.get('username')}'"


def _start_run(a):
    return f"Started run {a.get('run')}" if a.has('run') else 'Asked to start a run'


def _stop_run(a):
    return f"Stopped run {a.get('run')}" if a.has('run') else 'Asked to stop the run (none was going)'


def _update_user(a):
    who = a.get('target', f"account #{a.get('user_id')}")
    changes = []
    if 'role' in a.body:
        changes.append(f"role {a.get('role')}")
    if isinstance(a.body.get('active'), bool):
        changes.append('activated' if a.body['active'] else 'deactivated')
    if 'password' in a.body:
        changes.append('new password')
    if 'email' in a.body:
        changes.append('e-mail')
    return f"Changed the account {who}" + (f" ({', '.join(changes)})" if changes else '')


def _entry(verb):
    # The subject comes from the route (g.audit_extra): the request of an edit
    # or a removal names the entry only by its identifier.
    def say(a):
        text = f'{verb} the logbook entry'
        if a.has('subject'):
            text += f" \"{a.get('subject')}\""
        if a.has('author'):
            text += f" by {a.get('author')}"
        if a.has('run_number'):
            text += f" (run {a.get('run_number')})"
        return text
    return say


def _resolve_entry(a):
    done = a.body.get('resolved')
    text = 'Marked the logbook entry' if done is not False else 'Reopened the logbook entry'
    if a.has('subject'):
        text += f" \"{a.get('subject')}\""
    return text + (' as done' if done is not False else '')


def _update_experiment(a):
    which = a.get('experiment', a.get('experiment_id'))
    if isinstance(a.body.get('archived'), bool):
        return f"{'Archived' if a.body['archived'] else 'Took out of the archive'} the experiment {which}"
    if 'name' in a.body:
        return f"Renamed the experiment {which} to {a.get('name')}"
    return f'Changed the experiment {which} on the list'


def _export(verb):
    # What was exported comes from the route (g.audit_extra): "runs 41, 42".
    def say(a):
        return f"{verb} the export of {a.get('what')}" if a.has('what') else f'{verb} an export'
    return say


def _deposit(verb, after=''):
    # Title, DOI and repository come from the route (g.audit_extra).
    def say(a):
        text = f'{verb} the deposit'
        if a.has('title'):
            text += f" \"{a.get('title')}\""
        if a.has('runs'):
            text += f" ({a.get('runs')} run(s))"
        if a.has('doi'):
            text += f", DOI {a.get('doi')}"
        if a.has('where'):
            text += f" on {a.get('where')}"
        return text + after
    return say


def _refresh_deposit(a):
    text = _deposit('Asked the repository about')(a)
    now = a.get('now', None)
    return text + {'published': ': it was published there, and its DOI is now on the runs',
                   'discarded': ': the draft was removed there'}.get(now, '')


def _server_control(a):
    # Only this computer can, with the server's control token (routes/ui.py).
    return ('Stopped the DAQ server from the DAQ computer (the stop command)' if a.ok
            else 'Tried to stop the DAQ server without the control token of the DAQ computer')


def _restart_server(a):
    if not a.ok:
        return 'Asked to restart the DAQ server; it was refused'
    return 'Restarted the DAQ server' + (': the run in progress was closed first' if a.has('during_run') else '')


def _watcher(a):
    return 'Stopped the alert watcher' if a.get('action', 'start').lower() == 'stop' \
        else 'Started the alert watcher'


def _acknowledged(a):
    # The alarm's name comes from the route (g.audit_extra): the request
    # names it only by its id.
    text = f"Acknowledged the alarm \"{a.get('alarm')}\"" if a.has('alarm') \
        else f"Tried to acknowledge the alarm {a.get('alarm_id')}"
    return text + (f": {a.get('comment')}" if a.has('comment') and a.get('comment') else '')


def _muted(a):
    if a.body.get('until_run_end') is True:
        text = 'Muted the alarm messages until the run ends'
    else:
        text = f"Muted the alarm messages for {a.get('minutes')} minutes"
    return text + (f" ({a.get('reason')})" if a.has('reason') and a.get('reason') else '')


def _rule_named(verb):
    def say(a):
        if a.has('rule'):
            return f"{verb} the alert rule \"{a.get('rule')}\""
        return f"{verb} the alert rule {a.get('rule_id')}" if a.has('rule_id') else f'{verb} an alert rule'
    return say


SENTENCES: Dict[str, Any] = {
    # Runs
    'experiment.start_run': _start_run,
    'experiment.stop_run': _stop_run,
    'experiment.reset': 'Reset the acquisition',
    'experiment.add_note': 'Wrote the notes of run {run_number}',
    'experiment.append_run_note': 'Added a note to run {run_number}',
    'experiment.update_run_notes': 'Edited the notes of run {run_number}',
    'experiment.update_run_flag': 'Flagged run {run_number} as {flag}',
    'experiment.add_run_metadata': 'Edited the parameters of run {run_number}',
    'experiment.set_run_number': 'Set the next run number to {value}',
    'experiment.confirm_boards': 'Confirmed the boards rebuilt after a damaged settings file',
    'experiment.update_save_data': lambda a: f'Turned data saving {_on_off(a)}',
    'experiment.update_limit_size': lambda a: f'Turned the data file size limit {_on_off(a)}',
    'experiment.update_file_size_limit': 'Set the data file size limit to {value}',
    'experiment.set_auto_restart': lambda a: f"Turned automatic restart {_on_off(a, 'enabled')}",
    'experiment.set_run_fields': 'Changed the run fields',
    'experiment.set_experiment_info': "Edited the experiment's description",
    'stats.start_stats_run': 'Started the statistics of run {run_number}',
    'stats.stop_stats_run': 'Stopped the statistics of the run',
    'histograms.write_roi_snapshot': 'Wrote the ROI snapshot of run {run_number}',
    'data.start_conversion': 'Started the conversion of run {run_number}',
    # Boards
    'autotune.start': 'Started an automatic tuning scan or target queue',
    'autotune.stop': 'Requested automatic tuning to stop after cleanup',
    'autotune.freeze': 'Requested a checkpoint of the automatic tuning scan',
    'autotune.resume': 'Resumed automatic tuning from checkpoint {name}',
    'autotune.reconnect': 'Refreshed board connections from the automatic tuner',
    'experiment.add_caen': 'Added board {id} ({name})',
    'experiment.remove_caen': 'Removed board {id}',
    'experiment.refresh_board_connections': 'Reopened the connections to the boards',
    'experiment.reset_board': 'Reset board {id}',
    'digitizer.set_setting_online': 'Set register {setting} of board {id} to {value}',
    'digitizer.set_full_config': 'Replaced the configuration of board {id}',
    'digitizer.set_polarity': 'Set the polarity of board {id} channel {channel} to {value}',
    'digitizer.set_channel_enable': 'Set channel {channel} of board {id} enabled to {value}',
    'digitizer.start_board_scan': 'Started a scan for boards',
    'digitizer.cancel_board_scan': 'Cancelled the scan for boards',
    'sis3316.set_settings': 'Changed the settings of SIS3316 board {board_id}',
    'daq.set_board_settings': 'Changed the settings of board {board_id}',
    'sis3316.clear_onboard_histograms': 'Cleared the on-board histograms of SIS3316 board {board_id}',
    # Beam current
    'current.set_module_type': 'Chose the current module {module_type}',
    'current.update_module_settings': 'Changed the settings of the current module',
    'current.set_plugin_settings': 'Changed the settings of the current module {key}',
    'current.set_ip_port': 'Set the address of the current module to {ip}:{port}',
    'current.connect': 'Connected the current module',
    'current.start_acquisition': 'Started the current measurement for run {run_number}',
    'current.stop_acquisition': 'Stopped the current measurement',
    'current.set_setting': 'Set {settings} of the current module to {value}',
    'current.reset_device': 'Reset the current module',
    'current.reset_total_accumulated': 'Reset the accumulated charge',
    'current.set_graphite_config': 'Changed where the beam current is sent in Graphite',
    # Calibrations
    'calib.put_channel': 'Changed the calibration of board {board_id} channel {channel}',
    'calib.set_calib': 'Changed the calibration of board {board_id} channel {channel}',
    # Histogram dashboard and ROIs
    'histograms.replace_dashboard_config': 'Replaced the histogram dashboard',
    'histograms.update_dashboard_settings': 'Changed the settings of the histogram dashboard',
    'histograms.add_dashboard_histogram': 'Added a histogram to the dashboard',
    'histograms.update_dashboard_histogram': 'Changed the histogram {histogram_id}',
    'histograms.delete_dashboard_histogram': 'Removed the histogram {histogram_id}',
    'histograms.reorder_dashboard_histograms': 'Reordered the histograms of the dashboard',
    'histograms.clear_dashboard_zoom': 'Reset the zoom of every histogram',
    'histograms.add_dashboard_roi': 'Added an ROI to the histogram {histogram_id}',
    'histograms.update_dashboard_roi': 'Changed the ROI {roi_id} of the histogram {histogram_id}',
    'histograms.delete_dashboard_roi': 'Removed the ROI {roi_id} of the histogram {histogram_id}',
    'histograms.set_rebin_factor': 'Set the rebinning of the histograms to {factor}',
    'histograms.activate_waveforms': 'Turned waveform recording on for every board',
    'histograms.deactivate_waveforms': 'Turned waveform recording off for every board',
    'histograms.activate_waveforms_board': 'Turned waveform recording on for board {board_id}',
    'histograms.deactivate_waveforms_board': 'Turned waveform recording off for board {board_id}',
    'coincidences.put_config': 'Changed the coincidence gates',
    'coincidences.reset': 'Cleared the coincidence spectra',
    'coincidences.align': 'Measured the time alignment of the gate {gate_id}',
    # The logbook's own entries
    'logbook.create_entry': _entry('Wrote'),
    'logbook.update_entry': _entry('Edited'),
    'logbook.delete_entry': _entry('Deleted'),
    'logbook.resolve_entry': _resolve_entry,
    'logbook.add_attachment': lambda a: _entry('Attached a file to')(a),
    'logbook.delete_attachment': lambda a: f"Removed the attachment {a.get('name')} from "
                                           f"{_entry('')(a).strip()}",
    'logbook.post_entry_to_elog': lambda a: _entry('Posted to the ELOG')(a),
    'logbook.set_types': 'Changed the types of logbook entry',
    # ELOG, monitoring, notifications, alert rules
    'elog.set_settings': 'Changed the ELOG settings',
    'elog.post_entry': 'Posted an entry to the ELOG',
    'elog.start_import': 'Imported an ELOG into the logbook',
    # A refused add (no answer, a port in use) is what was tried, not done.
    'slow_control.add_device': lambda a: (f"{'Added' if a.ok else 'Tried to add'} the slow-control device "
                                          f"{a.get('device', a.get('label'))} on {a.get('port')}"),
    'slow_control.update_device': lambda a: (
        (f"Made {a.get('device')} read only" if a.get('read_only') == 'on' else
         f"Allowed commands on {a.get('device')}" if a.get('read_only') == 'off' else
         f"Changed the slow-control device {a.get('device')}") if a.ok else
        f"Tried to change the slow-control device {a.get('device')}"),
    'slow_control.remove_device': lambda a: (f"Removed the slow-control device {a.get('device')}" if a.ok else
                                             f"Tried to remove the slow-control device {a.get('device')}"),
    'slow_control.device_action': lambda a: (f'Sent "{a.get("action_label")}" to {a.get("device")}' if a.ok else
                                             f'Tried to send "{a.get("action_label")}" to {a.get("device")} (refused)'),
    'slow_control.start_discovery': 'Looked for slow-control devices on the serial ports',
    'slow_control.put_scheme': lambda a: (('Changed the slow-control scheme' if str(a.get('items', '0')) != '0' else
                                           'Removed the slow-control scheme') if a.ok else
                                          'Tried to change the slow-control scheme'),
    'slow_control.connect_device': 'Asked {device} to connect (a chassis is never taken from another computer)',
    'slow_control.take_over_device': lambda a: (f"Took {a.get('device')} over from another computer" if a.ok else
                                                f"Tried to take {a.get('device')} over from another computer"),
    'slow_control.put_interlocks': lambda a: (f"Changed the interlocks of {a.get('device')}" if a.ok else
                                              f"Tried to change the interlocks of {a.get('device')}"),
    'slow_control.remove_unloaded': lambda a: (
        f"Took the stored slow-control device {a.get('device', a.get('label'))} (not loaded) out of the file" if a.ok
        else f"Tried to take the stored slow-control device {a.get('label')} out of the file"),
    'slow_control.put_protect': lambda a: (f"Changed the trips of {a.get('device')}" if a.ok else
                                           f"Tried to change the trips of {a.get('device')}"),
    'slow_control.acknowledge_trip': lambda a: (f"Acknowledged the trip {a.get('trip')} of {a.get('device')}" if a.ok
                                                else f"Tried to acknowledge the trip {a.get('trip')} of {a.get('device')}"),
    'slow_control.release_device': lambda a: (f"Released {a.get('device')} for another computer" if a.ok else
                                              f"Tried to release {a.get('device')}"),
    'slow_control.load_stored_setup': lambda a: (
        f"Loaded the slow-control setup {a.get('setup')}: added {a.get('added') or 'none'}, "
        f"updated {a.get('updated') or 'none'}" if a.ok else 'Tried to load a slow-control setup (nothing changed)'),
    'slow_control.save_stored_setup': 'Saved the slow-control setup {setup} on the DAQ computer',
    # A setup file: which devices it added or changed (a refused one changed nothing).
    'slow_control.load_setup': lambda a: (
        f"Loaded a slow-control setup: added {a.get('added') or 'none'}, updated {a.get('updated') or 'none'}"
        if a.ok else 'Tried to load a slow-control setup (nothing changed)'),
    'grafana.set_settings': 'Changed the Grafana settings',
    'grafana.update_alert_rule': 'Changed the Grafana alert rule {uid}',
    'stats.set_graphite_config': 'Changed where rates and trends are kept (Settings → Monitoring)',
    'stats.set_sampling': 'Changed how often statistics are sampled',
    'stats.add_path': 'Added the metric {path} to the statistics',
    'stats.update_path': 'Changed the metric {path} of the statistics',
    'stats.remove_path': 'Removed the metric {path} from the statistics',
    'stats.set_pinned': 'Changed the pinned metrics',
    'notifications.set_telegram': 'Changed the Telegram settings',
    'notifications.set_zulip': 'Changed the Zulip settings',
    'notifications.set_email': 'Changed the e-mail settings of the alarms',
    'notifications.set_webhook': 'Changed the webhooks of the alarms',
    'notifications.set_routing': 'Changed which alarms go to which transport',
    'notifications.acknowledge_alarm': _acknowledged,
    'notifications.mute_alarms': _muted,
    'notifications.unmute_alarms': 'Switched the alarm messages back on',
    'notifications.test_transport': 'Sent a test message through {transport}',
    'notifications.add_rule': _rule_named('Added'),
    'notifications.update_rule': _rule_named('Changed'),
    'notifications.delete_rule': _rule_named('Deleted'),
    'notifications.set_settings': 'Changed the notification settings',
    'notifications.set_watcher': _watcher,
    'notifications.clear_events': 'Deleted the alert history',
    'notifications.run_recovery_action': 'Ran the recovery action {name}',
    # The System page
    'diagnostics.set_settings': 'Changed the free disk space below which the System page warns',
    'diagnostics.check_databases': 'Ran the integrity check of the databases',
    'diagnostics.make_bundle': 'Downloaded a support bundle (settings without secrets, log, diagnostics)',
    'experiment.set_telegram_settings': 'Changed the Telegram settings',
    'experiment.test_telegram': 'Sent a test message through Telegram',
    # Analysis
    'analysis.create_workflow': 'Saved a new analysis workflow',
    'analysis.update_workflow': 'Changed the analysis workflow {ident}',
    'analysis.load_workflow': 'Opened the analysis workflow {ident}',
    'analysis.execute': 'Ran an analysis',
    'analysis.convert_batch': 'Started a batch conversion of runs',
    'analysis.create_report': 'Saved the analysis report "{name}"',
    'analysis.add_report_version': 'Saved a new version of the analysis report {ident}',
    'analysis.update_report': 'Changed the analysis report {ident}',
    'analysis.delete_report': 'Deleted the analysis report {ident}',
    # Getting data out
    'exports.create_export': _export('Started'),
    'exports.cancel_export': _export('Stopped'),
    'exports.verify_export': _export('Checked the files of'),
    'exports.delete_export': _export('Removed'),
    'exports.set_export_settings': 'Set exports to be kept for {keep_days} days',
    'deposits.set_repository': lambda a: 'Changed the data repository settings'
                                         + (f" ({a.get('where')})" if a.has('where') else ''),
    'deposits.test_repository': 'Asked the data repository whether it accepts the access token',
    'deposits.create_deposit': _deposit('Made a draft for', ': nothing is published'),
    'deposits.resume_deposit': _deposit('Went on sending'),
    'deposits.stop_deposit': _deposit('Stopped sending'),
    'deposits.refresh_deposit': _refresh_deposit,
    'deposits.publish_deposit': lambda a: _deposit('PUBLISHED' if a.ok else 'Asked to publish')(a),
    'deposits.discard_deposit': _deposit('Discarded the draft of'),
    'deposits.delete_deposit': _deposit('Took off the list'),
    # Backups
    'backup.create_backup': 'Made a backup of the experiment',
    'backup.delete_backup': 'Deleted the backup {name}',
    # Accounts and the installation
    'auth.login': _login,
    'auth.setup': lambda a: f"Set up the installation: first administrator {a.get('username')}",
    'auth.change_password': 'Changed their own password',
    'auth.create_user': 'Created the account {username} ({role})',
    'auth.register': 'Registered the account {username} (by the person themself)',
    'auth.approve_user': lambda a: f"Approved the account {a.get('target', '#' + a.get('user_id'))} as {a.get('role')}",
    'auth.update_user': _update_user,
    'auth.delete_user': lambda a: f"Removed the account {a.get('target', '#' + a.get('user_id'))}",
    'auth.create_token': lambda a: (f"Made the API token {a.get('name')} ({a.get('role', 'viewer')}"
                                    f"{', read-only' if a.body.get('read_only') is True else ''})"),
    'auth.revoke_token': lambda a: f"Revoked their API token {a.get('api_token', '#' + a.get('token_row_id'))}",
    'auth.revoke_any_token': lambda a: (f"Revoked the API token {a.get('api_token', '#' + a.get('token_row_id'))}"
                                        f" of {a.get('target', 'an account that is gone')}"),
    'site.set_settings': "Changed the installation's settings",
    'site.set_logo': "Changed the installation's logo",
    'site.install_plugin': 'Installed a plug-in file ({kind})',
    'site.remove_plugin': 'Removed the plug-in file {name} ({kind})',
    'site.delete_logo': "Removed the installation's logo",
    'updates.check_updates': 'Asked whether a newer version of WebDAQ exists',
    'updates.set_update_settings': 'Changed how this installation is updated (channel, pinned version)',
    'updates.install_update': lambda a: (f"Installed version {a.get('version', '?')} of WebDAQ: the DAQ server restarts"
                                         if a.ok else f"Asked to install version {a.get('version', '?')} of WebDAQ"),
    'updates.upload_update': 'Brought a release of WebDAQ as a file, to be installed',
    'updates.go_back': lambda a: ('Went back to the version of WebDAQ before the last update: the DAQ server restarts'
                                  if a.ok else 'Asked to go back to the version of WebDAQ before the last update'),
    'updates.set_schedule': 'Planned the installation of version {version} of WebDAQ for {at}',
    'updates.delete_schedule': 'Cancelled the planned installation of an update',
    'experiments.create_experiment': 'Made the new experiment {name}',
    'experiments.add_experiment': 'Put the folder {directory} on the list of experiments',
    'experiments.set_base': 'Set the folder for new experiments to {directory}',
    'experiments.update_experiment': lambda a: _update_experiment(a),
    'experiments.open_experiment': lambda a: (f"Opened the experiment {a.get('experiment', a.get('experiment_id'))}"
                                              f"{': the DAQ server restarts in it' if a.ok else ''}"),
    'site.save_template': 'Saved this experiment as the template for new ones',
    'site.clear_template': 'Removed the template for new experiments',
    'setup.set_guide': lambda a: {'done': 'Finished the setup guide',
                                  'dismissed': 'Closed the setup guide',
                                  'pending': 'Started the setup guide'}.get(
                                      a.get('status'), 'Went on with the setup guide'),
    'setup.set_demo': lambda a: f"Switched demo mode {_on_off(a, 'enabled')} "
                                f"(simulated boards and beam current)",
    'backup.set_backup_settings': lambda a: 'Turned the automatic backups '
                                            f"{_on_off(a, 'automatic')}",
    # The server
    'ui.server_control': _server_control,
    'diagnostics.restart_server': _restart_server,
}

# For an endpoint the table does not know: its name read aloud, when the name
# starts with a verb that reads as an action ("stats.set_sampling" → "Stats:
# set sampling"). A name that does not is still recorded — nothing is ever
# dropped for want of a sentence — but tests/test_audit.py fails until it has
# a sentence here or a line in NOT_RECORDED, so a new route gets looked at.
_VERBS = ('set_', 'update_', 'add_', 'remove_', 'delete_', 'create_', 'start_', 'stop_',
          'reset_', 'clear_', 'save_', 'put_', 'replace_', 'enable_', 'disable_', 'cancel_',
          'rename_', 'restore_', 'import_', 'upload_', 'run_', 'apply_', 'move_', 'write_',
          'append_', 'activate_', 'deactivate_', 'reorder_', 'send_', 'post_')


def has_generic_sentence(endpoint: str) -> bool:
    return endpoint.rsplit('.', 1)[-1].startswith(_VERBS)


def _generic_sentence(endpoint: str) -> str:
    blueprint, _, name = endpoint.rpartition('.')
    words = name.replace('_', ' ')
    return f"{blueprint.replace('_', ' ').capitalize()}: {words}" if blueprint else words.capitalize()


def covered(endpoint: str) -> bool:
    """Whether this endpoint has been thought about: a sentence of its own, a
    name that reads as one, or a stated reason not to be recorded."""
    return endpoint in SENTENCES or endpoint in NOT_RECORDED or has_generic_sentence(endpoint)


def sentence(endpoint: str, status, args, body, extra=None) -> str:
    asked = _Asked(endpoint, status, args, body, extra)
    template = SENTENCES.get(endpoint)
    try:
        if callable(template):
            return str(template(asked))
        if template:
            return template.format_map(_Fields(asked))
    except Exception as e:
        logger.debug(f'audit sentence for {endpoint}: {e}')
    return _generic_sentence(endpoint)


# ── The hook ─────────────────────────────────────────────────────────────────

def should_record(endpoint: Optional[str], method: str) -> bool:
    # No endpoint: an address this server does not have (404), or a method it
    # does not take there (405). Noise from scanners and typos, not actions.
    if not endpoint or endpoint in NOT_RECORDED:
        return False
    from ..utils.jwt_utils import ACTING_GETS
    if method in _READ_METHODS:
        # HEAD as well: Flask answers it with the same function, so it acts.
        return method in ('GET', 'HEAD') and endpoint in ACTING_GETS
    return True


MAX_PATH = 300


class _AnonymousLimit:
    """
    Requests without a session cannot be allowed to push the real history out
    of the files: someone without an account could otherwise erase the trail
    by sending rubbish until it rotates away. Per address, the first few in a
    minute are recorded; the rest are counted, and the count is written with
    the next one that is.
    """

    PER_MINUTE = 20

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: Dict[str, List[float]] = {}     # address → [window start, recorded, dropped]

    def allow(self, address: str) -> Optional[int]:
        """None to drop this one; otherwise how many were dropped before it."""
        now = self._clock()
        with self._lock:
            if len(self._seen) > 2000:
                self._seen = {a: s for a, s in self._seen.items() if now - s[0] < 60}
            state = self._seen.get(address)
            if state is None or now - state[0] >= 60:
                dropped = int(state[2]) if state else 0
                self._seen[address] = [now, 1, 0]
                return dropped
            if state[1] >= self.PER_MINUTE:
                state[2] += 1
                return None
            state[1] += 1
            return 0

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


anonymous_limit = _AnonymousLimit()
# The same, per account, for requests that were refused.
refused_limit = _AnonymousLimit()


def _account():
    """The account of this request, also on the addresses that are open
    without one (the login page's server controls check the session themselves)."""
    from ..utils.jwt_utils import current_account, session_matches
    user = current_account()
    if user is not None:
        return user
    try:
        from flask_jwt_extended import get_jwt, get_jwt_identity, verify_jwt_in_request
        from .. import db
        from ..models.user import User
        if verify_jwt_in_request(optional=True) is None:
            return None
        user = db.session.get(User, int(get_jwt_identity()))
        if user is None or not user.active or not session_matches(user, get_jwt()):
            return None
        return user
    except Exception:
        return None


def _json_body(request):
    """The request's JSON, or a word about what it was instead."""
    if (request.content_length or 0) > 512 * 1024:
        return {'_body': f'{request.content_length} bytes, not kept'}
    body = request.get_json(silent=True)
    if body is None and (request.content_length or 0) > 0:
        kind = (request.mimetype or 'unknown type')[:80]
        return {'_body': f'{request.content_length} bytes of {kind}, not kept'}
    return body


def _whole_number(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 0 <= number < 2 ** 53 else None


def _note_before():
    """
    before_request: what will no longer be there to ask once the view has run —
    the number of the run being stopped (it moves on), the name of the account
    being removed.
    """
    try:
        from flask import g, request
        endpoint = request.endpoint
        if endpoint == 'experiment.stop_run':
            from .. import boards as board_domain
            daq = board_domain.get_manager()
            if daq.is_running():
                g.audit_run = _whole_number(daq.get_run_number())
        elif endpoint in ('auth.update_user', 'auth.delete_user', 'auth.approve_user'):
            from .. import db
            from ..models.user import User
            user_id = (request.view_args or {}).get('user_id')
            if isinstance(user_id, int) and user_id < 2 ** 63:
                user = db.session.get(User, user_id)
                if user is not None:
                    g.audit_target = user.username
        elif endpoint in ('experiments.update_experiment', 'experiments.open_experiment'):
            from . import experiments
            import experiment_choice
            wanted = (request.view_args or {}).get('experiment_id')
            for entry in experiment_choice.read()['experiments']:
                if experiments.ident(entry['directory']) == wanted:
                    g.audit_experiment = entry['name']
                    break
        elif endpoint in ('auth.revoke_token', 'auth.revoke_any_token'):
            from . import api_tokens
            token = api_tokens.get((request.view_args or {}).get('token_row_id'))
            if token is not None:
                g.audit_api_token = token.name
                owner = api_tokens.owner_of(token)
                if owner is not None and endpoint == 'auth.revoke_any_token':
                    g.audit_target = owner.username
    except Exception as e:
        logger.debug(f'audit, before the request: {e}')
    return None


def _webhook_addresses_shortened(body, removed: List[str]):
    """The address of a webhook is its password (a Slack or Teams address is
    nothing but a long secret path), so only the server it points at is kept."""
    if not isinstance(body, dict) or not isinstance(body.get('endpoints'), list):
        return body
    from urllib.parse import urlsplit
    endpoints = []
    def shortened(url: str) -> str:
        try:
            parts = urlsplit(url)
            kept = f'{parts.scheme}://{parts.hostname or ""}/' if parts.scheme else ''
        except ValueError:
            kept = ''
        _note_removed(url, removed)
        return kept + REDACTED

    for endpoint in body['endpoints']:
        if isinstance(endpoint, dict) and isinstance(endpoint.get('url'), str):
            endpoint = dict(endpoint, url=shortened(endpoint['url']))
        elif isinstance(endpoint, str):
            # Sent wrongly (a plain address, refused with 400): still an
            # address, kept out of the trail the same way.
            endpoint = shortened(endpoint)
        elif not isinstance(endpoint, dict):
            endpoint = REDACTED
        endpoints.append(endpoint)
    return dict(body, endpoints=endpoints)


def _record_request(response):
    from flask import g, request

    endpoint = request.endpoint
    if not should_record(endpoint, request.method):
        return
    status = response.status_code
    body = _json_body(request)
    if _is_noop(endpoint, body):
        return

    account = _account()
    from .accounts import client_address
    address = client_address(request.remote_addr, request.headers.get('X-Forwarded-For'))

    # An address is a few dozen characters; what a client put in a header
    # behind a proxy can be anything.
    address = (address or '')[:64]

    details: Dict[str, Any] = {}
    suppressed = 0
    if account is None:
        suppressed = anonymous_limit.allow(address)
        if suppressed is None:
            return
        if suppressed:
            details['unrecorded_before'] = (f'{suppressed} more request(s) without a session from '
                                            f'this address in the minute before were not recorded')
    elif status >= 400:
        # Refusals are recorded — who tried matters — but an account that is
        # refused over and over (a viewer's script, someone locked out of a
        # restricted experiment) must not be able to push the history of what
        # was actually done out of the files.
        suppressed = refused_limit.allow(f'account:{account.id}')
        if suppressed is None:
            return
        if suppressed:
            details['unrecorded_before'] = (f'{suppressed} more refused request(s) from this account '
                                            f'in the minute before were not recorded')

    # The parts of the address are named by the routes, not by whoever sent
    # the request, so their names are not judged — except that a register or a
    # setting called like a secret has a value that is one.
    removed: List[str] = []
    raw_args = dict(request.view_args or {})
    # Whole, the address of a request can be as long as the web server allows.
    path = request.path if len(request.path) <= MAX_PATH else request.path[:MAX_PATH] + '…'
    args = {str(name): sanitise(value) for name, value in raw_args.items()}
    if is_secret_name(str(raw_args.get('setting') or raw_args.get('settings') or '')):
        if 'value' in args:
            _note_removed(raw_args.get('value'), removed)
            args['value'] = REDACTED
        if isinstance(body, dict) and 'value' in body:
            _note_removed(body.get('value'), removed)
            body = dict(body, value=REDACTED)
        path = request.url_rule.rule if request.url_rule is not None else ''
    if endpoint == 'notifications.set_webhook':
        body = _webhook_addresses_shortened(body, removed)
    elif endpoint == 'notifications.test_transport' and isinstance(body, dict) \
            and isinstance(body.get('endpoint'), (str, dict)):
        # A webhook tried out is its address too.
        shortened = _webhook_addresses_shortened({'endpoints': [body['endpoint']]}, removed)
        body = dict(body, endpoint=shortened['endpoints'][0])
    query = sanitise(request.args.to_dict(flat=True), removed=removed) if request.args else {}
    clean_body = sanitise(body, removed=removed)
    if args:
        details['args'] = args
    if query:
        details['query'] = query
    if clean_body not in (None, {}, []):
        details['body'] = clean_body

    answer = None
    if response.is_json and not response.direct_passthrough:
        try:
            answer = response.get_json(silent=True)
        except Exception:
            answer = None
    answer = answer if isinstance(answer, dict) else {}

    # Which run it concerns, where the request says.
    run = None
    for source in (raw_args, body if isinstance(body, dict) else {}):
        for name in ('run_number', 'run'):
            if run is None and name in source:
                run = _whole_number(source.get(name))
    extra: Dict[str, Any] = {}
    if endpoint == 'experiment.stop_run':
        run = getattr(g, 'audit_run', None)
    elif endpoint == 'experiment.start_run' and 200 <= status < 300:
        # After the view: the number the run really got (a start can move it
        # past a run that already has data).
        try:
            from .. import boards as board_domain
            run = _whole_number(board_domain.get_manager().get_run_number())
        except Exception:
            run = None
    if endpoint in ('experiment.start_run', 'experiment.stop_run') and run is not None:
        extra['run'] = run
    # What a route says about its own request, for the sentence and the
    # record: the subject of the logbook entry that was edited or removed.
    said = getattr(g, 'audit_extra', None)
    if isinstance(said, dict):
        cleaned = sanitise(said)
        extra.update({k: v for k, v in cleaned.items() if not isinstance(v, (dict, list))})
        details['about'] = cleaned
        if run is None:
            run = _whole_number(said.get('run_number'))
    target = getattr(g, 'audit_target', None)
    if target:
        extra['target'] = target
        details['account'] = target
    experiment = getattr(g, 'audit_experiment', None)
    if experiment:
        extra['experiment'] = experiment
        details['experiment'] = experiment
    revoked = getattr(g, 'audit_api_token', None)
    if revoked:
        # Under a name the cleaning does not take for a secret: it is the
        # token's label, not the token.
        extra['api_token'] = revoked
        details['revoked'] = revoked

    user = account.username if account is not None else None
    # What they were in this experiment (its access list may give another role
    # than the installation's), which is what decided whether they could.
    role = (getattr(g, 'experiment_role', None) or account.role) if account is not None else None
    if account is None and endpoint in ('auth.login', 'auth.setup', 'auth.register') and 200 <= status < 300:
        # The session did not exist when the request arrived: the answer says
        # whose it is.
        user = answer.get('username') if isinstance(answer.get('username'), str) else None
        role = answer.get('role') if isinstance(answer.get('role'), str) else None

    # A request made with an API token is its owner's, and says which token.
    via = None
    try:
        from ..utils.jwt_utils import current_token
        token = current_token()
        via = token.name if token is not None else None
    except Exception:
        via = None

    message = ''
    if status >= 400:
        said = answer.get('message') or answer.get('error') or answer.get('msg')
        # An answer often repeats what was sent ("'x' is not a number").
        message = without(said, removed) if isinstance(said, str) else ''

    blueprint = endpoint.split('.', 1)[0]
    record(endpoint, without(sentence(endpoint, status, args, clean_body, extra), removed),
           user=user, role=role, address=address, method=request.method, path=path,
           status=status, run=run, details=details, message=message, cleaned=True, via=via,
           scope='installation' if blueprint in INSTALLATION_BLUEPRINTS else 'experiment')


def _after(response):
    """after_request: record, and hand the response back untouched."""
    try:
        _record_request(response)
    except Exception as e:
        logger.debug(f'audit, after the request: {e}')
    return response


def init_app(app) -> None:
    """Record every request that changes something (see the module comment)."""
    app.before_request(_note_before)
    app.after_request(_after)


# ── Reading ──────────────────────────────────────────────────────────────────

class QueryError(ValueError):
    """A filter that cannot be understood; the message is for the person asking."""


MAX_LIMIT = 500
DEFAULT_LIMIT = 100


def parse_time(text, what: str) -> Optional[float]:
    """An ISO 8601 time as seconds since 1970; without an offset, local time."""
    if text is None or str(text).strip() == '':
        return None
    value = str(text).strip()
    if value[-1:] in ('Z', 'z'):
        value = value[:-1] + '+00:00'
    try:
        moment = datetime.fromisoformat(value)
        return moment.timestamp()
    except (ValueError, OverflowError, OSError):
        raise QueryError(f"'{what}' has to be a time like 2026-03-14T08:00 or "
                         f'2026-03-14T08:00:00+01:00.')


def parse_cursor(text):
    if text is None or text == '':
        return None
    try:
        ts, ident = str(text).split('~', 1)
        ts = float(ts)
        if ts != ts or ts in (float('inf'), float('-inf')) or not re.fullmatch(r'[0-9a-f]{1,32}', ident):
            raise ValueError
        return ts, ident
    except ValueError:
        raise QueryError("'cursor' is not one this server gave.")


def parse_filters(args) -> Dict[str, Any]:
    """The filters of a query string, checked. Raises QueryError."""
    filters: Dict[str, Any] = {
        'since': parse_time(args.get('since'), 'since'),
        'until': parse_time(args.get('until'), 'until'),
        'user': (args.get('user') or '').strip().lower(),
        'action': (args.get('action') or '').strip(),
        'kind': (args.get('kind') or '').strip().lower(),
        'q': (args.get('q') or '').strip().lower(),
        'run': None,
        'refused': (args.get('refused') or '').strip().lower() in ('1', 'true', 'yes'),
    }
    if filters['since'] is not None and filters['until'] is not None \
            and filters['since'] > filters['until']:
        raise QueryError("'since' is later than 'until'.")
    for name, most in (('user', 64), ('action', 100), ('q', 200)):
        if len(filters[name]) > most:
            raise QueryError(f"'{name}' is at most {most} characters.")
    if filters['kind'] and filters['kind'] not in KINDS:
        raise QueryError(f"'kind' is one of: {', '.join(KINDS)}.")
    run = args.get('run')
    if run is not None and str(run).strip() != '':
        filters['run'] = _whole_number(run)
        if filters['run'] is None:
            raise QueryError("'run' has to be a run number.")
    return filters


def parse_limit(text, default: int = DEFAULT_LIMIT) -> int:
    if text is None or str(text).strip() == '':
        return default
    try:
        limit = int(str(text).strip())
    except ValueError:
        raise QueryError("'limit' has to be a number.")
    if limit < 1:
        raise QueryError("'limit' has to be at least 1.")
    return min(limit, MAX_LIMIT)


def _matches(entry: Dict[str, Any], filters: Dict[str, Any]) -> bool:
    ts = entry.get('ts')
    ts = ts if isinstance(ts, (int, float)) else 0.0
    if filters['since'] is not None and ts < filters['since']:
        return False
    if filters['until'] is not None and ts > filters['until']:
        return False
    if filters['user'] and str(entry.get('user') or '').lower() != filters['user']:
        return False
    if filters['action'] and not str(entry.get('action') or '').startswith(filters['action']):
        return False
    if filters['kind'] and entry.get('kind') != filters['kind']:
        return False
    if filters['run'] is not None and entry.get('run') != filters['run']:
        return False
    if filters['refused']:
        status = entry.get('status')
        if not (isinstance(status, int) and status >= 400):
            return False
    if filters['q']:
        try:
            text = json.dumps(entry, ensure_ascii=False, default=str).lower()
        except (TypeError, ValueError):
            return False
        if filters['q'] not in text:
            return False
    return True


def search(scope: str, filters: Dict[str, Any], limit: Optional[int] = DEFAULT_LIMIT,
           cursor=None):
    """
    Entries newest first. Returns (entries, next_cursor): pass the cursor back
    for the ones before. `limit` None is all of them (the export).
    """
    found: List[Dict[str, Any]] = []
    more = False
    waiting = cursor is not None
    for entry in log_for(scope).entries():
        if waiting:
            # Older than the cursor's entry: it itself, then anything written
            # before it. By time as well as by name, so a cursor whose entry
            # has since rotated away still finds its place.
            ts = entry.get('ts') if isinstance(entry.get('ts'), (int, float)) else 0.0
            if entry.get('id') == cursor[1]:
                waiting = False
                continue
            if ts >= cursor[0]:
                continue
            waiting = False
        if not _matches(entry, filters):
            continue
        if limit is not None and len(found) >= limit:
            more = True
            break
        found.append(entry)
    next_cursor = None
    if more and found:
        last = found[-1]
        next_cursor = f"{float(last.get('ts') or 0):.3f}~{last.get('id') or '0'}"
    return found, next_cursor


CSV_COLUMNS = ('time', 'user', 'role', 'address', 'kind', 'action', 'summary', 'status',
               'message', 'run', 'method', 'path', 'details')


def who(entry: Dict[str, Any]) -> Optional[str]:
    """The account, and the API token it acted through where it did:
    "ana via token night-shift monitor"."""
    user, via = entry.get('user'), entry.get('via')
    return f'{user} via {via}' if user and via else user


def csv_rows(entries) -> Iterator[List[str]]:
    """Rows for a spreadsheet, header first."""
    yield list(CSV_COLUMNS)
    for e in entries:
        details = e.get('details')
        row = [e.get('at'), who(e), e.get('role'), e.get('address'), e.get('kind'),
               e.get('action'), e.get('summary'), e.get('status'), e.get('message'),
               e.get('run'), e.get('method'), e.get('path'),
               json.dumps(details, ensure_ascii=False, default=str) if details else '']
        yield [_cell(value) for value in row]


def _cell(value) -> str:
    text = '' if value is None else str(value)
    # A spreadsheet runs a cell that starts like a formula; these are words
    # typed by whoever made the request.
    if text[:1] in ('=', '+', '-', '@', '\t', '\r'):
        text = "'" + text
    return text
