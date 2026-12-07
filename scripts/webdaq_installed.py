"""
What an installer does after it has put a version on the disk, and what the
uninstaller does before it takes the program away. One implementation for the
Windows installer (packaging/windows/webdaq.iss) and the Linux package
(packaging/linux/install.sh), which both only copy files and then run

    <version>/python <version>/scripts/standalone.py installed --root <root> --version <v> ...

`configure` — a first installation and an upgrade are the same steps:

    1. the data directories are made (never inside the program folder):
       the installation's own (WEBDAQ_HOME: accounts, settings) and the folder
       for experiments;
    2. a server that is running is stopped cleanly (an upgrade);
    3. webdaq.json is written: what the person chose (data, port, whether
       other computers may reach the server);
    4. `current` is pointed at the version just copied;
    5. the `webdaq` command and, on Windows, the files the Start menu opens
       are written;
    6. the service is registered through the documented entry point
       (`standalone.py service install`), in the experiment that was open;
    7. on Windows the firewall rule is added — or removed — to match the choice;
    8. the service is started, and the address and the setup code are shown;
    9. versions older than the one before are removed.

`remove` undoes 4 to 7. The data is not touched: that is for whoever
uninstalls to ask for, by name.

Everything handed to the system — netsh, icacls, the stub files — is built by
a function that returns it as data, so it is tested on any system.

Standard library only.
"""
import json
import os
import stat
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SERVER = os.path.join(REPO, 'server')
WINDOWS = os.name == 'nt'

sys.path.insert(0, HERE)
import webdaq_deploy as deploy          # noqa: E402

FIREWALL_RULE = 'WebDAQ'
FIRST_EXPERIMENT = 'first-experiment'
RESULT_FILE = 'install-result.json'
KINDS = ('windows-installer', 'linux-package')


def say(mark: str, text: str) -> None:
    print(f'  {mark} {text}', flush=True)


# ── Commands and files, as data ──────────────────────────────────────────────

def firewall_commands(port: int, lan: bool, rule: str = FIREWALL_RULE) -> list:
    """The netsh command lines that make the Windows firewall match the
    choice. The rule is always removed first: there is never more than one,
    and never one for a port that is no longer used."""
    commands = [['netsh', 'advfirewall', 'firewall', 'delete', 'rule', f'name={rule}']]
    if lan:
        # Not on networks Windows calls public (a café, a conference).
        commands.append(['netsh', 'advfirewall', 'firewall', 'add', 'rule', f'name={rule}', 'dir=in',
                         'action=allow', 'protocol=TCP', f'localport={int(port)}', 'profile=domain,private',
                         'description=WebDAQ data acquisition server, reached from other computers'])
    return commands


def home_access_command(home: str) -> list:
    """Windows: the installation's own directory (accounts, the key that signs
    sessions) for the system and the administrators only. ProgramData lets
    every user of the computer read what is put in it."""
    return ['icacls', home, '/inheritance:r', '/grant:r', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F']


def windows_command_stub() -> str:
    """<root>\\webdaq.cmd: the same commands as scripts\\standalone.py, with the
    version in use and its own Python."""
    return ('@echo off\r\n'
            'rem WebDAQ: the commands of the version in use. Written by the installer.\r\n'
            '"%~dp0current\\python\\python.exe" -X utf8 "%~dp0current\\scripts\\standalone.py" %*\r\n')


def windows_service_stub(action: str) -> str:
    """A file the Start menu opens: it asks for administrator rights once,
    then starts or stops the service and leaves the result on the screen."""
    return ('@echo off\r\n'
            'net session >nul 2>nul\r\n'
            'if errorlevel 1 (\r\n'
            '    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath \'%~f0\'"\r\n'
            '    exit /b\r\n'
            ')\r\n'
            f'call "%~dp0webdaq.cmd" service {action}\r\n'
            'pause\r\n')


def url_shortcut(url: str) -> str:
    return f'[InternetShortcut]\r\nURL={url}\r\n'


def posix_command_stub() -> str:
    return ('#!/bin/sh\n'
            '# WebDAQ: the commands of the version in use. Written by the installer.\n'
            'root=$(dirname "$(dirname "$(readlink -f "$0")")")\n'
            'exec "$root/current/python/bin/python3" -X utf8 "$root/current/scripts/standalone.py" "$@"\n')


def stub_files(root: str, port: int, windows: bool = WINDOWS) -> dict:
    """{path: text} of what is written next to the versions."""
    address = f'http://localhost:{int(port)}'
    if windows:
        return {os.path.join(root, 'webdaq.cmd'): windows_command_stub(),
                os.path.join(root, 'Start WebDAQ service.cmd'): windows_service_stub('start'),
                os.path.join(root, 'Stop WebDAQ service.cmd'): windows_service_stub('stop'),
                os.path.join(root, 'Open WebDAQ.url'): url_shortcut(address),
                os.path.join(root, 'WebDAQ documentation.url'): url_shortcut(address + '/help')}
    return {os.path.join(root, 'bin', 'webdaq'): posix_command_stub()}


def _write_stubs(root: str, port: int) -> None:
    for path, text in stub_files(root, port).items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='ascii', newline='') as f:
            f.write(text)
        if not WINDOWS:
            os.chmod(path, 0o755)


