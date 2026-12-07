# main.py — the DAQ server.
#
# It runs as a service: the systemd unit, the Windows task, the container and
# `standalone.py serve` all start it under the supervisor
# (scripts/webdaq_deploy.py supervise), which starts it again when it fails.
# The pages neither start nor stop it. By hand, on any system (a developer):
#
#     python server/main.py --dir <working directory> [--test] [--port 5001]
#
# --dir pins the server to that experiment. Started with --open or
# --default-dir instead (the service and `serve` do), it can be sent to
# another experiment from Settings → Installation: it then stops cleanly and
# starts again there. See experiment_choice.py and app/services/experiments.py.
#
# It also serves the pages, once they are built (npm run build:static in
# frontend/): one process, one port. See app/routes/ui.py.
import os
import signal
import sys
import logging


_SET_FOR_THIS_DIRECTORY = []     # environment variables _standalone_options set
_STARTED_IN = os.getcwd()        # before any --dir: what relative paths on the command line mean


def _standalone_options(argv):
    """
    The options of the server. They set the working directory and the
    environment, and must do so before the application is imported: importing
    it reads conf/ and opens the hardware.
    """
    import argparse
    parser = argparse.ArgumentParser(
        prog='main.py', description='The WebDAQ server. Without options it runs in the current '
                                    'directory.')
    where = parser.add_mutually_exclusive_group()
    where.add_argument('--dir', metavar='DIRECTORY',
                       help='the working directory of the experiment (created if missing); '
                            'its run database is <DIRECTORY>/app.db and its log <DIRECTORY>/server.log. '
                            'The server stays in it: the page cannot open another experiment')
    where.add_argument('--open', metavar='DIRECTORY',
                       help='start in this experiment and remember it as the one to open; '
                            'another can be opened from Settings, Installation')
    where.add_argument('--default-dir', metavar='DIRECTORY',
                       help='start in the experiment last opened from the page (or with --open); '
                            'in this one where there is none yet. For a service')
    parser.add_argument('--test', action='store_true',
                        help='simulated boards and current module: no hardware is opened')
    parser.add_argument('--demo', action='store_true',
                        help='switch demo mode on for this experiment directory: a simulated board '
                             'and beam current can be added from the pages, and its runs are marked '
                             'as simulated. It stays on until switched off under Settings.')
    parser.add_argument('--port', type=int, help='port to listen on (default 5001)')
    parser.add_argument('--host', help='address to listen on (default: every address)')
    parser.add_argument('--log', metavar='FILE', help='also write the log to this file')
    parser.add_argument('--force', action='store_true',
                        help='replace a server that is already running, even during a run')
    options = parser.parse_args(argv)

    # Which experiment: experiment_choice.py (standard library only — nothing
    # of the application may be imported yet).
    import experiment_choice
    start = experiment_choice.starting_directory(pinned=options.dir, opened=options.open,
                                                 default=options.default_dir)
    options.start = start
    # A run database named from outside does not follow the directory, so the
    # experiment cannot be changed by changing directory.
    options.database_from_outside = bool(os.environ.get('DATABASE_URL'))
    if start:
        directory = start['directory']
        if start['fell_back']:
            print(f"WARNING: the experiment that was open last, {start['fell_back']}, is not there "
                  f"(a disk that is not mounted?). Starting in {directory} instead.", file=sys.stderr)
        for sub in ('conf', 'calib', 'data'):
            os.makedirs(os.path.join(directory, sub), exist_ok=True)
        os.chdir(directory)
        # What is set here is taken away again before the server restarts in
        # another experiment (_restart_elsewhere): it belongs to this directory.
        for name, value in (('DATABASE_URL', 'sqlite:///' + os.path.join(directory, 'app.db')),
                            ('WEBDAQ_LOG_FILE', os.path.join(directory, 'server.log'))):
            if not os.environ.get(name):
                os.environ[name] = value
                _SET_FOR_THIS_DIRECTORY.append(name)
    if options.test:
        os.environ['TEST_FLAG'] = 'True'
    if options.demo:
        # A property of the experiment directory, not of this process
        # (app/services/demo.py): written before anything of the application
        # reads conf/, and found again at the next start without the option.
        os.makedirs('conf', exist_ok=True)
        with open(os.path.join('conf', 'demo.json.tmp'), 'w', encoding='utf-8') as f:
            f.write('{\n    "enabled": true\n}\n')
        os.replace(os.path.join('conf', 'demo.json.tmp'), os.path.join('conf', 'demo.json'))
    if options.port:
        os.environ['WEBDAQ_PORT'] = str(options.port)
    if options.host:
        os.environ['WEBDAQ_HOST'] = options.host
    if options.log:
        os.environ['WEBDAQ_LOG_FILE'] = os.path.abspath(options.log)
    return options


