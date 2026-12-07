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
    python scripts/standalone.py service start|stop|restart|status|logs|uninstall
                                                       the service: it starts with the computer
                                                       and is started again if it fails
    python scripts/standalone.py pages --from <zip> --sums SHA256SUMS
                                                       the pages of a release, checked
    python scripts/standalone.py update status         which versions are installed (an installed package)
    python scripts/standalone.py update --from <file>  install a release from a file, checked against
                                                       the SHA256SUMS next to it; --go-back to return
    python scripts/standalone.py caen build            build the CAEN module against CAEN's libraries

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


def bundled_python() -> str:
    """The interpreter a packaged version carries (scripts/build_release.py), '' in a checkout."""
    path = (os.path.join(REPO, 'python', 'python.exe') if WINDOWS
            else os.path.join(REPO, 'python', 'bin', 'python3'))
    return path if os.path.isfile(path) else ''


def packaged() -> bool:
    return bool(bundled_python()) and not os.environ.get('WEBDAQ_VENV')


def venv_python() -> str:
    if packaged():
        return bundled_python()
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
    if packaged():
        say('+', 'This is a packaged version of WebDAQ: it came with its Python environment and its '
                 'pages, and there is nothing to set up. Start it with  serve <working directory>.')
        return 0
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
        say('+', f'Python environment: {os.path.dirname(venv_python()) if packaged() else VENV}')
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
    print('Stop it with Ctrl+C in this window, or from another window with  standalone.py stop :\n'
          'both close a run in progress properly. Closing the window does too, but gives it only a\n'
          'few seconds. It is started again by itself if it fails, for as long as this window is open;\n'
          'to have it start with the computer and keep running, install the service:\n'
          '   standalone.py service install <working directory>\n', flush=True)
    watch = '--no-watchdog' not in args.options
    first = [o for o in first if o != '--no-watchdog']
    # --demo switches demo mode on in the directory named here, once: a
    # restart (after a crash, or into another experiment) must not switch it
    # on again where someone switched it off, nor in another experiment.
    again = [o for o in again if o not in ('--no-watchdog', '--demo')]
    return _serve_until_stopped(first, again, watchdog=deploy.watchdog_from() if watch else None, record=True)


def _serve_until_stopped(first, again, popen=subprocess.Popen, sleep=time.sleep, watchdog=None,
                         record=False) -> int:
    """
    Run the server and keep it running, as the service does — it is the same
    supervisor (deploy.supervise):

    - it exits asking to be started again (told from the page to open another
      experiment, or to restart): started again at once;
    - it was stopped on purpose (exit code 0, or Ctrl+C in this window): done;
    - anything else is a crash or a kill: started again after a pause that
      grows while it keeps failing straight away, so a server that cannot
      start does not spin;
    - it stops answering for minutes: ended, and started again.
    """
    def say_line(text):
        print(f'\n{time.strftime("%Y-%m-%d %H:%M:%S")} {text}. Ctrl+C to give up.', flush=True)
    return deploy.supervise(None, first, after_restart=again, marker='terminal',
                            watchdog=watchdog, popen=popen, sleep=sleep, record=record, say_line=say_line)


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
                          pin=args.pin, watchdog=not args.no_watchdog, lines=args.lines, follow=args.follow)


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


# ── update, installed, uninstall, caen: an installed package ─────────────────

def _engine_and_root():
    engine = deploy.update_engine()
    return engine, engine.managed_root(REPO)


def _wait_for_switch(engine, root, version, timeout) -> int:
    """After the service was started with a switch pending: what its supervisor decided."""
    def decided():
        here = engine.describe(root)
        return here['pending'] is None and here['trial'] is None
    if not deploy.wait_until(decided, timeout, every=2):
        say('!', 'The supervisor has not decided yet whether the new version came up. '
                 'Look again with  update status.')
        return 1
    last = engine.describe(root)['last'] or {}
    if last.get('result') == 'done' and last.get('to') == version:
        say('+', f'WebDAQ {version} is running. {last.get("from")} is kept for going back.')
        return 0
    say('x', f'WebDAQ {version} is not in use: {last.get("reason") or last.get("result") or "unknown"}. '
             f'The version in use is {engine.current_name(root)}.')
    return 1


def _give_back(folder: str, like: str) -> None:
    """What root just wrote into an experiment belongs to whoever owns the
    experiment: the server must be able to tidy its own backups."""
    if WINDOWS or not hasattr(os, 'geteuid') or os.geteuid() != 0:
        return
    try:
        owner = os.stat(like)
        for parent, directories, files in os.walk(folder):
            for name in [parent] + [os.path.join(parent, n) for n in files]:
                if os.stat(name).st_uid == 0:
                    os.chown(name, owner.st_uid, owner.st_gid)
    except OSError:
        pass


