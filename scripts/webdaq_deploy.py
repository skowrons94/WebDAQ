"""
What `scripts/standalone.py` does for a WebDAQ that runs unattended:

    stop       ask the running server to stop cleanly (close the run, release
               the hardware), from this computer, without a session
    service    start it with the computer: a Task Scheduler task on Windows, a
               systemd unit on Linux
    supervise  what every supported way of starting runs: the server, started
               again when it ends badly or stops answering
    pages      unpack the pages of a release, after checking their checksum

Only the standard library: `stop` must work for whoever administers the
computer, whether or not the server's Python environment is theirs. For the
same reason it does not import the server: the name of the token file is
written here as it is in server/app/utils/control_token.py (a test keeps the
two in step).

Everything that is a command line or a file handed to the system — the
schtasks commands, the task's XML, the systemd unit — is built by a function
that returns it as data, so it is tested on any system; only running it needs
the system it is for.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from xml.sax.saxutils import escape as _xml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO, 'server')
WINDOWS = os.name == 'nt'
DEFAULT_PORT = 5001
CONTROL_HEADER = 'X-WebDAQ-Control'

# What the task and the unit are called. One per computer: a second
# installation on the same computer is given another name with --name.
SERVICE_NAME = 'WebDAQ'


def say(mark: str, text: str) -> None:
    print(f'  {mark} {text}', flush=True)


# ── stop ─────────────────────────────────────────────────────────────────────

def instance_dir() -> str:
    """The installation's own directory, as server/app/utils/instance.py finds it."""
    path = os.environ.get('WEBDAQ_HOME') or os.path.join(SERVER, 'instance')
    return os.path.abspath(os.path.expanduser(path))


def token_path(port: int) -> str:
    return os.path.join(instance_dir(), f'control-{int(port)}.token')


def read_token(port: int):
    """(token or None, why not). The second says what the person can do about it."""
    path = token_path(port)
    try:
        with open(path, 'r', encoding='ascii', errors='replace') as f:
            token = f.read().strip()
    except FileNotFoundError:
        return None, 'missing'
    except PermissionError:
        return None, 'unreadable'
    except OSError:
        return None, 'unreadable'
    if len(token) == 64 and all(c in '0123456789abcdef' for c in token):
        return token, ''
    return None, 'missing'


def address_path(port: int) -> str:
    return os.path.join(instance_dir(), f'control-{int(port)}.address')


def server_host(port: int) -> str:
    """
    Where the server on this port is reached from this computer: 127.0.0.1,
    unless it wrote down that it listens on one address only (--host), which
    is then the only place it answers.
    """
    try:
        with open(address_path(port), 'r', encoding='utf-8', errors='replace') as f:
            host = f.read().strip()
    except OSError:
        return '127.0.0.1'
    # Only what a host can look like: this goes into a URL.
    if not host or len(host) > 255 or not re.fullmatch(r'[A-Za-z0-9.:_\-\[\]]+', host):
        return '127.0.0.1'
    return host


def _url(port: int, path: str) -> str:
    host = server_host(port)
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'           # an IPv6 address
    return f'http://{host}:{int(port)}{path}'


def _open(request, timeout):
    # Never through a proxy: http_proxy in the environment would send a
    # request meant for this computer — and the token — somewhere else.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(request, timeout=timeout)