def _run(command, **kwargs) -> bool:
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, **kwargs)
    except OSError as e:
        say('!', f'{command[0]}: {e}')
        return False
    return done.returncode == 0


def _own(path: str, user) -> None:
    """Linux: give a data directory, and what is in it, to the account the server runs as."""
    if WINDOWS or not user or not hasattr(os, 'geteuid') or os.geteuid() != 0:
        return
    for folder, directories, files in os.walk(path):
        for name in [''] + files:
            try:
                shutil.chown(os.path.join(folder, name) if name else folder, user, user)
            except (OSError, LookupError):
                pass
        # Not into the runs: an experiment's data can be terabytes, and it
        # was written by the server's own account anyway.
        directories[:] = [d for d in directories if d != 'data']


# ── configure ────────────────────────────────────────────────────────────────

def _standalone(root: str, *arguments, engine=None) -> list:
    engine = engine or deploy.update_engine()
    tree = os.path.join(root, engine.CURRENT)
    return [engine.python_of(tree), '-X', 'utf8', os.path.join(tree, 'scripts', 'standalone.py')] + list(arguments)


def _open_experiment(home: str, fallback: str) -> str:
    """The experiment that was open (an upgrade keeps it); the first one otherwise."""
    try:
        with open(os.path.join(home, 'experiments.json'), encoding='utf-8-sig') as f:
            chosen = json.load(f).get('open')
        if isinstance(chosen, str) and os.path.isdir(chosen):
            return chosen
    except (OSError, ValueError, AttributeError):
        pass
    return fallback