def _switch(engine, root, version, kind, args) -> int:
    settings = engine.layout_settings(root)
    port, name = settings['port'], settings['service']
    running = deploy.answers(port)
    if running and not args.force:
        try:
            with deploy._open(deploy.urllib.request.Request(deploy._url(port, '/experiment/run_active')), 5) as r:
                going = deploy.json.loads(r.read(65536).decode('utf-8', 'replace')).get('running') is True
        except (OSError, ValueError, AttributeError):
            going = False
        if going:
            say('x', 'A run is going: stop it first (installing a version restarts the DAQ server), '
                     'or add --force to close the run.')
            return 1
    if running:
        # The records of the open experiment, before anything changes.
        try:
            with deploy._open(deploy.urllib.request.Request(deploy._url(port, '/api/server-control')), 5) as r:
                directory = deploy.json.loads(r.read(65536).decode('utf-8', 'replace')).get('currentDirectory')
            if directory and os.path.isdir(directory):
                done = subprocess.call([venv_python(), '-X', 'utf8', os.path.join(SERVER, 'scripts', 'backup.py'),
                                        'create', '--dir', directory])
                _give_back(os.path.join(directory, 'backups'), directory)
                say('+' if done == 0 else '!', 'Backup of the open experiment '
                    + ('made' if done == 0 else 'could NOT be made') + f' ({directory})')
        except (OSError, ValueError, AttributeError) as e:
            say('!', f'No backup was made ({e}).')
    if not engine.can_change_versions(root)[0]:
        say('x', f'This account may not write {root}: run this as an administrator'
                 + (' (an elevated Command Prompt).' if WINDOWS else ' (sudo).'))
        return 1
    if _only_root_switches(root, settings):
        return _switch_as_root(engine, root, version, settings)
    try:
        engine.request_switch(root, version, kind=kind, requested_by='the command line')
    except engine.UpdateError as e:
        say('x', str(e))
        return 1
    if args.no_restart:
        say('+', f'WebDAQ {version} will be switched to at the next start of the service.')
        return 0
    if deploy.service('stop', venv_python(), name=name, timeout=120) != 0 and deploy.port_open(port):
        say('x', 'The running server could not be stopped: nothing was switched. '
                 f'{version} will be switched to at the next start of the service.')
        return 1
    if deploy.service('start', venv_python(), name=name) != 0:
        say('!', 'The service did not report a running server yet.')
    return _wait_for_switch(engine, root, version, engine.DEFAULT_HEALTH_TIMEOUT_S + 120)


def _only_root_switches(root, settings) -> bool:
    """Linux, installed with --no-self-update: the program folder is root's,
    so the supervisor (which runs as the server's account) cannot re-point
    `current`. Whoever runs this command as root does it instead."""
    if WINDOWS or not hasattr(os, 'geteuid') or os.geteuid() != 0:
        return False
    try:
        return os.stat(root).st_uid == 0 and settings.get('user') not in (None, 'root')
    except OSError:
        return False


def _switch_as_root(engine, root, version, settings) -> int:
    """Stop, switch, start, look — and switch back when it does not come up."""
    port, name = settings['port'], settings['service']
    deploy.service('stop', venv_python(), name=name, timeout=120)
    try:
        before = engine.switch_now(root, version)
    except (engine.UpdateError, OSError) as e:
        say('x', str(e))
        deploy.service('start', venv_python(), name=name)
        return 1
    deploy.service('start', venv_python(), name=name)
    if deploy.wait_until(lambda: deploy.server_version(port) == version, engine.DEFAULT_HEALTH_TIMEOUT_S, every=2):
        say('+', f'WebDAQ {version} is running. {before} is kept for going back.')
        return 0
    say('x', f'WebDAQ {version} did not come up: going back to {before}.')
    deploy.service('stop', venv_python(), name=name, timeout=60)
    if before:
        engine.switch_now(root, before)
    deploy.service('start', venv_python(), name=name)
    return 1


