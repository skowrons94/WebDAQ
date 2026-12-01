"""
Whether a newer WebDAQ has been released.

Once a day, and when an administrator asks, the server reads one public
address:

    https://api.github.com/repos/<owner>/<repository>/releases/latest

— the latest release of the repository this installation came from
(skowrons94/WebDAQ, or the fork named in the installation settings) — and
compares its tag with the version that is running. The request says nothing
about this installation (no version, no name, no path; the same User-Agent
from every WebDAQ). GitHub sees the address the request comes from, as any web
server does.

Which release counts is the installation's choice (services/update_install.py,
updates.json): the latest release; the latest including pre-releases
(…/releases?per_page=30); or one version it is pinned to (…/releases/tags/<tag>).

Asking downloads and installs nothing. Installing a release is a separate step
that an administrator starts (services/update_install.py); what is remembered
here for it is the release's notes and the addresses of its files for this
kind of computer.

A laboratory network without a way out is normal. Any failure is silent — one
debug line in the log, "could not check" on the page — and is not tried again
before the next day.

It is a setting of the installation (site.json: update_check, on by default;
Settings → Installation), shown to administrators only.

The watcher is started from main.py, never from create_app: importing the
application (tests, `flask` commands) contacts nobody.
"""

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from . import site

logger = logging.getLogger(__name__)

# Where releases are asked for and where their files may come from. Both are
# fixed: an installation chooses a repository, not a server.
API_BASE = 'https://api.github.com'
DOWNLOAD_BASE = 'https://github.com'
API = API_BASE + '/repos/{repository}/releases/latest'
MAX_NOTES_CHARS = 20000
# The same from every installation, and nothing of this one in it.
USER_AGENT = 'WebDAQ-update-check'
TIMEOUT_S = 6
MAX_ANSWER_BYTES = 512 * 1024
CHECK_EVERY_S = 24 * 3600
# After the start: the acquisition comes up first, and a server that is
# restarted in a loop asks nobody anything.
FIRST_CHECK_AFTER_S = 120

_lock = threading.Lock()
_state: Dict[str, Any] = {'checked_at': None, 'ok': None, 'problem': None,
                          'repository': None, 'latest': None, 'url': None,
                          'notes': None, 'files': {}, 'asked_for': None}
_running_version: Optional[str] = None
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


# ── Versions ─────────────────────────────────────────────────────────────────

_PRE = {'dev': 0, 'a': 1, 'alpha': 1, 'b': 2, 'beta': 2, 'pre': 3, 'rc': 3}
_VERSION = re.compile(
    r'v?(?P<numbers>\d+(?:\.\d+){0,3})'
    r'(?:[-._]?(?P<pre>dev|alpha|beta|pre|rc|a|b)[-._]?(?P<pre_n>\d*))?'
    r'(?:-(?P<ahead>\d+)-g[0-9a-f]{4,40})?'
    r'(?:-dirty)?', re.IGNORECASE)


def parse_version(text) -> Optional[Tuple]:
    """
    A version as something that can be ordered, or None when it is not one.

    Understood: a release tag (v6.0, 6.1.2), a pre-release (v6.1-rc1), and what
    `git describe` makes of either in a checkout that has moved on
    (v6.0-12-gabc1234, with or without -dirty). Not a version: 'unknown', a bare
    commit id (a checkout without tags), anything else.

    Ordered by the numbers, then pre-release before release, then the number of
    commits after the tag: v6.0-rc1 < v6.0 < v6.0-12-gabc1234 < v6.0.1 < v6.1.
    """
    if not isinstance(text, str):
        return None
    found = _VERSION.fullmatch(text.strip())
    if not found:
        return None
    numbers = [int(n) for n in found.group('numbers').split('.')]
    if any(n > 10 ** 6 for n in numbers):
        return None                       # a date or a commit id made of digits, not a version
    numbers += [0] * (4 - len(numbers))
    pre = found.group('pre')
    stage = (_PRE[pre.lower()], int(found.group('pre_n') or 0)) if pre else (9, 0)
    return (tuple(numbers), stage, int(found.group('ahead') or 0))


