"""
Recovery — the fix offered next to the problem.

An alert that says "board 1 stopped reading" leaves the operator to work out what
to press, usually by asking someone who knows. This module names the handful of
things that actually recover a DAQ session, reports whether each one is currently
needed, and runs it on request:

    boards      reopen the digitizer connections (after a link glitch)
    acquisition reset the acquisition (after a failed or wedged run)
    current     reconnect the beam-current monitor
    stats       restart the statistics collection for the current run
    graphite    re-check the Graphite server

Nothing here runs by itself. The operator presses it, so a recovery never happens
behind their back in the middle of a measurement — the one exception in WebDAQ is
auto-restart, which is opt-in and says so. Every action reports what it did in
words that can go straight into the UI, and refuses when it would do harm (no
reopening boards mid-run, no restarting statistics without a run).
"""

import logging
import os
from typing import Any, Callable, Dict, List, Optional
from ..runs.state import BUSY_MESSAGE, not_during_transition

logger = logging.getLogger(__name__)

# os.getenv returns strings: 'False' is truthy, which would run a shift against
# the mock hardware. Read it the way the rest of the server means it.
TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')


def _daq():
    from .. import boards as board_domain
    return board_domain.get_manager()


def _current_module():
    from ..readers.current import service
    return service


def _stats_manager():
    from .stats_manager import instance
    return instance()


# ── state: what is wrong right now ───────────────────────────────────────────

def _boards_state() -> Dict[str, Any]:
    daq = _daq()
    try:
        connectivity = daq.check_board_connectivity()
    except Exception as e:
        return {'ok': False, 'detail': f'Board connectivity is unknown: {e}'}
    if not connectivity:
        return {'ok': True, 'detail': 'No boards configured.'}
    closed = [bid for bid, s in connectivity.items() if not s.get('connected')]
    failed = [bid for bid, s in connectivity.items() if s.get('failed')]
    if closed:
        return {'ok': False,
                'detail': f"Board(s) {', '.join(sorted(closed))} are disconnected."}
    if failed:
        # The flags belong to the run that raised them; between runs they are
        # history, not a problem with the boards right now.
        when = 'during this run' if daq.is_running() else 'during the last run'
        return {'ok': daq.is_running() is False,
                'detail': f"Board(s) {', '.join(sorted(failed))} raised the FAIL flag "
                          f"{when}."}
    n = len(connectivity)
    return {'ok': True, 'detail': f"{n} board{'' if n == 1 else 's'} connected."}


def _current_state() -> Dict[str, Any]:
    from .. import readers
    if not readers.current_started():
        # Not loaded in this process (a support bundle made from a terminal):
        # loading it would start the monitor and repair its settings files.
        return {'ok': True, 'detail': 'The beam-current monitor is checked by the running server.'}
    module = _current_module()
    controller = module.controller
    if getattr(module, 'settings', {}).get('module_type') == 'none':
        return {'ok': True, 'detail': 'This experiment measures no beam current.'}
    if controller is None:
        return {'ok': False, 'detail': 'No beam-current monitor is configured.'}
    try:
        if not controller.is_connected():
            return {'ok': False, 'detail': 'The beam-current monitor is not connected.'}
    except Exception as e:
        return {'ok': False, 'detail': f'The beam-current monitor cannot be reached: {e}'}
    from .alerting import _live_beam_current
    if _live_beam_current() is None:
        return {'ok': False,
                'detail': 'The monitor is connected but has produced no recent reading.'}
    return {'ok': True, 'detail': 'The beam-current monitor is reading.'}