def port_open(port: int, timeout: float = 1.0) -> bool:
    """Whether anything accepts connections on this computer's port."""
    try:
        with socket.create_connection((server_host(port).strip('[]'), int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def answers(port: int, timeout: float = 3.0) -> bool:
    """Whether a WebDAQ server answers on this port."""
    try:
        with _open(urllib.request.Request(_url(port, '/api/server-control')), timeout) as r:
            body = json.loads(r.read(65536).decode('utf-8', 'replace'))
        return isinstance(body, dict) and body.get('running') is True
    except (OSError, ValueError):
        return False


def wait_until(condition, timeout: float, every: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if condition():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(every)


def clean_stop(port: int, timeout: float = 60.0):
    """
    Ask the server on this port to stop the way Ctrl+C would, and wait for it.

    (outcome, message): 'stopped'; 'not_running'; 'no_token' (a server is
    there, but its token is not ours to read); 'refused' (it did not accept
    the token); 'timeout' (it accepted and is still there).
    """
    token, why = read_token(port)
    if not port_open(port):
        return 'not_running', f'No WebDAQ server is running on port {port}.'
    if token is None:
        if why == 'unreadable':
            return 'no_token', (
                f'A server is running on port {port}, but its control token ({token_path(port)}) '
                f'cannot be read by this account. Run this as the account the server runs as, or '
                f'as an administrator' + (' (an elevated Command Prompt).' if WINDOWS else ' (sudo).'))
        return 'no_token', (
            f'Something is running on port {port}, but there is no control token for it in '
            f'{instance_dir()}. Either it is not a WebDAQ server of this installation (another '
            f'checkout, or another WEBDAQ_HOME), or it was started by a version without this command. '
            f'Stop it with Ctrl+C in its window.')
    request = urllib.request.Request(
        _url(port, '/api/server-control'), method='POST',
        data=json.dumps({'action': 'stop'}).encode(),
        headers={'Content-Type': 'application/json', CONTROL_HEADER: token})
    try:
        with _open(request, 20) as response:
            response.read(65536)
    except urllib.error.HTTPError as e:
        try:
            said = json.loads(e.read(65536).decode('utf-8', 'replace')).get('error') or ''
        except (OSError, ValueError, AttributeError):
            said = ''
        if e.code == 401:
            return 'refused', (
                f'The server on port {port} did not accept the control token of this installation '
                f'({token_path(port)}): it belongs to another installation, or it is behind a proxy '
                f'(WEBDAQ_BEHIND_PROXY).')
        return 'refused', f'The server on port {port} refused to stop (HTTP {e.code}). {said}'.strip()
    except OSError as e:
        if not port_open(port):
            return 'not_running', f'No WebDAQ server is running on port {port}.'
        return 'refused', f'The server on port {port} could not be asked to stop: {e}'
    if wait_until(lambda: not port_open(port), timeout):
        return 'stopped', f'The WebDAQ server on port {port} has stopped (a run in progress was closed).'
    return 'timeout', (f'The server on port {port} accepted the stop but is still there after '
                       f'{int(timeout)} s. Its log (<working directory>/server.log) says what it is doing.')


def stop(port: int = DEFAULT_PORT, timeout: float = 60.0) -> int:
    """`standalone.py stop`: 0 stopped; 1 nothing was running; 2 it could not be
    asked; 3 it did not stop in time."""
    outcome, message = clean_stop(port, timeout)
    say('+' if outcome == 'stopped' else '-' if outcome == 'not_running' else 'x', message)
    return {'stopped': 0, 'not_running': 1, 'timeout': 3}.get(outcome, 2)


# ── What the service runs ────────────────────────────────────────────────────

# What a server that was asked to open another experiment exits with, and the
# variable that tells it something is here to start it again. Written a second
# time in server/experiment_choice.py; a test keeps the two in step.
RESTART_EXIT_CODE = 75
SUPERVISED_ENV = 'WEBDAQ_SUPERVISED'


def server_arguments(directory: str, test: bool = False, port=None, how: str = 'default') -> list:
    """
    The arguments after the interpreter: the server, in UTF-8 mode.

    how 'default'  what a service runs: the experiment last opened from the
                   page, and `directory` where none was (--default-dir)
        'open'     what serve runs first: `directory`, remembered (--open)
        'pin'      `directory` and no other, whatever the page says (--dir)
    """
    option = {'default': '--default-dir', 'open': '--open', 'pin': '--dir'}[how]
    arguments = ['-X', 'utf8', os.path.join(SERVER, 'main.py'), option, directory]
    if test:
        arguments.append('--test')
    if port:
        arguments += ['--port', str(int(port))]
    return arguments


def installed_port(definition: str) -> int:
    """The port in an installed task or unit (its text), 5001 when it names none."""
    found = re.search(r'--port[ =]+"?(\d{1,5})\b', definition or '')
    return int(found.group(1)) if found else DEFAULT_PORT


# ── Windows: a Task Scheduler task ───────────────────────────────────────────
#
# The Task Scheduler is part of every Windows; a real Windows service needs a
# wrapper program to be installed first. The choices, and why:
#
# Account. SYSTEM (S-1-5-18) unless --user names another. It starts at boot
#   with nobody logged in and has no password to store, to expire, or to be
#   changed under the task (an account's task stops starting, silently, the day
#   its password changes). What follows from it: the files the server writes —
#   the runs in the working directory, the accounts and the session key in
#   server\instance — are created by SYSTEM and take the permissions of the
#   folder they are in; administrators can always read them, other accounts
#   only where the folder lets its users. SYSTEM reaches the network as the
#   computer, not as a person: a working directory on a network share needs
#   --user. And git refuses a checkout owned by someone else, so the server
#   records its version as "unknown" unless the checkout is declared safe
#   (git config --system --add safe.directory <checkout>).
#
# The control token is in the installation directory (server\instance), not in
#   a per-user place, exactly so that the administrator who runs `service
#   stop` finds the token the SYSTEM-run server wrote.
#
# Restart. The task runs the supervisor (see supervise), which starts the
#   server again when it ends with an error or stops answering; should the
#   supervisor itself fail, the task starts it again after a minute. A clean
#   stop exits with 0 and is left stopped. The start-up of a server after a
#   crash closes the run that was open.
#
# No time limit (the default ends a task after 72 hours), normal priority (the
#   default for tasks is below normal, with low disk priority), not stopped on
#   battery power, one instance at a time.
#
# The log is the server's own: <working directory>\server.log. The task has no
# console, so there is nothing else to capture.

SYSTEM_SID = 'S-1-5-18'


def task_xml(python: str, arguments: list, user=None) -> str:
    """The task's definition, as `schtasks /Create /XML` reads it."""
    if user:
        principal = (f'      <UserId>{_xml(user)}</UserId>\n'
                     f'      <LogonType>Password</LogonType>\n'
                     f'      <RunLevel>LeastPrivilege</RunLevel>\n')
    else:
        principal = (f'      <UserId>{SYSTEM_SID}</UserId>\n'
                     f'      <RunLevel>HighestAvailable</RunLevel>\n')
    return f'''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>WebDAQ data acquisition server. Installed by scripts\\standalone.py service install; stop it with "webdaq service stop", which closes a run in progress.</Description>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
      <Delay>PT30S</Delay>
    </BootTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
{principal}    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>4</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml(python)}</Command>
      <Arguments>{_xml(subprocess.list2cmdline(arguments))}</Arguments>
      <WorkingDirectory>{_xml(REPO)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
'''


def schtasks(action: str, name: str = SERVICE_NAME, xml_file=None, user=None) -> list:
    """One schtasks command line, as a list of arguments."""
    if action == 'create':
        command = ['schtasks', '/Create', '/TN', name, '/XML', xml_file, '/F']
        if user:
            # No /RP: schtasks then asks for the password itself, without
            # showing it — it is never on a command line or in a file of ours.
            command += ['/RU', user]
        return command
    if action == 'run':
        return ['schtasks', '/Run', '/TN', name]
    if action == 'end':
        return ['schtasks', '/End', '/TN', name]
    if action == 'delete':
        return ['schtasks', '/Delete', '/TN', name, '/F']
    if action == 'query':
        return ['schtasks', '/Query', '/TN', name, '/XML']
    raise ValueError(action)


def _is_administrator() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run(command, show=True, **kwargs):
    """(succeeded, output). The output is shown when the command failed."""
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=kwargs.pop('stdin', subprocess.DEVNULL), **kwargs)
    except OSError as e:
        if show:
            say('x', f'{command[0]}: {e}')
        return False, str(e)
    output = done.stdout.decode('utf-8', 'replace') if isinstance(done.stdout, bytes) else (done.stdout or '')
    if done.returncode != 0 and show:
        say('x', f"{' '.join(command)}\n      " + output.strip().replace('\n', '\n      '))
    return done.returncode == 0, output


def _task_definition(name: str) -> str:
    """The installed task's XML, '' when there is none."""
    if not WINDOWS:
        return ''
    try:
        done = subprocess.run(schtasks('query', name), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL)
    except OSError:
        return ''
    if done.returncode != 0:
        return ''
    raw = done.stdout
    # UTF-16 when redirected on some versions, the console's code page on others.
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff') or b'\x00' in raw[:64]:
        return raw.decode('utf-16', 'replace')
    return raw.decode('utf-8', 'replace')


def _need_administrator() -> bool:
    if _is_administrator():
        return True
    say('x', 'This needs an administrator: open the Command Prompt with "Run as administrator" '
             'and run it again there.')
    return False


def remember_experiment(directory: str) -> bool:
    """Make `directory` the experiment the server opens next (the person
    installing a service or starting the server named it). False when the
    installation directory could not be written."""
    try:
        if SERVER not in sys.path:
            sys.path.insert(0, SERVER)
        import experiment_choice          # standard library only, like this file
        experiment_choice.choose(directory)
        return True
    except Exception as e:
        say('!', f'The choice of experiment could not be written down ({e}): the server starts in '
                 f'the experiment that was open last, if there was one.')
        return False


# ── The supervisor: what keeps the server running ────────────────────────────
#
# Every supported way of starting the server runs it under this: the systemd
# unit, the Windows task, the container, `standalone.py serve` and `lunadaq`.
# One mechanism on every system, for three things no service manager does the
# same way everywhere:
#
# * a server that ends badly (a crash, a kill) is started again;
# * a server that exits with RESTART_EXIT_CODE asked for it (another
#   experiment, "Restart server" on the System page) and is started at once;
# * a server that is still there but no longer answers is ended and started
#   again (the watchdog below). systemd's own WatchdogSec was the alternative:
#   it needs the server to send sd_notify from a thread, which keeps beating
#   while the web server is the part that hangs, and it exists on Linux only.
#   Asking the server over HTTP, as a browser would, tests what matters and
#   is the same on Windows, in a container and in a terminal.
#
# The supervisor says how it was started in WEBDAQ_SUPERVISED, so the System
# page can tell a service from a server in a terminal window.

# 'service': the systemd unit or the Windows task (starts with the computer).
# 'container': the image's entry point. 'terminal': standalone.py serve, in a
# window that ends it when closed. 'background': lunadaq, detached from the
# terminal but not started with the computer. '1': an earlier version's.
MARKERS = ('service', 'container', 'terminal', 'background', '1')
HEALTH_PATH = '/healthz'


class Watchdog:
    """
    Decides when a server that does not answer is to be ended.

    Conservative on purpose: ending a server ends its run. Nothing counts
    during the first `grace` seconds after a start (the database upgrade, the
    boards being opened); after that it takes `failures` checks in a row
    without an answer, the first of them at least `window` seconds ago.
    """

    def __init__(self, grace: float = 300.0, window: float = 120.0, failures: int = 6,
                 every: float = 15.0, clock=time.monotonic):
        self.grace, self.window, self.failures, self.every = grace, window, max(1, int(failures)), every
        self.clock = clock
        self.started()

    def started(self) -> None:
        """A server was just started: begin again."""
        self.since = self.clock()
        self.next_check = self.since + self.every
        self.missed = 0
        self.first_miss = None

    def due(self) -> bool:
        return self.clock() >= self.next_check

    def note(self, answered: bool) -> bool:
        """The result of one check. True: end the server and start it again."""
        now = self.clock()
        self.next_check = now + self.every
        if answered or now - self.since < self.grace:
            self.missed, self.first_miss = 0, None
            return False
        if self.first_miss is None:
            self.first_miss = now
        self.missed += 1
        return self.missed >= self.failures and now - self.first_miss >= self.window


def watchdog_from(environment=None, clock=time.monotonic):
    """The watchdog as the environment sets it, None when switched off.

    WEBDAQ_WATCHDOG=off              no watchdog
    WEBDAQ_WATCHDOG_MINUTES=2        how long without an answer (at least half a minute)
    WEBDAQ_WATCHDOG_GRACE_MINUTES=5  how long after a start nothing counts
    """
    environment = os.environ if environment is None else environment
    if str(environment.get('WEBDAQ_WATCHDOG', '')).strip().lower() in ('off', '0', 'no', 'false'):
        return None

    def minutes(name, default, least):
        try:
            return max(least, float(environment.get(name) or default))
        except ValueError:
            return default
    window = minutes('WEBDAQ_WATCHDOG_MINUTES', 2.0, 0.5) * 60
    every = 15.0
    return Watchdog(grace=minutes('WEBDAQ_WATCHDOG_GRACE_MINUTES', 5.0, 0.0) * 60, window=window,
                    failures=max(2, int(window // every) - 2), every=every, clock=clock)


def healthy(port: int, timeout: float = 5.0) -> bool:
    """Whether the server answers at all. Any answer counts, also an error:
    what is looked for is a server that has stopped answering."""
    try:
        with _open(urllib.request.Request(_url(port, HEALTH_PATH)), timeout) as response:
            response.read(1024)
        return True
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False


def state_path(port: int) -> str:
    """Where the supervisor of the server on this port writes what it did, for
    `service status`. Nothing secret: start times and exit codes."""
    return os.path.join(instance_dir(), f'supervisor-{int(port)}.json')


def read_state(port: int) -> dict:
    try:
        with open(state_path(port), 'r', encoding='utf-8') as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(port: int, state: dict) -> None:
    """Never a reason to stop supervising: a directory that cannot be written
    only leaves `service status` with less to say."""
    path = state_path(port)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(state, f, indent=2)
        os.replace(path + '.tmp', path)
    except OSError:
        pass


def _stamp() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def supervised_port(arguments, environment=None) -> int:
    """The port of the server these arguments start."""
    environment = os.environ if environment is None else environment
    found = re.search(r'--port[ =]+"?(\d{1,5})\b', ' '.join(str(a) for a in arguments))
    if found:
        return int(found.group(1))
    try:
        return int(environment.get('WEBDAQ_PORT') or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


def supervise(python: str, arguments: list, first_wait: float = 5.0, longest_wait: float = 60.0,
              sleep=time.sleep, after_restart=None, marker: str = '1', watchdog=None, probe=None,
              popen=subprocess.Popen, clock=time.monotonic, handle_signals: bool = False,
              record: bool = False, say_line=None) -> int:
    """
    Keep the server running: start it, and start it again when it ends badly
    or stops answering.

    A server that exits with 0 was stopped on purpose — the stop command,
    Ctrl+C, the service being stopped — and stays stopped. Anything else is a
    crash or a kill: it is started again after a pause that grows while it
    keeps failing straight away, so a server that cannot start does not spin.

    A server that exits with RESTART_EXIT_CODE asked to be started again
    (another experiment was opened from the page, or an administrator pressed
    "Restart server"): at once. `after_restart`, where given, are the
    arguments for every start after the first.

    `watchdog` (a Watchdog) and `probe` (a function answering whether the
    server answers) end a server that hangs; the run it had open is closed by
    the next one at its start. `record` writes what happened where
    `service status` reads it. `python` None: `arguments` and `after_restart`
    are whole command lines. `handle_signals`: pass a SIGTERM on to the
    server, which stops cleanly, and end with it (a service being stopped).
    Returns the exit code of the last server, 0 for a stop that was asked for.
    """
    if say_line is None:
        def say_line(text):
            print(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {text}', flush=True)
    wait = first_wait
    environment = dict(os.environ, **{SUPERVISED_ENV: marker})
    # The server's own environment's programs first, as if it were activated:
    # a service started at boot has no login that activated it, and ROOT's
    # interpreter, finding no compiler on PATH, crashes the server.
    if python:
        bin_dir = os.path.dirname(os.path.abspath(python))
        rest = [p for p in environment.get('PATH', '').split(os.pathsep) if p and p != bin_dir]
        environment['PATH'] = os.pathsep.join([bin_dir] + rest)
    port = supervised_port(arguments)
    if probe is None:
        def probe():
            return healthy(port)
    state = {'supervisor_pid': os.getpid(), 'marker': marker, 'port': port,
             'supervisor_since': _stamp(), 'restarts': 0, 'last_exit': None,
             'watchdog': watchdog is not None, 'running': False}
    current = {'server': None, 'stopping': False}

    def stop_asked(signum=None, frame=None):
        # A service manager stopping the service: the server closes its run
        # and releases the hardware, then this ends with it.
        current['stopping'] = True
        server = current['server']
        if server is None or server.poll() is not None:
            return
        if WINDOWS:
            # Ending the process here would leave the run open.
            import threading
            threading.Thread(target=clean_stop, args=(port, 30.0), daemon=True).start()
        else:
            server.terminate()

    if handle_signals:
        import signal
        signal.signal(signal.SIGTERM, stop_asked)
        if hasattr(signal, 'SIGHUP'):
            signal.signal(signal.SIGHUP, stop_asked)

    # Updates and going back, in an installation made by an installer (see
    # "Versions" below); None everywhere else, and nothing changes.
    versions = versions_step(arguments)

    while True:
        started = clock()
        command = ([python] if python else []) + list(arguments)
        server = (_Versioned(versions, command, environment, popen) if versions is not None
                  else popen(command, env=environment))
        current['server'] = server
        if watchdog is not None:
            watchdog.started()
        state.update(running=True, since=_stamp(), server_pid=getattr(server, 'pid', None))
        if record:
            _write_state(port, state)
        code, interrupted, hung = _watch(server, watchdog, probe, say_line)
        current['server'] = None
        reason = ('stopped' if code == 0 or interrupted or current['stopping'] else
                  'asked to restart' if code == RESTART_EXIT_CODE else
                  'did not answer' if hung else 'ended unexpectedly')
        state.update(running=False, last_exit={'code': code, 'at': _stamp(), 'why': reason})
        if code == 0 or interrupted or current['stopping']:
            if record:
                _write_state(port, state)
            return 0 if current['stopping'] else code
        state['restarts'] += 1
        if record:
            _write_state(port, state)
        if after_restart is not None:
            arguments = after_restart
        if code == RESTART_EXIT_CODE and not hung:
            say_line('the DAQ server asked to be started again')
            wait = first_wait
            continue
        if hung or clock() - started > 120:
            wait = first_wait                # it ran for a while: not a start that keeps failing
        say_line(f'the DAQ server {"did not answer and was ended" if hung else f"ended with code {code}"}; '
                 f'starting it again in {wait:.0f} s')
        try:
            sleep(wait)
        except KeyboardInterrupt:
            return code
        if current['stopping']:
            return 0
        wait = min(wait * 2, longest_wait)


class _Versioned:
    """
    The server as the version step runs it (it switches to a version that was
    asked for, watches its first minutes and goes back when it does not come
    up: server/update_engine.py), with the face of a process, so that the
    supervisor watches, ends and waits for it like any other.
    """

    def __init__(self, versions, command, environment, popen):
        import threading
        self._server = None
        self._code = None
        self._done = threading.Event()
        self._started = threading.Event()

        def start(arguments, **options):
            self._server = popen(arguments, **options)
            self._started.set()
            return self._server

        versions.popen = start
        versions.call = lambda arguments, **options: start(arguments, **options).wait()

        def run():
            try:
                self._code = versions.run(command, environment)
            except BaseException as e:               # never leave the supervisor waiting
                print(f'versions: {type(e).__name__}: {e}', flush=True)
                self._code = 1
            finally:
                self._started.set()
                self._done.set()

        threading.Thread(target=run, name='versions', daemon=True).start()
        self._started.wait(10)

    @property
    def pid(self):
        return getattr(self._server, 'pid', None)

    def poll(self):
        return self._code if self._done.is_set() else None

    def wait(self, timeout=None):
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired('the DAQ server', timeout)
        return self._code

    def _each(self, how):
        server = self._server
        if server is not None and server.poll() is None:
            getattr(server, how)()

    def terminate(self):
        self._each('terminate')

    def kill(self):
        self._each('kill')


def _watch(server, watchdog, probe, say_line):
    """Wait for the server to end. (exit code, whether Ctrl+C was pressed here,
    whether it was ended because it did not answer)."""
    interrupted = False
    while True:
        try:
            if watchdog is None:
                return server.wait(), interrupted, False
            try:
                return server.wait(timeout=1.0), interrupted, False
            except subprocess.TimeoutExpired:
                pass
            if watchdog.due() and watchdog.note(probe()):
                say_line(f'the DAQ server has not answered for {watchdog.window / 60:.0f} minutes: ending it')
                return _end(server), interrupted, True
        except KeyboardInterrupt:
            interrupted = True
            # Ctrl+C reached the server as well: it is stopping the run and
            # releasing the hardware. Wait for it rather than cut it short.
            print('\nStopping (closing the run, releasing the hardware)…', flush=True)
            try:
                return server.wait(timeout=60), True, False
            except subprocess.TimeoutExpired:
                print('The server did not stop within a minute: ending it.', flush=True)
                server.kill()
                return 1, True, False
            except KeyboardInterrupt:
                continue                 # a second Ctrl+C: keep waiting


def _end(server, patience: float = 20.0) -> int:
    """End a server that hangs: asked first (it may still be able to close
    its run), then by force. Never 0: this was not a stop someone asked for."""
    try:
        server.terminate()
        try:
            code = server.wait(timeout=patience)
        except subprocess.TimeoutExpired:
            server.kill()
            code = server.wait()
    except OSError:
        code = server.poll()
    return code if code else 1


def supervise_command(argv) -> int:
    """`python webdaq_deploy.py supervise [--as KIND] [--no-watchdog] <the server's arguments>`"""
    argv = list(argv)
    marker, watch = '1', True
    while argv and argv[0] in ('--as', '--no-watchdog'):
        if argv.pop(0) == '--as':
            marker = argv.pop(0) if argv else '1'
            if marker not in MARKERS:
                marker = '1'
        else:
            watch = False
    # Started with --open (this directory, and remember it): every later start
    # is in the experiment that is open then, which the page may have changed.
    again = ['--default-dir' if a == '--open' else a for a in argv] if '--open' in argv else None
    # --demo is for the first start only: a restart into whatever experiment
    # is open then must not switch demo mode on there.
    if '--demo' in argv:
        again = [a for a in (again if again is not None else argv) if a != '--demo']
    return supervise(sys.executable, argv, marker=marker, watchdog=watchdog_from() if watch else None,
                     handle_signals=True, record=True, after_restart=again)


def supervisor_arguments(server_args: list, marker: str, watchdog: bool = True) -> list:
    """What follows the interpreter to run a server under the supervisor."""
    return ([os.path.abspath(__file__), 'supervise', '--as', marker]
            + ([] if watchdog else ['--no-watchdog']) + list(server_args))


def _windows_install(python, directory, test, port, user, name, pin=False, watchdog=True) -> int:
    if not _need_administrator():
        return 1
    # Not the server itself but its supervisor (see supervise), which restarts
    # it after a crash. The server's own arguments follow, so the port can
    # still be read back from the task's definition.
    arguments = supervisor_arguments(server_arguments(directory, test, port, 'pin' if pin else 'default'),
                                     'service', watchdog)
    if not pin:
        remember_experiment(directory)
    fd, xml_file = tempfile.mkstemp(prefix='webdaq-task.', suffix='.xml')
    try:
        # UTF-16 with its byte-order mark: what the declaration says and what
        # the Task Scheduler writes itself.
        with os.fdopen(fd, 'w', encoding='utf-16', newline='\r\n') as f:
            f.write(task_xml(python, arguments, user))
        # With --user, schtasks asks for that account's password here.
        ok, _ = _run(schtasks('create', name, xml_file, user), stdin=None if user else subprocess.DEVNULL)
    finally:
        try:
            os.unlink(xml_file)
        except OSError:
            pass
    if not ok:
        return 1
    say('+', f'Task "{name}" installed: the server starts with Windows, as '
             f'{user or "the SYSTEM account"}, in {directory}')
    say('·', f'It runs  {python} {subprocess.list2cmdline(arguments)}')
    say('·', f'Its log is {os.path.join(directory, "server.log")}')
    if not user:
        say('·', 'As SYSTEM the server cannot ask git for its version (the checkout is another '
                 'account\'s). To have it recorded with the runs:\n'
                 f'      git config --system --add safe.directory "{REPO.replace(os.sep, "/")}"')
    say('·', 'Start it now with:  webdaq service start')
    say('·', 'Then: webdaq service status, logs, restart, stop, uninstall.')
    return 0


def _windows_start(name) -> int:
    definition = _task_definition(name)
    if not definition:
        say('x', f'There is no task "{name}": install it with  webdaq service install <working directory>')
        return 1
    port = installed_port(definition)
    if answers(port):
        say('+', f'The server is already running: http://localhost:{port}')
        return 0
    if not _need_administrator():
        return 1
    ok, _ = _run(schtasks('run', name))
    if not ok:
        return 1
    return _report_started(port)


def _windows_stop(name, timeout) -> int:
    definition = _task_definition(name)
    port = installed_port(definition)
    outcome, message = clean_stop(port, timeout)
    say('+' if outcome == 'stopped' else '-' if outcome == 'not_running' else 'x', message)
    if not definition:
        return 0 if outcome in ('stopped', 'not_running') else 1
    # Only now the task itself: ending it first would end the server without
    # closing the run. After a clean stop there is nothing left to end, and
    # schtasks says so; after a failed one this is what is left to do.
    _run(schtasks('end', name), show=False)
    if outcome in ('stopped', 'not_running'):
        return 0
    if wait_until(lambda: not port_open(port), 15):
        say('!', 'The task was ended without a clean stop: a run that was going is closed at the '
                 'next start, with the time of its last data.')
    else:
        say('x', f'Something still holds port {port}.')
    return 1


def _windows_status(name) -> int:
    definition = _task_definition(name)
    lines, running = status_report(installed_port(definition), definition,
                                   f'installed (the Task Scheduler task "{name}": it starts with Windows)'
                                   if definition else 'not installed')
    for mark, text in lines:
        say(mark, text)
    return 0 if running else 3


def _windows_remove(name, timeout) -> int:
    if not _task_definition(name):
        say('-', f'There is no task "{name}".')
        return 0
    if not _need_administrator():
        return 1
    stopped = _windows_stop(name, timeout)
    ok, _ = _run(schtasks('delete', name))
    if ok:
        say('+', f'Task "{name}" removed. The working directory and the accounts are untouched.')
    return 0 if ok and stopped == 0 else 1


# ── Linux: a systemd unit ────────────────────────────────────────────────────

def _systemd_quote(argument: str) -> str:
    """One word of an ExecStart line: systemd splits on spaces, reads % and $
    as its own, and understands double quotes with backslash escapes."""
    text = argument.replace('%', '%%').replace('$', '$$')
    if text and re.fullmatch(r'[A-Za-z0-9_@%+=:,./-]+', text):
        return text
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def unit_text(template: str, python: str, arguments: list, user=None, environment=None) -> str:
    """
    The unit to install, from scripts/webdaq.service: its settings (the clean
    stop, the restart) with this installation's paths. `user` is the account a
    system unit runs the server as; None makes a unit of the user's own
    systemd, which needs no account named and starts with default.target.
    """
    lines = ['# WebDAQ as a systemd service. Written by scripts/standalone.py service install',
             '# from scripts/webdaq.service: change it by installing again.']
    body = template.splitlines()
    while body and (body[0].startswith('#') or not body[0].strip()):
        body.pop(0)                      # the template's instructions for adapting it by hand
    for line in body:
        if line.startswith('ExecStart='):
            line = 'ExecStart=' + ' '.join(_systemd_quote(a) for a in [python] + list(arguments))
        elif line.startswith('User='):
            if not user:
                continue
            line = f'User={user}'
        elif line.startswith('WantedBy=') and not user:
            line = 'WantedBy=default.target'
        elif line.startswith('[Install]'):
            # Before the section ends: what the installing shell had set and
            # the server must find again (a service starts with a bare environment).
            while lines and not lines[-1].strip():
                lines.pop()
            for key, value in sorted((environment or {}).items()):
                lines.append('Environment=' + _systemd_quote(f'{key}={value}'))
            lines.append('')
        lines.append(line)
    return '\n'.join(lines) + '\n'


def unit_name(name: str = SERVICE_NAME) -> str:
    return f'{name.lower()}.service'


def unit_path(system: bool, name: str = SERVICE_NAME) -> str:
    if system:
        return '/etc/systemd/system/' + unit_name(name)
    config = os.environ.get('XDG_CONFIG_HOME') or os.path.join(os.path.expanduser('~'), '.config')
    return os.path.join(config, 'systemd', 'user', unit_name(name))


def systemctl(action: str, system: bool, name: str = SERVICE_NAME) -> list:
    """The systemctl command lines of one action, in order."""
    base = ['systemctl'] + ([] if system else ['--user'])
    unit = unit_name(name)
    if action == 'install':
        return [base + ['daemon-reload'], base + ['enable', unit]]
    if action == 'start':
        return [base + ['start', unit]]
    if action == 'stop':
        return [base + ['stop', unit]]
    if action == 'restart':
        return [base + ['restart', unit]]
    if action == 'status':
        return [base + ['status', '--no-pager', unit]]
    if action == 'enabled':
        return [base + ['is-enabled', unit]]
    if action == 'remove':
        return [base + ['disable', '--now', unit]]
    if action == 'reload':
        return [base + ['daemon-reload']]
    raise ValueError(action)


def give_instance_to(user: str) -> None:
    """The installation directory and what is in it, owned by `user`:
    a command run with sudo creates them as root."""
    try:
        import pwd
        account = pwd.getpwnam(user)
    except (ImportError, KeyError):
        return
    top = instance_dir()
    for folder, _dirs, files in os.walk(top):
        for path in [folder] + [os.path.join(folder, f) for f in files]:
            try:
                if os.lstat(path).st_uid == 0:
                    os.chown(path, account.pw_uid, account.pw_gid, follow_symlinks=False)
            except OSError as e:
                say('!', f'{path} could not be given to {user}: {e}')


def _is_root() -> bool:
    return hasattr(os, 'geteuid') and os.geteuid() == 0


def _kept_environment() -> dict:
    return {key: os.environ[key] for key in ('WEBDAQ_HOME', 'WEBDAQ_UI_DIR', 'WEBDAQ_HOST', 'WEBDAQ_BEHIND_PROXY',
                                             'WEBDAQ_WATCHDOG', 'WEBDAQ_WATCHDOG_MINUTES',
                                             'WEBDAQ_WATCHDOG_GRACE_MINUTES')
            if os.environ.get(key)}


def _by_hand(text: str, path: str, commands: list, why: str) -> int:
    """It could not be installed from here: say exactly what to do instead."""
    say('x', why)
    print('\nTo install it by hand, write this to ' + path + ':\n')
    print(text)
    print('then run:\n')
    for command in commands:
        print('   ' + ' '.join(command))
    return 1


def _linux_install(python, directory, test, port, user, name, print_only=False, pin=False,
                   watchdog=True) -> int:
    system = _is_root()
    me = os.environ.get('USER') or ''
    if not system and user and user != me:
        say('x', f'Only root can install a service that runs as {user}: run this with sudo. '
                 f'Without --user it is installed for this account ({me or "yours"}).')
        return 1
    if system:
        # sudo keeps the name of who called it: that account, not root, owns
        # the checkout and should own the data.
        user = user or os.environ.get('SUDO_USER') or 'root'
        if user == 'root':
            say('!', 'The server will run as root. Name the account that owns the data with --user NAME.')
    try:
        with open(os.path.join(REPO, 'scripts', 'webdaq.service'), encoding='utf-8') as f:
            template = f.read()
    except OSError as e:
        say('x', f'scripts/webdaq.service could not be read: {e}')
        return 1
    # The supervisor, which runs the server (see supervise): what restarts it
    # is then the same on every system.
    arguments = supervisor_arguments(server_arguments(directory, test, port, 'pin' if pin else 'default'),
                                     'service', watchdog)
    text = unit_text(template, python, arguments, user if system else None, _kept_environment())
    path = unit_path(system, name)
    commands = systemctl('install', system, name)
    if print_only:
        print(f'# {path}\n{text}\n# then:')
        for command in commands:
            print('#   ' + ' '.join(command))
        return 0
    if not shutil.which('systemctl'):
        return _by_hand(text, path, commands, 'systemctl is not here: this system does not use systemd, '
                                              'or this is a container without it.')
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
    except OSError as e:
        return _by_hand(text, path, commands, f'{path} could not be written: {e}')
    if not pin:
        # The directory named here is where it starts, until another
        # experiment is opened from the page.
        remember_experiment(directory)
    if system and user != 'root':
        # Run with sudo, this command made the installation directory (and its
        # experiment list) as root: the service account must own it, or it
        # cannot write its session key and the server fails at every start.
        give_instance_to(user)
    if system and os.environ.get('SUDO_USER'):
        missing = [key for key in ('WEBDAQ_HOME', 'WEBDAQ_HOST', 'WEBDAQ_BEHIND_PROXY') if not os.environ.get(key)]
        if missing:
            say('!', 'sudo does not pass on WEBDAQ_* settings. If you set ' + ', '.join(missing)
                     + ' in your shell, they are NOT in this service: run it again as  sudo --preserve-env='
                     + ','.join(missing) + ' …  (or put them in the unit).')
    for command in commands:
        ok, output = _run(command, show=False)
        if not ok:
            say('x', f"{' '.join(command)}\n      " + output.strip().replace('\n', '\n      '))
            say('·', f'The unit is written ({path}). What is left to run, once the cause is dealt with'
                     + ('' if system else ' (a user\'s systemd needs a login session of that user)') + ':')
            for left in commands[commands.index(command):]:
                print('      ' + ' '.join(left))
            return 1
    say('+', f'{path} installed and enabled: the server starts with '
             + ('the computer' if system else 'your session') + f', in {directory}')
    say('·', f'Its log is {os.path.join(directory, "server.log")}  (and: journalctl '
             + ('' if system else '--user ') + f'-u {unit_name(name)})')
    if not system:
        say('!', 'A user\'s service starts when that user logs in AND STOPS WHEN THEY LOG OUT: closing '
                 'the SSH session that installed it would end a run. To keep it running, and to start '
                 'it with the computer with nobody logged in, an administrator runs once:\n'
                 f'      sudo loginctl enable-linger {me or "<account>"}\n'
                 '      (or install it as a system service: run this command with sudo)')
    say('·', 'Start it now with:  python scripts/standalone.py service start')
    say('·', 'Then: service status, service logs, service restart, service stop, service uninstall.')
    return 0


def _linux_scope(name):
    """(system, the unit's text) of the installed unit: the user's own if there
    is one, the system's otherwise; (None, '') when neither is there."""
    order = (True, False) if _is_root() else (False, True)
    for system in order:
        try:
            with open(unit_path(system, name), encoding='utf-8') as f:
                return system, f.read()
        except OSError:
            continue
    return None, ''


def _linux_do(action, name, timeout) -> int:
    system, text = _linux_scope(name)
    if system is None and action == 'status':
        lines, running = status_report(DEFAULT_PORT, '', 'not installed (install it with  python '
                                       'scripts/standalone.py service install <working directory>)')
        for mark, line in lines:
            say(mark, line)
        return 0 if running else 3
    if system is None:
        say('-' if action == 'remove' else 'x',
            f'There is no {unit_name(name)}' + ('.' if action == 'remove' else
                                                 ': install it with  python scripts/standalone.py service install <working directory>'))
        return 0 if action == 'remove' else 1
    port = installed_port(text)
    if action == 'status':
        enabled, _ = _run(systemctl('enabled', system, name)[0], show=False)
        what = (f'installed ({unit_path(system, name)}; ' +
                ('it starts with the computer' if system else _user_unit_starts()) +
                ('' if enabled else '; NOT enabled: it does not start by itself') + ')')
        lines, running = status_report(port, text, what)
        for mark, line in lines:
            say(mark, line)
        say('·', 'More from systemd:  ' + ' '.join(systemctl('status', system, name)[0]))
        return 0 if running else 3
    if system and not _is_root():
        say('x', f'{unit_name(name)} is a system service: run this with sudo.')
        return 1
    for command in systemctl(action, system, name):
        ok, _ = _run(command)
        if not ok:
            return 1
    if action in ('start', 'restart'):
        return _report_started(port)
    if action == 'stop':
        # systemd sends SIGTERM, which the server takes as Ctrl+C: it closes
        # the run and releases the hardware before it exits.
        if wait_until(lambda: not port_open(port), timeout):
            say('+', f'The WebDAQ server on port {port} has stopped (a run in progress was closed).')
            return 0
        say('x', f'Something still holds port {port}.')
        return 1
    # remove
    try:
        os.unlink(unit_path(system, name))
    except OSError as e:
        say('x', f'{unit_path(system, name)} could not be removed: {e}')
        return 1
    _run(systemctl('reload', system, name)[0], show=False)
    say('+', f'{unit_name(name)} removed. The working directory and the accounts are untouched.')
    return 0


def _user_unit_starts() -> str:
    """When a user's own unit starts: with the computer only where the account
    lingers (loginctl enable-linger), otherwise with its first login."""
    me = os.environ.get('USER') or ''
    ok, output = _run(['loginctl', 'show-user', me, '--property=Linger'], show=False) if me else (False, '')
    if ok and 'Linger=yes' in output:
        return 'it starts with the computer and keeps running when you log out'
    return (f'it starts when {me or "this account"} logs in and STOPS at log out; to keep it running: '
            f'sudo loginctl enable-linger {me or "<account>"}')


def _age(stamp, now=None) -> str:
    """'3 h' for a time written by _stamp(), '' when it is not one."""
    try:
        seconds = (now or time.time()) - time.mktime(time.strptime(stamp, '%Y-%m-%dT%H:%M:%S'))
    except (TypeError, ValueError, OverflowError):
        return ''
    if seconds < 0:
        return ''
    for size, word in ((86400, 'd'), (3600, 'h'), (60, 'min')):
        if seconds >= size:
            return f'{seconds / size:.0f} {word}'
    return f'{seconds:.0f} s'


def experiment_directory(port: int, definition: str = '', running=None) -> str:
    """Which experiment the service's server is in, or will start in: what the
    running server says; else the directory it is tied to (--dir); else the
    experiment last opened; else the one it was installed with."""
    if running is None:
        try:
            with _open(urllib.request.Request(_url(port, '/api/server-control')), 3) as r:
                running = json.loads(r.read(65536).decode('utf-8', 'replace'))
        except (OSError, ValueError):
            running = {}
    if isinstance(running, dict) and isinstance(running.get('currentDirectory'), str):
        return running['currentDirectory']

    def named(option):
        found = re.search(option + r'[ =]+(?:"((?:[^"\\]|\\.)*)"|(\S+))', definition or '')
        if not found:
            return ''
        # As the task's XML holds it: with &amp; and friends.
        text = found.group(1) if found.group(1) is not None else found.group(2)
        return text.split('<')[0].replace('&amp;', '&').replace('&quot;', '"')
    pinned = named('--dir')
    if pinned:
        return pinned
    try:
        with open(os.path.join(instance_dir(), 'experiments.json'), 'r', encoding='utf-8-sig') as f:
            chosen = json.load(f).get('open')
        if isinstance(chosen, str) and chosen:
            return chosen
    except (OSError, ValueError, AttributeError):
        pass
    return named('--default-dir') or named('--open')


def status_report(port: int, definition: str, installed: str, running=None, state=None, directory=None,
                  now=None):
    """
    What `service status` says, the same on every system: installed or not,
    running or not and since when, how the last server ended and how often it
    was started again, which experiment and which port. Returns
    ([(mark, line)], whether the server is running).
    """
    running = answers(port) if running is None else running
    state = read_state(port) if state is None else state
    directory = experiment_directory(port, definition) if directory is None else directory
    lines = [('+' if definition else '-', f'Service: {installed}')]
    since = state.get('since') if running and state.get('running') else None
    if running:
        lines.append(('+', 'Server: running' + (f' since {since.replace("T", " ")} ({_age(since, now)})' if since else '')))
    else:
        lines.append(('-', 'Server: not running'))
    lines.append(('·', f'Experiment directory: {directory or "not known"}'))
    lines.append(('·', f'Port: {port}' + (f'  (http://localhost:{port})' if running else '')))
    last = state.get('last_exit')
    if isinstance(last, dict):
        code = last.get('code')
        lines.append(('·', f"Last exit: {str(last.get('at', '')).replace('T', ' ')}, {last.get('why', 'ended')}"
                           + ('' if code in (0, None) else f' (exit code {code})')))
    elif state:
        lines.append(('·', 'Last exit: none since the service was started'))
    else:
        lines.append(('·', 'Last exit: not known (this server was not started by the service, '
                           'or has not been started yet)'))
    if state:
        lines.append(('·', f"Started again {state.get('restarts', 0)} time(s) since "
                           f"{str(state.get('supervisor_since', '?')).replace('T', ' ')}"
                           + ('' if state.get('watchdog', True) else '; the watchdog is switched off')))
    return lines, running


def tail(path: str, lines: int = 50, follow: bool = False, out=None, sleep=time.sleep) -> int:
    """`service logs`: the end of the server's log, and what is added to it."""
    out = out or sys.stdout
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 64 * 1024 * max(1, lines // 100 + 1)))
            text = f.read().decode('utf-8', 'replace').splitlines()[-lines:]
            out.write('\n'.join(text) + ('\n' if text else ''))
            out.flush()
            while follow:
                block = f.read()
                if block:
                    out.write(block.decode('utf-8', 'replace'))
                    out.flush()
                    continue
                try:
                    if os.path.getsize(path) < f.tell():
                        f.seek(0)            # the log was rolled over
                        continue
                    sleep(1)
                except KeyboardInterrupt:
                    return 0
                except OSError:
                    sleep(1)
    except KeyboardInterrupt:
        return 0
    except OSError as e:
        say('x', f'{path} could not be read: {e}')
        return 1
    return 0


def service_logs(port: int, definition: str, lines: int = 50, follow: bool = False) -> int:
    directory = experiment_directory(port, definition)
    if not directory:
        say('x', 'Which experiment the service runs in is not known: its log is server.log in that directory.')
        return 1
    path = os.path.join(directory, 'server.log')
    say('·', path + ('  (Ctrl+C to leave)' if follow else ''))
    return tail(path, lines, follow)


def _report_started(port) -> int:
    if wait_until(lambda: answers(port), 120, every=1):
        say('+', f'The server is running: http://localhost:{port}')
        return 0
    say('x', f'The server does not answer on port {port} after two minutes. Its log '
             f'(<working directory>/server.log) says why.')
    return 1


# ── service: one command on every system ─────────────────────────────────────

NOT_ON_MACOS = ('Starting WebDAQ with the computer is not supported on macOS yet (there is no launchd '
                'set-up). Start it with  python scripts/standalone.py serve <working directory>  and stop '
                'it with  python scripts/standalone.py stop.')


def service(action: str, python: str, directory=None, test=False, port=None, user=None,
            name: str = SERVICE_NAME, timeout: float = 60.0, print_only: bool = False,
            pin: bool = False, watchdog: bool = True, lines: int = 50, follow: bool = False) -> int:
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', name or ''):
        say('x', 'The name of the service is 1 to 40 letters, digits, - or _.')
        return 2
    if sys.platform == 'darwin':
        say('x', NOT_ON_MACOS)
        return 2
    if action == 'install':
        if not directory:
            say('x', 'Which working directory? service install <working directory> [--test] [--port N]')
            return 2
        directory = os.path.abspath(os.path.expanduser(directory))
        if WINDOWS:
            return _windows_install(python, directory, test, port, user, name, pin, watchdog)
        return _linux_install(python, directory, test, port, user, name, print_only, pin, watchdog)
    if action == 'uninstall':
        action = 'remove'                    # the same thing; both words are accepted
    if WINDOWS:
        if action == 'start':
            return _windows_start(name)
        if action == 'stop':
            return _windows_stop(name, timeout)
        if action == 'restart':
            if not _task_definition(name):
                return _windows_start(name)  # says there is none, and how to install it
            return _windows_stop(name, timeout) or _windows_start(name)
        if action == 'status':
            return _windows_status(name)
        if action == 'logs':
            definition = _task_definition(name)
            return service_logs(installed_port(definition), definition, lines, follow)
        return _windows_remove(name, timeout)
    if action == 'logs':
        _, text = _linux_scope(name)
        return service_logs(installed_port(text), text, lines, follow)
    return _linux_do(action, name, timeout)


# ── Versions: updates and going back (server/update_engine.py) ───────────────
#
# Everything about versions that touches this file is in this section, and
# two places call into it: `supervise` (versions_step) and `_linux_install`
# (managed_arguments). Outside an installation made by the Windows installer
# or the Linux package both do nothing.

def update_engine():
    """server/update_engine.py: standard library only, like this file."""
    if SERVER not in sys.path:
        sys.path.insert(0, SERVER)
    import update_engine as engine
    return engine


def server_version(port: int, timeout: float = 3.0):
    """The version the server on this port says it is; None when none answers."""
    try:
        with _open(urllib.request.Request(_url(port, '/api/server-control')), timeout) as r:
            body = json.loads(r.read(65536).decode('utf-8', 'replace'))
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict) or body.get('running') is not True:
        return None
    return body.get('version') if isinstance(body.get('version'), str) else ''


def versions_step(arguments, root=None, **options):
    """
    What `supervise` runs the server through where versions are installed
    next to each other: it switches to a version that was asked for, watches
    whether it comes up, and goes back to the one before when it does not.
    None outside such an installation.
    """
    try:
        engine = update_engine()
        root = root or engine.managed_root(REPO)
        if not root:
            return None
        port = installed_port(subprocess.list2cmdline([str(a) for a in arguments]))
        return engine.Supervision(root, health=lambda expected: server_version(port) == expected, **options)
    except Exception as e:
        print(f'versions: not available ({type(e).__name__}: {e})', flush=True)
        return None


def managed_arguments(arguments: list) -> list:
    """
    What a systemd unit runs in an installed package: the supervisor in front
    of the server, as the Windows task always has, because it is the
    supervisor that switches versions and goes back. Unchanged elsewhere.
    """
    try:
        if not update_engine().managed_root(REPO):
            return arguments
    except Exception:
        return arguments
    return [os.path.abspath(__file__), 'supervise'] + list(arguments)


# ── pages: the pages of a release, checked before they are unpacked ──────────

class PagesError(Exception):
    """A refusal with a message for the person at the screen."""


# More than any build of the pages; a file that claims more is not one.
MAX_UNPACKED_BYTES = 1024 ** 3
MAX_FILES = 50000


def sha256_of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def expected_from_sums(sums_file: str, archive: str) -> str:
    """The checksum a SHA256SUMS file gives for this archive, by its file name."""
    wanted = os.path.basename(archive)
    try:
        with open(sums_file, 'r', encoding='utf-8', errors='replace') as f:
            lines = f.read(1024 * 1024).splitlines()
    except OSError as e:
        raise PagesError(f'{sums_file} could not be read: {e}')
    for line in lines:
        # "<64 hex>  <name>" (text) or "<64 hex> *<name>" (binary), as sha256sum writes.
        found = re.fullmatch(r'\s*([0-9A-Fa-f]{64})\s+\*?(.+?)\s*', line)
        if found and os.path.basename(found.group(2).replace('\\', '/')) == wanted:
            return found.group(1).lower()
    raise PagesError(f'{sums_file} has no checksum for {wanted}. It must be the SHA256SUMS of the same '
                     f'release, and the archive must keep the name it was published under.')


def verify_checksum(archive: str, sha256=None, sums_file=None) -> str:
    """The archive's checksum, after comparing it with the one given. Raises on a mismatch."""
    if sha256 and sums_file:
        raise PagesError('Give --sha256 or --sums, not both.')
    actual = sha256_of(archive)
    if sums_file:
        expected = expected_from_sums(sums_file, archive)
    elif sha256:
        expected = sha256.strip().lower()
        if not re.fullmatch(r'[0-9a-f]{64}', expected):
            raise PagesError('--sha256 is the 64 hexadecimal characters of a SHA-256 checksum.')
    else:
        return actual
    if expected != actual:
        raise PagesError(
            f'The checksum does not match: nothing was unpacked.\n'
            f'      expected  {expected}\n'
            f'      this file {actual}\n'
            f'    {os.path.basename(archive)} is damaged, incomplete, or not the file that was published. '
            f'Download it again from the release page.')
    return actual


def _safe_members(archive: zipfile.ZipFile) -> list:
    """(zip entry, path parts) of every file, or a refusal of the whole archive:
    one entry that would land outside the pages is reason not to trust the rest."""
    members, total = [], 0
    for info in archive.infolist():
        name = info.filename.replace('\\', '/')
        parts = [p for p in name.split('/') if p not in ('', '.')]
        if (name.startswith('/') or '..' in parts or any(':' in p or '\0' in p for p in parts)):
            raise PagesError(f'The archive holds "{info.filename}", which would be written outside the '
                             f'pages directory. Nothing was unpacked: this is not a release of the pages.')
        if stat.S_ISLNK(info.external_attr >> 16):
            raise PagesError(f'The archive holds a link ("{info.filename}"). Nothing was unpacked: '
                             f'this is not a release of the pages.')
        if info.is_dir() or not parts:
            continue
        total += info.file_size
        members.append((info, parts))
        if total > MAX_UNPACKED_BYTES or len(members) > MAX_FILES:
            raise PagesError('The archive is far larger than any build of the pages. Nothing was unpacked.')
    if not any(parts == ['index.html'] for _, parts in members):
        raise PagesError('The archive has no index.html at its top: it is not the pages of a release '
                         '(webdaq-pages-<version>.zip).')
    return members


def unpack_pages(archive: str, destination: str, sha256=None, sums_file=None) -> str:
    """
    Check the archive, then replace the pages in `destination` with its
    content. Returns the checksum. The pages there now are only replaced once
    the new ones are completely unpacked next to them.
    """
    if not os.path.isfile(archive):
        raise PagesError(f'{archive} is not a file.')
    checksum = verify_checksum(archive, sha256, sums_file)
    destination = os.path.abspath(destination)
    parent = os.path.dirname(destination)
    os.makedirs(parent, exist_ok=True)
    staging = tempfile.mkdtemp(prefix='.pages-new.', dir=parent)
    try:
        try:
            with zipfile.ZipFile(archive) as z:
                members = _safe_members(z)
                written = 0
                for info, parts in members:
                    target = os.path.join(staging, *parts)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with z.open(info) as source, open(target, 'wb') as out:
                        while True:
                            block = source.read(1024 * 1024)
                            if not block:
                                break
                            # What the entry really holds, not what it claimed.
                            written += len(block)
                            if written > MAX_UNPACKED_BYTES:
                                raise PagesError('The archive is far larger than any build of the '
                                                 'pages. Nothing was unpacked.')
                            out.write(block)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, EOFError, NotImplementedError) as e:
            raise PagesError(f'{os.path.basename(archive)} is not a zip archive that can be read ({e}).')
        os.chmod(staging, 0o755)
        old = destination + '.old'
        shutil.rmtree(old, ignore_errors=True)
        if os.path.exists(destination):
            os.replace(destination, old)
        try:
            os.replace(staging, destination)
        except OSError:
            if os.path.exists(old) and not os.path.exists(destination):
                os.replace(old, destination)        # keep the pages that were there
            raise
        shutil.rmtree(old, ignore_errors=True)
    except OSError as e:
        raise PagesError(f'The pages could not be unpacked into {destination}: {e}'
                         + (' (stop the server first: on Windows it holds the files it serves)' if WINDOWS else ''))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return checksum


if __name__ == '__main__':
    # What the service runs:  python webdaq_deploy.py supervise --as service <the server's arguments>
    if sys.argv[1:2] == ['supervise']:
        try:
            # An installed package: where its data is (WEBDAQ_HOME), which
            # address it listens on — what the installer was told.
            update_engine().apply_environment()
        except Exception as e:
            print(f'versions: {type(e).__name__}: {e}', flush=True)
        sys.exit(supervise_command(sys.argv[2:]))
    sys.exit('This file is used through scripts/standalone.py (stop, service, pages).')