def _demo_directory() -> bool:
    """Whether the working directory is an experiment in demo mode
    (conf/demo.json, app/services/demo.py), read without the application."""
    try:
        import json
        with open(os.path.join('conf', 'demo.json'), 'r', encoding='utf-8-sig') as f:
            stored = json.load(f)
        return isinstance(stored, dict) and stored.get('enabled') is True
    except (OSError, ValueError):
        return False


# Before anything else: creating the app opens the digitizers and the
# picoammeter, so a second launch has already reached into a running
# acquisition by the time waitress discovers the port is taken. The check has
# to happen above these imports, not in __main__ below, because `app =
# create_app()` runs at import time.
if __name__ == '__main__':
    # First, before anything of the application is imported: importing it
    # reads the configuration, and with it where the run database is.
    _options = _standalone_options(sys.argv[1:])

    from app.utils.console import tolerant_output
    tolerant_output()

    if os.name == 'nt' and not sys.flags.utf8_mode:
        # On Windows a text file is written in the console's legacy encoding
        # unless Python is told otherwise, and a note or a setting with a
        # character outside it would fail to be saved. scripts/standalone.py
        # starts the server in UTF-8 mode; started by hand, say how.
        print("WARNING: start the server with  python -X utf8 server\\main.py ...  (or with "
              "scripts\\standalone.py serve): without UTF-8 mode, text outside the Windows "
              "code page cannot be saved.", file=sys.stderr)

    from app.utils.single_instance import ensure_sole_instance

    # A backend left behind by a crash or a restart is cleaned up here rather
    # than being reported to the operator as a problem to go and solve: the
    # people who start this server are running an experiment, not maintaining
    # it. Only a run in progress, or a port held by something that is not ours,
    # still stops the launch.
    _force = (os.environ.get('WEBDAQ_FORCE_RESTART', '').lower() in ('1', 'true', 'yes')
              or _options.force)
    # With simulated hardware (--test, TEST_FLAG) this server shares no
    # digitizer with any other: it neither looks for the installation's
    # running server nor registers as it. Only its own port is its concern.
    # The same goes for an experiment directory in demo mode (--demo, or
    # switched on from its pages earlier): it opens no digitizer, and trying
    # the program must never stop the server that is taking the data.
    _simulated = (str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')
                  or _demo_directory())
    _conflict = ensure_sole_instance(port=int(os.environ.get('WEBDAQ_PORT') or 5001), force=_force,
                                     **({'pid_file': None} if _simulated else {}))
    if _conflict:
        print(f"Cannot start the WebDAQ backend.\n\n{_conflict}", file=sys.stderr)
        sys.exit(1)

from waitress import serve
from app import create_app, db
from app.models.user import User
from app.models.run_metadata import RunMetadata

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

