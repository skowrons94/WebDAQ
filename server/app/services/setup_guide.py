"""
The setup guide: where a new installation is in being set up.

Shown to the administrator right after the first account is created, and
again from Settings whenever somebody asks for it. Each step of the guide
saves through the route the Settings page uses for the same thing; all that
is kept here is how far the guide got, so that it is not started over in
another browser and does not come back for the next administrator once it
was finished or closed.

Kept in the installation's own directory (setup_guide.json, next to
site.json — app/utils/instance.py), because it is about the installation:
a second experiment directory does not bring the guide back.

    status   never      no guide was ever started here (an installation made
                        before the guide existed, or by scripts/users.py):
                        nothing is shown, the guide can be opened from Settings
             pending    started and not finished: the administrator is taken
                        to it
             done       finished
             dismissed  closed with "Not now"
    step     the step the guide is at (index into STEPS)
    steps    what became of each step so far: done or skipped
"""

import json
import logging
import os
import shutil
import tempfile
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from ..utils import instance
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

# The order is the guide's.
STEPS = ('names', 'modules', 'hardware', 'run_fields', 'storage', 'people', 'test')
STATUSES = ('never', 'pending', 'done', 'dismissed')
OUTCOMES = ('done', 'skipped')

_lock = threading.Lock()


class GuideError(ValueError):
    """A refusal with a message meant for the person at the screen."""


# Ready-made sets of run parameters (step "run_fields"), in the form
# services/run_fields.py takes them; the guide saves the chosen one through
# PUT /experiment/run_fields like the Settings page. The target's name and
# the run type are recorded with every run whatever is chosen here.
RUN_FIELD_SETS = (
    {'key': 'accelerator', 'label': 'Accelerator experiment',
     'description': 'Beam energy, beam particle and the beam current asked for.',
     'fields': [
         {'key': 'beam_energy', 'label': 'Beam energy', 'type': 'number', 'unit': 'keV',
          'description': 'Energy of the beam on target', 'carry_over': True},
         {'key': 'beam_particle', 'label': 'Beam particle', 'type': 'text',
          'description': 'What is accelerated: p, alpha, 12C ...', 'carry_over': True},
         {'key': 'beam_current', 'label': 'Beam current', 'type': 'number', 'unit': 'µA',
          'description': 'Beam current on target at the start of the run', 'carry_over': True},
     ]},
    {'key': 'electrostatic', 'label': 'Electrostatic accelerator',
     'description': 'Terminal voltage and ion source probe voltage, from which the beam energy follows.',
     'fields': [
         {'key': 'terminal_voltage', 'label': 'Terminal voltage', 'type': 'number', 'unit': 'kV',
          'description': 'Accelerator terminal voltage during the run', 'carry_over': True},
         {'key': 'probe_voltage', 'label': 'Probe voltage', 'type': 'number', 'unit': 'kV',
          'description': 'Ion source probe (extraction) voltage during the run', 'carry_over': True},
     ]},
    {'key': 'detector', 'label': 'Detector tests',
     'description': 'Source, its distance from the detector and the bias voltage.',
     'fields': [
         {'key': 'source', 'label': 'Source', 'type': 'text',
          'description': 'The radioactive source in front of the detector', 'carry_over': True},
         {'key': 'distance', 'label': 'Distance', 'type': 'number', 'unit': 'cm',
          'description': 'From the source to the detector', 'carry_over': True},
         {'key': 'bias_voltage', 'label': 'Bias voltage', 'type': 'number', 'unit': 'V',
          'description': 'Detector bias during the run', 'carry_over': True},
     ]},
    {'key': 'empty', 'label': 'Nothing more',
     'description': 'Only what every run has: its number, times, type, target name and notes.',
     'fields': []},
)


def _path() -> str:
    return os.path.join(instance.instance_dir(), 'setup_guide.json')


def _empty() -> Dict[str, Any]:
    return {'status': 'never', 'step': 0, 'steps': {}}


def _clean(raw: Any) -> Dict[str, Any]:
    """What a stored file may hold; anything else in it is dropped."""
    state = _empty()
    if not isinstance(raw, dict):
        return state
    if raw.get('status') in STATUSES:
        state['status'] = raw['status']
    step = raw.get('step')
    if isinstance(step, int) and not isinstance(step, bool) and 0 <= step < len(STEPS):
        state['step'] = step
    if isinstance(raw.get('steps'), dict):
        state['steps'] = {key: value for key, value in raw['steps'].items()
                          if key in STEPS and value in OUTCOMES}
    for key in ('started_by', 'updated_by', 'updated_at'):
        if isinstance(raw.get(key), str):
            state[key] = raw[key][:200]
    return state