def _stats_state() -> Dict[str, Any]:
    daq, stats = _daq(), _stats_manager()
    collecting = bool(getattr(stats, 'collecting', False))
    if not daq.is_running():
        if collecting:
            return {'ok': False,
                    'detail': f'Statistics are still being collected for run '
                              f'{stats.current_run_number} although no run is active — '
                              'the rows are going into that run\'s file.'}
        # Nothing to restart: offering the button anyway invites a press that
        # can only answer "no run is active".
        return {'ok': True, 'detail': 'Statistics run with the run; none is active.',
                'blocked': 'Only during a run that saves data.'}
    if not daq.get_save_data():
        return {'ok': True, 'detail': 'This run saves no data, so no stats.csv is written.',
                'blocked': 'This run saves no data.'}
    if collecting and stats.current_run_number != daq.get_run_number():
        return {'ok': False,
                'detail': f'stats.csv is being written for run {stats.current_run_number}, '
                          f'but run {daq.get_run_number()} is going: its rows go into the '
                          'wrong run\'s file.'}
    if collecting:
        return {'ok': True, 'detail': f'Writing stats.csv for run {stats.current_run_number}.'}
    return {'ok': False, 'detail': 'This run is saving data but no stats.csv is being written.'}


def _metric_client(stats):
    """(client, is it the built-in store): what the series are read from."""
    from . import metrics
    if metrics.backend_kind() == metrics.BUILTIN:
        return metrics.builtin_backend(), True
    return stats.graphite_client, False


def _receiving_problem() -> Optional[Dict[str, Any]]:
    try:
        from . import metrics
        return metrics.receiving_problem()
    except Exception:
        return None


def _graphite_state() -> Dict[str, Any]:
    try:
        from ..utils.graphite import GraphiteClient   # noqa: F401  (import check)
        stats = _stats_manager()
        client, builtin = _metric_client(stats)
        reachable = bool(client.check_connection())
    except Exception as e:
        return {'ok': False, 'detail': f'Where the rates and trends are kept could not be checked: {e}'}
    if builtin:
        if not reachable:
            return {'ok': False, 'detail': 'The built-in store of rates and trends (metrics.db) cannot be read.'}
        # Readable is not receiving: the acquisition's rates arrive on its port.
        problem = _receiving_problem()
        if problem:
            return {'ok': not problem.get('severe'), 'detail': problem['message']}
        return {'ok': True, 'detail': 'Rates and trends are kept by WebDAQ itself (the built-in store).'}
    where = f"{getattr(client, 'host', '?')}:{getattr(client, 'port', '?')}"
    return ({'ok': True, 'detail': f'Graphite at {where} is answering.'} if reachable else
            {'ok': False, 'detail': f'Graphite at {where} is not answering.'})


# ── actions: the fix ─────────────────────────────────────────────────────────

@not_during_transition(busy=lambda: {'success': False, 'message': BUSY_MESSAGE})
def _reopen_boards() -> Dict[str, Any]:
    daq = _daq()
    if daq.is_running():
        return {'success': False,
                'message': 'A run is in progress. Stop it before reopening the boards.'}
    boards = daq.get_boards()
    if not boards:
        return {'success': False, 'message': 'No boards are configured.'}
    reopened, failed = 0, []
    for board in boards:
        if daq.refresh_board_connection(str(board['id'])):
            reopened += 1
        else:
            failed.append(str(board['id']))
    if failed:
        return {'success': False,
                'message': f"Reopened {reopened}/{len(boards)} board(s); "
                           f"board(s) {', '.join(failed)} stayed shut."}
    return {'success': True, 'message': f'Reopened {reopened} board connection(s).'}


def _acquisition_state() -> Dict[str, Any]:
    from ..boards.settings import still_acquiring
    if _daq().is_running():
        return {'ok': False, 'detail': 'A run is in progress.'}
    if still_acquiring():
        return {'ok': False, 'detail': 'Boards still acquiring.'}
    return {'ok': True, 'detail': 'Idle.'}


def _reset_acquisition() -> Dict[str, Any]:
    from ..runs import controller as run_controller
    if run_controller.reset():
        return {'success': True,
                'message': 'Acquisition reset: the boards are closed, reopened and idle.'}
    if run_controller.acq.is_running():
        return {'success': False,
                'message': f'Not every board stopped ({run_controller.acq.last_stop_error or "unknown error"}). '
                           'Try again, or use Force reset on the Overview to let go of them.'}
    return {'success': False,
            'message': 'The acquisition could not be reset: a start or stop is under way. Try again.'}


