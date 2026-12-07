"""
Who may open this experiment, and as what.

Accounts belong to the installation: one list of people for every experiment
run with it (services/accounts.py). A laboratory that hosts several groups also
needs "this experiment is ours". That is this file, `conf/access.json` in the
measurement directory:

    {"restricted": false, "members": {"<username>": "viewer|operator|admin"}}

    restricted false   (and where there is no file: every experiment made
                       before this existed) every account gets in, with the
                       role it has in the installation. The members are kept
                       but decide nothing.
    restricted true    an account gets in only if it is a member, with the role
                       the list gives it HERE — which may be lower or higher
                       than its role in the installation.

There are therefore two kinds of administrator, and the code names them apart:

    installation administrator   the account's own role is admin. Manages the
                                 accounts, the installation's settings and the
                                 backups. Always gets into every experiment, as
                                 an administrator, whatever its list says:
                                 someone must be able to repair a list that
                                 locks everybody out.
    experiment administrator     a member whose role in the list is admin.
                                 Changes this experiment's settings and this
                                 list. Nothing of the installation.

The role an account has in this experiment — the answer to every question about
the experiment — is `role_in_experiment`. It is not part of the experiment
template: who belongs to an experiment is not something the next one inherits.

A name is matched the way a login is, whatever its capitals. A name may be
listed before its account exists; the person gets in once it does. Removing an
account does not touch the lists: the name simply opens nothing.

A file that cannot be read or understood is taken as "restricted, members
unknown": only installation administrators get in until one of them saves the
list again. The other reading — open to all — would hand a group's experiment
to everyone the moment its file is damaged.
"""

import json
import logging
import os
import tempfile
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..models.user import ROLE_RANK, ROLES
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

_FILE = os.path.join('conf', 'access.json')
MAX_MEMBERS = 200
# Re-entrant: taking a join request in saves the list, which takes it too.
_lock = threading.RLock()


