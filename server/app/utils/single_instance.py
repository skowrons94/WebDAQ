"""
Refuse to start a second backend against the same hardware.

Two WebDAQ servers on one machine is not a case of "the second one loses the
port and gives up". By the time waitress tries to bind, the app has already
been constructed, and constructing it opens the CAEN digitizers over USB and
the picoammeter socket — so the losing instance has already reached into a
running acquisition. It then hits EADDRINUSE, falls into the generic error
path, and calls cleanup_on_shutdown(), which stops acquisition and closes
digitizer handles for the hardware the FIRST server is still using. It also
rewrites the pid file on the way in and deletes it on the way out, leaving the
real server untracked and kill-server.sh pointing at nothing.

So the check has to happen before anything is imported that talks to hardware,
which is why this lives in its own module: main.py calls it at the very top,
above its own application imports.

Two independent signals, because either alone has a blind spot:

  * the pid file, which is definitive when present and verifiable, but is
    deleted on clean shutdown and can be stale after a SIGKILL; and
  * the listening port, which catches a server whose pid file was lost or
    removed by hand.

Finding the obstacle is only half of it. Detecting one and telling the operator
to go and run a script is a dead end for anyone who does not know the codebase,
and the usual obstacle — a backend left behind by a crash or a restart — is one
we can clear up without asking. ensure_sole_instance() therefore stops a
leftover backend itself and carries on. Two cases still refuse, because neither
is ours to decide: a server that is currently taking data, and a port held by a
process that is not a WebDAQ backend at all.
"""

import errno
import logging
import os
import socket
import time
from typing import List, Optional, Tuple

from . import platform_hints, processes

logger = logging.getLogger(__name__)

# Kept in the installation's own directory (utils/instance.py), not the working
# directory: one machine drives one set of digitizers, so "is a backend already
# running here" is a question about the installation, not about which experiment
# directory it was started from. Not next to the code either: a packaged
# installation's code directory belongs to root and cannot be written.
# PID_FILE stands for "the installation's pid file", resolved when used, so
# WEBDAQ_HOME set after this module is imported is still honoured.
PID_FILE = '<installation pid file>'


def default_pid_file() -> str:
    from .instance import instance_dir
    return os.path.join(instance_dir(), 'daq-server.pid')


def _pid_path(pid_file: Optional[str]) -> Optional[str]:
    return default_pid_file() if pid_file == PID_FILE else pid_file

# The options of server/main.py: a "main.py" with one of these is a WebDAQ
# backend even when its path cannot be checked (started as `python main.py`
# from server/, after which it changed into the experiment directory).
_MAIN_OPTIONS = ('--dir', '--open', '--default-dir', '--port', '--test', '--demo', '--pin',
                 '--host', '--log', '--force', '--simulated')

DEFAULT_PORT = 5001

# Read to tell a leftover process apart from a server that is mid-run. Relative,
# like everywhere else in the app: it names the experiment directory the server
# was started from.
SETTINGS_FILE = os.path.join('conf', 'settings.json')

# How long a backend gets to shut down cleanly before it is killed outright.
# Its own shutdown stops acquisition and closes the digitizer handles, which is
# exactly what we want to happen before we open them ourselves.
STOP_TIMEOUT = 15.0


def _looks_like_webdaq(cmdline: str, cwd: Optional[str] = None) -> bool:
    """
    Whether a command line runs WebDAQ's server/main.py.

    Not just "main.py" anywhere in it: another program's `python main.py` is
    not ours to stop. A main.py counts when its path leads to a WebDAQ server
    directory (one with app/__init__.py beside it), or, where the path cannot
    be checked, when it is given one of main.py's own options.
    """
    tokens = cmdline.split()
    mains = [t for t in tokens if os.path.basename(t) == 'main.py']
    if not mains:
        return False
    for token in mains:
        path = token if os.path.isabs(token) else (os.path.join(cwd, token) if cwd else None)
        if path and os.path.isfile(os.path.join(os.path.dirname(path), 'app', '__init__.py')):
            return True
    return any(t.split('=', 1)[0] in _MAIN_OPTIONS for t in tokens)


def _is_webdaq_process(pid: int) -> bool:
    """
    Whether a pid is a WebDAQ backend we may stop.

    PIDs are recycled, and a stale pid file that happens to name some unrelated
    process must not lock the operator out, nor get that process killed. Where
    the command line cannot be read the answer is False here; _identify()
    reports that case as "unknown", which refuses rather than kills.
    """
    cmdline = processes.command_line(pid)
    if not cmdline:
        return False          # unreadable (see _identify) or gone
    return _looks_like_webdaq(cmdline, processes.working_directory(pid))