if __name__ == '__main__' and os.environ.get('WEBDAQ_LOG_FILE'):
    # The server keeps its own log. Rolled over, so a long campaign cannot
    # fill the disk.
    from logging.handlers import RotatingFileHandler
    try:
        _log_file = RotatingFileHandler(os.environ['WEBDAQ_LOG_FILE'], maxBytes=32 * 1024 * 1024,
                                        backupCount=3, encoding='utf-8')
        _log_file.setFormatter(logging.Formatter('%(asctime)s %(levelname)s:%(name)s:%(message)s'))
        logging.getLogger().addHandler(_log_file)
    except OSError as e:
        logger.warning(f"Could not write the log to {os.environ['WEBDAQ_LOG_FILE']}: {e}")

app = create_app()


def ensure_schema_current(flask_app) -> None:
    """
    Bring the database schema up to date with the code before serving.

    The server is often run from a working directory that holds its own app.db
    (and its own conf/, data/, calib/), while the code — and therefore the
    models — come from the repository. Upgrading only the repository's database
    then leaves the one actually in use behind, and every request touching the
    missing columns fails with "no such column" *after* the acquisition has
    already started, which is a confusing half-broken state.

    Alembic upgrades are idempotent, so running this on every start is cheap and
    makes the schema follow the code automatically. The migrations directory is
    taken from next to this file, not the working directory, so the revisions
    applied always match the models being imported.

    Set WEBDAQ_SKIP_DB_UPGRADE=1 to opt out (e.g. for a shared database managed
    elsewhere).
    """
    if os.getenv("WEBDAQ_SKIP_DB_UPGRADE", "").strip().lower() in ("1", "true", "yes"):
        logger.info("Skipping the database schema check (WEBDAQ_SKIP_DB_UPGRADE set)")
        return

    from app.utils.db_repair import repair_database

    migrations_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations")
    if not os.path.isdir(migrations_dir):
        logger.warning(f"No migrations directory at {migrations_dir} — skipping schema check")
        return

    database = flask_app.config.get("SQLALCHEMY_DATABASE_URI", "?")

    # Alembic's env.py applies the logging configuration from alembic.ini, which
    # sets the root logger to WARN. In-process that would silence the server's
    # own INFO logging for the rest of the run, so put logging back afterwards.
    root_logger = logging.getLogger()
    saved_level = root_logger.level
    saved_handlers = root_logger.handlers[:]

    failure = None
    actions = []
    try:
        # Upgrades, and repairs what an upgrade cannot: an unreadable file, a
        # pre-migration or half-created database, a revision stamp out of step
        # with the tables (see app/utils/db_repair.py).
        actions = repair_database(flask_app, migrations_dir)
    except Exception as e:
        failure = e
    finally:
        root_logger.handlers[:] = saved_handlers
        root_logger.setLevel(saved_level)

    # Reported only after logging has been restored — otherwise these messages
    # would be swallowed by the configuration Alembic just applied.
    if failure is None:
        for action in actions:
            logger.warning(f"Database repaired: {action}")
        logger.info(f"Database schema is up to date ({database})")
        return

    # Do not abort: the acquisition itself does not need the database, and
    # refusing to start would be worse during a shift. But say loudly what broke
    # and how to fix it, because run metadata will not be recorded.
    logger.error(
        "\n"
        "  ┌──────────────────────────────────────────────────────────────┐\n"
        "  │ DATABASE SCHEMA IS OUT OF DATE                               │\n"
        "  └──────────────────────────────────────────────────────────────┘\n"
        f"  Database : {database}\n"
        f"  Reason   : {failure}\n"
        "  Runs will start, but their metadata will NOT be recorded and the\n"
        "  Logbook and Data pages will fail.\n"
        "  Fix it with:\n"
        f"      flask --app {os.path.dirname(os.path.abspath(__file__))}/app:create_app "
        f"db upgrade --directory {migrations_dir}\n")


# NOTE: deliberately NOT called at import time. `flask --app main.py db ...`
# imports this module, so doing the upgrade here would fire in the middle of the
# very commands meant to manage the database — including scripts/check_db.sh,
# which drives its own upgrade/stamp against a different migrations directory.
# It is invoked from __main__ instead, so it only runs when actually serving.

