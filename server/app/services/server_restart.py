"""
"Restart server" on the System page.

The page neither starts nor stops the DAQ server: it runs as a service, and
what keeps it running is on the DAQ computer (utils/supervision.py). The one
thing an administrator can ask from a browser is a restart — the server stops
cleanly (a run in progress is closed properly, the hardware released) and
exits with the code that asks its supervisor to start it again. That is only
offered where there is a supervisor: a server started by hand would exit and
stay away, with nobody at the DAQ computer to start it.

main.py tells this module how to restart (configure) once it serves; until
then — the tests, a command — nothing can.
"""

import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Optional

from ..utils import platform_hints, supervision

logger = logging.getLogger(__name__)

_restart: Optional[Callable[[], None]] = None

NOT_SUPERVISED = ('This server was started by hand, so nothing would start it again after it stops. '
                  'Run it as a service: it then starts with the computer, is started again if it fails, '
                  'and can be restarted from this page.')
NOT_SERVING = 'This server cannot restart itself.'


class RestartRefused(Exception):
    """A refusal with a message for the person at the screen."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def configure(restart: Optional[Callable[[], None]]) -> None:
    global _restart
    _restart = restart


def _test_mode() -> bool:
    return str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')


def state() -> Dict[str, Any]:
    """Whether a restart can be asked for; where not, why, and the command
    that installs the service (for administrators: it names the directory)."""
    kind = supervision.kind()
    if _restart is not None:
        return {'possible': True, 'kind': kind, 'message': None, 'command': None}
    command = None
    message = NOT_SERVING
    if not supervision.restarted_when_it_exits():
        message = NOT_SUPERVISED
        try:
            command = platform_hints.service_install_command(
                os.getcwd(), _test_mode(), int(os.environ.get('WEBDAQ_PORT') or 5001))
        except Exception as e:
            logger.debug(f'service command: {e}')
    return {'possible': False, 'kind': kind, 'message': message, 'command': command}


def request(run_going: bool, confirmed: bool, delay: float = 0.5,
            on_failure: Optional[Callable[[], None]] = None) -> None:
    """Restart once the answer is on its way. Refused where nothing would
    start the server again, and during a run unless that was confirmed."""
    restart = _restart
    if restart is None:
        raise RestartRefused(state()['message'], 'not_supervised')
    if run_going and not confirmed:
        raise RestartRefused('A run is going. Restarting the server closes it first: the run is stopped '
                             'properly and its data are kept, but nothing is acquired until someone '
                             'starts the next run. Confirm to restart anyway.', 'run_going')

    def later():
        time.sleep(delay)
        try:
            restart()
        except Exception as e:
            logger.error(f'The server could not restart: {e}')
            if on_failure is not None:
                on_failure()
    threading.Thread(target=later, name='restart-server', daemon=True).start()