def _identify(pid: int) -> str:
    """'ours', 'foreign' or 'unknown' (its command line cannot be read)."""
    if processes.command_line(pid) is None:
        return 'unknown'
    return 'ours' if _is_webdaq_process(pid) else 'foreign'


def running_server_pid(pid_file: str = PID_FILE) -> Optional[int]:
    """
    The pid of a live backend recorded in the pid file, or None.

    None covers every "no obstacle" case: no file, unreadable, garbage, our own
    pid, a dead process, or a live process that is something else entirely.
    """
    pid_file = _pid_path(pid_file)
    if not pid_file:
        return None
    try:
        with open(pid_file) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None

    if pid <= 0 or pid == os.getpid():
        return None

    # Never os.kill(pid, 0) here: on Windows that ends the process (utils/processes.py).
    if not processes.process_alive(pid):
        return None                     # stale file, process is gone

    # A process we cannot inspect is reported: refusing is safe, starting a
    # second server on the same digitizers is not. Whoever acts on it must not
    # kill it on this evidence alone (ensure_sole_instance asks _identify).
    return pid if _identify(pid) != 'foreign' else None


def port_in_use(port: int = DEFAULT_PORT) -> bool:
    """
    Whether the backend's port cannot be bound.

    A test bind rather than a connect: a connect would also succeed against
    something that is merely listening on the same port for other reasons, and
    would race with a server that is starting up.

    SO_REUSEADDR is set because waitress sets it too (wasyncore.py). Probing
    without it is STRICTER than the real bind: the connections a just-killed
    server leaves in TIME_WAIT make a plain bind fail while waitress would have
    started fine. That is not hypothetical — it refused a restart, and because
    no LISTEN socket was left to name, the operator was told only that the
    holder "could not be identified".
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == 'nt':
            # On Windows SO_REUSEADDR means something else: it lets a second
            # socket bind a port that is in use, so the probe would always
            # succeed. Ask for the port exclusively instead.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(('0.0.0.0', port))
        return False
    except OSError as e:
        # Windows reports these with its own numbers (10048, 10013).
        return e.errno in (errno.EADDRINUSE, errno.EACCES, 10048, 10013)
    finally:
        probe.close()


def _command_line(pid: int) -> str:
    """A process's command line, for naming it in a message. '' if unreadable."""
    return processes.command_line(pid) or ''


def _describe(pid: int) -> str:
    command = _command_line(pid)
    return f"pid {pid} ({command})" if command else f"pid {pid}"


def _listening_inodes(port: int) -> set:
    """Socket inodes of everything LISTENing on `port`, from /proc/net."""
    inodes = set()
    for path in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            with open(path) as f:
                next(f, None)                       # column headers
                for line in f:
                    fields = line.split()
                    if len(fields) < 10 or fields[3] != '0A':   # 0A = TCP_LISTEN
                        continue
                    try:
                        if int(fields[1].rsplit(':', 1)[1], 16) == port:
                            inodes.add(fields[9])
                    except (IndexError, ValueError):
                        continue
        except OSError:
            continue
    return inodes


def pids_listening_on(port: int = DEFAULT_PORT) -> List[int]:
    """
    The pids holding `port` open.

    Walks /proc rather than shelling out to lsof or ss, neither of which is
    guaranteed to be installed on a control-room machine. Returns [] when
    nothing holds the port or when /proc cannot be read — the caller treats
    "could not identify" and "nothing there" differently, so this never guesses.
    Where there is no /proc (Windows, macOS) psutil is asked instead.
    """
    if not os.path.isdir('/proc/net'):
        return processes.listening_pids(port) or []
    inodes = _listening_inodes(port)
    if not inodes:
        return []

    targets = {f'socket:[{inode}]' for inode in inodes}
    pids: List[int] = []
    try:
        entries = os.listdir('/proc')
    except OSError:
        return []

    for entry in entries:
        if not entry.isdigit():
            continue
        fd_dir = f'/proc/{entry}/fd'
        try:
            descriptors = os.listdir(fd_dir)
        except OSError:
            continue            # gone, or another user's process
        for fd in descriptors:
            try:
                if os.readlink(os.path.join(fd_dir, fd)) in targets:
                    pids.append(int(entry))
                    break
            except OSError:
                continue
    return pids


