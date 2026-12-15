"""
What may leave the installation in a support bundle, and what never does.

A support bundle (services/support_bundle.py) is one file a laboratory sends to
someone outside it. It must carry the configuration, because that is where most
problems are, and it must not carry a single password, token, bot key, webhook
address, session key, setup code or token hash. Three rules, each closed by
default:

* by file — every settings file has a policy written out below. A file this
  module has never heard of is NOT included (the bundle only says that it was
  left out): a file added to conf/ next year cannot leak because nobody
  thought of it. tests/test_support_bundle.py fails when the code starts
  writing a conf/ file that has no policy here.
* by key — in a file that is included, the value under any name that looks
  like a secret is removed, at any depth. The files that exist to hold
  credentials are stricter: only the keys named for them are kept at all.
* by value — every text that goes into the bundle (settings, log lines, the
  audit trail, the diagnostics) is scrubbed of what looks like a credential
  wherever it stands, and of every secret that was removed from a settings
  file or read from the installation directory: a token that was logged is
  taken out of the log because it is known, not because it was recognised.

Standard library only, and nothing of the application is imported: this is
also used by `standalone.py support-bundle` when the server does not start.
"""

import re
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

REMOVED = '[removed]'

# ── By key name ──────────────────────────────────────────────────────────────
# However it is spelled: bot_token, apiKey, "Webhook URL", X-Api-Key. The short
# words only as whole words: "keyboard" and "author" are not secrets.
_SECRET_PARTS = ('password', 'passwd', 'passphrase', 'token', 'secret', 'apikey', 'authorization',
                 'setupcode', 'webhook', 'credential', 'cookie', 'signature', 'privatekey',
                 'sessionkey', 'tokenhash', 'passwordhash')
_SECRET_WORDS = frozenset({'key', 'pwd', 'auth', 'pass', 'hash', 'salt', 'jwt', 'bearer', 'session'})
_CAMEL = re.compile(r'(?<=[a-z0-9])(?=[A-Z])')
_WORDS = re.compile(r'[^a-z0-9]+')


def is_secret_key(name: Any) -> bool:
    if not isinstance(name, str):
        return False
    words = [w for w in _WORDS.split(_CAMEL.sub('_', name).lower()) if w]
    joined = ''.join(words)
    return any(part in joined for part in _SECRET_PARTS) or any(w in _SECRET_WORDS for w in words)


