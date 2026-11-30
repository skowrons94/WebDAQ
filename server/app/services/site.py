"""
What a laboratory sets once for its installation, rather than per experiment.

    name      what the pages call the program (the browser tab, the header)
    modules   which optional parts this laboratory uses; one that is switched
              off is not offered anywhere in the pages
    update_check, update_repository
              whether the server asks GitHub once a day for the latest release,
              and of which repository (services/updates.py)

Kept in the installation's own directory (site.json, next to the accounts —
app/utils/instance.py) and edited by an administrator under Settings →
Installation.

The same directory holds the **experiment template**: copies of the settings
files a new measurement directory should start with (the current module and its
address, the monitoring server, the run parameters, the logbook's entry types, the ELOG server, the
notification channels). A laboratory configures one experiment the way its
set-up is, saves it as the template, and every experiment started after that
begins there instead of from the built-in defaults — which are deliberately
empty: no address of anybody's instrument is built into the program.
"""

import json
import logging
import os
import re
import shutil
import tempfile
import threading
from typing import Any, Dict, List

from ..utils import instance
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

DEFAULT_NAME = 'LUNADAQ'
# Where releases are looked for (services/updates.py); a fork names its own.
DEFAULT_UPDATE_REPOSITORY = 'skowrons94/WebDAQ'

# key: (label, what switching it off removes). The order is the page's.
MODULES: Dict[str, Dict[str, str]] = {
    'monitoring': {'label': 'Monitoring (Graphite, Grafana)',
                   'description': 'The Stats page, metrics recorded with a run, Grafana alerts'},
    'elog': {'label': 'Logbook server (ELOG)',
             'description': 'Posting run entries to a PSI ELOG logbook'},
    'sis3316': {'label': 'Struck SIS3316 boards',
                'description': 'Adding and configuring SIS3316 digitizers next to the CAEN ones'},
    'coincidences': {'label': 'Online coincidences',
                     'description': 'Coincidence gates and their spectra'},
    'analysis': {'label': 'Analysis',
                 'description': 'Near-line analysis workflows over converted runs'},
    'tuner': {'label': 'Tuner',
              'description': 'Guided tuning of the digitizer parameters'},
}

# What a new experiment can start from. Not the board list or the run number
# (settings.json), not what belongs to one experiment's history (the alert
# log, the dashboard layout, the calibrations).
TEMPLATE_FILES = (
    'current.json', 'tetram.json', 'rbd9103.json', 'stats.json', 'run_fields.json',
    'logbook.json',
    'elog_settings.json', 'grafana_settings.json', 'telegram_settings.json', 'zulip_settings.json',
    'alerts.json',
)

_lock = threading.Lock()


class SiteError(ValueError):
    """A refusal with a message meant for the person at the screen."""


def _path() -> str:
    return os.path.join(instance.instance_dir(), 'site.json')


def template_dir() -> str:
    return os.path.join(instance.instance_dir(), 'experiment-template')


# owner/name as GitHub allows them: it becomes part of an address.
_REPOSITORY = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}')


def _clean(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    name = raw.get('name', DEFAULT_NAME)
    if not isinstance(name, str):
        raise SiteError('The name is text.')
    name = ' '.join(name.split())
    if not 1 <= len(name) <= 40:
        raise SiteError('The name is 1 to 40 characters.')
    given = raw.get('modules', {})
    if not isinstance(given, dict):
        raise SiteError('modules is an object of name and true/false.')
    unknown = sorted(set(given) - set(MODULES))
    if unknown:
        raise SiteError(f"Not a module: {', '.join(unknown)}.")
    modules = {}
    for key in MODULES:
        value = given.get(key, True)
        if not isinstance(value, bool):
            raise SiteError(f'{key} is true or false.')
        modules[key] = value
    update_check = raw.get('update_check', True)
    if not isinstance(update_check, bool):
        raise SiteError('update_check is true or false.')
    repository = raw.get('update_repository', DEFAULT_UPDATE_REPOSITORY)
    if not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository.strip()):
        raise SiteError('The repository is written owner/name, as on GitHub (skowrons94/WebDAQ).')
    return {'name': name, 'modules': modules,
            'update_check': update_check, 'update_repository': repository.strip()}


def load() -> Dict[str, Any]:
    """The installation's settings; everything on, under the default name, where none were made."""
    try:
        with open(_path(), 'r', encoding='utf-8') as f:
            stored = json.load(f)
        # Tolerant on reading: a module added by a later version is on, one
        # this version does not know is ignored.
        if isinstance(stored, dict) and isinstance(stored.get('modules'), dict):
            stored['modules'] = {k: v for k, v in stored['modules'].items()
                                 if k in MODULES and isinstance(v, bool)}
        if isinstance(stored, dict):
            # Likewise: a value edited into nonsense is the default, not a
            # reason to lose the name and the modules.
            if not isinstance(stored.get('update_check', True), bool):
                del stored['update_check']
            repository = stored.get('update_repository')
            if repository is not None and not (isinstance(repository, str)
                                               and _REPOSITORY.fullmatch(repository.strip())):
                del stored['update_repository']
        return _clean(stored)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        logger.error(f'{_path()} could not be used ({e}); using the default installation settings')
    return _clean({})