def _reconnect_current() -> Dict[str, Any]:
    controller = _current_module().controller
    if controller is None:
        return {'success': False, 'message': 'No beam-current monitor is configured.'}
    try:
        from ..readers.current.service import reconnect
        reconnect(controller)
    except Exception as e:
        return {'success': False, 'message': f'The monitor did not answer: {e}'}
    try:
        connected = controller.is_connected()
    except Exception as e:
        return {'success': False, 'message': f'The monitor did not answer: {e}'}
    return ({'success': True, 'message': 'The beam-current monitor is connected again.'}
            if connected else
            {'success': False, 'message': 'The monitor is still not connected.'})


def _keep_existing_stats_file(run_number: int) -> str:
    """Move an existing stats.csv aside, and say where it went.

    Starting a statistics run opens stats.csv for writing, so restarting one
    mid-run would erase everything the run had already recorded. The rows already
    on disk are measurements: they are kept as stats.csv.part1, part2, … and the
    analysis can concatenate them.
    """
    path = os.path.join('data', f'run{run_number}', 'stats.csv')
    if not os.path.exists(path):
        return ''
    for index in range(1, 100):
        candidate = f'{path}.part{index}'
        if not os.path.exists(candidate):
            try:
                os.replace(path, candidate)
            except OSError as e:
                logger.error(f"recovery: could not keep {path}: {e}")
                return ''
            return os.path.basename(candidate)
    return ''


def _restart_stats() -> Dict[str, Any]:
    daq, stats = _daq(), _stats_manager()
    if not daq.is_running():
        return {'success': False,
                'message': 'Statistics belong to a run, and no run is active.'}
    if not daq.get_save_data():
        return {'success': False, 'message': 'This run saves no data, so there is no stats.csv.'}
    run_number = daq.get_run_number()
    if getattr(stats, 'collecting', False):
        stats.stop_run()
    existing = os.path.join('data', f'run{run_number}', 'stats.csv')
    had_file = os.path.exists(existing)
    kept = _keep_existing_stats_file(run_number)
    if had_file and not kept:
        # Starting a statistics run opens stats.csv for writing. Rather than
        # truncate measurements we cannot move aside, refuse and say why.
        return {'success': False,
                'message': f'The statistics of run {run_number} could not be moved aside, '
                           'so they were left alone rather than overwritten. Check the '
                           'permissions on the run directory (see server.log).'}
    if stats.start_run(run_number):
        message = f'Statistics restarted for run {run_number}.'
        if kept:
            message += (f' What had been collected is kept as {kept}, and the run '
                        'report reads it together with the new file.')
        return {'success': True, 'message': message}
    return {'success': False, 'message': 'The statistics collection did not start.'}


def _recheck_graphite() -> Dict[str, Any]:
    stats = _stats_manager()
    try:
        client, builtin = _metric_client(stats)
        # A breaker opened by an earlier outage would answer from memory.
        if hasattr(client, 'reset_breaker'):
            client.reset_breaker()
        reachable = bool(client.check_connection())
    except Exception as e:
        return {'success': False, 'message': f'Graphite could not be checked: {e}'}
    if builtin:
        if not reachable:
            return {'success': False, 'message': 'The built-in store of rates and trends (metrics.db) '
                                                 'cannot be read. Check the disk of the experiment directory.'}
        problem = _receiving_problem()
        if problem:
            return {'success': not problem.get('severe'), 'message': f"{problem['message']} {problem['hint']}"}
        return {'success': True, 'message': 'The built-in store of rates and trends is working.'}
    where = f"{getattr(client, 'host', '?')}:{getattr(client, 'port', '?')}"
    return ({'success': True, 'message': f'Graphite at {where} is answering again.'}
            if reachable else
            {'success': False, 'message': f'Graphite at {where} is still not answering.'})


def _set_aside_state() -> Dict[str, Any]:
    from ..utils import conf_files
    found = conf_files.problems()
    if not found:
        return {'ok': True, 'detail': 'No settings file was set aside.',
                'blocked': 'Nothing to mark.'}
    count = len({e.get('file') for e in found})
    return {'ok': False, 'detail': f"{count} settings file{'' if count == 1 else 's'} unreadable or missing at start."}


