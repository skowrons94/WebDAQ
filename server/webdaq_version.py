"""
The version of WebDAQ that is here. One place answers, for the server, the
commands and the updater:

    1. WEBDAQ_VERSION in the environment — a container image is told its
       version when it is built;
    2. the VERSION file at the top of the installation — written by the release
       workflow into every packaged version (scripts/build_release.py). It is
       believed only where there is no git checkout around it: a checkout that
       has moved on is not the release it once unpacked;
    3. `git describe` in a checkout (v6.0, v6.0-12-gabc1234, with -dirty);
    4. 'unknown'.

Standard library only, and nothing of the application: update_engine.py and
the scripts read it before the server's environment exists.
"""
import os
import re
import subprocess

_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(_SERVER_DIR)
VERSION_FILE = 'VERSION'

# What a version may look like wherever it becomes a directory name, a file
# name or a line on a page.
SAFE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,63}')

_asked = {}


def read_version_file(top: str = TOP) -> str:
    """The VERSION file of an installation, '' where there is none or it does
    not hold one line that can be a version."""
    try:
        with open(os.path.join(top, VERSION_FILE), encoding='utf-8-sig') as f:
            text = f.read(200).strip()
    except OSError:
        return ''
    return text if SAFE.fullmatch(text) else ''


def is_checkout(top: str = TOP) -> bool:
    return os.path.exists(os.path.join(top, '.git'))


def _git_describe(top: str) -> str:
    try:
        out = subprocess.run(['git', '-C', top, 'describe', '--always', '--dirty', '--tags'],
                             capture_output=True, text=True, timeout=5)
    except Exception:
        return ''
    return out.stdout.strip() if out.returncode == 0 else ''


def source(top: str = TOP) -> str:
    """Where the version comes from: 'environment', 'file', 'git' or 'unknown'."""
    return version_and_source(top)[1]


def version_and_source(top: str = TOP):
    given = (os.environ.get('WEBDAQ_VERSION') or '').strip()
    if given and given != 'unknown':
        return given, 'environment'
    if is_checkout(top):
        described = _git_describe(top)
        if described:
            return described, 'git'
    stamped = read_version_file(top)
    if stamped:
        return stamped, 'file'
    return 'unknown', 'unknown'


def version(top: str = TOP, fresh: bool = False) -> str:
    """This installation's version; asked once per process (it may run git)."""
    key = (top, os.environ.get('WEBDAQ_VERSION') or '')
    if fresh or key not in _asked:
        _asked[key] = version_and_source(top)[0]
    return _asked[key]
