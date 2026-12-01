"""
Versions of WebDAQ next to each other, and moving from one to another.

An installation made by the Windows installer or by the Linux package looks
like this (doc/installation.md, "What is where"):

    <root>/                       C:\\Program Files\\WebDAQ        /opt/webdaq
        webdaq.json               what the installer was told: where the data
                                  is, the port, who may reach the server
        current                   a link to the version in use (a symbolic link
                                  on Linux, a directory junction on Windows)
        versions/
            v6.1.0/               one release, exactly as it was published:
                VERSION  MANIFEST.json
                python/           its own interpreter, with its packages
                server/  scripts/  frontend/out/  doc/
            v6.0.0/               the version before, kept for going back
            state.json            which is in use, which was before, what the
                                  last update did
            pending.json          a switch the server asked its supervisor for

Nothing of the laboratory is in there: accounts, settings and experiments are
in the data directory (WEBDAQ_HOME and the experiments folder), which an
update, a going back and an uninstall leave alone.

An update, step by step, and who does what:

  the server (app/services/updater.py), asked by an administrator:
    downloads the release's file for this system, checks it against the
    release's SHA256SUMS (and the signature of that file, where this
    installation has a key to check it with), makes backups, unpacks it into
    versions/<new> (`stage`), writes pending.json (`request_switch`) and stops
    itself, asking to be started again;

  the supervisor (scripts/webdaq_deploy.py `supervise`, the old code, still in
  memory), between two starts of the server (`Supervision`):
    points `current` at the new version, starts it, and watches: when it
    answers on its port and says it is the new version, for a short while, the
    update is done. When it does not within the time given, the supervisor
    ends it, points `current` back and starts the version that worked. The new
    code is never asked whether it is well.

Standard library only, and nothing of the application: the supervisor and the
installers use this file without the server's environment.
"""
import base64
import hashlib
import hmac
import json
import os
import platform as _platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

import webdaq_version

WINDOWS = os.name == 'nt'
_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))

LAYOUT_FILE = 'webdaq.json'
VERSIONS = 'versions'
CURRENT = 'current'
STATE_FILE = 'state.json'
PENDING_FILE = 'pending.json'
MANIFEST = 'MANIFEST.json'
SUMS_NAME = 'SHA256SUMS'
SIGNATURE_NAME = 'SHA256SUMS.sig'
KEYS_FILE = 'release_keys.json'

FORMAT = 1
# What the server exits with to be started again (experiment_choice.py; a test
# keeps the three copies in step).
RESTART_EXIT_CODE = 75
SUPERVISOR_ENV = 'WEBDAQ_UPDATE_SUPERVISOR'

# How long a new version has to come up, and how long it must then stay up.
DEFAULT_HEALTH_TIMEOUT_S = 300
MIN_HEALTH_TIMEOUT_S, MAX_HEALTH_TIMEOUT_S = 60, 3600
SETTLE_S = 15.0
POLL_S = 2.0
HISTORY_KEPT = 20

# Far more than any release; an archive that claims more is not one.
MAX_UNPACKED_BYTES = 4 * 1024 ** 3
MAX_FILES = 200000


class UpdateError(Exception):
    """A refusal with a sentence for the person at the screen."""


# ── This system, and the files of a release ──────────────────────────────────

def platform_tag(system: Optional[str] = None, machine: Optional[str] = None) -> str:
    """'windows-x64', 'linux-x86_64', 'linux-aarch64', 'macos-arm64' …: the
    part of a release file's name that says which computers it is for."""
    system = (system or sys.platform).lower()
    machine = (machine or _platform.machine() or '').lower()
    machine = {'amd64': 'x86_64', 'x64': 'x86_64', 'arm64': 'aarch64'}.get(machine, machine) or 'unknown'
    if system.startswith('win'):
        return 'windows-' + {'x86_64': 'x64', 'aarch64': 'arm64'}.get(machine, machine)
    if system == 'darwin':
        return 'macos-' + {'aarch64': 'arm64'}.get(machine, machine)
    return 'linux-' + machine


def artefact_name(version: str, tag: Optional[str] = None) -> str:
    """webdaq-v6.1.0-windows-x64.zip, webdaq-v6.1.0-linux-x86_64.tar.gz."""
    tag = tag or platform_tag()
    return f'webdaq-{version}-{tag}' + ('.zip' if tag.startswith('windows') else '.tar.gz')


def python_of(tree: str, windows: bool = WINDOWS) -> str:
    """The interpreter a packaged version carries."""
    if windows:
        return os.path.join(tree, 'python', 'python.exe')
    return os.path.join(tree, 'python', 'bin', 'python3')


def sha256_of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def parse_sums(text: str) -> Dict[str, str]:
    """{file name: checksum} of a SHA256SUMS file, as sha256sum writes it."""
    sums = {}
    for line in text.splitlines():
        found = re.fullmatch(r'\s*([0-9A-Fa-f]{64})\s+\*?(.+?)\s*', line)
        if found:
            sums[os.path.basename(found.group(2).replace('\\', '/'))] = found.group(1).lower()
    return sums