# ── By value, in running text ────────────────────────────────────────────────
# Each pattern says what it is for; the order matters only in that the more
# specific come first.
_IN_TEXT = (
    # An API token of this program (services/api_tokens.py): wdq_<id>_<secret>.
    (re.compile(r'\bwdq_[A-Za-z0-9_-]{4,}'), 'wdq_' + REMOVED),
    # Authorization headers, as logged or pasted.
    (re.compile(r'(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}'), r'\1 ' + REMOVED),
    # A session (JWT), wherever it stands.
    (re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*'), REMOVED),
    # A Telegram bot key (<digits>:<35 characters>), bare or inside the address
    # the bot is called at.
    (re.compile(r'\b(?:bot)?\d{6,12}:[A-Za-z0-9_-]{30,}'), REMOVED),
    # A webhook address is a password with a host name in front: keep the host.
    (re.compile(r'(?i)(https?://[^/\s"\'<>]+)/(?:[^\s"\'<>]*/)?(?:[^\s"\'<>/]*webhook|hooks?/|services/)'
                r'[^\s"\'<>]*'), r'\1/' + REMOVED),
    (re.compile(r'(?i)(https?://hooks?\.[^/\s"\'<>]+)/[^\s"\'<>]+'), r'\1/' + REMOVED),
    # name=value and name: value, as in a query string, a header or a log line.
    (re.compile(r'(?i)((?:password|passwd|passphrase|pwd|token|secret|api[_-]?key|(?<![A-Za-z0-9])key|'
                r'authorization|setup[ _-]?code)["\']?\s*[=:]\s*["\']?)[^\s&;,"\']+'), r'\1' + REMOVED),
    # "the setup code 3F9A-11C2" as the server prints it at its first start,
    # and the code alone (services/accounts.py: XXXX-XXXX, capitals).
    (re.compile(r'(?i)(setup code\s+)\S+'), r'\1' + REMOVED),
    (re.compile(r'\b[0-9A-F]{4}-[0-9A-F]{4}\b'), REMOVED),
    # user:password@host in an address.
    (re.compile(r'(?i)(://[^/\s:@]+:)[^@\s/]+@'), r'\1' + REMOVED + '@'),
    # A long run of hexadecimal digits: the session key, a token's hash, a
    # password hash. Also a git commit or a checksum, which nobody misses.
    (re.compile(r'\b[0-9a-fA-F]{32,}\b'), REMOVED),
)

# A value shorter than this is not searched for in other texts: "1" and "on"
# would be taken out of every line.
_MIN_KNOWN = 6


class Scrubber:
    """Removes secrets from text: what looks like one, and what is known to be one."""

    def __init__(self) -> None:
        self._known: List[str] = []

    def learn(self, value: Any) -> None:
        """Remember a secret (or everything inside a structure of them), so
        that it is removed wherever else it appears."""
        if isinstance(value, dict):
            for item in value.values():
                self.learn(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self.learn(item)
        elif isinstance(value, str):
            text = value.strip()
            if len(text) >= _MIN_KNOWN and text != REMOVED and text not in self._known:
                self._known.append(text)
                # Longest first: a secret that contains another is removed whole.
                self._known.sort(key=len, reverse=True)

    def known(self) -> Tuple[str, ...]:
        return tuple(self._known)

    def known_only(self, text: str) -> str:
        """Only what is known to be a secret, taken out literally: for text
        that was already cleaned and whose form must stay as it is."""
        for secret in self._known:
            if secret in text:
                text = text.replace(secret, REMOVED)
        return text

    def text(self, text: str) -> str:
        text = self.known_only(text)
        for pattern, replacement in _IN_TEXT:
            text = pattern.sub(replacement, text)
        return text

    def value(self, value: Any, only: Optional[FrozenSet[str]] = None,
              plain: FrozenSet[str] = frozenset(), _depth: int = 0) -> Any:
        """A JSON value without its secrets. `only`: the keys kept at the top
        level (everything else there is removed, whatever it is called).
        `plain`: keys that look like a secret and in this file are not one
        (PLAIN_KEYS); their values are scrubbed as any text is."""
        if _depth > 40:
            return REMOVED
        if isinstance(value, dict):
            out: Dict[str, Any] = {}
            for key, item in value.items():
                name = self.text(str(key))
                if _removed(key, only, plain):
                    # Whether something is set is worth knowing; what, is not.
                    out[name] = REMOVED if item not in ('', None, [], {}) else item
                else:
                    out[name] = self.value(item, None, plain, _depth + 1)
            return out
        if isinstance(value, (list, tuple)):
            return [self.value(item, None, plain, _depth + 1) for item in value]
        if isinstance(value, str):
            return self.text(value)
        return value


def _removed(key: Any, only: Optional[FrozenSet[str]], plain: FrozenSet[str]) -> bool:
    if only is not None and key not in only:
        return True
    return is_secret_key(key) and key not in plain


def secrets_in(value: Any, plain: FrozenSet[str] = frozenset()) -> List[Any]:
    """Every value that stands under a secret-looking key: to be learned
    before anything is written, so that the same secret is also taken out of
    the log and of every other file. (What a credentials file loses only
    because its key is not on the list — a host name, a stream — is removed
    there and not hunted elsewhere: "localhost" is not a secret.)"""
    found: List[Any] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if is_secret_key(key) and key not in plain:
                found.append(item)
            else:
                found.extend(secrets_in(item, plain))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.extend(secrets_in(item, plain))
    return found


# ── By file ──────────────────────────────────────────────────────────────────
# KEYS: included; secret-looking keys removed, every text scrubbed.
# A frozenset: included, and ONLY these top-level keys are kept — for the
#       files that exist to hold a credential.
# NEVER: not included, with the reason the bundle gives.
KEYS = 'keys'


class Never(str):
    """Not included; the text is why."""


_CREDENTIALS = 'holds only a secret'
_DATABASE = 'a database: no run data and no accounts are included'

# conf/ of the experiment.
EXPERIMENT_FILES: Dict[str, Any] = {
    'settings.json': KEYS,                # the boards and the run state
    'stats.json': KEYS,                   # where rates and trends are kept
    'current.json': KEYS,                 # the beam-current monitor
    'slow_control.json': KEYS,            # gauges and pumps: ports, names, readings
    'rbd9103.json': KEYS,
    'tetram.json': KEYS,
    'histograms.json': KEYS,
    'histogram-configs.json': KEYS,
    'dashboard-settings.json': KEYS,
    'coincidences.json': KEYS,
    'conversion.json': KEYS,              # the ROOT folder and timestamp unit of conversions
    'alerts.json': KEYS,                  # the alert rules
    'run_fields.json': KEYS,
    'logbook.json': KEYS,
    'experiment.json': KEYS,              # title, people, licence
    'access.json': KEYS,                  # who may open the experiment (names, roles)
    'demo.json': KEYS,
    'backup.json': KEYS,
    'diagnostics.json': KEYS,
    'analysis-workflows.json': KEYS,
    'alert_log.json': KEYS,               # the alerts that fired, as text
    'alarms.json': KEYS,                  # the alarms that are or were on
    'export.json': KEYS,                  # how long exported datasets are kept
    'deposits.json': KEYS,                # what was deposited in a repository, and its DOI
    'alert_delivery.json': KEYS,          # which severity goes where, quiet hours, mute
    'snoozes.json': KEYS,                 # the warnings each person hid for a while, until when
    # The files that exist to hold a credential: only what is named is kept.
    'telegram_settings.json': frozenset({'enabled'}),
    'zulip_settings.json': frozenset({'enabled', 'site', 'stream', 'topic'}),
    'elog_settings.json': frozenset({'enabled', 'url', 'default_attributes'}),
    'grafana_settings.json': frozenset({'url'}),
    # Not the user name, the password or the recipients (people's addresses).
    'email_settings.json': frozenset({'enabled', 'host', 'port', 'security', 'verify_certificate'}),
    # The data repository: its address, never the access token.
    'repository_settings.json': frozenset({'version', 'kind', 'base_url', 'community', 'default_license', 'test'}),
    # A webhook's address is itself the credential.
    'webhook_settings.json': frozenset({'enabled'}),
    # Its last entries go in as audit-experiment.jsonl, scrubbed line by line.
    'audit.jsonl': Never('included separately: its last entries, as audit-experiment.jsonl'),
    # Settings files set aside or kept by utils/conf_files.py.
    'set-aside.jsonl': Never('which settings files were set aside: said in the diagnostics'),
    'elog_import_state.json': KEYS,        # how far the last ELOG import got
}

# Copies of the files above (utils/conf_files.py): the last good copy, and one
# set aside as unreadable. The file itself is what is included.
_COPY = re.compile(r'\.(bak|unreadable-[0-9-]+)$')

# Keys that look like a secret and, in the file named, are not: the "key" of a
# run parameter or of a logbook entry type is its identifier. Allowed by file
# and by name, nowhere else.
PLAIN_KEYS: Dict[str, FrozenSet[str]] = {
    'run_fields.json': frozenset({'key'}),
    'logbook.json': frozenset({'key'}),
}

# A board's registers: <model>_<number>.json (V1730_0.json, SIS3316_2.json).
_BOARD_FILE = re.compile(r'^[A-Za-z][A-Za-z0-9-]*_\d+\.json$')

# The installation directory (server/instance/ or WEBDAQ_HOME).
INSTALLATION_FILES: Dict[str, Any] = {
    'site.json': KEYS,                    # name, modules, update check
    'experiments.json': KEYS,             # the experiments this installation knows
    'setup_guide.json': KEYS,
    'updates.json': KEYS,                 # channel, pinned version, a planned update
    'install-result.json': Never('what the installer showed at the end: it holds the setup code'),
    'secret.key': Never('the key that signs the sessions'),
    'setup.code': Never('the code for the first set-up'),
    'accounts.db': Never('the accounts: names, password hashes and API token hashes'),
    'audit.jsonl': Never('included separately: its last entries, as audit-installation.jsonl'),
    'daq-server.pid': Never('only the number of the running server process'),
}
_INSTALLATION_PATTERNS = (
    (re.compile(r'^control-\d+\.token$'), Never('the token that stops the server from this computer')),
    (re.compile(r'^site-logo\.'), Never('the logo: a picture, not a setting')),
    (re.compile(r'^control-\d+\.address$'), Never('only the address the server listens on: it is in the diagnostics')),
    # What the supervisor did (scripts/webdaq_deploy.py): start times, exit codes, a count.
    (re.compile(r'^supervisor-\d+\.json$'), KEYS),
    (re.compile(r'\.db(-wal|-shm|-journal)?$'), Never(_DATABASE)),
)

UNKNOWN = Never('not a file this version knows how to clean: left out')


def policy_for(area: str, name: str) -> Any:
    """KEYS, a frozenset of the keys kept, or a Never saying why not.
    `area` is 'experiment' (conf/) or 'installation'. Unknown: left out."""
    if area == 'experiment':
        if name in EXPERIMENT_FILES:
            return EXPERIMENT_FILES[name]
        if _COPY.search(name):
            return Never('a copy of a settings file (last good copy or set aside): the file itself is included')
        if _BOARD_FILE.match(name):
            return KEYS
        if name.endswith(('.db', '.db-wal', '.db-shm', '.db-journal')):
            return Never(_DATABASE)
        return UNKNOWN
    if area == 'installation':
        if name in INSTALLATION_FILES:
            return INSTALLATION_FILES[name]
        for pattern, policy in _INSTALLATION_PATTERNS:
            if pattern.search(name):
                return policy
        return UNKNOWN
    return UNKNOWN


def included(policy: Any) -> bool:
    return not isinstance(policy, Never)


def only_keys(policy: Any) -> Optional[FrozenSet[str]]:
    return policy if isinstance(policy, frozenset) else None


def plain_keys(name: str) -> FrozenSet[str]:
    return PLAIN_KEYS.get(name, frozenset())


def known_names(area: str) -> Iterable[str]:
    return (EXPERIMENT_FILES if area == 'experiment' else INSTALLATION_FILES).keys()