def acquisition_in_progress(settings_file: str = SETTINGS_FILE) -> bool:
    """
    Whether the experiment directory says a run is being taken.

    The server maintains this flag, so together with a live process it is the
    difference between a leftover worth reaping and a run worth protecting.
    Unreadable or absent means "no claim", so a missing file never blocks a
    start.
    """
    from .conf_files import peek            # read only: that file is another server's
    try:
        return bool(peek(settings_file, {}).get('running'))
    except AttributeError:
        return False


def _taking_data(pids: List[int], settings_file: str = SETTINGS_FILE) -> bool:
    """
    Whether any of these servers is taking a run.

    Asked of the directory *that* server runs in, not of ours: a server started
    in another experiment's directory would otherwise read its own, idle,
    settings and stop one that is in the middle of a run elsewhere. Where a
    server's directory cannot be found out, ours is the best guess left.
    """
    for pid in pids:
        directory = processes.working_directory(pid)
        theirs = os.path.join(directory, settings_file) if directory and not os.path.isabs(settings_file) \
            else settings_file
        if acquisition_in_progress(theirs):
            return True
    return False


def stop_process(pid: int, timeout: float = STOP_TIMEOUT) -> bool:
    """
    Ask a process to stop, then insist. True once it is gone.

    SIGTERM first, because the backend's own handler stops acquisition and
    releases the digitizers; SIGKILL only if it will not go, which leaves the
    USB handles to be cleaned up by the kernel.
    """
    if not processes.process_alive(pid):
        return True
    if not processes.terminate(pid):
        logger.warning(f"Could not signal pid {pid}")
        return False

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.2)
        if not processes.process_alive(pid):
            return True

    logger.warning(f"pid {pid} ignored SIGTERM after {timeout:.0f}s — sending SIGKILL")
    processes.kill(pid)

    for _ in range(10):
        time.sleep(0.2)
        if not processes.process_alive(pid):
            return True
    return False


def _wait_for_free_port(port: int, timeout: float = 5.0) -> bool:
    """Poll until the port can be bound: a closing listener is not instant."""
    deadline = time.monotonic() + timeout
    while True:
        if not port_in_use(port):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def _clear_pid_file(pid_file: Optional[str], pids: List[int]) -> None:
    """Drop a pid file that names a process we have just stopped."""
    pid_file = _pid_path(pid_file)
    if not pid_file:
        return                  # a simulated server keeps none
    try:
        with open(pid_file) as f:
            owner = int(f.read().strip())
    except (OSError, ValueError):
        return
    if owner in pids:
        try:
            os.remove(pid_file)
        except OSError:
            pass


