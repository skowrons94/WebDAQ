"""
What keeps this server running.

The server is meant to run as a service: started with the computer, started
again when it fails. Every supported way of starting it runs it under the
supervisor (scripts/webdaq_deploy.py `supervise`), which says how it was
started in WEBDAQ_SUPERVISED:

    service      the systemd unit or the Windows task: starts with the computer
    container    the image's entry point; the container runtime starts it
    terminal     standalone.py serve / webdaq serve: restarted while its window
                 is open, gone when the window is closed or the person logs out
    background   lunadaq: detached from the terminal, restarted when it fails,
                 but not started with the computer
    hand         python main.py with nothing around it (a developer): nothing
                 starts it again

Read by the System page (services/diagnostics.py) and by what decides whether
"Restart server" can be offered (services/server_restart.py, main.py): a
server may only exit to be restarted where something will start it again.
"""

import os

SUPERVISED_ENV = 'WEBDAQ_SUPERVISED'     # as experiment_choice.py and scripts/webdaq_deploy.py

SERVICE, CONTAINER, TERMINAL, BACKGROUND, HAND = 'service', 'container', 'terminal', 'background', 'hand'


def _parent_is_systemd() -> bool:
    """Whether systemd itself started this process. INVOCATION_ID alone does
    not say so: a terminal opened from a desktop session can inherit it."""
    try:
        with open(f'/proc/{os.getppid()}/comm', 'r', encoding='utf-8', errors='replace') as f:
            return f.read().strip() == 'systemd'
    except OSError:
        return os.getppid() == 1


def kind(environ=None) -> str:
    environ = os.environ if environ is None else environ
    marker = str(environ.get(SUPERVISED_ENV) or '').strip().lower()
    if marker in (SERVICE, CONTAINER, BACKGROUND):
        return marker
    if marker:
        # 'terminal', and the '1' of a supervisor from before the kinds had names.
        return TERMINAL
    # A unit written by hand that runs main.py itself, with Restart=on-failure.
    if environ.get('INVOCATION_ID') and (environ is not os.environ or _parent_is_systemd()):
        return SERVICE
    # A container started with an entry point of its own.
    if os.path.exists('/.dockerenv') or environ.get('container'):
        return CONTAINER
    return HAND


def restarted_when_it_exits(environ=None) -> bool:
    """Whether something starts this server again when it exits with the code
    that asks for it (experiment_choice.RESTART_EXIT_CODE)."""
    environ = os.environ if environ is None else environ
    if environ.get(SUPERVISED_ENV):
        return True
    # systemd restarts a unit that exits with an error (Restart=on-failure, as
    # every unit of ours has). A container without the supervisor: only its
    # runtime knows whether it restarts, so no.
    return kind(environ) == SERVICE


def starts_with_the_computer(environ=None) -> bool:
    return kind(environ) in (SERVICE, CONTAINER)
