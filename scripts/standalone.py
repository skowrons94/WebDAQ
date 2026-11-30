#!/usr/bin/env python3
"""
WebDAQ without conda and without a shell: set up and start it on any system.

    python scripts/standalone.py setup                 once: environment, modules, pages
    python scripts/standalone.py serve <directory>     start it there, on port 5001
    python scripts/standalone.py serve <directory> --test --port 8080
    python scripts/standalone.py users add <name>      accounts, from a terminal
    python scripts/standalone.py check                 say what is and is not in place

It is what `install.sh` and `lunadaq` are on Linux, reduced to what Python
alone can do — which is what Windows has. `setup` creates a virtual environment
in .venv/ next to this checkout, installs the server's requirements and the
acquisition modules that can be built here, and builds the pages if Node.js is
installed. Nothing is installed outside this directory.

What it cannot give: ROOT (so no conversion of runs to ROOT files) and the
ELOG client, which only conda provides — see doc/installation.md.
"""
import argparse
import os
import shutil
import subprocess
import sys
import venv

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO, 'server')
FRONTEND = os.path.join(REPO, 'frontend')
VENV = os.environ.get('WEBDAQ_VENV') or os.path.join(REPO, '.venv')
WINDOWS = os.name == 'nt'


def venv_python() -> str:
    return os.path.join(VENV, 'Scripts', 'python.exe') if WINDOWS else os.path.join(VENV, 'bin', 'python')


def pages_dir() -> str:
    return os.environ.get('WEBDAQ_UI_DIR') or os.path.join(FRONTEND, 'out')


def pages_built() -> bool:
    return os.path.isfile(os.path.join(pages_dir(), 'index.html'))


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

    if pages_built():
        say('+', f'Pages already built ({pages_dir()})')
    elif npm():
        say('·', 'Building the pages (a few minutes)')
        lock = os.path.isfile(os.path.join(FRONTEND, 'package-lock.json'))
        if (run([npm(), 'ci' if lock else 'install', '--no-audit', '--no-fund'], cwd=FRONTEND)
                and run([npm(), 'run', 'build:static'], cwd=FRONTEND)):
            say('+', 'Pages built')
        else:
            say('x', 'The pages could not be built.')
            return 1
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
    say('+' if built else 'x', f"Pages: {'built' if built else 'not built'} ({pages_dir()})")
    return 0 if ready and built else 1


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
    command = [venv_python(), '-X', 'utf8', os.path.join(SERVER, 'main.py'), '--dir', args.directory] + args.options
    print('Starting WebDAQ in', os.path.abspath(args.directory))
    print('Stop it with Ctrl+C in this window.\n', flush=True)
    try:
        return subprocess.call(command)
    except KeyboardInterrupt:
        return 0


def users(args) -> int:
    if not _need_environment():
        return 1
    return subprocess.call([venv_python(), '-X', 'utf8', os.path.join(SERVER, 'scripts', 'users.py')] + args.options)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='standalone.py', description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('setup', help='create the environment, install, build the pages').set_defaults(run=setup)
    sub.add_parser('check', help='say what is and is not in place').set_defaults(run=check)
    s = sub.add_parser('serve', help='start the DAQ server in a working directory')
    s.add_argument('directory')
    s.set_defaults(run=serve)
    u = sub.add_parser('users', help='manage the accounts (list, add <name>, passwd <name> …)')
    u.set_defaults(run=users)
    # What follows the working directory, or "users", is passed on untouched
    # (--test, --port 8080; add ana --role admin).
    args, rest = parser.parse_known_args(argv)
    args.options = rest
    if args.command not in ('serve', 'users') and rest:
        parser.error(f"unrecognized arguments: {' '.join(rest)}")
    return args.run(args)


if __name__ == '__main__':
    sys.exit(main())