# Store app reference for use in background threads (e.g., auto-restart)
from app.routes.experiment import set_flask_app
set_flask_app(app)

@app.cli.command("create-user")
def create_user():
    """Create a new account (see also scripts/users.py, which does not open the hardware)."""
    import getpass
    from app.services import accounts

    username = input("Enter username: ")
    password = getpass.getpass("Enter password: ")
    role = 'admin' if accounts.setup_required() else 'operator'
    try:
        user = accounts.create(username, password, role=role)
    except accounts.AccountError as e:
        raise SystemExit(f"✗ {e}")
    print(f"User {user.username} created successfully ({user.role}).")

@app.shell_context_processor
def make_shell_context():
    return {'db': db, 'User': User, 'RunMetadata': RunMetadata}

def _stop_slow_control():
    from app.services import slow_control
    if slow_control._manager is not None:
        slow_control._manager.stop()


def _stop_current_monitors():
    from app.routes.current import monitors
    monitors.shutdown()


def _stop_backups():
    from app.services import backup
    backup.stop_automatic()
    # A backup being written is let finish (it writes to a temporary name and
    # renames at the end), for a while: a stop is never held up for long.
    thread = getattr(backup, '_thread', None)
    if thread is not None and thread.is_alive():
        thread.join(timeout=30)


def _stop_update_checks():
    from app.services import update_install, updates
    updates.stop()
    update_install.stop()


