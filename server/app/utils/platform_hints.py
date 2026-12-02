"""
What to tell the person at the screen to type, on the system the server runs on.

A refusal that ends in "check it with 'ss -tanlp'" or "rebuild it with
./install.sh" is only an instruction where those exist. On Windows there is no
ss, no ps and no shell script; on macOS there is no ss; and a server set up
with scripts/standalone.py has no conda environment for install.sh to rebuild
into. Each hint here is one piece of such a message, worded for the system and
the kind of installation in use, so that the messages themselves stay in the
modules that raise them and read as before on Linux.

Every function takes the system (and, where it matters, the kind of
environment) as an argument, defaulting to the one it runs on: the texts are
data, and the tests read them for all three systems from any one of them.
"""

import os
import sys
from typing import Optional

LINUX, MACOS, WINDOWS = 'linux', 'macos', 'windows'

# The two ways WebDAQ gets installed (doc/installation.md): install.sh into a
# conda environment, or scripts/standalone.py setup into a virtual environment.
CONDA, STANDALONE = 'conda', 'standalone'


def current_system() -> str:
    """'windows', 'macos' or 'linux' (which also stands for any other Unix)."""
    if os.name == 'nt':
        return WINDOWS
    if sys.platform == 'darwin':
        return MACOS
    return LINUX


def conda_environment_name() -> str:
    """The conda environment install.sh builds into, for messages that name it.

    WEBDAQ_CONDA_ENV is the one variable for it (install.sh and scripts/lunadaq
    read the same); LUNA_CONDA_ENV is its older name.
    """
    prefix = os.path.normpath(sys.prefix)
    running_in = (os.path.basename(prefix)
                  if os.path.basename(os.path.dirname(prefix)) == 'envs' else None)
    return (os.environ.get('WEBDAQ_CONDA_ENV') or os.environ.get('LUNA_CONDA_ENV')
            or os.environ.get('CONDA_DEFAULT_ENV') or running_in or 'webdaq')


def current_environment(system: Optional[str] = None) -> str:
    """Whether this server runs from a conda environment or a standalone one.

    install.sh is a shell script, so on Windows the answer is always the
    standalone set-up, whatever Python it happens to run on.
    """
    if (system or current_system()) == WINDOWS:
        return STANDALONE
    if os.path.isdir(os.path.join(sys.prefix, 'conda-meta')):
        return CONDA
    return STANDALONE


def setup_command(system: Optional[str] = None, environment: Optional[str] = None) -> str:
    """The command that (re)builds what WebDAQ needs into the environment in use."""
    system = system or current_system()
    environment = environment or current_environment(system)
    if system == WINDOWS:
        return 'webdaq setup'
    if environment == CONDA:
        return './install.sh'
    return 'python scripts/standalone.py setup'


def service_install_command(directory: str = '<working directory>', test: bool = False,
                            port: Optional[int] = None, system: Optional[str] = None) -> str:
    """The command that makes the server start with the computer, in this
    experiment (scripts/standalone.py service; doc/installation.md)."""
    system = system or current_system()
    if ' ' in directory and not directory.startswith('<'):      # a real path, not the placeholder
        directory = f'"{directory}"'
    command = 'webdaq service install' if system == WINDOWS else 'python scripts/standalone.py service install'
    command += f' {directory}'
    if test:
        command += ' --test'
    if port and int(port) != 5001:
        command += f' --port {int(port)}'
    return command


SERVICE_ACTIONS = ('status', 'start', 'restart', 'stop', 'logs', 'uninstall')


def service_command(action: str = 'status', system: Optional[str] = None) -> str:
    """The command of one action on the installed service. The same words on
    every system; the pages ship these texts for when the server does not
    answer (frontend/src/lib/service-commands.ts — a test keeps them in step)."""
    if action not in SERVICE_ACTIONS:
        raise ValueError(action)
    system = system or current_system()
    return ('webdaq service ' if system == WINDOWS else 'python scripts/standalone.py service ') + action


def service_shell(system: Optional[str] = None) -> str:
    """Where those commands are typed."""
    system = system or current_system()
    if system == WINDOWS:
        return 'In a Command Prompt opened with "Run as administrator", in the WebDAQ folder'
    return 'In a terminal on the DAQ computer, in the WebDAQ folder'


def reinstall_hint(system: Optional[str] = None, environment: Optional[str] = None) -> str:
    """Short form, for a parenthesis: 'install.sh', 'webdaq setup', …"""
    command = setup_command(system, environment)
    return 'install.sh' if command == './install.sh' else command


def port_holder_command(port: int, system: Optional[str] = None) -> str:
    """The command that shows which process listens on a port."""
    system = system or current_system()
    if system == WINDOWS:
        return f'netstat -ano | findstr :{port}'
    if system == MACOS:
        return f'lsof -nP -iTCP:{port} -sTCP:LISTEN'
    return f'ss -tanlp | grep {port}'


