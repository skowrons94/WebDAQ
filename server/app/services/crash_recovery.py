"""
What a crash, a kill or a power cut can leave half done outside the runs,
finished at start (the runs: runs/recovery.py):

* a settings save cut short: its temporary files in conf/ are removed;
* a backup interrupted mid-write: its hidden temporary files (one a copy of
  the database with the accounts' password hashes) are removed.

Each step on its own: one that fails is logged and the other still runs.
Called once, at start (main.py).
"""

import logging
import os
import time
from typing import List

logger = logging.getLogger(__name__)


def remove_conf_temporaries(directory: str = '.') -> List[str]:
    """Temporary files a settings save cut short left in conf/ (older than a
    minute: one being written right now is kept)."""
    removed = []
    folder = os.path.join(directory, 'conf')
    try:
        names = os.listdir(folder)
    except OSError:
        return removed
    now = time.time()
    for name in names:
        if not (name.endswith('.tmp') or name.endswith('.restoring')):
            continue
        path = os.path.join(folder, name)
        try:
            if os.path.isfile(path) and now - os.path.getmtime(path) > 60:
                os.unlink(path)
                removed.append(name)
        except OSError as e:
            logger.error(f'{path} could not be removed: {e}')
    return removed


def remove_backup_leftovers(directory: str = '.') -> List[str]:
    """Hidden temporary files of a backup the server did not finish."""
    from .backup import backups_dir
    removed = []
    folder = backups_dir(os.path.abspath(directory))
    try:
        names = os.listdir(folder)
    except OSError:
        return removed
    now = time.time()
    for name in names:
        if name.startswith('.backup.') and (name.endswith('.tmp') or name.endswith('.tmp.db')
                                             or name.endswith('.tmp.metrics.db')):
            # Not one a backup is writing right now (the command line can make
            # one while the server starts): only leftovers older than an hour.
            try:
                if now - os.path.getmtime(os.path.join(folder, name)) < 3600:
                    continue
            except OSError:
                continue
            try:
                os.unlink(os.path.join(folder, name))
                removed.append(name)
            except OSError as e:
                logger.error(f'{name} in {folder} could not be removed: {e}')
    return removed


def repair_after_start() -> List[str]:
    """Everything above, once, at start."""
    done: List[str] = []
    for step, what in ((remove_backup_leftovers, 'leftover backup file(s) removed'),
                       (remove_conf_temporaries, 'leftover settings file(s) removed from conf/')):
        try:
            removed = step()
            if removed:
                done.append(f'{len(removed)} {what}')
        except Exception as e:
            logger.error(f'{what.capitalize()}: failed: {e}')
    if done:
        logger.warning('After the last server stopped: ' + '; '.join(done))
    return done