def cleanup_on_shutdown(signum=None, frame=None):
    """
    Clean shutdown handler for CTRL+C (SIGINT) and SIGTERM.
    Stops acquisition, background threads and hardware connections gracefully.
    
    Args:
        signum: Signal number (unused but required by signal handler interface)
        frame: Current stack frame (unused but required by signal handler interface)
    """
    logger.info(f"Received signal {signum}, initiating clean shutdown...")
    # frame parameter is unused but required by signal handler interface
    _ = frame
    
    try:
        # Import here to avoid circular imports
        from app.services.daq_manager import get_daq_manager
        from app.services.spy_manager import get_spy_manager
        
        # Get manager instances if they exist
        try:
            daq_mgr = get_daq_manager()
            # Not alongside a start or stop under way (they finish first);
            # the shutdown goes on regardless after a while. A restart asked
            # from the page already holds the lock (a plain Lock: taking it
            # again would wait the whole timeout).
            locked = False if _caller_holds_run_lock else daq_mgr.run_lock.acquire(timeout=30)

            # In the order of a Stop: the board monitor (it would take the
            # stopping boards for failed ones and restart the run), the spy,
            # then the acquisition.
            try:
                daq_mgr.stop_board_monitoring()
            except Exception as e:
                logger.debug(f"board monitoring stop: {e}")
            try:
                get_spy_manager().stop_spy()
            except Exception as e:
                logger.debug(f"spy stop: {e}")
            try:
                from app.services.caen_acquisition import get_caen_acquisition
                logger.info("Stopping acquisition...")
                get_caen_acquisition().stop()
            except Exception as e:
                logger.debug(f"acquisition stop: {e}")

            # A run cut short by the shutdown gets its end time and moves the
            # run number on, so the next Start does not land on it.
            if daq_mgr.is_running():
                try:
                    with app.app_context():
                        daq_mgr.end_interrupted_run('a shutdown of the DAQ server')
                except Exception as e:
                    logger.error(f"Could not close the interrupted run: {e}")
                    daq_mgr.set_running_state(False)

            # Cleanup digitizer connections
            logger.info("Cleaning up digitizer connections...")
            daq_mgr.cleanup()
            if locked:
                daq_mgr.run_lock.release()

        except Exception as e:
            logger.warning(f"Error during DAQ cleanup: {e}")
        
        # Stop the alert watcher
        try:
            from app.services.alerting import get_alert_manager
            get_alert_manager().stop()
        except Exception as e:
            logger.debug(f"alert watcher stop: {e}")

        # The built-in store of rates and trends: close its port and write
        # what is still queued. After the acquisition, whose last rates it takes.
        try:
            from app.services import metrics as _metrics
            _metrics.stop()
        except Exception as e:
            logger.debug(f"metric store stop: {e}")

        # The other threads that read devices or write files: slow control,
        # the extra current monitors, the automatic backups, the update checks.
        # Stopped here, before anything of this process is closed, so that none
        # of them writes into a file descriptor reused by the next server (a
        # restart into another experiment replaces this process) or into the
        # directory it changes to.
        for name, stop in (('slow control', _stop_slow_control),
                           ('current monitors', _stop_current_monitors),
                           ('automatic backups', _stop_backups),
                           ('update checks', _stop_update_checks)):
            try:
                stop()
            except Exception as e:
                logger.debug(f"{name} stop: {e}")

        # Stop tetramm current acquisition and close socket
        try:
            from app.routes.current import controller
            if controller and controller.is_connected():
                logger.info("Stopping TetrAMM controller...")
                controller.disconnect()  # This calls stop_acquisition() and closes socket
        except (ImportError, AttributeError, Exception) as e:
            logger.debug(f"No TetrAMM controller to cleanup or error: {e}")
        
        logger.info("Clean shutdown completed")

        # In the audit trail too, next to who did what before it stopped.
        try:
            from app.services import audit as _audit
            _audit.record_server_event('server.stop', 'Server stopped',
                                       signal=None if signum is None else str(signum))
        except Exception as e:
            logger.debug(f"audit, server stop: {e}")

    except Exception as e:
        logger.error(f"Error during cleanup: {e}")

    _remove_pid_file()
    try:
        # This server's control token (utils/control_token.py) ends with it.
        from app.utils import control_token
        control_token.stop()
    except Exception as e:
        logger.debug(f"control token: {e}")
    if _restart_after_cleanup is not None:
        # Asked to open another experiment: everything above has closed this
        # one; now become the server of the other (it does not return).
        try:
            _restart_after_cleanup()
        except Exception as e:
            logger.error(f"The server could not start itself again in the other experiment: {e}")
            os._exit(1)      # a service manager starts it again, in the experiment chosen
    # Exit: 0 for a stop that was asked for, otherwise what went wrong.
    os._exit(_exit_code)


# ---------------------------------------------------------------------------
# Opening another experiment (Settings → Installation).
#
# Not done inside this process. Where the experiment is, is everywhere in it:
# the run database's address is read when config.py is imported and the engine
# bound to it; the route modules hold what they loaded from conf/ when they
# were imported (the board list and its open digitizers, the current module's
# controller, the histogram dashboard, the statistics and alert watchers, the
# ELOG and Grafana clients); the log handler has the old server.log open; the
# backup thread was given the old database's path. Re-pointing each of them
# would be a second, rarely exercised way of starting the server, and anything
# missed would write one experiment's data into another's records. So the
# server does what an operator would: it stops cleanly and starts again in the
# other directory — the one start-up path there is.
# ---------------------------------------------------------------------------
_restart_after_cleanup = None