def configure(root: str, version: str, kind: str, home: str, experiments: str, port: int = 5001,
              lan: bool = False, user=None, name: str = deploy.SERVICE_NAME, service: bool = True,
              start: bool = True, self_update: bool = True) -> int:
    engine = deploy.update_engine()
    root, home, experiments = (os.path.abspath(p) for p in (root, home, experiments))
    tree = os.path.join(root, engine.VERSIONS, version)
    if not engine.usable(tree):
        say('x', f'{tree} is not a complete version of WebDAQ: the installer did not copy everything.')
        return 1
    if kind not in KINDS:
        say('x', f'The kind of installation is one of: {", ".join(KINDS)}.')
        return 2
    upgrade = engine.current_name(root) is not None

    # 1. The data, outside the program folder.
    first = os.path.join(experiments, FIRST_EXPERIMENT)
    for path in (home, experiments):
        os.makedirs(path, exist_ok=True)
    if WINDOWS and not upgrade:
        if not _run(home_access_command(home)):
            say('!', f'{home} could not be closed to the other users of this computer.')
    os.environ['WEBDAQ_HOME'] = home
    os.environ['WEBDAQ_EXPERIMENTS_DIR'] = experiments

    # 2. An upgrade: the server that runs is stopped cleanly, through the
    #    version that started it.
    if upgrade and service:
        say('·', 'Stopping the running server (a run in progress is closed)')
        _run(_standalone(root, 'service', 'stop', '--name', name, '--timeout', '120'))

    # 3. to 5.
    engine.write_json(os.path.join(root, engine.LAYOUT_FILE), {
        'layout': engine.FORMAT, 'kind': kind, 'home': home, 'experiments': experiments,
        'host': '0.0.0.0' if lan else '127.0.0.1', 'port': int(port), 'service': name, 'user': user})
    before = engine.switch_now(root, version)
    _write_stubs(root, port)
    say('+', f'WebDAQ {version} is in {tree}' + (f' (before: {before})' if before and before != version else ''))

    # 6. The service, in the experiment that was open.
    directory = _open_experiment(home, first)
    os.makedirs(directory, exist_ok=True)
    result = 0
    if service:
        command = _standalone(root, 'service', 'install', directory, '--port', str(int(port)), '--name', name)
        if user and not WINDOWS:
            command += ['--user', user]
        if subprocess.call(command) != 0:
            say('x', 'The service could not be registered; the program is installed. Try  webdaq service '
                     f'install "{directory}" --port {int(port)}  as an administrator.')
            result = 1
    _own(home, user)
    _own(experiments, user)
    if not WINDOWS and hasattr(os, 'geteuid') and os.geteuid() == 0:
        # The program stays root's: <root>, versions/, bin/ and `current`.
        # The account the server runs as must not be able to change anything
        # that root later runs (the `webdaq` command, the uninstaller), or
        # whoever takes over the network-facing server becomes root at the
        # next `sudo webdaq …`. Earlier versions gave <root> and versions/ to
        # that account for self-updates: taken back here.
        for path in (root, os.path.join(root, engine.VERSIONS), os.path.join(root, 'bin')):
            if os.path.islink(path):
                # Not followed (root would chown what it points at). An
                # administrator may have made it a link on purpose: left alone.
                say('!', f'{path} is a link: not changed. Check who owns what it points at.')
                continue
            if os.path.isdir(path):
                try:
                    os.chown(path, 0, 0, follow_symlinks=False)
                    os.chmod(path, 0o755)
                except (OSError, LookupError) as e:
                    say('!', f'{path} could not be given back to root ({e}).')
        # Version trees staged by that account under the old scheme, which
        # `current` may point at, are taken back too: root runs them.
        versions = os.path.join(root, engine.VERSIONS)
        for top in ([os.path.join(versions, n) for n in os.listdir(versions)] if os.path.isdir(versions) else []) \
                + [os.path.join(root, 'bin')]:
            # Never following a link: the account that owned this tree could
            # have put one there, and root would then chown what it points at.
            for here, dirs, files in os.walk(top, followlinks=False):
                # `path`, not `name`: that is the service's name, started below.
                for path in [here] + [os.path.join(here, f) for f in files] + [os.path.join(here, d) for d in dirs]:
                    try:
                        info = os.lstat(path)
                        if stat.S_ISLNK(info.st_mode):
                            continue
                        if info.st_uid != 0:
                            os.chown(path, 0, 0, follow_symlinks=False)
                    except OSError as e:
                        say('!', f'{path} could not be given back to root ({e}).')
                        break
        if user and self_update:
            say('·', 'Updates are installed by an administrator:  sudo webdaq update --from <file>  '
                     '(the server account cannot change the program).')

    # 7. The firewall, on Windows only: on Linux there are several, and each
    #    laboratory has its own rules for them.
    if WINDOWS and service:
        for command in firewall_commands(port, lan):
            ok = _run(command)
            if not ok and 'add' in command:
                say('!', f'The firewall rule could not be added: other computers may not reach port {port}.')

    # 8. Start it, and say where it is.
    code = None
    if service and start and result == 0:
        if subprocess.call(_standalone(root, 'service', 'start', '--name', name)) != 0:
            result = 1
        code = _setup_code(home)
    address = f'http://localhost:{int(port)}'
    engine.write_json(os.path.join(home, RESULT_FILE), {'address': address, 'setup_code': code, 'version': version,
                                                        'lan': bool(lan), 'upgrade': upgrade})
    _own(home, user)
    print()
    say('+', f'WebDAQ {version}: {address}' + ('' if lan else '   (this computer only)'))
    if code:
        say('·', 'Open that address on this computer to create the first administrator.')
        if lan:
            say('·', f'From another computer the page asks for the setup code: {code}')
    elif upgrade:
        say('·', 'Accounts, settings and experiments are as they were.')

    # 9.
    state = engine.read_state(root)
    engine.prune(root, {state['previous'], version})
    return result


def _setup_code(home: str):
    """The code the first-run page asks for from another computer; None once
    an administrator exists (the server removes the file then)."""
    try:
        with open(os.path.join(home, 'setup.code'), encoding='ascii') as f:
            return f.read().strip() or None
    except OSError:
        return None


# ── remove ───────────────────────────────────────────────────────────────────

def remove(root: str, purge: bool = False) -> int:
    """Before the program folder is deleted: the service, the firewall rule,
    the link. With purge=True also the installation's own data directory —
    never the experiments: those are named, and deleted, by a person."""
    engine = deploy.update_engine()
    root = os.path.abspath(root)
    settings = engine.layout_settings(root)
    result = 0
    if engine.current_name(root):
        if subprocess.call(_standalone(root, 'service', 'remove', '--name', settings['service'],
                                       '--timeout', '120')) != 0:
            result = 1
    if WINDOWS:
        for command in firewall_commands(settings['port'], False):
            _run(command)
    for path in stub_files(root, settings['port']):
        try:
            os.unlink(path)
        except OSError:
            pass
    try:
        engine.default_links().remove(os.path.join(root, engine.CURRENT))
    except OSError as e:
        say('!', f'The link to the version in use could not be removed: {e}')
    if purge and settings['home']:
        shutil.rmtree(settings['home'], ignore_errors=True)
        say('+', f'{settings["home"]} (accounts and settings) removed.')
    elif settings['home']:
        say('·', f'Kept: {settings["home"]} (accounts and settings)'
                 + (f' and {settings["experiments"]} (experiments)' if settings['experiments'] else '') + '.')
    return result
