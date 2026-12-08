"""
What could not be written for a run, and saying so.

A run's own record files (roi.json, roi_history.csv, stats.csv,
coincidences_summary.json, metadata.json) are written by several parts of the
program, each of which used to log a failure and go on: on a read-only or full
data directory the run ended "successfully" with those files missing, and only
the server log knew. Each writer now notes its failure here; the board monitor
raises it during the run and the Stop answers with it (routes/experiment.py),
with an alert and a Problem entry in the logbook (report_problem below).
"""

import logging
import threading
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_failures: Dict[int, Dict[str, str]] = {}      # run -> {file: first error}
_raised: Dict[int, set] = {}                   # run -> files already reported


def failed(run_number: Optional[int], what: str, error) -> None:
    """`what` (a file name) could not be written for run `run_number`."""
    if run_number is None:
        return
    try:
        run = int(run_number)
    except (TypeError, ValueError):
        return
    if isinstance(error, BaseException):
        from ..utils.files import plain_error
        error = plain_error(error)
    with _lock:
        _failures.setdefault(run, {}).setdefault(what, str(error)[:200])


def pending(run_number: int) -> Dict[str, str]:
    """Failures of this run not yet reported: marked reported."""
    with _lock:
        failures = _failures.get(int(run_number), {})
        seen = _raised.setdefault(int(run_number), set())
        new = {k: v for k, v in failures.items() if k not in seen}
        seen.update(new)
        return new


def take(run_number: int) -> Dict[str, str]:
    """Every failure of this run (reported or not), forgotten afterwards."""
    with _lock:
        _raised.pop(int(run_number), None)
        return _failures.pop(int(run_number), {})


def describe(failures: Dict[str, str]) -> str:
    return '; '.join(f'{name} ({error})' for name, error in sorted(failures.items()))


def report_problem(subject: str, failure: str, run_number=None, lines: Optional[List[str]] = None) -> None:
    """An alert through the Run problem rules (they notify where the board
    failures do by default) and a Problem entry in the logbook, from a request
    or from a background thread. Never raises: it is called on paths that are
    already failing."""
    try:
        from .alerting import get_alert_manager
        get_alert_manager().run_problem(subject, failure, run_number=run_number, extra_lines=lines)
    except Exception as e:
        logger.error(f"Could not send the alert '{subject}': {e}")
    try:
        from flask import has_app_context
        from .. import logbook
        text = failure + ('\n\n' + '\n'.join(lines) if lines else '')

        def write():
            logbook.automatic_entry(None, 'problem', 'Problem', subject, text, run_number=run_number,
                                    tags=['daq'])
        if has_app_context():
            write()
        else:
            from .. import boards as board_domain
            app = getattr(board_domain.get_manager(), 'flask_app', None)
            if app is None:
                logger.error(f"No application to write the logbook entry '{subject}'")
                return
            with app.app_context():
                write()
    except Exception as e:
        logger.error(f"Could not write the logbook entry '{subject}': {e}")