def update(args) -> int:
    """Install a release from a file, go back, or say which versions are here."""
    engine, root = _engine_and_root()
    if not root:
        kind = engine.kind(REPO)
        say('-', {'checkout': 'This is a git checkout: update it with  git fetch --tags && git checkout <tag> '
                              '&& git submodule update --init , then  setup  and restart the server.',
                  'container': 'This runs in a container: the update is the image of the new version.',
                  }.get(kind, 'This is a release unpacked by hand: unpack the next one in its place. '
                              'Installed with the Windows installer or the Linux package, WebDAQ keeps '
                              'versions next to each other and this command switches between them.'))
        return 0 if args.action == 'status' and not (args.archive or args.go_back) else 2
    here = engine.describe(root)
    if args.go_back:
        if not here['previous']:
            say('x', 'There is no earlier version on this computer to go back to.')
            return 1
        return _switch(engine, root, here['previous'], 'go_back', args)
    if not args.archive:
        say('+', f'In use: {here["current"]}   ({root})')
        say('·', 'Kept for going back: ' + (here['previous'] or 'none'))
        others = [v['version'] for v in here['versions'] if v['version'] not in (here['current'], here['previous'])]
        if others:
            say('·', 'Also unpacked: ' + ', '.join(others))
        if here['pending']:
            say('·', f'Waiting for the next start of the service: a switch to {here["pending"]["to"]}')
        if here['trial']:
            say('·', f'Being decided: whether {here["trial"]["to"]} came up')
        last = here['last']
        if last:
            say('·', f'Last change: {last["result"]}, {last["from"]} -> {last["to"]}, {last["at"]}'
                     + (f' ({last["reason"]})' if last.get('reason') else ''))
        if not here['writable']:
            say('!', f'This account may not write {here["not_writable"]}: run this as an administrator to install.')
        return 0
    archive = os.path.abspath(args.archive)
    sums = args.sums or os.path.join(os.path.dirname(archive), engine.SUMS_NAME)
    signature = args.signature or os.path.join(os.path.dirname(archive), engine.SIGNATURE_NAME)
    try:
        if args.sha256:
            # One checksum given by hand stands for the list (and cannot be signed).
            given = f'{args.sha256.strip().lower()}  {os.path.basename(archive)}\n'.encode()
            checked = engine.check_archive(archive, given, None, keys=[])
        elif os.path.isfile(sums):
            with open(sums, 'rb') as f:
                content = f.read(1024 * 1024)
            mark = None
            if os.path.isfile(signature):
                with open(signature, 'rb') as f:
                    mark = f.read(1024 * 1024)
            checked = engine.check_archive(archive, content, mark)
        else:
            say('x', f'There is no {engine.SUMS_NAME} next to the file: download it from the same release '
                     '(or name it with --sums, or give the checksum with --sha256). Without it nothing '
                     'says that the file is the one that was published.')
            return 1
        say('+', 'Checksum verified' + (' and the list is signed with this installation\'s key'
                                        if checked['trust'] == 'signed' else
                                        ' (the list itself is not signed: it is as trustworthy as where you got it)'))
        manifest = engine.stage(archive, root)
    except engine.UpdateError as e:
        say('x', str(e))
        return 1
    say('+', f'WebDAQ {manifest["version"]} unpacked next to {here["current"]}')
    return _switch(engine, root, manifest['version'], 'update', args)


def installed(args) -> int:
    """What the installers run after copying a version (scripts/webdaq_installed.py)."""
    import webdaq_installed
    if args.log:
        # The installer shows no console: everything said here, and by the
        # commands started from here, goes to a file it can point at.
        try:
            log = open(args.log, 'a', encoding='utf-8', errors='replace')
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
            sys.stdout = sys.stderr = log
        except OSError:
            pass
    return webdaq_installed.configure(args.root, args.version, args.kind, args.home, args.experiments,
                                      port=args.port, lan=args.lan, user=args.user, name=args.name,
                                      service=not args.no_service, start=not args.no_start,
                                      self_update=not args.no_self_update)


def uninstall(args) -> int:
    """What the uninstallers run before deleting the program folder."""
    import webdaq_installed
    engine, root = _engine_and_root()
    root = args.root or root
    if not root:
        say('x', 'This is not an installed package: there is nothing to uninstall here.')
        return 2
    return webdaq_installed.remove(root, purge=args.purge)


