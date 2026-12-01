#!/usr/bin/env python3
"""
WebDAQ without conda and without a shell: set up and start it on any system.

    python scripts/standalone.py setup                 once: environment, modules, pages
    python scripts/standalone.py serve <directory>     start it there, on port 5001
    python scripts/standalone.py serve <directory> --test --port 8080
    python scripts/standalone.py serve <directory> --pin
                                                       this experiment only: the page cannot open another
    python scripts/standalone.py serve <directory> --demo     try it without hardware
    python scripts/standalone.py users add <name>      accounts, from a terminal
    python scripts/standalone.py users token create <name> <token name>
                                                       API tokens for scripts (doc/api.md)
    python scripts/standalone.py backup create         backups: create, list, verify, restore
    python scripts/standalone.py check                 say what is and is not in place
    python scripts/standalone.py support-bundle [--dir <directory>]
                                                       one file to send when asking for help
    python scripts/standalone.py stop [--port N]       stop the running server cleanly
    python scripts/standalone.py service install <directory> [--test] [--port N]
    python scripts/standalone.py service start|stop|status|remove
                                                       start it with the computer
    python scripts/standalone.py pages --from <zip> --sums SHA256SUMS
                                                       the pages of a release, checked

It is what `install.sh` and `lunadaq` are on Linux, reduced to what Python
alone can do — which is what Windows has. `setup` creates a virtual environment
in .venv/ next to this checkout, installs the server's requirements and the
acquisition modules that can be built here, and builds the pages if Node.js is
installed. Nothing is installed outside this directory.

What it cannot give: ROOT (so no conversion of runs to ROOT files) and the
ELOG client, which only conda provides — see doc/installation.md.
"""
import sys

if sys.version_info < (3, 10):
    sys.exit('WebDAQ needs Python 3.10 or later; this is Python %d.%d (%s).\n'
             'Install a current one from https://www.python.org/downloads/ and run this again with it.'
             % (sys.version_info[0], sys.version_info[1], sys.executable))

import argparse
import hashlib
import os
import shutil
import subprocess
import time
import venv

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO, 'server')
FRONTEND = os.path.join(REPO, 'frontend')
VENV = os.environ.get('WEBDAQ_VENV') or os.path.join(REPO, '.venv')
WINDOWS = os.name == 'nt'

# stop, service and the pages of a release: scripts/webdaq_deploy.py.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import webdaq_deploy as deploy          # noqa: E402


def venv_python() -> str:
    return os.path.join(VENV, 'Scripts', 'python.exe') if WINDOWS else os.path.join(VENV, 'bin', 'python')


def pages_dir() -> str:
    return os.environ.get('WEBDAQ_UI_DIR') or os.path.join(FRONTEND, 'out')


def pages_built() -> bool:
    return os.path.isfile(os.path.join(pages_dir(), 'index.html'))


def _pages_source_id() -> str:
    """What the pages would be built from, as one short identifier: it changes
    when the checkout is updated. '' where there is no source to build from."""
    digest = hashlib.sha256()
    source = os.path.join(FRONTEND, 'src')
    if not os.path.isdir(source):
        return ''
    for root, dirs, files in os.walk(source):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(root, name)
            digest.update(os.path.relpath(path, FRONTEND).replace(os.sep, '/').encode())
            with open(path, 'rb') as f:
                digest.update(f.read())
    # The manual is built into the pages (frontend/scripts/build-help.mjs).
    manual = os.path.join(REPO, 'doc')
    if os.path.isdir(manual):
        for name in sorted(n for n in os.listdir(manual) if n.endswith(('.md', '.rst'))):
            digest.update(('doc/' + name).encode())
            with open(os.path.join(manual, name), 'rb') as f:
                digest.update(f.read())
    for name in ('package.json', 'package-lock.json', 'next.config.mjs'):
        try:
            with open(os.path.join(FRONTEND, name), 'rb') as f:
                digest.update(f.read())
        except OSError:
            pass
    return digest.hexdigest()[:16]


def _built_from() -> str:
    try:
        with open(os.path.join(pages_dir(), 'BUILT_FROM'), encoding='ascii') as f:
            return f.read().strip()
    except OSError:
        return ''