class AccessError(ValueError):
    """A refusal with a message meant for the person at the screen."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ── The list ─────────────────────────────────────────────────────────────────

def _open_to_all() -> Dict[str, Any]:
    return {'restricted': False, 'members': {}, 'problem': None}


def _read() -> Dict[str, Any]:
    """
    {'restricted', 'members': {name as written: role}, 'problem'}.

    `problem` says, for the page and the log, why the file could not be used;
    the list is then restricted and empty (see the module comment).
    """
    try:
        # utf-8-sig: a file saved by Notepad starts with a byte-order mark,
        # which must not make the list unreadable (and so lock the group out).
        with open(_FILE, 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
    except FileNotFoundError:
        return _open_to_all()
    except (OSError, ValueError) as e:      # ValueError: not JSON, or not UTF-8
        return {'restricted': True, 'members': {}, 'problem': f'cannot be read ({e})'}
    if not isinstance(stored, dict) or not isinstance(stored.get('restricted'), bool) \
            or not isinstance(stored.get('members', {}), dict):
        return {'restricted': True, 'members': {},
                'problem': 'is not {"restricted": true or false, "members": {name: role}}'}

    members: Dict[str, str] = {}
    seen = {}
    dropped = []
    for name, role in stored.get('members', {}).items():
        key = name.strip().lower()
        if not key or role not in ROLES:
            dropped.append(name)
            continue
        if key in seen:
            # The same person twice, by hand: the lower role is the one that
            # cannot give anybody more than was meant.
            if ROLE_RANK[role] < ROLE_RANK[members[seen[key]]]:
                members[seen[key]] = role
            continue
        seen[key] = name.strip()
        members[name.strip()] = role
    problem = None
    if dropped:
        # The rest of the list is still what was written: only these open nothing.
        problem = (f"has entries that are not a name and a role ({', '.join(map(repr, dropped[:5]))}); "
                   f"they are ignored")
    return {'restricted': stored['restricted'], 'members': members, 'problem': problem}


def load() -> Dict[str, Any]:
    """The list as it stands. Read every time: it may have been edited by hand,
    and a membership that was taken away must stop working at once."""
    state = _read()
    if state['problem']:
        logger.error(f"{_FILE} {state['problem']}")
    return state


def _member_role(state: Dict[str, Any], username: str) -> Optional[str]:
    wanted = (username or '').strip().lower()
    for name, role in state['members'].items():
        if name.lower() == wanted:
            return role
    return None


def is_installation_admin(user) -> bool:
    """Whether this account administers the installation (not just an experiment)."""
    return user is not None and user.role == 'admin'


def role_in_experiment(user, state: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """
    What this account is in THIS experiment: viewer, operator, admin — or None,
    when the experiment is restricted and the account is not a member.
    """
    if user is None:
        return None
    if is_installation_admin(user):
        return 'admin'
    state = load() if state is None else state
    if not state['restricted']:
        return user.role if user.role in ROLE_RANK else None
    return _member_role(state, user.username)


def has_role_in_experiment(user, minimum: str) -> bool:
    role = role_in_experiment(user)
    return role is not None and ROLE_RANK[role] >= ROLE_RANK[minimum]


def experiment_admins(state: Optional[Dict[str, Any]] = None) -> List[str]:
    """The members who administer this experiment, as the list names them."""
    state = load() if state is None else state
    return sorted((name for name, role in state['members'].items() if role == 'admin'),
                  key=str.lower)


def experiment_name() -> Dict[str, str]:
    """What to call this experiment to someone who cannot open it: its title
    where it has one, and the name of its directory."""
    directory = os.path.basename(os.getcwd().rstrip('/\\')) or os.getcwd()
    title = ''
    try:
        from . import experiment_info
        # create=False: asking who may come in must not write to conf/.
        title = experiment_info.load(create=False).get('title') or ''
    except Exception as e:
        logger.debug(f'The title of the experiment could not be read: {e}')
    return {'title': title, 'directory': directory}


def whom_to_ask(state: Optional[Dict[str, Any]] = None) -> str:
    names = experiment_admins(state)
    if not names:
        return 'an administrator'
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} or {names[-1]}"


def not_member_message(state: Optional[Dict[str, Any]] = None) -> str:
    name = experiment_name()
    return (f"You have an account on this installation, but not access to the experiment "
            f"{name['title'] or name['directory']}. Ask {whom_to_ask(state)}.")


# ── Changing it ──────────────────────────────────────────────────────────────

def _clean_members(raw) -> Dict[str, str]:
    from . import accounts

    if not isinstance(raw, dict):
        raise AccessError('members is an object of username and role.')
    if len(raw) > MAX_MEMBERS:
        raise AccessError(f'At most {MAX_MEMBERS} members.')
    members: Dict[str, str] = {}
    seen = set()
    for name, role in raw.items():
        try:
            name = accounts.check_username(name)
        except accounts.AccountError as e:
            raise AccessError(f'{name!r} is not a username. {e}')
        if not isinstance(role, str) or role not in ROLES:
            raise AccessError(f"The role of {name} is one of: {', '.join(ROLES)}.")
        if name.lower() in seen:
            raise AccessError(f'{name} is in the list twice.')
        seen.add(name.lower())
        # Written the way the account writes it, where there is one.
        account = accounts.find(name)
        members[account.username if account is not None else name] = role
    return members


def save(change, by) -> Dict[str, Any]:
    """
    Change what is given (`restricted`, `members`); the rest stays. `by` is the
    account doing it: an experiment administrator may not take their own
    administration away — by leaving the list, by a lower role, or by lifting
    the restriction their role rests on. Someone else has to, so an experiment
    cannot lose its last administrator by a slip of their own hand.
    """
    if not isinstance(change, dict):
        raise AccessError('The access list is an object: {"restricted": true or false, '
                          '"members": {username: role}}.')
    unknown = sorted(set(change) - {'restricted', 'members'})
    if unknown:
        raise AccessError(f"Not part of an access list: {', '.join(map(str, unknown))}.")
    if 'restricted' in change and not isinstance(change['restricted'], bool):
        raise AccessError('restricted is true or false.')
    members = _clean_members(change['members']) if 'members' in change else None

    with _lock:
        state = _read()
        if role_in_experiment(by, state) != 'admin':
            # Checked again here, under the lock: the list may have changed
            # since the request was let in.
            raise AccessError('Only an administrator of this experiment can change who may open it.', 403)
        new = {'restricted': change.get('restricted', state['restricted']),
               'members': state['members'] if members is None else members}
        if not is_installation_admin(by):
            if not new['restricted']:
                raise AccessError('Opening this experiment to every account would also end your own '
                                  'role as its administrator. Ask an administrator of the installation.', 409)
            if _member_role(new, by.username) != 'admin':
                raise AccessError('This would take away your own role as administrator of this '
                                  'experiment. Ask another of its administrators to do it.', 409)
        try:
            _write(new, damaged=bool(state['problem']))
        except OSError as e:
            raise AccessError(f'The access list could not be written to {_FILE}: {e}', 500)
    logger.warning(f"Access to this experiment changed by {by.username}: "
                   f"{'members only' if new['restricted'] else 'every account'}, "
                   f"{len(new['members'])} member(s)")
    return {**new, 'problem': None}


def _write(content: Dict[str, Any], damaged: bool = False) -> None:
    directory = os.path.dirname(_FILE)
    os.makedirs(directory, exist_ok=True)
    if damaged and os.path.exists(_FILE):
        # What somebody wrote by hand is kept beside the new file, not lost.
        aside = f"{_FILE}.unreadable-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        try:
            replace_file(_FILE, aside)
            logger.error(f'{_FILE} was not valid: kept as {aside}')
        except OSError as e:
            logger.error(f'{_FILE} was not valid and could not be kept aside: {e}')
    fd, temp = tempfile.mkstemp(prefix='.access.', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump({'restricted': content['restricted'], 'members': content['members']},
                      f, indent=4, ensure_ascii=False)
            f.write('\n')
        replace_file(temp, _FILE)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


# ── For the page ─────────────────────────────────────────────────────────────

def describe(user, state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The list as Settings → Access shows it to this account."""
    from . import accounts
    from ..models.user import User

    state = load() if state is None else state
    members = []
    for name, role in sorted(state['members'].items(), key=lambda item: item[0].lower()):
        account = accounts.find(name)
        members.append({
            'username': account.username if account is not None else name,
            'role': role,
            # False: listed in advance; the person gets in once the account exists.
            'has_account': account is not None,
            'active': bool(account.active) if account is not None else None,
            # Their role in the list is beside the point: they get in anyway.
            'installation_admin': is_installation_admin(account),
        })
    admins = User.query.filter_by(role='admin', active=True).order_by(User.username.collate('NOCASE')).all()
    return {
        'restricted': state['restricted'],
        'members': members,
        'installation_admins': [a.username for a in admins],
        'roles': list(ROLES),
        'problem': f"{_FILE} {state['problem']}" if state['problem'] else None,
        'can_edit': role_in_experiment(user, state) == 'admin',
        'installation_admin': is_installation_admin(user),
        'experiment': experiment_name(),
        'max_members': MAX_MEMBERS,
        # Who asked to join, for those who can take them in.
        'requests': requests_for_page() if role_in_experiment(user, state) == 'admin' else [],
    }