def _mark_set_aside_seen() -> Dict[str, Any]:
    from ..utils import conf_files
    moved = conf_files.acknowledge()
    return {'success': True, 'message': f'{moved} file(s) moved to conf/set-aside/.'}


# name -> (label, what it does, when it is offered, state probe, action)
_ACTIONS: Dict[str, Dict[str, Any]] = {
    'boards': {
        'label': 'Reopen the boards',
        'description': 'Close and reopen every digitizer connection. Use after a link '
                       'glitch or when a board reads as disconnected.',
        'available_while_running': False,
        'state': _boards_state,
        'run': _reopen_boards,
    },
    'acquisition': {
        'label': 'Reset the acquisition',
        'description': 'Stop whatever the acquisition is doing and bring the boards back '
                       'to idle. Use after a failed or wedged run.',
        'available_while_running': False,
        'state': _acquisition_state,
        'run': _reset_acquisition,
    },
    'current': {
        'label': 'Reconnect the current monitor',
        'description': 'Re-open the beam-current monitor. Use when the current reads as '
                       'disconnected or stops updating.',
        'available_while_running': True,
        'state': _current_state,
        'run': _reconnect_current,
    },
    'stats': {
        'label': 'Restart the statistics',
        'description': 'Start writing stats.csv for the current run again. Use when the '
                       'metrics stopped being recorded mid-run.',
        'available_while_running': True,
        'state': _stats_state,
        'run': _restart_stats,
    },
    'set_aside': {
        'label': 'Mark as seen',
        'description': 'The settings files that could not be read at start are moved to '
                       'conf/set-aside/ (kept, not deleted) and no longer reported.',
        'available_while_running': True,
        'state': _set_aside_state,
        'run': _mark_set_aside_seen,
    },
    'graphite': {
        'label': 'Re-check the trend store',
        'description': 'Test the Graphite server and clear the "unavailable" state that '
                       'an outage leaves behind.',
        'available_while_running': True,
        'state': _graphite_state,
        'run': _recheck_graphite,
    },
}


def actions() -> List[Dict[str, Any]]:
    """Every recovery action, with whether its subsystem currently looks healthy."""
    running = _daq().is_running()
    out = []
    for name, spec in _ACTIONS.items():
        try:
            state = spec['state']()
        except Exception as e:
            state = {'ok': False, 'detail': f'Unknown: {e}'}
        # A state may itself say the action has nothing to act on (statistics
        # with no saving run); otherwise only a run can block it.
        blocked = state.get('blocked') or (
            '' if spec['available_while_running'] or not running
            else 'Not while a run is in progress.')
        out.append({
            'name': name,
            'label': spec['label'],
            'description': spec['description'],
            'ok': bool(state.get('ok')),
            'detail': state.get('detail', ''),
            # Refusing in the UI beats refusing after the click.
            'enabled': not blocked,
            'blocked_reason': blocked,
        })
    return out


def run_action(name: str) -> Dict[str, Any]:
    """Run one recovery action. Always returns {'success', 'message'}."""
    spec = _ACTIONS.get(name)
    if spec is None:
        return {'success': False, 'message': f'Unknown recovery action {name!r}.'}
    if not spec['available_while_running'] and _daq().is_running():
        return {'success': False,
                'message': f"'{spec['label']}' is not available while a run is in progress."}
    try:
        result = spec['run']()
    except Exception as e:
        logger.error(f"Recovery action {name} failed: {e}", exc_info=True)
        result = {'success': False, 'message': f'{spec["label"]} failed: {e}'}

    # The log is what a shift reads later; a recovery someone performed belongs in
    # it just as much as the alert that prompted it.
    try:
        from .alert_log import get_alert_log
        get_alert_log().record(
            # A failed recovery is a problem, and belongs where problems are read.
            'recovery' if result.get('success') else 'alert',
            f"{spec['label']}: {'done' if result.get('success') else 'failed'}",
            [result.get('message', '')], subject=name,
            # Pressed by the person looking at the page: news only if it failed.
            seen=bool(result.get('success')))
    except Exception as e:
        logger.debug(f"recovery: could not log {name}: {e}")
    return result