def caen(args) -> int:
    """
    Build the CAEN acquisition module on this computer, against CAEN's
    libraries (CAENVMELib, CAENComm, CAENDigitizer), which must be installed
    first and which no release of WebDAQ may contain. Needs a C++ compiler.

    In an installed package the module is built into <root>/local/…, outside
    the versions, so that an update keeps it; build it again after an update
    that says so on the System page.
    """
    source = os.path.join(SERVER, 'native', 'caendaq')
    if not os.path.isfile(os.path.join(source, 'pyproject.toml')):
        say('x', f'The source of the CAEN module is not here ({source}).')
        return 1
    if not _need_environment():
        return 1
    engine, root = _engine_and_root()
    command = [venv_python(), '-m', 'pip', 'install', '--disable-pip-version-check', '--no-deps']
    if root:
        target = engine.local_packages(root, create=True)
        command += ['--upgrade', '--target', target]
    else:
        command += ['--force-reinstall']
    say('·', 'Building the CAEN module (a few minutes)')
    if not run(command + [source], env=engine.compiler_environment()):
        say('x', 'The CAEN module could not be built. It needs a C++ compiler, CMake (pip fetches it '
                 'when this computer is online) and CAEN\'s libraries with their headers.')
        return 1
    environment = dict(os.environ)
    if root:
        environment['PYTHONPATH'] = target + os.pathsep + environment.get('PYTHONPATH', '')
    real = subprocess.run([venv_python(), '-c', 'import caendaq, sys; sys.exit(0 if caendaq.HAS_CAEN else 1)'],
                          env=environment).returncode == 0
    say('+' if real else '!', 'CAEN module built ' + (
        'with CAEN hardware support. Restart the server to use it.' if real else
        'for simulated boards only: CAEN\'s libraries were not found. Install them and run this again.'))
    return 0 if real else 1


def main(argv=None) -> int:
    # A console or a pipe in a legacy code page must not turn a message into
    # a traceback: what it cannot show becomes "?".
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass
    try:
        # An installed package: where its data is, as the installer was told.
        deploy.update_engine().apply_environment(deploy.update_engine().managed_root(REPO))
    except Exception:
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
    v = sub.add_parser('service', help='the service that runs the server: it starts with the computer and is '
                                       'started again if it fails (Windows task, systemd unit)')
    v.add_argument('action', choices=('install', 'uninstall', 'start', 'stop', 'restart', 'status', 'logs',
                                      'remove'),
                   help='uninstall and remove are the same')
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
    v.add_argument('--no-watchdog', action='store_true',
                   help='install: do not end and restart a server that has stopped answering')
    v.add_argument('--lines', type=int, default=50, help='logs: how many lines of the log to show (default 50)')
    v.add_argument('-f', '--follow', action='store_true', help='logs: keep showing what is added')
    v.add_argument('--print', dest='print_only', action='store_true',
                   help='install, on Linux: only show the unit and the commands, change nothing')
    v.set_defaults(run=service)
    d = sub.add_parser('update', help='an installed package: install a release from a file, go back, '
                                      'or say which versions are here')
    d.add_argument('action', nargs='?', default='status', choices=('status',))
    d.add_argument('--from', dest='archive', metavar='FILE', help='the release file for this computer')
    d.add_argument('--sums', metavar='FILE', help='the SHA256SUMS of the same release (default: next to the file)')
    d.add_argument('--signature', metavar='FILE', help='its SHA256SUMS.sig (default: next to the file)')
    d.add_argument('--sha256', metavar='HEX', help='the checksum the file must have, instead of --sums')
    d.add_argument('--go-back', action='store_true', help='switch to the version before the last update')
    d.add_argument('--no-restart', action='store_true', help='switch at the next start of the service')
    d.add_argument('--force', action='store_true', help='also during a run (it is closed)')
    d.set_defaults(run=update)
    # Run by the installers (scripts/webdaq_installed.py), not by people: not in the list.
    i = sub.add_parser('installed')
    i.add_argument('--root', required=True)
    i.add_argument('--version', required=True)
    i.add_argument('--kind', required=True)
    i.add_argument('--home', required=True)
    i.add_argument('--experiments', required=True)
    i.add_argument('--port', type=int, default=deploy.DEFAULT_PORT)
    i.add_argument('--lan', action='store_true')
    i.add_argument('--user')
    i.add_argument('--name', default=deploy.SERVICE_NAME)
    i.add_argument('--no-service', action='store_true')
    i.add_argument('--no-start', action='store_true')
    i.add_argument('--no-self-update', action='store_true')
    i.add_argument('--log')
    i.set_defaults(run=installed)
    n = sub.add_parser('uninstall')
    n.add_argument('--root')
    n.add_argument('--purge', action='store_true')
    n.set_defaults(run=uninstall)
    c = sub.add_parser('caen', help="build the CAEN module against CAEN's libraries, once they are installed")
    c.add_argument('action', choices=('build',))
    c.set_defaults(run=caen)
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