def pages_current() -> bool:
    """Built, and from the source that is here now. Pages unpacked from a
    release (no BUILT_FROM) are taken as they are."""
    if not pages_built():
        return False
    built_from = _built_from()
    return not built_from or built_from == _pages_source_id()


def build_pages() -> bool:
    lock = os.path.isfile(os.path.join(FRONTEND, 'package-lock.json'))
    if not (run([npm(), 'ci' if lock else 'install', '--no-audit', '--no-fund'], cwd=FRONTEND)
            and run([npm(), 'run', 'build:static'], cwd=FRONTEND)):
        return False
    with open(os.path.join(pages_dir(), 'BUILT_FROM'), 'w', encoding='ascii') as f:
        f.write(_pages_source_id() + '\n')
    return True


def say(mark: str, text: str) -> None:
    print(f'  {mark} {text}', flush=True)


def run(command, **kwargs) -> bool:
    """Run a command, showing its output; True when it succeeded."""
    try:
        return subprocess.run(command, **kwargs).returncode == 0
    except OSError as e:
        say('!', f'{command[0]}: {e}')
        return False


def can_import(module: str) -> bool:
    if not os.path.isfile(venv_python()):
        return False
    return subprocess.run([venv_python(), '-c', f'import {module}'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def npm() -> str:
    return shutil.which('npm.cmd' if WINDOWS else 'npm') or shutil.which('npm') or ''


# ── setup ────────────────────────────────────────────────────────────────────

def setup(_args) -> int:
    print('Setting up WebDAQ in', REPO)

    if not os.path.isfile(venv_python()):
        say('·', f'Creating the Python environment in {VENV}')
        venv.EnvBuilder(with_pip=True).create(VENV)
    pip = [venv_python(), '-m', 'pip', 'install', '--disable-pip-version-check', '-q']
    say('·', "Installing the server's requirements")
    if not run(pip + ['-r', os.path.join(SERVER, 'requirements.txt')]):
        say('x', 'The requirements could not be installed (is this computer online?).')
        return 1
    say('+', 'Server requirements installed')

    # The acquisition modules are git submodules: there only after
    # "git submodule update --init".
    sis = os.path.join(SERVER, 'native', 'sis3316daq')
    if os.path.isfile(os.path.join(sis, 'pyproject.toml')) or os.path.isfile(os.path.join(sis, 'setup.py')):
        ok = run(pip + ['-e', sis])
        say('+' if ok else '!', 'Struck SIS3316 backend ' + ('installed' if ok else 'could not be installed'))
    else:
        say('!', 'Struck SIS3316 backend not checked out (git submodule update --init server/native/sis3316daq)')

    caen = os.path.join(SERVER, 'native', 'caendaq')
    if os.path.isfile(os.path.join(caen, 'pyproject.toml')):
        say('·', 'Building the CAEN backend (needs a C++ compiler; a few minutes)')
        if run(pip + [caen]):
            real = subprocess.run([venv_python(), '-c', 'import caendaq, sys; sys.exit(0 if caendaq.HAS_CAEN else 1)']).returncode == 0
            say('+', 'CAEN backend built ' + ('with CAEN hardware support' if real
                                              else 'for simulated boards only (no CAEN libraries found)'))
        else:
            say('!', 'CAEN backend could not be built: runs cannot be started, the rest works. '
                     'It needs a C++ compiler and CMake.')
    else:
        say('!', 'CAEN backend not checked out (git submodule update --init server/native/caendaq)')

    if pages_current():
        say('+', f'Pages already built ({pages_dir()})')
    elif npm():
        say('·', 'Building the pages (a few minutes)' if not pages_built()
            else 'The pages were built from an earlier version: building them again (a few minutes)')
        if build_pages():
            say('+', 'Pages built')
        else:
            say('x', 'The pages could not be built.')
            return 1
    elif pages_built():
        say('!', 'The pages were built from an earlier version of WebDAQ and Node.js is not installed '
                 'to build them again: install it (https://nodejs.org) and run setup again, or unpack '
                 f'the pages of the matching release into {pages_dir()}.')
    else:
        say('!', 'Node.js is not installed, so the pages cannot be built here. Install it '
                 '(https://nodejs.org) and run setup again, or unpack the pages of a release '
                 f'into {pages_dir()}.')

    print('\nStart it with:\n   python scripts/standalone.py serve <working directory> --test\n'
          'then open http://localhost:5001 (leave out --test for real hardware).')
    return 0


# ── check ────────────────────────────────────────────────────────────────────

def check(_args) -> int:
    ready = True
    if os.path.isfile(venv_python()):
        say('+', f'Python environment: {VENV}')
    else:
        say('x', 'No Python environment yet: run  python scripts/standalone.py setup')
        return 1
    for module, what, needed in (
            ('flask', 'the server', True), ('waitress', 'the web server', True),
            ('caendaq', 'CAEN backend (starting runs)', False),
            ('sis3316daq', 'Struck SIS3316 backend', False),
            ('ROOT', 'ROOT (optional: only the conversion of runs needs it)', False)):
        there = can_import(module)
        say('+' if there else ('x' if needed else '-'), f"{what}: {'installed' if there else 'not installed'}")
        ready = ready and (there or not needed)
    built = pages_built()
    current = pages_current()
    say('+' if current else 'x',
        f"Pages: {'built' if current else 'built from an earlier version: run setup again' if built else 'not built'} ({pages_dir()})")
    return 0 if ready and current else 1


def pages(args) -> int:
    """Build the pages if they are missing or were built from an earlier version;
    or, with --from, take them from the archive of a release."""
    if getattr(args, 'archive', None):
        return pages_from_release(args)
    if getattr(args, 'sha256', None) or getattr(args, 'sums', None):
        say('x', '--sha256 and --sums go with --from <webdaq-pages-VERSION.zip>.')
        return 2
    if pages_current():
        return 0
    if not npm():
        if pages_built():
            say('!', 'The pages are from an earlier version and Node.js is not installed to rebuild them.')
            return 0
        say('x', 'The pages are not built and Node.js is not installed (https://nodejs.org).')
        return 1
    say('·', 'Building the pages (a few minutes)')
    return 0 if build_pages() else 1


def pages_from_release(args) -> int:
    """For a computer without Node.js: the pages a release was published with,
    unpacked only if they are the file that was published."""
    try:
        checksum = deploy.unpack_pages(args.archive, pages_dir(), sha256=args.sha256, sums_file=args.sums)
    except deploy.PagesError as e:
        say('x', str(e))
        return 1
    if args.sha256 or args.sums:
        say('+', f'Checksum verified (sha256 {checksum})')
    else:
        say('!', f'Not verified: no --sha256 or --sums was given. This file\'s sha256 is {checksum}; '
                 'compare it with SHA256SUMS on the release page.')
    say('+', f'Pages unpacked into {pages_dir()}')
    return 0


# ── serve, users ─────────────────────────────────────────────────────────────

def _need_environment() -> bool:
    if os.path.isfile(venv_python()) and can_import('flask'):
        return True
    print('WebDAQ is not set up here yet. Run:  python scripts/standalone.py setup', file=sys.stderr)
    return False


def serve(args) -> int:
    if not _need_environment():
        return 1
    if not pages_built():
        print('The pages are not built: the server would run without a web interface.\n'
              'Run  python scripts/standalone.py setup  (it needs Node.js).', file=sys.stderr)
        return 1
    # -X utf8: text files in UTF-8 whatever the system's default is (on
    # Windows it is a legacy code page that cannot hold every character).
    # --pin: this experiment and no other. Without it the server starts in the
    # directory named here, and Settings, Installation can send it to another:
    # it then exits asking to be started again, which is done below.
    options = [o for o in args.options if o != '--pin']
    pin = len(options) != len(args.options)
    first = [venv_python()] + deploy.server_arguments(args.directory, how='pin' if pin else 'open') + options
    again = [venv_python()] + deploy.server_arguments(args.directory, how='pin' if pin else 'default') + options
    if not pages_current():
        print('NOTE: the pages were built from an earlier version of WebDAQ than this checkout.\n'
              '      Run  python scripts/standalone.py setup  to build them again.\n', flush=True)
    print('Starting WebDAQ in', os.path.abspath(args.directory))
    print('Stop it with Ctrl+C in this window, with "Stop server" on the page, or from another window\n'
          'with  standalone.py stop : all close a run in progress properly. Closing the window does\n'
          'too, but gives it only a few seconds.\n', flush=True)
    return _serve_until_stopped(first, again)


def _serve_until_stopped(first, again, popen=subprocess.Popen, sleep=time.sleep) -> int:
    """
    Run the server and keep it running, as the service does (deploy.supervise):

    - it exits asking to be started again (told from the page to open another
      experiment): started again at once;
    - it was stopped on purpose (exit code 0, or Ctrl+C in this window): done;
    - anything else is a crash or a kill: started again after a pause that
      grows while it keeps failing straight away, so a server that cannot
      start does not spin.
    """
    environment = dict(os.environ, **{deploy.SUPERVISED_ENV: '1'})
    command = first
    wait = 5.0
    while True:
        started = time.monotonic()
        code, interrupted = _wait_for(popen(command, env=environment))
        if code == deploy.RESTART_EXIT_CODE:
            print('\nThe server is opening another experiment…', flush=True)
            command = again
            wait = 5.0
            continue
        if code == 0 or interrupted:
            return code
        if time.monotonic() - started > 120:
            wait = 5.0                   # it ran for a while: not a start that keeps failing
        print(f'\n{time.strftime("%Y-%m-%d %H:%M:%S")} the server ended unexpectedly (code {code}); '
              f'starting it again in {wait:.0f} s. Ctrl+C to give up.', flush=True)
        try:
            sleep(wait)
        except KeyboardInterrupt:
            return code
        wait = min(wait * 2, 60.0)
        command = again


def _wait_for(server):
    """The server's exit code, and whether Ctrl+C was pressed in this window."""
    interrupted = False
    while True:
        try:
            return server.wait(), interrupted
        except KeyboardInterrupt:
            interrupted = True
            # Ctrl+C reached the server as well: it is stopping the run and
            # releasing the hardware. Wait for it rather than cut it short.
            print('\nStopping (closing the run, releasing the hardware)…', flush=True)
            try:
                return server.wait(timeout=60), True
            except subprocess.TimeoutExpired:
                print('The server did not stop within a minute: ending it.', flush=True)
                server.kill()
                return 1, True
            except KeyboardInterrupt:
                continue                 # a second Ctrl+C: keep waiting


def stop(args) -> int:
    """Ask the running server to stop the way Ctrl+C would. Needs no
    environment: whoever administers the computer can run it."""
    return deploy.stop(args.port or int(os.environ.get('WEBDAQ_PORT') or deploy.DEFAULT_PORT), args.timeout)


def service(args) -> int:
    """Start the server with the computer (scripts/webdaq_deploy.py says how, per system)."""
    if args.action == 'install' and sys.platform != 'darwin' and not args.print_only:
        # Either the environment made by setup, or — an installation made with
        # install.sh — the conda environment this was started in.
        here = subprocess.run([sys.executable, '-c', 'import flask, waitress'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if not os.path.isfile(venv_python()) and not here:
            _need_environment()
            return 1
        if not pages_built():
            print('The pages are not built: the server would run without a web interface.\n'
                  'Run  python scripts/standalone.py setup  (it needs Node.js), or unpack the pages of a\n'
                  'release with  python scripts/standalone.py pages --from <zip>.', file=sys.stderr)
            return 1
    # The environment set up here; where there is none (a conda installation
    # on Linux), the interpreter this was started with.
    python = venv_python() if os.path.isfile(venv_python()) else sys.executable
    return deploy.service(args.action, python, directory=args.directory, test=args.test, port=args.port,
                          user=args.user, name=args.name, timeout=args.timeout, print_only=args.print_only,
                          pin=args.pin)


def users(args) -> int:
    if not _need_environment():
        return 1
    return subprocess.call([venv_python(), '-X', 'utf8', os.path.join(SERVER, 'scripts', 'users.py')] + args.options)


def backup(args) -> int:
    if not _need_environment():
        return 1
    return subprocess.call([venv_python(), '-X', 'utf8', os.path.join(SERVER, 'scripts', 'backup.py')] + args.options)


def support_bundle(args) -> int:
    """The diagnostics and the cleaned settings in one zip, for when the server
    will not start. It needs only Python, so it runs in the environment set up
    here or, where that is missing or broken, in the one this was started with."""
    python = venv_python() if os.path.isfile(venv_python()) else sys.executable
    return subprocess.call([python, '-X', 'utf8', os.path.join(SERVER, 'scripts', 'support_bundle.py')]
                           + args.options)


def main(argv=None) -> int:
    # A console or a pipe in a legacy code page must not turn a message into
    # a traceback: what it cannot show becomes "?".
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog='standalone.py', description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('setup', help='create the environment, install, build the pages').set_defaults(run=setup)
    sub.add_parser('check', help='say what is and is not in place').set_defaults(run=check)
    p = sub.add_parser('pages', help='build the pages if they are missing or from an earlier version; '
                                     'or unpack those of a release (--from)')
    p.add_argument('--from', dest='archive', metavar='ZIP',
                   help='unpack webdaq-pages-<version>.zip of a release instead of building')
    p.add_argument('--sha256', metavar='HEX', help='the checksum the archive must have')
    p.add_argument('--sums', metavar='FILE', help='the SHA256SUMS file of the same release')
    p.set_defaults(run=pages)
    t = sub.add_parser('stop', help='stop the running server cleanly: the run is closed, the hardware released')
    t.add_argument('--port', type=int, help='the port it serves on (default 5001)')
    t.add_argument('--timeout', type=float, default=60, help='seconds to wait for it (default 60)')
    t.set_defaults(run=stop)
    v = sub.add_parser('service', help='start the server with the computer (Windows task, systemd unit)')
    v.add_argument('action', choices=('install', 'start', 'stop', 'status', 'remove'))
    v.add_argument('directory', nargs='?', help='install: the working directory of the experiment')
    v.add_argument('--test', action='store_true', help='install: simulated boards and current module')
    v.add_argument('--pin', action='store_true',
                   help='install: always this experiment; it cannot be changed from the page')
    v.add_argument('--port', type=int, help='install: the port to serve on (default 5001)')
    v.add_argument('--user', metavar='NAME',
                   help='install: the account the server runs as (Windows: default SYSTEM; '
                        'Linux with sudo: default the account that called sudo)')
    v.add_argument('--name', default=deploy.SERVICE_NAME,
                   help='the name of the task or unit, for a second installation on one computer (default WebDAQ)')
    v.add_argument('--timeout', type=float, default=60, help='stop: seconds to wait for a clean stop')
    v.add_argument('--print', dest='print_only', action='store_true',
                   help='install, on Linux: only show the unit and the commands, change nothing')
    v.set_defaults(run=service)
    s = sub.add_parser('serve', help='start the DAQ server in a working directory')
    s.add_argument('directory')
    s.set_defaults(run=serve)
    u = sub.add_parser('users', help='manage the accounts (list, add <name>, passwd <name> …)')
    u.set_defaults(run=users)
    b = sub.add_parser('backup', add_help=False,
                       help='back up or restore an experiment (create, list, verify <archive>, '
                            'restore <archive> <new directory>)')
    b.set_defaults(run=backup)
    g = sub.add_parser('support-bundle', add_help=False,
                       help='one zip to send when asking for help: diagnostics, the log, the settings '
                            'without passwords (--dir <experiment>, --out <file>, --print)')
    g.set_defaults(run=support_bundle)
    # What follows the working directory, or "users", is passed on untouched
    # (--test, --port 8080; add ana --role admin).
    args, rest = parser.parse_known_args(argv)
    args.options = rest
    if args.command not in ('serve', 'users', 'backup', 'support-bundle') and rest:
        parser.error(f"unrecognized arguments: {' '.join(rest)}")
    return args.run(args)


if __name__ == '__main__':
    sys.exit(main())