# ── Asking to join ───────────────────────────────────────────────────────────
# Someone with an account who is not on the list of a restricted experiment
# can ask to join it, with a line saying who they are. The experiment's
# administrators see the requests in Settings → Access and take one in (with a
# role) or turn it down. Kept apart from the list, in conf/access-requests.json:
# {username: {"note": ..., "at": ISO time}}.

_REQUESTS = os.path.join('conf', 'access-requests.json')
MAX_REQUESTS = 200


def _read_requests() -> Dict[str, Dict[str, str]]:
    try:
        with open(_REQUESTS, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_requests(requests: Dict[str, Dict[str, str]]) -> None:
    os.makedirs(os.path.dirname(_REQUESTS), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.access-requests.', suffix='.tmp', dir=os.path.dirname(_REQUESTS))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(requests, f, indent=2, ensure_ascii=False)
        replace_file(temp, _REQUESTS)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def my_request(user) -> Optional[Dict[str, str]]:
    return _read_requests().get(user.username) if user is not None else None


def ask_to_join(user, note) -> Dict[str, str]:
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        raise AccessError('The note is text of at most 300 characters.')
    with _lock:
        state = _read()
        if role_in_experiment(user, state) is not None:
            raise AccessError('You can already open this experiment.', 409)
        requests = _read_requests()
        if user.username not in requests and len(requests) >= MAX_REQUESTS:
            raise AccessError('Too many requests are waiting. Ask an administrator directly.', 409)
        requests[user.username] = {'note': ' '.join((note or '').split()),
                                   'at': datetime.now().isoformat(timespec='seconds')}
        _write_requests(requests)
    logger.info(f'{user.username} asked to join this experiment')
    return requests[user.username]


def withdraw(user) -> None:
    with _lock:
        requests = _read_requests()
        if requests.pop(user.username, None) is not None:
            _write_requests(requests)


def answer_request(username: str, role: Optional[str], by) -> Dict[str, Any]:
    """role: take them in with it; None: turn the request down."""
    with _lock:
        requests = _read_requests()
        if username not in requests:
            raise AccessError(f'{username} has not asked to join.', 404)
        if role is not None:
            if role not in ROLES:
                raise AccessError(f"The role is one of: {', '.join(ROLES)}.")
            state = _read()
            save({'members': {**state['members'], username: role}}, by)
        requests.pop(username, None)
        _write_requests(requests)
    return load()


def requests_for_page() -> List[Dict[str, Any]]:
    from . import accounts
    out = []
    for name, req in sorted(_read_requests().items(), key=lambda kv: kv[1].get('at', '')):
        account = accounts.find(name)
        out.append({'username': name, 'note': req.get('note', ''), 'at': req.get('at'),
                    'full_name': getattr(account, 'full_name', None) if account else None,
                    'has_account': account is not None})
    return out