def _how_to_restart(options):
    """
    (function, None) where this server can restart itself in another
    experiment, or (None, why not) — a word the page turns into a sentence
    (app/services/experiments.py PINNED).
    """
    import experiment_choice
    start = getattr(options, 'start', None)
    if start is None:
        # Started by hand where it stands, without naming a directory.
        return None, 'no_directory'
    if start['how'] == 'dir':
        return None, 'pinned'
    if options.database_from_outside:
        return None, 'database'

    if os.environ.get(experiment_choice.SUPERVISED_ENV):
        # Something restarts this server when it exits with the code that asks
        # for it (standalone.py serve, the Windows task's supervisor).
        def by_exiting():
            os._exit(experiment_choice.RESTART_EXIT_CODE)
        return by_exiting, None

    if os.name != 'posix':
        # Windows cannot replace a running process by another, and nothing is
        # there to start a new one.
        return None, 'unsupervised'

    def by_replacing_itself():
        # The same process number, so whatever started this server — systemd,
        # a container, a terminal — is still looking at its server.
        arguments = experiment_choice.restart_arguments(list(sys.orig_argv))
        for name in _SET_FOR_THIS_DIRECTORY:
            os.environ.pop(name, None)
        # A relative path on the command line (the script, a directory) means
        # what it meant when this server was started.
        os.chdir(_STARTED_IN)
        logging.shutdown()
        # Nothing of this experiment may stay open in the next one: the
        # listening socket, a library's handle on a digitizer.
        try:
            os.closerange(3, 4096)
        except OSError:
            pass
        os.execv(sys.executable, arguments)
    return by_replacing_itself, None


_caller_holds_run_lock = False   # set by the restarts below: their route holds the run lock


def restart_here():
    """Stop as Ctrl+C would — a run in progress is closed properly — then exit
    with the code that asks the supervisor to start the server again
    ("Restart server" on the System page). Called from a thread of its own,
    and only where something will start it again (utils/supervision.py)."""
    global _restart_after_cleanup, _caller_holds_run_lock
    _caller_holds_run_lock = True
    import experiment_choice

    def by_exiting():
        os._exit(experiment_choice.RESTART_EXIT_CODE)
    _restart_after_cleanup = by_exiting
    cleanup_on_shutdown()


def restart_for_update():
    """Stop as Ctrl+C would, then exit asking the supervisor to start the
    server again: it switches to the version that was asked for first
    (app/services/update_install.py, server/update_engine.py). Unlike opening
    another experiment this needs no choice of directory, so a server tied to
    one experiment (--dir) can do it too."""
    global _restart_after_cleanup, _caller_holds_run_lock
    _caller_holds_run_lock = True
    import experiment_choice
    _restart_after_cleanup = lambda: os._exit(experiment_choice.RESTART_EXIT_CODE)
    cleanup_on_shutdown()


def restart_in_chosen_experiment():
    """Stop as Ctrl+C would, then start again in the experiment that
    experiment_choice says is open. Called from a thread of its own."""
    global _restart_after_cleanup, _caller_holds_run_lock
    restart, _ = _how_to_restart(_options)
    if restart is None:
        raise RuntimeError('this server cannot restart itself')
    _caller_holds_run_lock = True
    _restart_after_cleanup = restart
    cleanup_on_shutdown()


# ---------------------------------------------------------------------------
# Robustness: never orphan the backend, and be easy to kill if left dangling.
# ---------------------------------------------------------------------------

# PID file so a stray backend is trivial to find/kill (scripts/kill-server.sh),
# and so the guard at the top of this file can tell whether one is already up.
# Removing it is ownership-checked: see app/utils/single_instance.py.
from app.utils.single_instance import (
    remove_pid_file as _remove_pid_file,
    write_pid_file as _write_pid_file,
)


_console_handler = None      # kept: Windows calls it for as long as the process lives
_exit_code = 0               # what cleanup_on_shutdown exits with: 0 for a stop that was asked for


def _in_session_zero() -> bool:
    """Windows: whether this process runs in session 0, where services and
    tasks started with the computer run and nobody is logged in."""
    try:
        import ctypes
        from ctypes import wintypes
        session = wintypes.DWORD()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
            return session.value == 0
    except Exception:
        pass
    return False