def is_prerelease(text) -> bool:
    parsed = parse_version(text)
    return parsed is not None and parsed[1][0] != 9


def compare(running, latest) -> str:
    """
    'newer'    the latest release is newer than what is running
    'current'  what is running is that release, or is ahead of it
    'unknown'  one of the two is not a version that can be compared
    """
    ours, theirs = parse_version(running), parse_version(latest)
    if ours is None or theirs is None:
        return 'unknown'
    return 'newer' if theirs > ours else 'current'


def running_version() -> str:
    """The version that runs (server/webdaq_version.py), asked once."""
    global _running_version
    if _running_version is None:
        try:
            import webdaq_version
            _running_version = webdaq_version.version() or 'unknown'
        except Exception as e:
            logger.debug(f'running version: {e}')
            _running_version = 'unknown'
    return _running_version


# ── Asking ───────────────────────────────────────────────────────────────────

def _fetch(repository: str, path: str = '/releases/latest') -> Any:
    """What GitHub says at this address of the repository. Raises on any failure."""
    request = urllib.request.Request(
        f'{API_BASE}/repos/{repository}{path}',
        headers={'User-Agent': USER_AGENT, 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        raw = response.read(MAX_ANSWER_BYTES + 1)
    if len(raw) > MAX_ANSWER_BYTES:
        raise ValueError('answer too large')
    body = json.loads(raw.decode('utf-8', 'replace'))
    if not isinstance(body, (dict, list)):
        raise ValueError('not a release')
    return body


def _read_release(repository: str, body: Dict[str, Any],
                  prereleases: bool = False) -> Tuple[Optional[str], Optional[str]]:
    """(tag, address of its notes) — only what is safe to show on a page: the
    answer comes from outside, and the link is one an administrator clicks."""
    if not isinstance(body, dict):
        return None, None
    tag = body.get('tag_name')
    if not isinstance(tag, str) or not re.fullmatch(r'[A-Za-z0-9._+-]{1,64}', tag):
        return None, None
    if body.get('draft') is True:
        return None, None
    if not prereleases and (body.get('prerelease') is True or is_prerelease(tag)):
        # "latest" is never a pre-release; one that says it is, is not offered.
        return None, None
    url = body.get('html_url')
    ours = f'{DOWNLOAD_BASE}/{repository}/releases/'
    if not isinstance(url, str) or not url.startswith(ours) or len(url) > 300 \
            or not re.fullmatch(r'[A-Za-z0-9:/._%+-]+', url):
        url = f'{ours}tag/{tag}'
    return tag, url


def _read_files(repository: str, body: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """{name: {'url', 'size'}} of the files attached to a release — only those
    whose address is under this repository's own releases."""
    files: Dict[str, Dict[str, Any]] = {}
    ours = f'{DOWNLOAD_BASE}/{repository}/releases/download/'
    for entry in body.get('assets') if isinstance(body.get('assets'), list) else []:
        if not isinstance(entry, dict):
            continue
        name, url, size = entry.get('name'), entry.get('browser_download_url'), entry.get('size')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9._+-]{1,120}', name):
            continue
        if not isinstance(url, str) or not url.startswith(ours) or len(url) > 400 \
                or not re.fullmatch(r'[A-Za-z0-9:/._%+-]+', url):
            continue
        files[name] = {'url': url, 'size': size if isinstance(size, int) and not isinstance(size, bool)
                       and size >= 0 else None}
        if len(files) >= 60:
            break
    return files


def _read_notes(body: Dict[str, Any]) -> Optional[str]:
    notes = body.get('body')
    if not isinstance(notes, str) or not notes.strip():
        return None
    return notes.replace('\r\n', '\n').strip()[:MAX_NOTES_CHARS]


def _wanted() -> Dict[str, Any]:
    """Which release this installation looks at: its channel, or the one
    version it is pinned to (services/update_install.py)."""
    try:
        from . import update_install
        chosen = update_install.settings()
        return {'channel': chosen['channel'], 'pinned': chosen['pinned']}
    except Exception as e:
        logger.debug(f'update settings: {e}')
        return {'channel': 'stable', 'pinned': None}


def _newest(repository: str, releases) -> Optional[Dict[str, Any]]:
    """Of a list of releases, the one with the highest version, pre-releases included."""
    best = None
    for body in releases if isinstance(releases, list) else []:
        tag, _ = _read_release(repository, body, prereleases=True)
        parsed = parse_version(tag)
        if parsed is not None and (best is None or parsed > best[0]):
            best = (parsed, body)
    return best[1] if best else None


def check() -> Dict[str, Any]:
    """Ask now (whatever the setting says: the caller decides), and remember the answer."""
    repository = site.load()['update_repository']
    wanted = _wanted()
    tag = url = notes = None
    files: Dict[str, Dict[str, Any]] = {}
    try:
        if wanted['pinned']:
            body = _fetch(repository, '/releases/tags/' + wanted['pinned'])
            tag, url = _read_release(repository, body, prereleases=True)
        elif wanted['channel'] == 'prerelease':
            body = _newest(repository, _fetch(repository, '/releases?per_page=30'))
            tag, url = _read_release(repository, body, prereleases=True) if body else (None, None)
        else:
            body = _fetch(repository)
            tag, url = _read_release(repository, body)
        problem = None if tag else 'no_release'
        if tag:
            notes, files = _read_notes(body), _read_files(repository, body)
    except urllib.error.HTTPError as e:
        # 404: the repository has no release (or is not there, or is private).
        problem = 'no_release' if e.code == 404 else 'unreachable'
        logger.debug(f'update check: HTTP {e.code} from GitHub for {repository}')
    except Exception as e:
        problem = 'unreachable'
        logger.debug(f'update check: {type(e).__name__}: {e}')
    with _lock:
        _state.update(checked_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                      ok=problem is None, problem=problem, repository=repository, latest=tag, url=url,
                      notes=notes, files=files, asked_for=wanted)
    return status()


def release_files(version: str) -> Dict[str, Dict[str, Any]]:
    """The files of the release that was last looked at, when it is `version`."""
    with _lock:
        if _state.get('ok') and _state.get('latest') == version \
                and _state.get('repository') == site.load()['update_repository']:
            return dict(_state.get('files') or {})
    return {}


_PROBLEMS = {
    'unreachable': 'Could not check: GitHub did not answer from this computer (no way out of the '
                   'laboratory network is a normal reason).',
    'no_release': 'Could not check: the repository has published no release (or not the one this '
                  'installation is set to).',
}


def status() -> Dict[str, Any]:
    """For the page (administrators): what runs, what the latest release is."""
    settings = site.load()
    running = running_version()
    with _lock:
        state = dict(_state)
    # An answer about another repository than the one now set is not an answer.
    wanted = _wanted()
    if state['repository'] != settings['update_repository'] \
            or (state.get('asked_for') is not None and state.get('asked_for') != wanted):
        state = {'checked_at': None, 'ok': None, 'problem': None, 'latest': None, 'url': None}
    latest = state['latest'] if state['ok'] else None
    return {
        'channel': wanted['channel'],
        'pinned': wanted['pinned'],
        'notes': state.get('notes') if latest else None,
        'enabled': settings['update_check'],
        'repository': settings['update_repository'],
        'running': running,
        'checked_at': state['checked_at'],
        'ok': state['ok'],
        'message': _PROBLEMS.get(state['problem']) if state['ok'] is False else None,
        'latest': latest,
        'url': state['url'] if latest else None,
        'comparison': compare(running, latest) if latest else None,
    }


# ── Once a day ───────────────────────────────────────────────────────────────

def _watch() -> None:
    wait = FIRST_CHECK_AFTER_S
    while not _stop.wait(wait):
        wait = CHECK_EVERY_S
        try:
            if site.load()['update_check']:
                check()
        except Exception as e:                      # never the server's problem
            logger.debug(f'update check: {e}')


def start() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_watch, name='update-check', daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