def unidentified_port_hint(port: int, system: Optional[str] = None) -> str:
    """How to find, and clear, whatever holds a port the server could not identify."""
    system = system or current_system()
    if system == WINDOWS:
        return (f"Check it with '{port_holder_command(port, system)}' (the last column is "
                f"the process id; Task Manager → Details shows which program that is), "
                f"and end it there or with 'taskkill /PID <id> /F'.")
    return (f"Check it with '{port_holder_command(port, system)}', or use "
            f"server/scripts/kill-server.sh {port} to clear it by port.")


def process_check_command(pid: int, system: Optional[str] = None) -> str:
    """The command that shows whether a process is still there, and what it is."""
    if (system or current_system()) == WINDOWS:
        return f'tasklist /FI "PID eq {pid}"'
    return f'ps -p {pid}'


def forced_stop_name(system: Optional[str] = None) -> str:
    """What the last resort of stopping a process is called on this system."""
    return 'being ended by force' if (system or current_system()) == WINDOWS else 'SIGKILL'


def stop_server_hint(pid: Optional[int] = None, system: Optional[str] = None) -> str:
    """How to stop a WebDAQ backend that is known to be running."""
    if (system or current_system()) == WINDOWS:
        target = f'/PID {pid}' if pid else '/PID <id>'
        return (f"Ctrl+C in the window it runs in, or 'taskkill {target} /F' "
                f"(Task Manager → Details → End task does the same)")
    return 'server/scripts/kill-server.sh'


def leftover_server_hint(port: int, system: Optional[str] = None) -> str:
    """How to find a leftover server that no pid file names."""
    system = system or current_system()
    if system == WINDOWS:
        return (f"'{port_holder_command(port, system)}' shows its process id in the last "
                f"column; 'taskkill /PID <id> /F' ends it.")
    return f'server/scripts/kill-server.sh {port} will find it by port.'


def rureader_missing_hint(binary: str, system: Optional[str] = None,
                          environment: Optional[str] = None) -> str:
    """What to do when the converter to ROOT files is not installed."""
    system = system or current_system()
    environment = environment or current_environment(system)
    if system != WINDOWS and environment == CONDA:
        return (f"'{binary}' is not installed. Build it with ./install.sh, "
                "or set RUREADER_BIN to its path.")
    # The standalone set-up cannot build it: RUReader needs ROOT, which only
    # the conda installation provides.
    return (f"'{binary}' is not installed. It needs ROOT, which the installation made by "
            f"'{setup_command(system, environment)}' does not include (see doc/installation.md); "
            "where it is installed separately, set RUREADER_BIN to its path.")


def rureader_rebuild_hint(system: Optional[str] = None, environment: Optional[str] = None) -> str:
    """How to get the converter this version of WebDAQ expects."""
    system = system or current_system()
    environment = environment or current_environment(system)
    if system != WINDOWS and environment == CONDA:
        return 'Rebuild it with ./install.sh to get the version pinned by this repository.'
    return ('Rebuild it from the version pinned by this repository (see doc/installation.md) '
            'to get them.')


def native_module_hint(system: Optional[str] = None, environment: Optional[str] = None) -> str:
    """Where an acquisition module (caendaq, sis3316daq) gets built from."""
    system = system or current_system()
    environment = environment or current_environment(system)
    if system != WINDOWS and environment == CONDA:
        return 'see server/native/README.md'
    return f"'{setup_command(system, environment)}' builds it; see server/native/README.md"


def elog_client_hint(system: Optional[str] = None, environment: Optional[str] = None) -> str:
    """How to get py_elog, which is not on PyPI."""
    system = system or current_system()
    environment = environment or current_environment(system)
    if environment == CONDA:
        return ("Install it with 'conda install -c paulscherrerinstitute elog' "
                "and restart the server.")
    return ("It is not on PyPI: install it from its repository with "
            "'pip install git+https://github.com/paulscherrerinstitute/py_elog' into the "
            "environment the server runs in, and restart the server.")


def serial_port_example(system: Optional[str] = None) -> str:
    """What a serial port is called here, for placeholders and messages."""
    system = system or current_system()
    if system == WINDOWS:
        return 'COM3'
    if system == MACOS:
        return '/dev/tty.usbserial-XXXX'
    return '/dev/ttyUSB0'


def serial_permission_hint(system: Optional[str] = None) -> str:
    """What to do when a serial port exists but may not be opened."""
    system = system or current_system()
    if system == WINDOWS:
        return ('another program has the port open (a terminal program, the '
                "instrument's own software): close it, or check the COM number in "
                'Device Manager → Ports.')
    if system == MACOS:
        return ('another program has the port open, or the adapter\'s driver is not '
                'installed: close the other program, and check that the port is listed '
                'by \'ls /dev/tty.*\'.')
    return ("the server's user needs to be in the 'dialout' "
            'group (sudo usermod -aG dialout $USER, then log in again).')