def ensure_sole_instance(port: int = DEFAULT_PORT,
                         pid_file: str = PID_FILE,
                         force: bool = False,
                         settings_file: str = SETTINGS_FILE) -> Optional[str]:
    """
    Clear the way for this server, or explain why it cannot start.

    Refusing and naming a script to run was a dead end for anyone who does not
    know the codebase, and the overwhelmingly common case — a backend left over
    from a crash or a restart — is one we can simply clean up. So a leftover
    WebDAQ backend is stopped automatically, and only two things still refuse:

      * a run in progress, where killing the server would throw away data. Set
        WEBDAQ_FORCE_RESTART=1 (or pass --force) to override deliberately.
      * a port held by something that is not ours, which we will not kill.

    Returns None when it is safe to continue, otherwise a message for the
    operator. Never exits; the decision stays visible at the call site.
    """
    blockers: List[int] = []
    foreign: List[int] = []
    unknown: List[int] = []
    for holder in pids_listening_on(port):
        if holder == os.getpid():
            continue
        {'ours': blockers, 'foreign': foreign, 'unknown': unknown}[_identify(holder)].append(holder)

    # pid_file None: a server with simulated hardware. It shares no digitizer
    # with anyone, so another server elsewhere on this computer is not in its
    # way — only whatever holds its own port is.
    recorded = running_server_pid(pid_file) if pid_file else None
    if recorded is not None and recorded not in blockers + foreign + unknown:
        (unknown if _identify(recorded) == 'unknown' else blockers).append(recorded)

    if unknown:
        # Its command line cannot be read (another user's process, or Windows
        # refusing to say), so it cannot be told apart from some other program:
        # never stopped on a guess.
        return (
            f"{'Port ' + str(port) + ' is held by' if pids_listening_on(port) else 'The pid file names'} "
            f"a process WebDAQ cannot inspect: pid {', '.join(str(p) for p in unknown)}.\n"
            f"It was left alone. If it is an old WebDAQ server, stop it with "
            f"{platform_hints.stop_server_hint(unknown[0])} and start again.")

    if foreign:
        return (
            f"Port {port} is held by another program, not a WebDAQ backend:\n"
            f"  {', '.join(_describe(p) for p in foreign)}\n"
            f"WebDAQ will not kill a process it does not recognise. Stop that "
            f"program and start the server again.")

    if not blockers:
        if not port_in_use(port):
            return None
        # The port will not bind, yet nothing is listening on it. That is a
        # socket on its way out — the previous server has gone and the kernel is
        # still holding its connections. Give it a moment rather than refusing a
        # start that is about to succeed.
        if not pids_listening_on(port) and _wait_for_free_port(port, timeout=10.0):
            logger.info(f"Port {port} was still settling from a previous server; it is free now")
            return None
        # Something holds the port but /proc would not say who — an unprivileged
        # view of another user's process, typically. Killing blind is not an
        # option, so this is one case that still needs a human.
        return (
            f"Port {port} is in use by a process that could not be identified, "
            f"so it was left alone.\n"
            f"{platform_hints.unidentified_port_hint(port)}")

    if _taking_data(blockers, settings_file) and not force:
        return (
            f"A WebDAQ backend is already running ({_describe(blockers[0])}) and "
            f"it is taking data.\n"
            f"Stopping it would abandon the run in progress, so it was left "
            f"alone. Stop the run from the dashboard first, or start with "
            f"WEBDAQ_FORCE_RESTART=1 to override.")

    for pid in blockers:
        logger.warning(f"Stopping leftover WebDAQ backend {_describe(pid)} to free port {port}")
        if not stop_process(pid):
            return (
                f"A WebDAQ backend ({_describe(pid)}) is holding port {port} and "
                f"would not stop, even after {platform_hints.forced_stop_name()}.\n"
                f"It may be stuck in a driver call. Check it with "
                f"'{platform_hints.process_check_command(pid)}' before starting again.")

    _clear_pid_file(pid_file, blockers)

    if not _wait_for_free_port(port):
        return (
            f"The previous backend was stopped, but port {port} is still not "
            f"free.\nWait a moment and start again.")

    logger.warning(f"Reclaimed port {port} from {len(blockers)} leftover backend(s)")
    return None


def refuse_if_already_running(port: int = DEFAULT_PORT,
                              pid_file: str = PID_FILE) -> Optional[str]:
    """
    Report an obstacle without doing anything about it.

    Detection only: ensure_sole_instance() is what the server actually calls,
    and it clears a leftover backend rather than reporting it. This remains for
    callers that want to know the state without changing it.
    """
    pid = running_server_pid(pid_file)
    if pid is not None:
        return (
            f"A WebDAQ backend is already running (pid {pid}).\n"
            f"Starting a second one would open the same digitizers and, when it "
            f"failed to take port {port}, tear down the acquisition the first "
            f"one is running.\n"
            f"Use the running server, or stop it first with "
            f"{platform_hints.stop_server_hint(pid)}")

    if port_in_use(port):
        return (
            f"Port {port} is already in use, so a backend (or something else) "
            f"is already listening.\n"
            f"No pid file names a live server, so this may be a leftover "
            f"process: {platform_hints.leftover_server_hint(port)}")

    return None


def write_pid_file(pid_file: str = PID_FILE) -> None:
    """
    Record our pid so kill-server.sh and the guard above can find us.

    A failure here is not fatal — the port scan finds a running server without
    it — but it is worth saying out loud rather than swallowing: without it a
    second server started on another port would not see this one.
    """
    pid_file = _pid_path(pid_file)
    if not pid_file:
        return
    try:
        os.makedirs(os.path.dirname(pid_file), exist_ok=True)
        with open(pid_file, 'w') as f:
            f.write(str(os.getpid()))
    except OSError as e:
        logger.warning(f"Could not write the pid file {pid_file}: {e}")


def remove_pid_file(pid_file: str = PID_FILE) -> None:
    """
    Remove the pid file, but only if it is still ours.

    A process that did not write the current file must not delete it, or a
    mistaken second launch shutting down would leave the real server with no
    pid file at all.
    """
    pid_file = _pid_path(pid_file)
    if not pid_file:
        return
    try:
        with open(pid_file) as f:
            owner = int(f.read().strip())
    except (OSError, ValueError):
        return

    if owner != os.getpid():
        return

    try:
        os.remove(pid_file)
    except OSError:
        pass