def load() -> Dict[str, Any]:
    try:
        with open(_path(), 'r', encoding='utf-8-sig') as f:
            return _clean(json.load(f))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        # Not worth stopping anybody: the guide is a convenience.
        logger.error(f'{_path()} could not be used ({e}); the setup guide counts as never started')
    return _empty()


def _write(state: Dict[str, Any]) -> None:
    path = _path()
    fd, temp = tempfile.mkstemp(prefix='.setup_guide.', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(state, f, indent=4, ensure_ascii=False)
            f.write('\n')
        replace_file(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _stamp(state: Dict[str, Any], username: Optional[str]) -> None:
    state['updated_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    if username:
        state['updated_by'] = str(username)[:200]


def begin(username: Optional[str] = None) -> Dict[str, Any]:
    """The first administrator was just created: the guide is theirs to take.

    Only where no guide was ever started — never puts a finished or closed
    guide back in front of anybody. Never raises: an account must not fail
    to be created over this.
    """
    try:
        with _lock:
            state = load()
            if state['status'] != 'never':
                return state
            state = {'status': 'pending', 'step': 0, 'steps': {}}
            if username:
                state['started_by'] = str(username)[:200]
            _stamp(state, username)
            _write(state)
            return state
    except Exception as e:
        logger.error(f'The setup guide could not be started: {e}')
        return _empty()


def update(change: Any, username: Optional[str] = None) -> Dict[str, Any]:
    """
    Record where the guide is. `change` may hold:

        status   pending (start, or run it again), done, dismissed
        restart  true with status pending: from the first step, forgetting
                 what became of the steps the last time
        step     the step to be at
        steps    {step key: done | skipped | null (forget it)}
    """
    if not isinstance(change, dict):
        raise GuideError('The state of the guide is an object.')
    unknown = sorted(set(change) - {'status', 'restart', 'step', 'steps'})
    if unknown:
        raise GuideError(f"Not part of the guide's state: {', '.join(unknown)}.")
    with _lock:
        state = load()
        if 'status' in change:
            if change['status'] not in ('pending', 'done', 'dismissed'):
                raise GuideError('status is pending, done or dismissed.')
            state['status'] = change['status']
        if 'restart' in change:
            if not isinstance(change['restart'], bool):
                raise GuideError('restart is true or false.')
            if change['restart']:
                if state['status'] != 'pending':
                    raise GuideError('restart goes with status pending.')
                state['step'], state['steps'] = 0, {}
        if 'step' in change:
            step = change['step']
            if not isinstance(step, int) or isinstance(step, bool) or not 0 <= step < len(STEPS):
                raise GuideError(f'step is a whole number from 0 to {len(STEPS) - 1}.')
            state['step'] = step
        if 'steps' in change:
            if not isinstance(change['steps'], dict):
                raise GuideError('steps is an object of step and done, skipped or null.')
            for key, outcome in change['steps'].items():
                if key not in STEPS:
                    raise GuideError(f'Not a step of the guide: {key}.')
                if outcome is None:
                    state['steps'].pop(key, None)
                elif outcome in OUTCOMES:
                    state['steps'][key] = outcome
                else:
                    raise GuideError(f'{key} is done, skipped or null.')
        _stamp(state, username)
        _write(state)
        return state


def describe() -> Dict[str, Any]:
    """For the pages: the state, the steps in order, the ready-made sets."""
    return {**load(), 'order': list(STEPS),
            'run_field_sets': [dict(item) for item in RUN_FIELD_SETS]}


def storage(directory: str = '.') -> Dict[str, Any]:
    """Where this experiment's data go and how much room is left there."""
    from . import backup
    directory = os.path.abspath(directory)
    data = os.path.join(directory, 'data')
    free = total = None
    try:
        # The data directory may be a link to another disk: ask about it, and
        # about the experiment's own where it does not exist yet.
        usage = shutil.disk_usage(data if os.path.isdir(data) else directory)
        free, total = int(usage.free), int(usage.total)
    except OSError as e:
        logger.warning(f'The free space of {data} could not be read: {e}')
    return {'directory': directory, 'data_directory': data,
            'free_bytes': free, 'total_bytes': total,
            'backups_directory': os.path.abspath(backup.backups_dir(directory)),
            'automatic_backups': backup.automatic_enabled(directory),
            'keep_automatic': backup.KEEP_AUTOMATIC}