def _windows_console() -> None:
    """
    Two things a Windows console does to a program that logs to it.

    Closing the window, logging off or shutting down ends the process without
    Python hearing of it: the run in progress would be left open. Windows does
    announce it, and waits a few seconds — long enough to stop the run.

    And a click in the window ("QuickEdit" selection) freezes every thread that
    writes to it until Enter is pressed: a stray click would stop the server
    answering, in the middle of a run. Selecting by mouse is switched off for
    this window (the menu's Edit → Mark still works).
    """
    global _console_handler
    if os.name != 'nt':
        return
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
        def handler(event):
            # 2 the window is closed, 5 logoff, 6 shutdown. (0 and 1, Ctrl+C
            # and Ctrl+Break, are Python's signals above.)
            if event == 5 and _in_session_zero():
                # Started with the computer (the scheduled task), not by the
                # person logging off: Windows tells such processes about every
                # logoff of anyone, and the server must carry on taking data.
                return True
            if event in (2, 5, 6):
                cleanup_on_shutdown(event)
                return True
            return False

        _console_handler = handler
        kernel32.SetConsoleCtrlHandler(handler, True)

        ENABLE_QUICK_EDIT_MODE, ENABLE_EXTENDED_FLAGS = 0x0040, 0x0080
        console_input = kernel32.GetStdHandle(-10)
        mode = wintypes.DWORD()
        if kernel32.GetConsoleMode(console_input, ctypes.byref(mode)):
            kernel32.SetConsoleMode(console_input, (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS)
    except Exception as e:
        logger.debug(f"Console set-up skipped: {e}")


if __name__ == '__main__':
    # Only when we are the ones serving: see the note next to the definition.
    ensure_schema_current(app)
    try:
        from app.services.calibration import migrate_bin_centre_calibrations
        migrate_bin_centre_calibrations()
    except Exception as e:
        logger.error(f"Calibrations made before WebDAQ 5.0 could not be checked: {e}")

    # A run the last server did not get to stop (it was killed, the computer
    # lost power) is closed now, and the run number moved on.
    try:
        from app.services.daq_manager import get_daq_manager
        with app.app_context():
            get_daq_manager().close_run_left_open()
    except Exception as e:
        logger.error(f"A run left open by the last server could not be closed: {e}")
    # And what else a stop or a start cut short can leave half done (a charge
    # or a record not stored, a run directory with no record, a metadata.json
    # cut short, a backup's temporary files): services/crash_recovery.py.
    try:
        from app.services import crash_recovery
        from app.services.daq_manager import get_daq_manager
        with app.app_context():
            crash_recovery.repair_after_start(get_daq_manager())
    except Exception as e:
        logger.error(f"What the last server left half done could not be checked: {e}")

    # Register signal handlers for clean shutdown
    signal.signal(signal.SIGINT, cleanup_on_shutdown)   # CTRL+C
    signal.signal(signal.SIGTERM, cleanup_on_shutdown)  # Termination signal
    if hasattr(signal, 'SIGBREAK'):
        signal.signal(signal.SIGBREAK, cleanup_on_shutdown)   # Windows: Ctrl+Break
    _windows_console()

    # The clean stop that this computer can ask for with the control token
    # (routes/ui.py): `standalone.py stop`, the service being stopped.
    from app.routes import ui as _ui
    _ui.shutdown = cleanup_on_shutdown

    # And sent to another experiment (routes/experiments.py), where the way it
    # was started allows that.
    from app.services import experiments as _experiments
    _restart, _why_not = _how_to_restart(_options)
    _experiments.configure(restart=restart_in_chosen_experiment if _restart else None,
                           pinned=_why_not)
    try:
        _experiments.remember_current()
    except Exception as e:
        logger.warning(f"The list of experiments could not be updated: {e}")

    # And restarted from the System page, where something starts it again
    # after it exits (the supervisor of the service, of serve, of the container).
    from app.services import server_restart as _server_restart
    from app.utils import supervision as _supervision
    _server_restart.configure(restart_here if _supervision.restarted_when_it_exits() else None)

    # And by this computer without a session: a script, a service manager or
    # the Task Scheduler shows the token written here (`standalone.py stop`).
    # On Windows that is their only way to stop it that closes a run.
    from app.utils import control_token as _control_token
    _control_token.start(int(os.environ.get('WEBDAQ_PORT') or 5001), os.environ.get('WEBDAQ_HOST'))

    if not _simulated:
        _write_pid_file()

    # Watch what the alert rules ask to be watched (beam current, Graphite values,
    # boards that stop producing data). Started here rather than in create_app so
    # that importing the app — tests, `flask` commands — measures nothing.
    try:
        from app.services.alerting import get_alert_manager
        get_alert_manager().start()
    except Exception as e:
        logger.error(f"Could not start the alert watcher: {e}")

    # Where the rates and trends are kept (services/metrics.py). With the
    # built-in store this opens the port on which it takes Graphite lines, so
    # that the acquisition has somewhere to send its rates. Here and not in
    # create_app, so that tests and terminal commands open no port; and a port
    # that is taken is said, not a reason not to start.
    try:
        from app.services import metrics as _metrics
        _metrics.start()
        _listener = _metrics.listener_status()
        if _listener.get('enabled') and not _listener.get('listening'):
            logger.warning(f"Built-in metric store: {_listener.get('error') or 'the listener did not start'}")
    except Exception as e:
        logger.error(f"Could not start the built-in metric store: {e}")

    # Slow control (services/slow_control.py): each gauge and pump read on its
    # own thread. Here, so that tests and terminal commands open no port.
    try:
        from app.services import slow_control as _slow_control
        _slow_control.start()
    except Exception as e:
        logger.error(f"Could not start slow control: {e}")

    # A backup of the experiment's records now and once a day (services/backup.py).
    # In its own thread, and never a reason not to start.
    try:
        from app.services import backup as _backup
        _backup.start_automatic(database=_backup.database_path(app.config.get('SQLALCHEMY_DATABASE_URI')))
    except Exception as e:
        logger.error(f"Could not start the automatic backups: {e}")

    # Once a day, whether a newer release exists (services/updates.py): a
    # setting of the installation, and never more than a question.
    try:
        from app.services import updates as _updates
        _updates.start()
    except Exception as e:
        logger.debug(f"update check not started: {e}")
    # Installing one (services/update_install.py): only ever when an
    # administrator asked, now or for a chosen time; and only where what
    # started this server restarts it.
    try:
        import experiment_choice as _choice
        from app.services import update_install as _update_install
        from app.services import backup as _backup_for_update
        _update_install.configure(restart=restart_for_update if os.environ.get(_choice.SUPERVISED_ENV) else None)
        _update_install.start(database=_backup_for_update.database_path(app.config.get('SQLALCHEMY_DATABASE_URI')))
    except Exception as e:
        logger.debug(f"update installer not started: {e}")

    logger.info(f"Starting WebDAQ server (pid {os.getpid()}) on port {os.environ.get('WEBDAQ_PORT') or 5001}...")
    # The audit trail starts each session of the server with where it ran.
    try:
        from app.services import audit as _audit
        _audit.record_server_event('server.start', f'Server started in {os.getcwd()}',
                                   directory=os.getcwd(), pid=os.getpid())
    except Exception as e:
        logger.debug(f"audit, server start: {e}")
    logger.info("Press CTRL+C for clean shutdown")

    try:
        # WEBDAQ_HOST / WEBDAQ_PORT: where to listen (every address, port 5001).
        serve(app, host=os.environ.get('WEBDAQ_HOST') or '0.0.0.0',
              port=int(os.environ.get('WEBDAQ_PORT') or 5001), threads=10)
    except KeyboardInterrupt:
        cleanup_on_shutdown(signal.SIGINT)
    except Exception as e:
        # Could not serve at all (the address is not there yet, the port is
        # refused). Not a stop someone asked for: say so with the exit code, so
        # that a service manager or the supervisor tries again.
        logger.error(f"Server error: {e}")
        _exit_code = 1
        cleanup_on_shutdown()