# ── The signature of SHA256SUMS ──────────────────────────────────────────────
#
# A checksum only says that the file is the one the release page lists. That
# the list itself is the project's is what a signature adds. GitHub's build
# attestation cannot be checked with Python alone; an RSA signature can —
# checking one is a single modular exponentiation and a comparison.
#
#   SHA256SUMS.sig    {"format": 1, "signatures": [
#                        {"key": "<id>", "algorithm": "rsa-pkcs1v15-sha256",
#                         "signature": "<base64>"}]}
#   release_keys.json {"keys": [{"id": "<id>", "algorithm": "rsa",
#                                "n": "<hex>", "e": 65537}]}     (next to this file)
#
# With no key in release_keys.json — the project publishes none yet — the list
# is trusted as far as HTTPS to the configured repository goes, and the pages
# say so. With a key, a release whose list is not signed by it is refused.
# Another algorithm is another entry in a signature's "algorithm"; what this
# version does not know, it does not count.

_SHA256_DIGEST_INFO = bytes.fromhex('3031300d060960864801650304020105000420')
MIN_RSA_BITS = 2048


def rsa_sha256_verifies(n: int, e: int, message: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256: the whole encoded block is rebuilt and
    compared, so nothing in the signature is parsed."""
    if not isinstance(n, int) or not isinstance(e, int) or n.bit_length() < MIN_RSA_BITS or e < 3 or e % 2 == 0:
        return False
    size = (n.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    value = int.from_bytes(signature, 'big')
    if value >= n:
        return False
    tail = _SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    expected = b'\x00\x01' + b'\xff' * (size - len(tail) - 3) + b'\x00' + tail
    return hmac.compare_digest(pow(value, e, n).to_bytes(size, 'big'), expected)


def trusted_keys(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """The keys this installation checks a release against; [] when it has none."""
    try:
        with open(path or os.path.join(_SERVER_DIR, KEYS_FILE), encoding='utf-8-sig') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        return []
    keys = []
    for entry in stored.get('keys') if isinstance(stored, dict) and isinstance(stored.get('keys'), list) else []:
        try:
            if entry.get('algorithm', 'rsa') != 'rsa':
                continue
            keys.append({'id': str(entry['id'])[:64], 'n': int(str(entry['n']), 16), 'e': int(entry['e'])})
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return keys


def check_sums(sums: bytes, signature: Optional[bytes], keys: Optional[List[Dict[str, Any]]] = None) -> str:
    """
    How far the list of checksums can be trusted: 'signed' (by a key of this
    installation) or 'checksum' (this installation has no key: the list is as
    trustworthy as where it came from). Raises where a key is there and the
    list is not signed by it.
    """
    keys = trusted_keys() if keys is None else keys
    if not keys:
        return 'checksum'
    if not signature:
        raise UpdateError('This release is not signed, and this installation only accepts signed '
                          f'releases (it has a key in server/{KEYS_FILE}). Nothing was installed.')
    try:
        stored = json.loads(signature.decode('utf-8'))
        entries = stored['signatures'] if isinstance(stored, dict) else []
    except (ValueError, KeyError, UnicodeDecodeError):
        entries = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or entry.get('algorithm') != 'rsa-pkcs1v15-sha256':
            continue
        try:
            raw = base64.b64decode(str(entry.get('signature') or ''), validate=True)
        except ValueError:
            continue
        for key in keys:
            if entry.get('key') in (None, key['id']) and rsa_sha256_verifies(key['n'], key['e'], sums, raw):
                return 'signed'
    raise UpdateError('The signature of this release does not match the key of this installation: '
                      'its files are not the ones the project published. Nothing was installed.')


def check_archive(archive: str, sums: bytes, signature: Optional[bytes] = None,
                  keys: Optional[List[Dict[str, Any]]] = None, name: Optional[str] = None) -> Dict[str, str]:
    """The archive against its release's list. {'sha256', 'trust'}; raises on any mismatch."""
    trust = check_sums(sums, signature, keys)
    name = name or os.path.basename(archive)
    expected = parse_sums(sums.decode('utf-8', 'replace')).get(name)
    if not expected:
        raise UpdateError(f'{SUMS_NAME} has no checksum for {name}. It must be the list of the same '
                          'release, and the file must keep the name it was published under.')
    actual = sha256_of(archive)
    if actual != expected:
        raise UpdateError(f'The checksum of {name} does not match the one the release lists: the file is '
                          'damaged, incomplete, or not the one that was published. Nothing was installed.')
    return {'sha256': actual, 'trust': trust}


# ── Files written whole ──────────────────────────────────────────────────────

def _replace(source: str, destination: str, wait_s: float = 2.0) -> None:
    # As app/utils/files.py (not importable here): on Windows the move is
    # refused for an instant while a reader has the old file open.
    deadline = time.monotonic() + wait_s
    while True:
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if not WINDOWS or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def write_json(path: str, content: Dict[str, Any]) -> None:
    fd, temporary = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', suffix='.tmp',
                                     dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(content, f, indent=2, ensure_ascii=False)
            f.write('\n')
        if not WINDOWS:
            os.chmod(temporary, 0o644)
        _replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def read_json(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, encoding='utf-8-sig') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        return None
    return stored if isinstance(stored, dict) else None


# ── Where this installation is, and of which kind ────────────────────────────

def managed_root(top: Optional[str] = None) -> Optional[str]:
    """
    The root of the installation this code is part of, when it is one made by
    an installer (versions next to each other); None for a checkout, a
    container, or an archive unpacked by hand.
    """
    top = os.path.realpath(top or webdaq_version.TOP)
    versions = os.path.dirname(top)
    root = os.path.dirname(versions)
    if os.path.basename(versions) == VERSIONS and os.path.isfile(os.path.join(root, LAYOUT_FILE)):
        return root
    return None


def in_container() -> bool:
    return os.path.exists('/.dockerenv') or bool(os.environ.get('container')) \
        or bool(os.environ.get('WEBDAQ_CONTAINER'))


def kind(top: Optional[str] = None) -> str:
    """
    'managed'    installed by the Windows installer or the Linux package: it
                 can update itself
    'container'  an image: the update is another image
    'checkout'   a git checkout: the update is git
    'unpacked'   a release unpacked by hand (the portable archive), or source
                 without git: the update is the next archive
    """
    if managed_root(top):
        return 'managed'
    if in_container():
        return 'container'
    if webdaq_version.is_checkout(top or webdaq_version.TOP):
        return 'checkout'
    return 'unpacked'


def layout_settings(root: str) -> Dict[str, Any]:
    """webdaq.json, cleaned: what the installer was told."""
    stored = read_json(os.path.join(root, LAYOUT_FILE)) or {}
    settings: Dict[str, Any] = {'kind': 'package', 'home': None, 'experiments': None, 'host': None,
                                'port': 5001, 'service': 'WebDAQ', 'user': None}
    for key in ('kind', 'home', 'experiments', 'host', 'service', 'user'):
        if isinstance(stored.get(key), str) and stored[key].strip():
            settings[key] = stored[key].strip()
    if isinstance(stored.get('port'), int) and not isinstance(stored['port'], bool) and 0 < stored['port'] < 65536:
        settings['port'] = stored['port']
    return settings


def apply_environment(root: Optional[str] = None, environment=None) -> Dict[str, Any]:
    """
    Give this process (and what it starts) what the installer was told: where
    the installation's data is, where new experiments go, which address the
    server listens on. What is already set is left: a person's own choice on
    the command line wins. Returns the settings ({} outside such an installation).
    """
    root = root or managed_root()
    if not root:
        return {}
    environment = os.environ if environment is None else environment
    settings = layout_settings(root)
    for name, key in (('WEBDAQ_HOME', 'home'), ('WEBDAQ_EXPERIMENTS_DIR', 'experiments'), ('WEBDAQ_HOST', 'host')):
        if settings.get(key) and not environment.get(name):
            environment[name] = settings[key]
    with_local_packages(root, environment)
    return settings


# What was built on this computer and must outlive an update: the CAEN module
# built against CAEN's libraries (`standalone.py caen build`). One folder per
# Python version, because a compiled module only loads in the one it was
# built for; a version that brings another Python simply does not see it.
LOCAL = 'local'


def local_packages(root: str, create: bool = False, tree: Optional[str] = None) -> str:
    manifest = read_manifest(tree or os.path.join(root, CURRENT)) or {}
    python = '.'.join((manifest.get('python') or '%d.%d' % sys.version_info[:2]).split('.')[:2])
    path = os.path.join(root, LOCAL, f'python{python}')
    if create:
        os.makedirs(path, exist_ok=True)
    return path


def compiler_environment(environment=None, which=shutil.which) -> Dict[str, str]:
    """
    The environment for building a compiled module with a packaged Python.
    That Python was built with clang and says so to every build tool; a
    laboratory's computer has gcc. So, unless the person chose (CC, CXX), the
    compilers that are there are named. Windows needs nothing: CMake finds
    Visual Studio's by itself.
    """
    environment = dict(os.environ if environment is None else environment)
    if WINDOWS:
        return environment
    for variable, candidates in (('CC', ('gcc', 'cc', 'clang')), ('CXX', ('g++', 'c++', 'clang++'))):
        if not environment.get(variable):
            found = next((which(name) for name in candidates if which(name)), None)
            if found:
                environment[variable] = found
    return environment


def with_local_packages(root: str, environment) -> None:
    """Put this installation's own packages in front of the version's, in
    `environment`, when there are any."""
    path = local_packages(root)
    listed = [p for p in (environment.get('PYTHONPATH') or '').split(os.pathsep)
              if p and os.path.normcase(os.path.dirname(p)) != os.path.normcase(os.path.join(root, LOCAL))]
    if os.path.isdir(path):
        listed.insert(0, path)
    if listed:
        environment['PYTHONPATH'] = os.pathsep.join(listed)
    else:
        environment.pop('PYTHONPATH', None)


# ── The link to the version in use ───────────────────────────────────────────

class PosixLinks:
    """`current` as a symbolic link, replaced in one step."""
    name = 'posix'

    def target(self, link: str) -> Optional[str]:
        return os.path.realpath(link) if os.path.lexists(link) else None

    def point(self, link: str, target: str) -> None:
        temporary = f'{link}.new-{os.getpid()}'
        try:
            os.unlink(temporary)
        except OSError:
            pass
        # Relative: the installation can be moved, or seen through another mount.
        os.symlink(os.path.relpath(target, os.path.dirname(link)), temporary, target_is_directory=True)
        os.replace(temporary, link)

    def remove(self, link: str) -> None:
        if os.path.lexists(link):
            os.unlink(link)


class WindowsLinks:
    """
    `current` as a directory junction: what a symbolic link is on Linux, and —
    unlike a symbolic link on Windows — made without a special right. Removing
    a junction removes the link, never what it points at; and it can be
    removed while programs run from the version it pointed at, which a
    directory that had to be renamed could not.

    There is no replacing one in a single step: it is removed and made again.
    If the second half fails, the first is undone.
    """
    name = 'windows'

    def __init__(self, create=None, rmdir=os.rmdir):
        if create is None:
            import _winapi
            create = _winapi.CreateJunction
        self._create, self._rmdir = create, rmdir

    def target(self, link: str) -> Optional[str]:
        return os.path.realpath(link) if os.path.lexists(link) else None

    def point(self, link: str, target: str) -> None:
        before = self.target(link)
        if before is not None:
            self._rmdir(link)            # refuses a real directory that is not empty: never a tree
        try:
            self._create(os.path.abspath(target), link)
        except OSError:
            if before is not None and not os.path.lexists(link):
                try:
                    self._create(before, link)
                except OSError:
                    pass
            raise

    def remove(self, link: str) -> None:
        if os.path.lexists(link):
            self._rmdir(link)


def default_links():
    return WindowsLinks() if WINDOWS else PosixLinks()


def versions_dir(root: str) -> str:
    return os.path.join(root, VERSIONS)


def version_dir(root: str, name: str) -> str:
    if not isinstance(name, str) or not webdaq_version.SAFE.fullmatch(name):
        raise UpdateError(f'{name!r} is not the name of a version.')
    return os.path.join(versions_dir(root), name)


def current_name(root: str, links=None) -> Optional[str]:
    """The name of the version `current` points at; None when it points at none."""
    target = (links or default_links()).target(os.path.join(root, CURRENT))
    if not target:
        return None
    if os.path.normcase(os.path.dirname(target)) != os.path.normcase(os.path.realpath(versions_dir(root))):
        return None
    return os.path.basename(target)


def read_manifest(tree: str) -> Optional[Dict[str, Any]]:
    manifest = read_json(os.path.join(tree, MANIFEST))
    if not manifest or manifest.get('format') != FORMAT:
        return None
    version = manifest.get('version')
    if not isinstance(version, str) or not webdaq_version.SAFE.fullmatch(version):
        return None
    return {'format': FORMAT, 'version': version,
            'platform': manifest.get('platform') if isinstance(manifest.get('platform'), str) else None,
            'python': manifest.get('python') if isinstance(manifest.get('python'), str) else None,
            'built': manifest.get('built') if isinstance(manifest.get('built'), str) else None}


def usable(tree: str, windows: bool = WINDOWS) -> bool:
    """Whether a version directory holds what is needed to start it."""
    return (read_manifest(tree) is not None
            and os.path.isfile(os.path.join(tree, 'server', 'main.py'))
            and os.path.isfile(os.path.join(tree, 'scripts', 'webdaq_deploy.py'))
            and os.path.isfile(python_of(tree, windows)))


def installed_versions(root: str, windows: bool = WINDOWS) -> List[Dict[str, Any]]:
    out = []
    try:
        names = sorted(os.listdir(versions_dir(root)))
    except OSError:
        return out
    for name in names:
        tree = os.path.join(versions_dir(root), name)
        if name.startswith('.') or not os.path.isdir(tree) or not webdaq_version.SAFE.fullmatch(name):
            continue
        manifest = read_manifest(tree)
        if manifest and manifest['version'] == name and usable(tree, windows):
            out.append({'version': name, 'built': manifest['built'], 'python': manifest['python']})
    return out


# ── state.json and pending.json ──────────────────────────────────────────────

def _name_or_none(value) -> Optional[str]:
    return value if isinstance(value, str) and webdaq_version.SAFE.fullmatch(value) else None


def read_state(root: str) -> Dict[str, Any]:
    stored = read_json(os.path.join(versions_dir(root), STATE_FILE)) or {}
    state: Dict[str, Any] = {'format': FORMAT, 'previous': _name_or_none(stored.get('previous')),
                             'trial': None, 'last': None, 'history': []}
    trial = stored.get('trial')
    if isinstance(trial, dict) and _name_or_none(trial.get('to')) and _name_or_none(trial.get('from')):
        state['trial'] = {'to': trial['to'], 'from': trial['from'],
                          'kind': 'go_back' if trial.get('kind') == 'go_back' else 'update',
                          'timeout_s': health_timeout(trial.get('timeout_s')),
                          'started': trial.get('started') if isinstance(trial.get('started'), str) else None,
                          'previous_before': _name_or_none(trial.get('previous_before')),
                          'requested_by': str(trial.get('requested_by') or '')[:80] or None}
    for entry in stored.get('history') if isinstance(stored.get('history'), list) else []:
        cleaned = _event(entry)
        if cleaned:
            state['history'].append(cleaned)
    state['history'] = state['history'][-HISTORY_KEPT:]
    state['last'] = _event(stored.get('last'))
    return state


def _event(entry) -> Optional[Dict[str, Any]]:
    if not isinstance(entry, dict) or entry.get('result') not in RESULTS:
        return None
    return {'result': entry['result'], 'kind': 'go_back' if entry.get('kind') == 'go_back' else 'update',
            'from': _name_or_none(entry.get('from')), 'to': _name_or_none(entry.get('to')),
            'at': entry.get('at') if isinstance(entry.get('at'), str) else None,
            'reason': str(entry.get('reason') or '')[:500] or None,
            'requested_by': str(entry.get('requested_by') or '')[:80] or None}


# 'done'         the version asked for is in use
# 'rolled_back'  it did not come up in time: the version before is in use again
# 'refused'      the switch was not made at all (the version is not there)
# 'stuck'        it did not come up, and going back was not possible either
RESULTS = ('done', 'rolled_back', 'refused', 'stuck')


def write_state(root: str, state: Dict[str, Any]) -> None:
    write_json(os.path.join(versions_dir(root), STATE_FILE), state)


def health_timeout(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_HEALTH_TIMEOUT_S
    return int(min(max(value, MIN_HEALTH_TIMEOUT_S), MAX_HEALTH_TIMEOUT_S))


def now_text() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def request_switch(root: str, to: str, kind: str = 'update', requested_by: Optional[str] = None,
                   timeout_s=None, windows: bool = WINDOWS, links=None) -> Dict[str, Any]:
    """
    Ask the supervisor to make `to` the version in use at the next start of
    the server. Everything that can be refused is refused here, where there is
    someone to tell.
    """
    target = version_dir(root, to)
    if not usable(target, windows):
        raise UpdateError(f'Version {to} is not installed here completely: it cannot be switched to.')
    now = current_name(root, links)
    if now == to:
        raise UpdateError(f'Version {to} is the one in use.')
    if not now:
        raise UpdateError('This installation does not say which version is in use (its "current" link is '
                          'missing): run the installer again to repair it.')
    pending = {'format': FORMAT, 'action': 'switch', 'to': to, 'from': now,
               'kind': 'go_back' if kind == 'go_back' else 'update',
               'timeout_s': health_timeout(timeout_s), 'requested_by': requested_by, 'requested_at': now_text()}
    write_json(os.path.join(versions_dir(root), PENDING_FILE), pending)
    return pending


def read_pending(root: str) -> Optional[Dict[str, Any]]:
    stored = read_json(os.path.join(versions_dir(root), PENDING_FILE))
    if not stored or stored.get('format') != FORMAT or stored.get('action') != 'switch':
        return None
    if not _name_or_none(stored.get('to')):
        return None
    return {'to': stored['to'], 'from': _name_or_none(stored.get('from')),
            'kind': 'go_back' if stored.get('kind') == 'go_back' else 'update',
            'timeout_s': health_timeout(stored.get('timeout_s')),
            'requested_by': str(stored.get('requested_by') or '')[:80] or None}


def cancel_pending(root: str) -> None:
    try:
        os.unlink(os.path.join(versions_dir(root), PENDING_FILE))
    except OSError:
        pass


def can_change_versions(root: str) -> Tuple[bool, Optional[str]]:
    """Whether the account this runs as may install a version and switch to it."""
    for path in (root, versions_dir(root)):
        if not os.access(path, os.W_OK | os.X_OK):
            return False, path
    return True, None


# ── Unpacking a release next to the versions that are there ──────────────────

def _inside(parts: List[str]) -> bool:
    return bool(parts) and '..' not in parts and not any(':' in p or '\0' in p for p in parts)


def _parts(name: str) -> List[str]:
    return [p for p in name.replace('\\', '/').split('/') if p not in ('', '.')]


def _unpack_zip(archive: str, destination: str) -> None:
    with zipfile.ZipFile(archive) as z:
        members, total = [], 0
        for info in z.infolist():
            parts = _parts(info.filename)
            if info.filename.startswith(('/', '\\')) or (parts and not _inside(parts)):
                raise UpdateError(f'The archive holds "{info.filename}", which would be written outside '
                                  'the installation. Nothing was installed.')
            if stat.S_ISLNK(info.external_attr >> 16):
                raise UpdateError(f'The archive holds a link ("{info.filename}"). Nothing was installed.')
            if info.is_dir() or not parts:
                continue
            total += info.file_size
            members.append((info, parts))
            if total > MAX_UNPACKED_BYTES or len(members) > MAX_FILES:
                raise UpdateError('The archive is far larger than any release. Nothing was installed.')
        written = 0
        for info, parts in members:
            target = os.path.join(destination, *parts)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as source, open(target, 'wb') as out:
                for block in iter(lambda: source.read(1024 * 1024), b''):
                    written += len(block)
                    if written > MAX_UNPACKED_BYTES:
                        raise UpdateError('The archive is far larger than any release. Nothing was installed.')
                    out.write(block)
            mode = (info.external_attr >> 16) & 0o777
            if mode and not WINDOWS:
                os.chmod(target, (mode | 0o644) & 0o755)


def _unpack_tar(archive: str, destination: str) -> None:
    with tarfile.open(archive, 'r:*') as t:
        count, total = 0, 0
        for member in t:
            parts = _parts(member.name)
            if member.name.startswith(('/', '\\')) or (parts and not _inside(parts)):
                raise UpdateError(f'The archive holds "{member.name}", which would be written outside '
                                  'the installation. Nothing was installed.')
            if not parts:
                continue
            target = os.path.join(destination, *parts)
            count += 1
            if count > MAX_FILES:
                raise UpdateError('The archive is far larger than any release. Nothing was installed.')
            if member.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if member.issym() or member.islnk():
                # A link may only lead to something of the same release: the
                # interpreter's own (python3 -> python3.12) are of that kind.
                link = member.linkname.replace('\\', '/')
                base = [] if member.islnk() else parts[:-1]
                resolved = os.path.normpath('/'.join(base + [link])).replace('\\', '/')
                if WINDOWS or link.startswith('/') or resolved == '..' or resolved.startswith('../') \
                        or os.path.isabs(resolved):
                    raise UpdateError(f'The archive holds a link ("{member.name}") that leads outside the '
                                      'release. Nothing was installed.')
                if member.issym():
                    os.symlink(member.linkname, target)
                else:
                    source = os.path.join(destination, *_parts(link))
                    if os.path.islink(source) or not os.path.isfile(source):
                        raise UpdateError(f'The archive holds a link ("{member.name}") to a file it does '
                                          'not hold. Nothing was installed.')
                    shutil.copy2(source, target)
                continue
            if not member.isfile():
                raise UpdateError(f'The archive holds "{member.name}", which is neither a file nor a '
                                  'folder. Nothing was installed.')
            source = t.extractfile(member)
            with open(target, 'wb') as out:
                for block in iter(lambda: source.read(1024 * 1024), b''):
                    total += len(block)
                    if total > MAX_UNPACKED_BYTES:
                        raise UpdateError('The archive is far larger than any release. Nothing was installed.')
                    out.write(block)
            os.chmod(target, (member.mode | 0o644) & 0o755)


def _release_tree(unpacked: str) -> str:
    """The folder that holds MANIFEST.json: the top of what was unpacked, or
    the one folder in it (webdaq-<version>/, as the Linux archive is packed)."""
    if os.path.isfile(os.path.join(unpacked, MANIFEST)):
        return unpacked
    inside = [n for n in os.listdir(unpacked)]
    if len(inside) == 1 and os.path.isfile(os.path.join(unpacked, inside[0], MANIFEST)):
        return os.path.join(unpacked, inside[0])
    raise UpdateError('This file is not a release of WebDAQ (it has no MANIFEST.json). The file to '
                      f'install on this computer is called {artefact_name("<version>")}.')


def stage(archive: str, root: str, expected_version: Optional[str] = None, tag: Optional[str] = None,
          windows: bool = WINDOWS, links=None) -> Dict[str, Any]:
    """
    Unpack a release into versions/<its version>, after looking at everything
    that can be looked at without running it. The archive's checksum is the
    caller's to check first (check_archive). Returns its manifest.

    Nothing that is in use is touched: the new version is unpacked next to
    the others under a temporary name and given its own only when complete.
    """
    tag = tag or platform_tag()
    if not os.path.isfile(archive):
        raise UpdateError(f'{archive} is not a file.')
    os.makedirs(versions_dir(root), exist_ok=True)
    staging = tempfile.mkdtemp(prefix='.staging-', dir=versions_dir(root))
    try:
        try:
            if zipfile.is_zipfile(archive):
                _unpack_zip(archive, staging)
            elif tarfile.is_tarfile(archive):
                _unpack_tar(archive, staging)
            else:
                raise UpdateError(f'{os.path.basename(archive)} is not an archive that can be read: the '
                                  'download was interrupted, or it is not a release of WebDAQ.')
        except (zipfile.BadZipFile, zipfile.LargeZipFile, tarfile.TarError, EOFError, RuntimeError,
                NotImplementedError) as e:
            raise UpdateError(f'{os.path.basename(archive)} is not an archive that can be read ({e}): '
                              'the download was interrupted, or it is not a release of WebDAQ.')
        tree = _release_tree(staging)
        manifest = read_manifest(tree)
        if manifest is None:
            raise UpdateError('This file is not a release this version of WebDAQ can install (its '
                              'MANIFEST.json is not understood).')
        version = manifest['version']
        if manifest['platform'] != tag:
            raise UpdateError(f'This file is for another kind of computer ({manifest["platform"] or "unknown"}); '
                              f'this one needs {artefact_name(version, tag)}.')
        if expected_version and version != expected_version:
            raise UpdateError(f'This file holds version {version}, not {expected_version}.')
        if webdaq_version.read_version_file(tree) != version:
            raise UpdateError('This release is not complete (its VERSION file does not match). Nothing was installed.')
        if not usable(tree, windows):
            raise UpdateError('This release is not complete (the server, its scripts or its Python '
                              'interpreter are missing). Nothing was installed.')
        if current_name(root, links) == version:
            raise UpdateError(f'Version {version} is the one in use: there is nothing to install.')
        target = version_dir(root, version)
        if os.path.isdir(target) and usable(target, windows) and read_manifest(target) == manifest:
            # The same release is here already, whole: brought earlier (from a
            # terminal, by an administrator of the computer, whose files this
            # service may not be allowed to replace) or gone back from. It is
            # used as it is; the copy just unpacked is thrown away below.
            return manifest
        if os.path.lexists(target):
            # Unpacked before and never used, or the version before last.
            shutil.rmtree(target)
        # A folder that was just written is still being read by a virus
        # scanner on Windows, which refuses the move meanwhile: wait for it.
        _replace(tree, target, wait_s=60.0)
        if not WINDOWS:
            os.chmod(target, 0o755)
        return manifest
    except OSError as e:
        raise UpdateError(f'The release could not be unpacked into {versions_dir(root)}: {e}')
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def prune(root: str, keep, links=None) -> List[str]:
    """Remove the versions that are neither in use nor kept for going back,
    and what an interrupted unpacking left. What cannot be removed now (a
    program still runs from it) is tried again another time."""
    kept = {name for name in keep if name} | {current_name(root, links)}
    removed = []
    try:
        names = os.listdir(versions_dir(root))
    except OSError:
        return removed
    for name in names:
        path = os.path.join(versions_dir(root), name)
        if not os.path.isdir(path) or os.path.islink(path) or name in kept:
            continue
        if not (name.startswith('.staging-') or webdaq_version.SAFE.fullmatch(name)):
            continue
        try:
            shutil.rmtree(path)
            removed.append(name)
        except OSError:
            pass
    return removed


def through_current(root: str, argument: str) -> str:
    """A path into one version, as the same path through `current`: what the
    supervisor starts must be the version in use, not the one it was itself
    started from."""
    if not isinstance(argument, str) or not os.path.isabs(argument):
        return argument
    base = os.path.normcase(os.path.realpath(versions_dir(root))) + os.sep
    for path in (os.path.abspath(argument), os.path.realpath(os.path.dirname(argument)) + os.sep
                 + os.path.basename(argument)):
        if os.path.normcase(path).startswith(base):
            rest = path[len(base):].split(os.sep, 1)
            if len(rest) == 2 and webdaq_version.SAFE.fullmatch(rest[0]):
                return os.path.join(root, CURRENT, rest[1])
    return argument


# ── The supervisor's part ────────────────────────────────────────────────────

class Supervision:
    """
    What the supervisor does about versions around each start of the server:
    take a switch that was asked for, watch the first minutes of the version
    switched to, and go back when it does not come up.

    health(expected) -> bool   whether a server answers on the port and says
                               it is version `expected`
    stop(process)              end a server that did not come up
    Clock, sleep and process creation are arguments so that all of it is
    tested without waiting and without a server.
    """

    def __init__(self, root: str, health: Callable[[str], bool], links=None, clock=time.monotonic,
                 sleep=time.sleep, popen=subprocess.Popen, call=subprocess.call,
                 log: Callable[[str], None] = None, windows: bool = WINDOWS,
                 settle_s: float = SETTLE_S, poll_s: float = POLL_S):
        self.root, self.health = root, health
        self.links = links or default_links()
        self.clock, self.sleep, self.popen, self.call = clock, sleep, popen, call
        self.log = log or (lambda text: print(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {text}', flush=True))
        self.windows, self.settle_s, self.poll_s = windows, settle_s, poll_s
        self._deadline: Optional[float] = None

    # -- between two starts --------------------------------------------------

    def _record(self, state, result, trial, reason=None) -> None:
        event = {'result': result, 'kind': trial.get('kind', 'update'), 'from': trial.get('from'),
                 'to': trial.get('to'), 'at': now_text(), 'reason': reason,
                 'requested_by': trial.get('requested_by')}
        state['last'] = event
        state['history'] = (state.get('history') or [])[-(HISTORY_KEPT - 1):] + [event]

    def before_start(self) -> None:
        """Take a pending switch. Never raises: a supervisor that stops over
        an update that cannot be made would take the server with it."""
        try:
            self._before_start()
        except Exception as e:
            self.log(f'versions: {type(e).__name__}: {e}')

    def _before_start(self) -> None:
        pending = read_pending(self.root)
        state = read_state(self.root)
        if pending is not None:
            cancel_pending(self.root)
            now = current_name(self.root, self.links)
            request = dict(pending, **{'from': now})
            target = version_dir(self.root, pending['to'])
            if not now or now == pending['to'] or not usable(target, self.windows):
                reason = ('that version is already the one in use' if now == pending['to']
                          else 'that version is not installed here completely')
                self._record(state, 'refused', request, reason)
                write_state(self.root, state)
                self.log(f'versions: not switching to {pending["to"]}: {reason}')
                return
            self.links.point(os.path.join(self.root, CURRENT), target)
            state['trial'] = dict(request, started=now_text(), previous_before=state['previous'])
            state['previous'] = now
            write_state(self.root, state)
            self._deadline = self.clock() + pending['timeout_s']
            self.log(f'versions: switched from {now} to {pending["to"]}; it has '
                     f'{pending["timeout_s"]} s to come up')
            return
        if state['trial'] is not None and self._deadline is None:
            # A supervisor that was itself restarted in the middle (the
            # computer was): the version under trial gets its time again.
            self._deadline = self.clock() + state['trial']['timeout_s']
        if state['trial'] is None:
            self._deadline = None

    # -- one run of the server -----------------------------------------------

    def run(self, command: List[str], environment: Dict[str, str]) -> int:
        """Start the server and wait for it to end, as subprocess.call does;
        while a version is under trial, decide about it meanwhile."""
        self.before_start()
        command = [through_current(self.root, argument) for argument in command]
        # Tells the server that what started it can switch versions
        # (app/services/update_install.py offers "Install" only then).
        environment = dict(environment, **{SUPERVISOR_ENV: '1'})
        try:
            with_local_packages(self.root, environment)     # of the version in use now
        except Exception as e:
            self.log(f'versions: {type(e).__name__}: {e}')
        try:
            trial = read_state(self.root)['trial']
        except Exception:
            trial = None
        if trial is None or self._deadline is None:
            return self.call(command, env=environment)
        process = self.popen(command, env=environment)
        well_since = None
        while True:
            code = process.poll()
            if code is not None:
                if code == 0 or self.clock() < self._deadline:
                    # Stopped on purpose, or it failed and still has time:
                    # the supervisor's own loop starts it again.
                    return code
                return self._go_back(trial, f'it ended with code {code} every time it was started')
            try:
                well = bool(self.health(trial['to']))
            except Exception:
                well = False
            if not well:
                well_since = None
            elif well_since is None:
                well_since = self.clock()
            if well_since is not None and self.clock() - well_since >= self.settle_s:
                self._confirm(trial)
                return process.wait()
            if self.clock() >= self._deadline:
                self._end(process)
                return self._go_back(trial, f'it did not answer as version {trial["to"]} within '
                                            f'{trial["timeout_s"]} s')
            self.sleep(self.poll_s)

    def _confirm(self, trial) -> None:
        self._deadline = None
        try:
            state = read_state(self.root)
            state['trial'] = None
            self._record(state, 'done', trial)
            write_state(self.root, state)
            # Only now, and only here: a version that was unpacked and is
            # waiting to be installed is never removed by a mere restart.
            prune(self.root, {trial['from'], trial['to']}, self.links)
        except Exception as e:
            self.log(f'versions: {type(e).__name__}: {e}')
        self.log(f'versions: {trial["to"]} is up; {trial["from"]} is kept for going back')

    def _end(self, process) -> None:
        try:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=30)
        except Exception as e:
            self.log(f'versions: the server that did not come up could not be ended: {e}')

    def _go_back(self, trial, reason: str) -> int:
        """Point `current` at the version that worked; the caller starts it at once."""
        self._deadline = None
        state = read_state(self.root)
        state['trial'] = None
        back = version_dir(self.root, trial['from'])
        try:
            if not usable(back, self.windows):
                raise UpdateError(f'version {trial["from"]} is not there any more')
            self.links.point(os.path.join(self.root, CURRENT), back)
        except Exception as e:
            self._record(state, 'stuck', trial, f'{reason}; and going back failed: {e}')
            write_state(self.root, state)
            self.log(f'versions: {trial["to"]} did not come up ({reason}) and going back to '
                     f'{trial["from"]} failed: {e}')
            return 1
        # What did not work stays on disk, to be looked at, until the next
        # update; what could be gone back to before can still be.
        state['previous'] = trial.get('previous_before')
        self._record(state, 'rolled_back', trial, reason)
        write_state(self.root, state)
        self.log(f'versions: {trial["to"]} did not come up ({reason}): back to {trial["from"]}')
        return RESTART_EXIT_CODE


# ── Without a supervisor: the installer, and `standalone.py update` ──────────

def switch_now(root: str, to: str, links=None, windows: bool = WINDOWS) -> Optional[str]:
    """Point `current` at a version while no server runs (the installer's
    upgrade). Returns the name of the version that was in use."""
    links = links or default_links()
    target = version_dir(root, to)
    if not usable(target, windows):
        raise UpdateError(f'Version {to} is not installed here completely.')
    before = current_name(root, links)
    if before == to:
        return before
    links.point(os.path.join(root, CURRENT), target)
    state = read_state(root)
    trial = {'kind': 'update', 'from': before, 'to': to, 'requested_by': 'the installer'}
    state['trial'] = None
    if before:
        state['previous'] = before
    event = {'result': 'done', 'kind': 'update', 'from': before, 'to': to, 'at': now_text(), 'reason': None,
             'requested_by': trial['requested_by']}
    state['last'] = event
    state['history'] = (state.get('history') or [])[-(HISTORY_KEPT - 1):] + [event]
    write_state(root, state)
    cancel_pending(root)
    return before


def describe(root: str, links=None, windows: bool = WINDOWS) -> Dict[str, Any]:
    """Everything the pages and `standalone.py update status` show about the versions here."""
    state = read_state(root)
    current = current_name(root, links)
    versions = installed_versions(root, windows)
    names = {v['version'] for v in versions}
    previous = state['previous'] if state['previous'] in names and state['previous'] != current else None
    allowed, blocked_by = can_change_versions(root)
    return {'root': root, 'current': current, 'previous': previous, 'versions': versions,
            'trial': state['trial'], 'pending': read_pending(root), 'last': state['last'],
            'history': state['history'], 'writable': allowed, 'not_writable': blocked_by}