def save(raw: Any) -> Dict[str, Any]:
    """Change what is given (name, some modules); the rest stays."""
    if not isinstance(raw, dict):
        raise SiteError('The installation settings are an object.')
    with _lock:
        current = load()
        merged = {'name': raw.get('name', current['name']),
                  'modules': {**current['modules'], **(raw.get('modules') if isinstance(raw.get('modules'), dict) else {})}}
        if 'modules' in raw and not isinstance(raw['modules'], dict):
            raise SiteError('modules is an object of name and true/false.')
        for key in ('update_check', 'update_repository'):
            merged[key] = raw.get(key, current[key])
        settings = _clean(merged)
        _write_json(_path(), settings)
    return settings


def _write_json(path: str, content: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.site.', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(content, f, indent=4, ensure_ascii=False)
            f.write('\n')
        replace_file(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def describe() -> Dict[str, Any]:
    """For the pages: the settings, and what each module is."""
    settings = load()
    return {**settings,
            'available_modules': [{'key': key, **info} for key, info in MODULES.items()],
            'template': template_files()}


# ── The experiment template ──────────────────────────────────────────────────

def template_files() -> List[str]:
    try:
        return sorted(name for name in os.listdir(template_dir()) if name in TEMPLATE_FILES)
    except OSError:
        return []


def save_template(conf_dir: str = 'conf') -> List[str]:
    """
    Make this experiment's settings what a new experiment starts with.

    Replaces the template as a whole: a file this experiment does not have is
    not in it afterwards.
    """
    with _lock:
        target = template_dir()
        staging = tempfile.mkdtemp(prefix='.template.', dir=instance.instance_dir())
        try:
            copied = []
            for name in TEMPLATE_FILES:
                source = os.path.join(conf_dir, name)
                if not os.path.isfile(source):
                    continue
                if name == 'current.json':
                    # The charge a target has seen belongs to that experiment.
                    try:
                        with open(source, 'r', encoding='utf-8') as f:
                            content = json.load(f)
                    except ValueError:
                        raise SiteError('conf/current.json of this experiment is not readable: '
                                        'open Settings → Current module and save it again.')
                    if isinstance(content, dict):
                        content['total_accumulated'] = 0
                        # The simulated beam of demo mode (services/demo.py) is
                        # not a laboratory's instrument: a template saved while
                        # trying the program starts new experiments without one.
                        if content.get('module_type') == 'simulated':
                            content['module_type'] = 'none'
                    with open(os.path.join(staging, name), 'w', encoding='utf-8') as f:
                        json.dump(content, f, indent=4)
                else:
                    shutil.copyfile(source, os.path.join(staging, name))
                copied.append(name)
            if not copied:
                raise SiteError('This experiment has no settings to use as a template yet.')
            # They can hold a logbook or a bot password: nobody else's to read.
            for name in copied:
                os.chmod(os.path.join(staging, name), 0o600)
            os.chmod(staging, 0o700)
            old = target + '.old'
            shutil.rmtree(old, ignore_errors=True)
            if os.path.isdir(target):
                os.replace(target, old)
            os.replace(staging, target)
            shutil.rmtree(old, ignore_errors=True)
            return sorted(copied)
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def clear_template() -> None:
    with _lock:
        shutil.rmtree(template_dir(), ignore_errors=True)


def apply_template(conf_dir: str = 'conf') -> List[str]:
    """
    Give a measurement directory the template's files it does not have.

    Called when the server starts in a directory, before anything reads conf/.
    Never replaces a file: an experiment that has its own settings keeps them.
    """
    copied = []
    try:
        names = template_files()
        if not names:
            return copied
        # Only an experiment that has not been started before. The server
        # writes settings.json (boards, run number) the first time it runs in
        # a directory; one that has it is an existing experiment, and must not
        # be handed the laboratory's logbook password or alert rules because
        # it happens never to have set its own.
        if os.path.exists(os.path.join(conf_dir, 'settings.json')):
            return copied
        os.makedirs(conf_dir, exist_ok=True)
        from ..utils.board_files import _umask
        for name in names:
            destination = os.path.join(conf_dir, name)
            if os.path.exists(destination):
                continue
            shutil.copyfile(os.path.join(template_dir(), name), destination)
            os.chmod(destination, 0o666 & ~_umask())
            copied.append(name)
    except Exception as e:
        # A start must not fail over a convenience.
        logger.error(f'The experiment template could not be applied: {e}')
    return copied
