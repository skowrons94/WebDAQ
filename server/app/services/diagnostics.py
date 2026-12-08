"""
Diagnostics — one page that says what is wrong, for a laboratory with nobody
next door to ask.

Every line of the System page is one *item*:

    {'id', 'group', 'title', 'status', 'summary', 'advice', 'details', 'action'}

`status` is 'ok' (green), 'warn' (amber), 'bad' (red) or 'unknown' — said
whenever something cannot be checked, never guessed at. `summary` is what was
found, `advice` one sentence on what to do about it.

This is not a second health system. The state of the acquisition and of the
instruments — the boards, the beam-current monitor, the run statistics, where
rates and trends are kept — is what services/recovery.py reports, shown here
with the recovery action it offers. What this module adds is everything
recovery.py has no button for: the installation (version, modules, how the
server was started), the disk and its forecast, the databases, the backups,
the clocks, the update check and what the server log has been complaining
about.

Two ways in:

    report(...)            inside the running server (routes/diagnostics.py)
    report(live=False)     from a terminal, when the server will not start
                           (`standalone.py support-bundle`): everything that
                           needs the running acquisition is 'unknown' and says
                           why.

Nothing here contacts anything outside the laboratory. The only network
question is the one recovery.py already asks: whether the experiment's own
Graphite server answers, where it uses one.

Imports are from the standard library; the rest of the application is
imported inside the checks that need it, each of which fails alone.
"""

import logging
import os
import platform
import re
import shutil
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

OK, WARN, BAD, UNKNOWN = 'ok', 'warn', 'bad', 'unknown'
_WORSE = {OK: 0, UNKNOWN: 0, WARN: 1, BAD: 2}

# The groups, in the order the page shows them.
GROUPS = (
    ('acquisition', 'Acquisition and instruments'),
    ('storage', 'Disk, database and backups'),
    ('installation', 'This installation'),
    ('log', 'Server log'),
)

# When this process started (the module is imported with the application).
STARTED_AT = time.time()

_SERVER_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SETTINGS_FILE = os.path.join('conf', 'diagnostics.json')
# Amber below this much free space on the disk of the data; red below a
# quarter of it. A setting of the experiment (the System page).
DEFAULT_DISK_WARNING_GB = 20.0
MIN_DISK_WARNING_GB, MAX_DISK_WARNING_GB = 0.1, 100000.0
# The forecast: amber when the disk fills within a week at the rate of the
# last runs, red within a day.
FORECAST_WARN_DAYS, FORECAST_BAD_DAYS = 7.0, 1.0
FORECAST_RUNS = 10
FORECAST_WINDOW_S = 30 * 86400
# Clocks: the DAQ computer against the browser that asks.
CLOCK_WARN_S, CLOCK_BAD_S = 30.0, 300.0
# The log: how much of its end is read, and how many different messages shown.
LOG_TAIL_BYTES = 512 * 1024
LOG_GROUPS = 30
LOG_RECENT_S = 3600


class DiagnosticsError(ValueError):
    """A request about the diagnostics that cannot be carried out."""


def item(ident: str, group: str, title: str, status: str, summary: str, advice: str = '',
         details: Optional[Dict[str, Any]] = None, admin: Optional[Dict[str, Any]] = None,
         action: Optional[Dict[str, Any]] = None, **more) -> Dict[str, Any]:
    """One line of the page. `admin`: details shown to administrators only
    (paths, addresses)."""
    return {'id': ident, 'group': group, 'title': title, 'status': status, 'summary': summary,
            'advice': advice, 'details': dict(details or {}), 'admin': dict(admin or {}),
            'action': action, **more}


def worst(statuses: Sequence[str]) -> str:
    """Red if anything is red, amber if anything is amber, else green.
    'unknown' is said on its line; it does not colour the whole."""
    level = max((_WORSE.get(s, 0) for s in statuses), default=0)
    return {0: OK, 1: WARN, 2: BAD}[level]


def human_bytes(n: Optional[float]) -> str:
    if n is None:
        return 'unknown'
    n = float(n)
    for unit in ('B', 'kB', 'MB', 'GB', 'TB'):
        if abs(n) < 1024 or unit == 'TB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024
    return ''


def human_age(seconds: Optional[float]) -> str:
    if seconds is None:
        return 'unknown'
    seconds = max(0.0, float(seconds))
    if seconds < 90:
        return f'{seconds:.0f} seconds'
    if seconds < 90 * 60:
        return f'{seconds / 60:.0f} minutes'
    if seconds < 48 * 3600:
        return f'{seconds / 3600:.0f} hours'
    return f'{seconds / 86400:.0f} days'


def _iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _test_flag() -> bool:
    return str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')


# ── Settings ─────────────────────────────────────────────────────────────────

def load_settings(directory: str = '.') -> Dict[str, Any]:
    from ..utils import conf_files
    stored = conf_files.load_json(os.path.join(directory, SETTINGS_FILE), {}, what='the disk warning setting')
    value = stored.get('disk_warning_gb') if isinstance(stored, dict) else None
    try:
        value = float(value)
        if isinstance(stored.get('disk_warning_gb'), bool) or not (
                MIN_DISK_WARNING_GB <= value <= MAX_DISK_WARNING_GB):
            raise ValueError
    except (TypeError, ValueError):
        value = DEFAULT_DISK_WARNING_GB
    return {'disk_warning_gb': value}


def save_settings(change: Any, directory: str = '.') -> Dict[str, Any]:
    """Body: {"disk_warning_gb": 20}."""
    if not isinstance(change, dict) or 'disk_warning_gb' not in change:
        raise DiagnosticsError('Give disk_warning_gb: the free space, in GB, below which the disk is a warning.')
    value = change['disk_warning_gb']
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise DiagnosticsError('disk_warning_gb is a number of gigabytes.')
    if not MIN_DISK_WARNING_GB <= float(value) <= MAX_DISK_WARNING_GB:
        raise DiagnosticsError(f'disk_warning_gb is between {MIN_DISK_WARNING_GB:g} and '
                               f'{MAX_DISK_WARNING_GB:g} GB.')
    settings = {'disk_warning_gb': float(value)}
    from ..utils import conf_files
    conf_files.save_json(os.path.join(directory, SETTINGS_FILE), settings, indent=4)
    forget()
    return settings


# ── The installation ─────────────────────────────────────────────────────────

def webdaq_version(live: bool = True) -> str:
    if live:
        try:
            from . import updates
            return updates.running_version()
        except Exception as e:
            logger.debug(f'diagnostics: version: {e}')
    try:
        import webdaq_version
        return webdaq_version.version()
    except Exception:
        return 'unknown'


def check_version(live: bool = True) -> Dict[str, Any]:
    version = webdaq_version(live)
    details = {'WebDAQ': version, 'Python': platform.python_version(),
               'Operating system': platform.platform()}
    admin = {'Python interpreter': sys.executable, 'Installed in': os.path.dirname(_SERVER_DIR)}
    try:
        # How it was installed decides how it is updated (Settings, Updates).
        import update_engine
        details['Installed as'] = {'managed': 'an installed package (it updates itself)',
                                   'container': 'a container image', 'checkout': 'a git checkout',
                                   'unpacked': 'an archive unpacked by hand'}[update_engine.kind()]
    except Exception:
        pass
    if version == 'unknown':
        return item('version', 'installation', 'Version', WARN,
                    f'The version of WebDAQ is not known. Python {platform.python_version()}.',
                    'Not a problem for taking data, but say which release or commit was installed when '
                    'asking for help.', details, admin)
    return item('version', 'installation', 'Version', OK,
                f'WebDAQ {version}, Python {platform.python_version()}, {platform.system() or "unknown system"}.',
                '', details, admin)


def _simulated_only(live: bool) -> bool:
    """Whether this experiment opens no real board at all (test or demo mode)."""
    if _test_flag():
        return True
    try:
        from . import demo
        return bool(demo.enabled())
    except Exception:
        return False


def check_plugins() -> List[Dict[str, Any]]:
    """A laboratory's own drivers, current modules and slow-control drivers: which
    were loaded, and which could not be — with the reason, since the person
    who installed one otherwise only sees that it is not offered. Also a
    board whose driver is not there: it cannot take data."""
    from ..readers.current import registry as current_modules
    from ..readers.slow_control import registry as slow_control_drivers
    from ..boards.drivers import registry as daq_drivers
    drivers = daq_drivers.drivers()
    modules = current_modules.modules()
    gauges = slow_control_drivers.listing()
    broken = [(f'digitizer driver "{i.key}"', i) for i in drivers if not i.available] + \
             [(f'current module "{i.key}"', i) for i in modules if not i.available] + \
             [(f'slow-control driver "{i.key}"', i) for i in gauges if not i.available]
    added = [f'{i.label} (driver, version {i.version or "?"})' for i in drivers if i.available and not i.builtin] + \
            [f'{i.label} (current module)' for i in modules if i.available and not i.builtin] + \
            [f'{i.label} (slow-control driver)' for i in gauges if i.available and not i.builtin]
    orphans = []
    try:
        from . import recovery
        orphans = [b for b in recovery._daq().get_boards() if daq_drivers.driver_for(b) is None]
    except Exception:
        pass
    details = {'Added': ', '.join(added) or 'none'}
    admin = {'Driver files': daq_drivers.plugins_dir(), 'Current-module files': current_modules.plugins_dir(),
             'Slow-control driver files': slow_control_drivers.plugins_dir()}
    for what, info in broken:
        details[f'Not loaded: {what}'] = f'{info.error} (from {info.source})'
    if orphans:
        ids = ', '.join(str(b.get('id')) for b in orphans)
        return [item('plugins', 'installation', 'Plug-ins', BAD,
                     f'Board {ids} needs a driver that is not installed: a run cannot start.',
                     'Install the driver under Settings, Digitizer drivers (or copy its file into the '
                     'folder below and restart the server), or remove the board.', details, admin)]
    if broken:
        names = ', '.join(what for what, _ in broken)
        return [item('plugins', 'installation', 'Plug-ins', WARN,
                     f'{len(broken)} plug-in{"" if len(broken) == 1 else "s"} could not be loaded: {names}.',
                     'The reason is under "details". Correct the file and restart the server; everything '
                     'else works meanwhile.', details, admin)]
    return [item('plugins', 'installation', 'Plug-ins', OK,
                 (f'{len(added)} added and loaded.' if added else 'None added; the built-in hardware only.'),
                 '', details, admin)]


def check_modules(live: bool = True) -> List[Dict[str, Any]]:
    """The acquisition modules: the compiled one for CAEN boards, and whether
    it found the vendor's libraries; the one for Struck boards."""
    try:
        from ..utils import platform_hints
        hint = platform_hints.native_module_hint()
    except Exception:
        hint = 'see server/native/README.md'
    simulated = _simulated_only(live)
    # Installed from the Windows installer or the Linux package: the module
    # that came with it is built without CAEN's libraries, which the project
    # may not pass on. What to do about it is one command (doc/installation.md).
    packaged = False
    try:
        import update_engine
        packaged = update_engine.managed_root() is not None
    except Exception:
        pass
    if packaged:
        hint = ('install the CAEN libraries on this computer, then run  webdaq caen build  there; '
                'Help, Installation, "CAEN boards" has the steps')
    out = []
    try:
        import caendaq
        version = str(getattr(caendaq, '__version__', 'unknown'))
        has_vendor = getattr(caendaq, 'HAS_CAEN', None)
        details = {'Version': version, 'CAEN libraries found': 'unknown' if has_vendor is None
                   else 'yes' if has_vendor else 'no'}
        admin = {'Loaded from': str(getattr(caendaq, '__file__', '?'))}
        if has_vendor is None:
            out.append(item('caendaq', 'installation', 'CAEN acquisition module', UNKNOWN,
                            f'Installed (version {version}); it does not say whether it found the CAEN libraries.',
                            '', details, admin))
        elif has_vendor:
            out.append(item('caendaq', 'installation', 'CAEN acquisition module', OK,
                            f'Installed (version {version}), with the CAEN libraries.', '', details, admin))
        else:
            out.append(item('caendaq', 'installation', 'CAEN acquisition module', OK if simulated else WARN,
                            f'Installed (version {version}) for simulated boards only: the CAEN libraries '
                            'were not found when it was built.',
                            '' if simulated else
                            ('Real CAEN boards cannot be read yet. The installer does not contain CAEN\'s '
                             f'libraries (CAENVMELib, CAENComm, CAENDigitizer): {hint}. Simulated boards, the demo '
                             'mode and Struck boards work without them.') if packaged else
                            'Real CAEN boards cannot be read. Install the CAEN libraries (CAENVMELib, CAENComm, '
                            f'CAENDigitizer) and build the module again ({hint}).', details, admin))
    except Exception as e:
        out.append(item('caendaq', 'installation', 'CAEN acquisition module', WARN if simulated else BAD,
                        f'Not installed: runs with CAEN boards cannot be started ({type(e).__name__}: {e}).',
                        f'Build it: {hint}.', {'Error': f'{type(e).__name__}: {e}'}))
    try:
        import sis3316daq
        out.append(item('sis3316daq', 'installation', 'Struck SIS3316 module', OK,
                        f"Installed (version {getattr(sis3316daq, '__version__', 'unknown')}).", '',
                        {}, {'Loaded from': str(getattr(sis3316daq, '__file__', '?'))}))
    except Exception as e:
        out.append(item('sis3316daq', 'installation', 'Struck SIS3316 module', UNKNOWN,
                        'Not installed. Needed only where Struck SIS3316 boards are used.',
                        f'Where they are: {hint}.', {'Error': f'{type(e).__name__}: {e}'}))
    return out


def start_description() -> Dict[str, Any]:
    """How this server was started, in words: what restarts it, whether it is
    tied to one experiment, whether the hardware is simulated."""
    switching: Dict[str, Any] = {'possible': False, 'reason': 'not_serving'}
    try:
        from . import experiments
        switching = experiments.switching()
    except Exception as e:
        logger.debug(f'diagnostics: switching: {e}')
    reason = switching.get('reason')
    # `kind`: what keeps the server running (utils/supervision.py). A
    # 'service' and a 'container' start with the computer and are started
    # again when they fail; 'terminal' and 'background' are started again but
    # do not outlive the window, the session or a power cut; 'hand' is left to
    # whoever is at the keyboard.
    from ..utils import supervision
    kind = supervision.kind()
    if kind == supervision.HAND and reason == 'not_serving':
        kind, how = 'none', 'not as a server (a command or a test)'
    else:
        how = {
            supervision.SERVICE: 'as a service: it starts with the computer and is started again if it fails',
            supervision.CONTAINER: 'in a container, which is started again if it fails',
            supervision.TERMINAL: 'in a terminal window (serve): it is started again if it fails, '
                                  'for as long as the window stays open',
            supervision.BACKGROUND: 'in the background (lunadaq): it is started again if it fails, '
                                    'but not with the computer',
            supervision.HAND: 'by hand (main.py in a terminal)',
        }[kind]
    demo_mode = False
    try:
        from . import demo
        demo_mode = bool(demo.enabled())
    except Exception:
        pass
    return {'how': how, 'kind': kind, 'pinned': reason == 'pinned', 'can_open_another': bool(switching.get('possible')),
            'can_restart': kind != 'none' and supervision.restarted_when_it_exits(),
            'test_mode': _test_flag(), 'demo_mode': demo_mode,
            'uptime_s': max(0.0, time.time() - STARTED_AT), 'started_at': _iso(STARTED_AT)}


def check_start() -> Dict[str, Any]:
    start = start_description()
    mode = ('Test mode: every board and the current are simulated.' if start['test_mode']
            else 'Demo mode: simulated boards can be added; their runs are marked as simulated.'
            if start['demo_mode'] else 'Real hardware.')
    tied = ('Tied to this experiment (started with --dir): another one cannot be opened from the pages.'
            if start['pinned'] else
            'Another experiment can be opened from Settings, Experiments.' if start['can_open_another']
            else 'Another experiment cannot be opened from the pages the way it was started.')
    details = {'Started': start['how'], 'Running for': human_age(start['uptime_s']),
               'Since': start['started_at'], 'Hardware': mode, 'Experiment': tied}
    admin = {'Working directory': os.getcwd(),
             'Port': os.environ.get('WEBDAQ_PORT') or '5001 (default)',
             'Log file': os.environ.get('WEBDAQ_LOG_FILE') or 'none of its own'}
    status, advice = OK, ''
    if start['kind'] in ('hand', 'terminal', 'background'):
        # The server is meant to run as a service: started any other way it
        # stops with the terminal or the session that started it, or does not
        # come back after a power cut; by hand, nothing restarts it if it fails.
        # The command as it is typed here goes to administrators, with the
        # directory; everyone else reads it with a placeholder (paths of the
        # DAQ computer are not shown to them anywhere on this page).
        general = 'python scripts/standalone.py service install <working directory>'
        try:
            from ..utils import platform_hints
            port = int(os.environ.get('WEBDAQ_PORT') or 5001)
            general = platform_hints.service_install_command(test=start['test_mode'], port=port)
            admin['Install the service'] = platform_hints.service_install_command(
                os.getcwd(), start['test_mode'], port)
        except Exception as e:
            logger.debug(f'diagnostics: service command: {e}')
        status = WARN
        risk = {'hand': 'Nothing restarts it.',
                'terminal': 'It stops when its window closes.',
                'background': 'It does not come back after a restart of the computer.'}[start['kind']]
        advice = f'{risk} Install it as a service between runs: {general}'
    if os.name == 'nt' and not sys.flags.utf8_mode:
        status = WARN
        advice = ('Start it with "webdaq serve" or as a service (or python -X utf8): without UTF-8 mode a note '
                  'or a setting with a character outside the Windows code page cannot be saved. ' + advice).strip()
    return item('start', 'installation', 'How the server runs', status,
                f"Started {start['how']}; running for {human_age(start['uptime_s'])}. {mode}",
                advice, details, admin, start=start)


# ── Disk ─────────────────────────────────────────────────────────────────────

def database_file(directory: str = '.') -> str:
    """The run database of the experiment: where the server looks."""
    uri = os.environ.get('DATABASE_URL') or ''
    if uri.startswith('sqlite:///') and os.path.abspath(directory) == os.path.abspath('.'):
        return uri[len('sqlite:///'):]
    return os.path.join(directory, 'app.db')


def _read_only(path: str) -> sqlite3.Connection:
    # A plain path on every system (a drive letter and backslashes included):
    # sqlite3 takes it as a URI only with the scheme and forward slashes.
    uri = 'file:' + os.path.abspath(path).replace('\\', '/').replace('?', '%3f').replace('#', '%23') + '?mode=ro'
    return sqlite3.connect(uri, uri=True, timeout=3)


_size_cache: Dict[str, Tuple[float, int]] = {}
_MAX_ENTRIES = 50000


def directory_bytes(path: str) -> int:
    """The size of a run directory. Remembered while the directory does not
    change, and given up on (what was counted so far) for one with more files
    than any run has."""
    try:
        stamp = os.stat(path).st_mtime
    except OSError:
        return 0
    cached = _size_cache.get(path)
    if cached and cached[0] == stamp:
        return cached[1]
    total, seen, pending = 0, 0, [path]
    while pending and seen < _MAX_ENTRIES:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    seen += 1
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    if len(_size_cache) > 500:
        _size_cache.clear()
    _size_cache[path] = (stamp, total)
    return total


def recent_runs(directory: str = '.', limit: int = FORECAST_RUNS) -> List[Dict[str, Any]]:
    """The last runs with when they started and how much they wrote, newest
    first. Read from the run database with SQLite alone, so that it also works
    without the application."""
    path = database_file(directory)
    if not os.path.isfile(path):
        return []
    rows: List[Tuple[Any, Any]] = []
    try:
        with closing(_read_only(path)) as connection:
            rows = connection.execute(
                'SELECT run_number, start_time FROM run_metadata WHERE start_time IS NOT NULL '
                'ORDER BY run_number DESC LIMIT ?', (int(limit),)).fetchall()
    except sqlite3.Error as e:
        logger.debug(f'diagnostics: the runs could not be read from {path}: {e}')
        return []
    out = []
    for number, started in rows:
        try:
            # Stored in UTC, without saying so.
            when = datetime.fromisoformat(str(started).replace(' ', 'T')).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        out.append({'run': number, 'started': when.timestamp(),
                    'bytes': directory_bytes(os.path.join(directory, 'data', f'run{number}'))})
    return out


def forecast_days(free_bytes: Optional[float], runs: Sequence[Dict[str, Any]],
                  now: Optional[float] = None) -> Optional[float]:
    """In how many days the disk is full at the rate of the last runs, or None
    where that cannot be said: no free space known, fewer than two runs that
    wrote something in the last month, or all of them within ten minutes."""
    if free_bytes is None:
        return None
    now = time.time() if now is None else now
    wrote = [r for r in runs if r.get('bytes', 0) > 0 and 0 <= now - r['started'] <= FORECAST_WINDOW_S]
    if len(wrote) < 2:
        return None
    span = now - min(r['started'] for r in wrote)
    if span < 600:
        return None
    rate = sum(r['bytes'] for r in wrote) / span          # bytes per second
    if rate <= 0:
        return None
    return float(free_bytes) / rate / 86400.0


def check_disk(directory: str = '.') -> Dict[str, Any]:
    settings = load_settings(directory)
    threshold = settings['disk_warning_gb'] * 1024 ** 3
    data = os.path.join(os.path.abspath(directory), 'data')
    # The data directory may be a link to another disk: ask about it, and
    # about the experiment's own where it does not exist yet.
    where = data if os.path.isdir(data) else os.path.abspath(directory)
    try:
        usage = shutil.disk_usage(where)
    except OSError as e:
        return item('disk', 'storage', 'Disk space for the data', UNKNOWN,
                    f'The free space could not be read ({e}).',
                    'Check that the data directory is there and its disk is mounted.',
                    {}, {'Data directory': data}, settings=settings)
    runs = recent_runs(directory)
    days = forecast_days(usage.free, runs)
    wrote = [r for r in runs if r['bytes'] > 0]
    details = {'Free': human_bytes(usage.free), 'Size of the disk': human_bytes(usage.total),
               'Warning below': f"{settings['disk_warning_gb']:g} GB free",
               'Runs the forecast is made from': len(wrote),
               'Written by them': human_bytes(sum(r['bytes'] for r in wrote)) if wrote else 'nothing'}
    if days is None:
        forecast = 'No forecast: it needs at least two runs that wrote data in the last month.'
    elif days > 3650:
        forecast = 'At the rate of the last runs it does not fill for years.'
    else:
        forecast = (f'At the rate of the last runs it is full in about '
                    f"{days:.0f} days." if days >= 2 else
                    f'At the rate of the last runs it is full in about {days * 24:.0f} hours.')
    summary = f'{human_bytes(usage.free)} free of {human_bytes(usage.total)}. {forecast}'
    advice = ('Move finished runs to another disk or free space on this one before starting long runs; '
              'a run that cannot write stops.')
    if usage.free < threshold / 4 or (days is not None and days < FORECAST_BAD_DAYS):
        status = BAD
    elif usage.free < threshold or (days is not None and days < FORECAST_WARN_DAYS):
        status = WARN
    else:
        status, advice = OK, ''
    return item('disk', 'storage', 'Disk space for the data', status, summary, advice, details,
                {'Data directory': data}, settings=settings,
                free_bytes=int(usage.free), total_bytes=int(usage.total), forecast_days=days)


# ── Databases ────────────────────────────────────────────────────────────────

_REVISION = re.compile(r'^revision\s*(?::\s*\w+\s*)?=\s*[\'"]([0-9a-f]+)[\'"]', re.M)
_DOWN = re.compile(r'^down_revision\s*(?::[^=]*)?=\s*(.+)$', re.M)


def expected_revision(migrations_dir: Optional[str] = None) -> Optional[str]:
    """The newest migration this code has: the revision no other one follows
    from. Read from the files, so that it needs neither Alembic nor the app."""
    versions = os.path.join(migrations_dir or os.path.join(_SERVER_DIR, 'migrations'), 'versions')
    revisions, parents = set(), set()
    try:
        names = [n for n in os.listdir(versions) if n.endswith('.py')]
    except OSError:
        return None
    for name in names:
        try:
            with open(os.path.join(versions, name), encoding='utf-8') as f:
                text = f.read()
        except OSError:
            continue
        found = _REVISION.search(text)
        if not found:
            continue
        revisions.add(found.group(1))
        down = _DOWN.search(text)
        if down:
            parents.update(re.findall(r'[\'"]([0-9a-f]+)[\'"]', down.group(1)))
    heads = revisions - parents
    return next(iter(heads)) if len(heads) == 1 else None


def database_revision(path: str) -> Optional[str]:
    with closing(_read_only(path)) as connection:
        row = connection.execute('SELECT version_num FROM alembic_version').fetchone()
    return row[0] if row else None


# The last integrity check of each database, by path: asked for on the page,
# kept for as long as the server runs.
_integrity: Dict[str, Dict[str, Any]] = {}


def integrity_check(path: str, quick: bool = False) -> Dict[str, Any]:
    """Ask SQLite whether a database file is sound. `quick` leaves out the
    comparison of every index with its table: for a file of hundreds of MB."""
    started = time.monotonic()
    result: Dict[str, Any] = {'path': path, 'checked_at': _iso(time.time()), 'quick': quick}
    if not os.path.isfile(path):
        result.update(ok=None, message='There is no such file.')
    else:
        try:
            with closing(_read_only(path)) as connection:
                rows = connection.execute('PRAGMA quick_check' if quick else 'PRAGMA integrity_check').fetchmany(20)
            found = [str(row[0]) for row in rows]
            result.update(ok=found == ['ok'], message='No damage found.' if found == ['ok'] else '; '.join(found))
        except sqlite3.Error as e:
            result.update(ok=False, message=f'It cannot be read: {e}')
    result['seconds'] = round(time.monotonic() - started, 2)
    _integrity[os.path.abspath(path)] = result
    forget()
    return result


def check_database(directory: str = '.') -> Dict[str, Any]:
    path = database_file(directory)
    admin = {'File': os.path.abspath(path)}
    if not os.path.isfile(path):
        return item('database', 'storage', 'Run database', UNKNOWN,
                    'There is no run database in this experiment yet (app.db).',
                    'It is made when the server starts here.', {}, admin)
    size = os.path.getsize(path)
    expected = expected_revision()
    details: Dict[str, Any] = {'Size': human_bytes(size), 'Expected version': expected or 'unknown'}
    checked = _integrity.get(os.path.abspath(path))
    if checked:
        details['Integrity check'] = f"{checked['message']} ({checked['checked_at']})"
    else:
        details['Integrity check'] = 'Not run since the server started.'
    try:
        revision = database_revision(path)
    except sqlite3.Error as e:
        return item('database', 'storage', 'Run database', BAD,
                    f'The run database cannot be read: {e}.',
                    'Run metadata is not being recorded. Stop the server and restore the newest backup '
                    '(Settings, Backups says how); keep the damaged file.', details, admin, integrity=checked)
    details['Version'] = revision or 'none'
    if checked and checked.get('ok') is False:
        return item('database', 'storage', 'Run database', BAD,
                    f"The integrity check found damage: {checked['message']}",
                    'Stop the server, keep a copy of app.db, and restore the newest backup '
                    '(Settings, Backups says how).', details, admin, integrity=checked)
    if expected is None:
        return item('database', 'storage', 'Run database', UNKNOWN,
                    f'{human_bytes(size)}. The version this WebDAQ expects could not be worked out.',
                    '', details, admin, integrity=checked)
    if revision != expected:
        return item('database', 'storage', 'Run database', BAD,
                    f'The run database is at version {revision or "none"}; this WebDAQ expects {expected}.',
                    'Restart the server: it brings the database up to date at start. If this stays, '
                    'the reason is in the server log.', details, admin, integrity=checked)
    return item('database', 'storage', 'Run database', OK,
                f'{human_bytes(size)}, at the version this WebDAQ expects.', '', details, admin,
                integrity=checked)


def databases(directory: str = '.', with_accounts: bool = False) -> List[Tuple[str, str, bool]]:
    """(name, path, quick) of the databases an integrity check looks at."""
    out = [('Run database', database_file(directory), False)]
    trends = os.path.join(directory, 'metrics.db')
    if os.path.isfile(trends):
        out.append(('Rates and trends', trends, True))
    if with_accounts:
        try:
            from ..utils import instance
            out.append(('Accounts', os.path.join(instance.instance_dir(), 'accounts.db'), False))
        except Exception as e:
            logger.debug(f'diagnostics: accounts database: {e}')
    return out


# ── Backups ──────────────────────────────────────────────────────────────────

def check_backup(directory: str = '.', live: bool = True) -> Dict[str, Any]:
    from . import backup
    archives = backup.list_backups(directory)
    automatic = backup.automatic_enabled(directory)
    last = backup.last_automatic() if live else None
    details: Dict[str, Any] = {'Automatic backups': 'on, once a day' if automatic else 'off',
                               'Archives kept': len(archives)}
    admin = {'Directory': os.path.abspath(backup.backups_dir(directory))}
    if last:
        details['Last automatic backup'] = {
            'written': 'an archive was written', 'unchanged': 'nothing had changed since the last archive',
            'off': 'switched off', 'failed': f"failed: {last.get('error')}"}.get(last['result'], last['result'])
        details['Tried at'] = last['at']
    if last and last['result'] == 'failed':
        return item('backup', 'storage', 'Backups', BAD,
                    f"The last automatic backup failed: {last.get('error')}",
                    'Check that the backups directory can be written and its disk is not full, then press '
                    '"Back up now" under Settings, Backups.', details, admin)
    if not archives:
        if automatic:
            return item('backup', 'storage', 'Backups', WARN if live else UNKNOWN,
                        'There is no backup of this experiment yet.',
                        'The first is made when the server starts and something has been recorded; '
                        '"Back up now" under Settings, Backups makes one at once.', details, admin)
        return item('backup', 'storage', 'Backups', WARN,
                    'There is no backup of this experiment, and the automatic backups are switched off.',
                    'Switch them on under Settings, Backups, or make one there now.', details, admin)
    newest = archives[0]
    try:
        age = time.time() - datetime.fromisoformat(newest['created']).timestamp()
    except (KeyError, ValueError):
        age = None
    details['Newest archive'] = f"{newest['name']} ({human_bytes(newest.get('size'))})"
    if not newest.get('readable'):
        return item('backup', 'storage', 'Backups', BAD,
                    f"The newest backup, {newest['name']}, cannot be read.",
                    'Make a new one now (Settings, Backups) and check the disk the backups are on.',
                    details, admin)
    summary = f'The newest backup was made {human_age(age)} ago and can be read.'
    if not automatic:
        return item('backup', 'storage', 'Backups', WARN,
                    summary + ' The automatic backups are switched off.',
                    'Switch them on under Settings, Backups, or remember to make one after each shift.',
                    details, admin)
    # An automatic backup is skipped while nothing changes, so an old archive
    # is only a warning when the server says it did not look at all.
    if age is not None and age > 3 * 86400 and live and not last:
        return item('backup', 'storage', 'Backups', WARN,
                    summary + ' This server has not made its daily backup.',
                    'Press "Back up now" under Settings, Backups; if it stays like this, the server log '
                    'says why the daily backup is not made.', details, admin)
    return item('backup', 'storage', 'Backups', OK, summary, '', details, admin)


# ── Clocks ───────────────────────────────────────────────────────────────────

def check_clock(browser_ms: Optional[float] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """The server's time, and its difference from the clock of the computer
    that asks. Nothing outside is asked: two clocks that agree are probably
    right, two that do not say that one of them is wrong."""
    now = time.time() if now is None else now
    local = datetime.fromtimestamp(now).astimezone()
    details = {'Time on the DAQ computer': local.strftime('%Y-%m-%d %H:%M:%S %Z').strip(),
               'In UTC': _iso(now)}
    if local.year < 2024:
        return item('clock', 'installation', 'Clock', BAD,
                    f"The clock of the DAQ computer says {details['Time on the DAQ computer']}: it is not set.",
                    'Set the date and time of the DAQ computer; runs are stamped with it.', details,
                    server_time=_iso(now), difference_s=None)
    if browser_ms is None:
        return item('clock', 'installation', 'Clock', UNKNOWN,
                    f"The DAQ computer says {details['Time on the DAQ computer']}. There is no second clock "
                    'to compare it with here.',
                    'The System page compares it with the clock of the computer it is opened on.', details,
                    server_time=_iso(now), difference_s=None)
    difference = now - float(browser_ms) / 1000.0
    details['Difference from this computer'] = f'{difference:+.1f} s'
    size = abs(difference)
    if size < CLOCK_WARN_S:
        return item('clock', 'installation', 'Clock', OK,
                    'The clock of the DAQ computer agrees with the clock of this computer '
                    f'(within {max(1, round(size))} s).', '', details,
                    server_time=_iso(now), difference_s=difference)
    which = 'ahead of' if difference > 0 else 'behind'
    return item('clock', 'installation', 'Clock', WARN if size < CLOCK_BAD_S else BAD,
                f'The clock of the DAQ computer is {human_age(size)} {which} the clock of this computer.',
                'One of the two is wrong. Check the DAQ computer first: runs, logbook entries and trends are '
                'stamped with its time. Where the laboratory has a time server, point the computer at it.',
                details, server_time=_iso(now), difference_s=difference)


# ── The update check ─────────────────────────────────────────────────────────

def check_updates() -> Dict[str, Any]:
    from . import updates
    state = updates.status()
    details = {'Running': state.get('running'), 'Latest release': state.get('latest') or 'not known',
               'Last asked': state.get('checked_at') or 'never', 'Asks': state.get('repository')}
    if not state.get('enabled'):
        return item('updates', 'installation', 'Updates', OK,
                    'The check for new versions is switched off: this installation asks nobody.',
                    '', details)
    if state.get('ok') is None:
        return item('updates', 'installation', 'Updates', UNKNOWN,
                    'Not checked yet: the server asks a few minutes after it starts, then once a day.',
                    '', details)
    if state.get('ok') is False:
        return item('updates', 'installation', 'Updates', UNKNOWN,
                    state.get('message') or 'Could not check.',
                    'Normal on a network without a way out. Look at the releases page from another computer '
                    'now and then.', details)
    if state.get('comparison') == 'newer':
        return item('updates', 'installation', 'Updates', WARN,
                    f"A newer version is released: {state.get('latest')} (this is {state.get('running')}).",
                    'Nothing is installed by itself. The installation guide says how to update, between runs.',
                    details, url=state.get('url'))
    if state.get('comparison') == 'current':
        return item('updates', 'installation', 'Updates', OK,
                    f"Up to date: the latest release is {state.get('latest')}.", '', details)
    return item('updates', 'installation', 'Updates', UNKNOWN,
                f"The latest release is {state.get('latest')}; the version that runs here "
                f"({state.get('running')}) cannot be compared with it.", '', details)


# ── The server log ───────────────────────────────────────────────────────────

# The file main.py writes: "2026-11-30 14:05:09,123 ERROR:app.x:message". And
# what the console shows: "ERROR:app.x:message".
_LOG_LINE = re.compile(r'^(?:(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:[,.]\d+)?\s+)?'
                       r'(DEBUG|INFO|WARNING|ERROR|CRITICAL):([^:\s]*):(.*)$')
_NUMBERS = re.compile(r'\d+(?:\.\d+)?')
_LEVELS = ('WARNING', 'ERROR', 'CRITICAL')


def log_path() -> str:
    return os.environ.get('WEBDAQ_LOG_FILE') or os.path.join(os.getcwd(), 'server.log')


def read_log_tail(path: Optional[str] = None, max_bytes: int = LOG_TAIL_BYTES) -> Tuple[Optional[str], int]:
    """(the end of the log, its whole size), or (None, 0) when there is none."""
    path = path or log_path()
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return None, 0
    text = data.decode('utf-8', 'replace')
    if size > max_bytes:
        # The first line is the end of one: drop it.
        text = text.split('\n', 1)[-1]
    return text, size


def group_log(text: str, limit: int = LOG_GROUPS) -> List[Dict[str, Any]]:
    """The warnings and errors of a log, the same message counted once however
    often it was written (numbers in it aside), the latest first."""
    groups: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    order = 0
    for line in text.splitlines():
        found = _LOG_LINE.match(line)
        if not found:
            continue                    # a traceback or a continuation line
        when, level, source, message = found.groups()
        if level not in _LEVELS:
            continue
        message = message.strip()
        key = (level, source, _NUMBERS.sub('#', message))
        order += 1
        group = groups.get(key)
        if group is None:
            groups[key] = group = {'level': level, 'source': source, 'count': 0, 'first': when}
        group.update(count=group['count'] + 1, last=when, message=message[:600], order=order)
    newest = sorted(groups.values(), key=lambda g: g['order'], reverse=True)[:limit]
    for group in newest:
        del group['order']
    return newest


def _log_time(text: Optional[str]) -> Optional[float]:
    try:
        return datetime.strptime(text, '%Y-%m-%d %H:%M:%S').timestamp() if text else None
    except ValueError:
        return None


def check_log(scrub: Optional[Callable[[str], str]] = None, with_lines: bool = True,
              path: Optional[str] = None) -> Dict[str, Any]:
    path = path or log_path()
    text, size = read_log_tail(path)
    admin = {'File': path}
    if text is None:
        return item('log', 'log', 'Recent warnings and errors', UNKNOWN,
                    'This server writes no log file that can be read here.',
                    'A server started as a service, with serve or with main.py --dir writes server.log in '
                    'the experiment directory; started another way, its messages are in the terminal.',
                    {}, admin, entries=[])
    groups = group_log(text)
    if scrub is None:
        from . import redaction
        scrub = redaction.Scrubber().text
    for group in groups:
        group['message'] = scrub(group['message'])
    now = time.time()
    errors = [g for g in groups if g['level'] != 'WARNING']
    recent = [g for g in errors if (_log_time(g.get('last')) or 0) > now - LOG_RECENT_S]
    details = {'Read': f'the last {human_bytes(min(size, LOG_TAIL_BYTES))} of {human_bytes(size)}',
               'Different warnings': len(groups) - len(errors), 'Different errors': len(errors)}
    entries = groups if with_lines else []
    if recent:
        count = sum(g['count'] for g in recent)
        return item('log', 'log', 'Recent warnings and errors', WARN,
                    f'{len(recent)} different error(s) in the last hour ({count} lines).',
                    'Read them below: each says what failed. An error that repeats while a run is going is '
                    'worth stopping for.', details, admin, entries=entries)
    if errors:
        return item('log', 'log', 'Recent warnings and errors', OK,
                    f'No error in the last hour; {len(errors)} different error(s) earlier in the log.',
                    '', details, admin, entries=entries)
    return item('log', 'log', 'Recent warnings and errors', OK,
                'No error in the part of the log that was read.' +
                (f' {len(groups)} different warning(s).' if groups else ''), '', details, admin,
                entries=entries)


# ── The acquisition and the instruments: what recovery.py reports ────────────

_NOT_LIVE = 'The server is not running, so this cannot be asked.'


def _last_board_alert(board_id: str) -> Optional[Dict[str, Any]]:
    """The newest alert the history holds about this board."""
    try:
        from .alert_log import get_alert_log
        for event in get_alert_log().list_events(limit=500, kind='alert'):
            if str(event.get('subject')) == str(board_id) and event.get('rule_type') == 'board_failure':
                return event
    except Exception as e:
        logger.debug(f'diagnostics: alert log: {e}')
    return None


def _action(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {'name': entry['name'], 'label': entry['label'], 'description': entry['description'],
            'enabled': bool(entry.get('enabled')), 'blocked_reason': entry.get('blocked_reason') or ''}


def check_boards(recovery_entry: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One line per board: its link, and the last failure the history holds."""
    from . import recovery
    daq = recovery._daq()
    try:
        boards = daq.get_boards()
        connectivity = daq.check_board_connectivity()
    except Exception as e:
        return [item('boards', 'acquisition', 'Boards', UNKNOWN, f'The boards could not be asked: {e}',
                     'See the server log.', action=_action(recovery_entry) if recovery_entry else None)]
    action = _action(recovery_entry) if recovery_entry else None
    out = []
    # A CAEN board needs CAEN's own library: without it no board can be
    # opened, and the server says so instead of pretending.
    try:
        from ..utils import dgtz as dgtz_module
        from . import demo
        from .. import boards as board_domain
        caen_boards = [b for b in boards if board_domain.board_kind(b) == 'caen']
        library = dgtz_module.library_status()
        if caen_boards and not library['test_mode'] and not library['loaded'] and not demo.enabled():
            out.append(item('caen-library', 'acquisition', 'CAEN Digitizer library', BAD,
                            library['error'] or 'The CAEN Digitizer library is not loaded.',
                            f"Install CAEN's CAENDigitizer library, or set {dgtz_module.LIBRARY_ENV} to its "
                            f"file, then restart the server."))
    except Exception as e:
        logging.getLogger(__name__).debug(f'CAEN library check: {e}')
    if not boards:
        return [item('boards', 'acquisition', 'Boards', UNKNOWN, 'No board is set up in this experiment.',
                     'Add one under Boards.')]
    running = bool(daq.is_running())
    for board in boards:
        board_id = str(board.get('id'))
        state = connectivity.get(board_id, {})
        title = f"Board {board_id} ({board.get('name') or 'unnamed'})"
        last = _last_board_alert(board_id)
        details: Dict[str, Any] = {'Link': 'open' if state.get('connected') else 'closed'}
        if last:
            details['Last failure'] = f"{_iso(last.get('at'))}: " + ' '.join(
                str(line) for line in (last.get('lines') or [last.get('title')])[:3])
        else:
            details['Last failure'] = 'none in the alert history'
        admin = {key.replace('_', ' ').capitalize(): board[key]
                 for key in ('link_type', 'link_num', 'node', 'conet_node', 'vme_base_address', 'address', 'vendor')
                 if board.get(key) not in (None, '')}
        if not state.get('connected'):
            out.append(item(f'board-{board_id}', 'acquisition', title, BAD,
                            'Not connected: the link to this board is closed.',
                            'Check its power and its optical or USB link, then press "Reopen the boards". '
                            'No run can read it until then.', details, admin, action=action))
        elif state.get('failed') and running:
            out.append(item(f'board-{board_id}', 'acquisition', title, BAD,
                            'This board raised its FAIL flag during this run.',
                            'Stop the run. If the flag returns at the next start, press "Reset the acquisition" '
                            'under Troubleshoot and check the board (temperature, PLL lock).', details, admin))
        elif state.get('failed'):
            out.append(item(f'board-{board_id}', 'acquisition', title, WARN,
                            'Connected. It raised its FAIL flag during the last run.',
                            'The flag is cleared by the next start. If it comes back, check the board '
                            '(temperature, PLL lock).', details, admin))
        else:
            out.append(item(f'board-{board_id}', 'acquisition', title, OK,
                            'Connected.' + (' Read by the run in progress.' if running else ''),
                            '', details, admin))
    return out


def check_instruments(live: bool = True) -> List[Dict[str, Any]]:
    """The boards, the beam-current monitor, the run statistics and where the
    rates and trends are kept: the states services/recovery.py reports, each
    with the action it offers."""
    if not live:
        return [item(ident, 'acquisition', title, UNKNOWN, _NOT_LIVE,
                     'Start the server, then open the System page.')
                for ident, title in (('boards', 'Boards'), ('current', 'Beam-current monitor'),
                                     ('metrics', 'Rates and trends'))]
    from . import recovery
    try:
        entries = {entry['name']: entry for entry in recovery.actions()}
    except Exception as e:
        return [item('acquisition', 'acquisition', 'Acquisition', UNKNOWN,
                     f'The state of the acquisition could not be asked: {e}', 'See the server log.')]
    out: List[Dict[str, Any]] = []
    try:
        out.extend(check_boards(entries.get('boards')))
    except Exception as e:
        out.append(item('boards', 'acquisition', 'Boards', UNKNOWN, f'The boards could not be asked: {e}',
                        'See the server log.'))

    current = entries.get('current')
    if current:
        unconfigured = 'No beam-current monitor is configured' in current.get('detail', '')
        if unconfigured:
            out.append(item('current', 'acquisition', 'Beam-current monitor', UNKNOWN,
                            'No beam-current monitor is set up: there is nothing to check.',
                            'Where one is used, choose it under Settings, Current module.'))
        else:
            out.append(item('current', 'acquisition', 'Beam-current monitor',
                            OK if current['ok'] else WARN, current.get('detail', ''),
                            '' if current['ok'] else
                            'Check its cable and power, then press "Reconnect the current monitor". '
                            'Without it the charge of a run is not recorded.',
                            action=None if current['ok'] else _action(current)))

    stats = entries.get('stats')
    if stats and not stats['ok']:
        out.append(item('stats', 'acquisition', 'Run statistics', BAD, stats.get('detail', ''),
                        'Press "Restart the statistics": what was collected so far is kept.',
                        action=_action(stats)))
    elif stats:
        out.append(item('stats', 'acquisition', 'Run statistics', OK, stats.get('detail', ''), ''))

    try:
        from .. import boards as board_domain
        at = getattr(board_domain.get_manager(), 'data_stopped_at', None)
        if at and board_domain.get_manager().is_running():
            when = time.strftime('%H:%M:%S', time.localtime(at))
            out.append(item('data_written', 'acquisition', 'Data file', BAD,
                            f'The data file could not be written from {when} on: the run takes no more data.',
                            'Free space on the data disk, then stop this run and start a new one.'))
    except Exception:
        pass

    out.append(check_metrics(entries.get('graphite')))
    return out


def set_aside_summary(found: List[Dict[str, Any]]) -> str:
    """One sentence per kind: which files, how many came back from their last
    good copy, how many from the defaults. A file met twice counts once (its
    latest entry)."""
    latest: Dict[str, Dict[str, Any]] = {}
    for e in found:
        latest[os.path.basename(e.get('file') or '')] = e
    names = ', '.join(sorted(latest))
    restored = sum(1 for e in latest.values() if e.get('restored'))
    others = len(latest) - restored
    if not others:
        tail = 'Restored from the last good copy.' if restored == 1 else 'All restored from their last good copies.'
    elif not restored:
        tail = 'Started from the defaults.'
    else:
        rest = 'the other' if others == 1 else f'the other {others}'
        tail = f'{restored} restored from the last good copy; {rest} started from the defaults.'
    return f'Unreadable or missing at start: {names}. {tail}'


def check_conf_files() -> Dict[str, Any]:
    """Settings files that could not be read at start (cut short by a crash,
    a power cut, a full disk): set aside, never overwritten, until someone
    marks them seen."""
    from ..utils import conf_files
    from . import recovery
    found = conf_files.problems()
    entry = {e['name']: e for e in recovery.actions()}.get('set_aside')
    if not found:
        return item('conf_files', 'storage', 'Settings files', OK, 'Every settings file could be read.')
    summary = set_aside_summary(found)
    return item('conf_files', 'storage', 'Settings files', BAD, summary,
                'Check these settings (boards, devices, gates, histograms, rules) and set them again '
                'where needed. The unreadable files are kept in conf/. Then press "Mark as seen".',
                admin={'files': [e.get('aside') for e in found if e.get('aside')]},
                action=_action(entry) if entry else None)


def check_metrics(recovery_entry: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Where the rates and trends are kept: the built-in store (its file, its
    listener, how old its last value is) or the experiment's Graphite server."""
    from . import metrics
    state = metrics.status()
    builtin = state.get('backend') == metrics.BUILTIN
    reachable = bool(recovery_entry and recovery_entry.get('ok'))
    action = _action(recovery_entry) if recovery_entry and not reachable else None
    if not builtin:
        details = {'Kept in': 'a Graphite server'}
        return item('metrics', 'acquisition', 'Rates and trends', OK if reachable else WARN,
                    (recovery_entry or {}).get('detail') or 'Graphite could not be asked.',
                    '' if reachable else
                    'Trends and rate alerts have nothing to read until it answers; the run itself is not '
                    'affected. Check that server, then press "Re-check the trend store".', details, action=action)
    store = state.get('store') or {}
    listener = state.get('listener') or {}
    newest = max([t for t in (store.get('last_write'), listener.get('last_point')) if t] or [0]) or None
    age = time.time() - newest if newest else None
    details = {
        'Kept in': 'WebDAQ itself (the built-in store)',
        'Size': human_bytes(store.get('size_bytes')) if store.get('exists') else 'nothing written yet',
        'Series': store.get('metrics') if store.get('metrics') is not None else 'unknown',
        'Listener for other programs': (
            'switched off' if not listener.get('enabled') else
            f"listening on port {listener.get('port')}" if listener.get('listening') else
            'not listening'),
        'Last value': f'{human_age(age)} ago' if age is not None else 'none since the server started',
    }
    admin = {'File': store.get('path')}
    if store.get('error'):
        return item('metrics', 'acquisition', 'Rates and trends', BAD,
                    f"The built-in store cannot be written: {store['error']}",
                    'Check the disk of the experiment directory (free space, permissions). Rates are not '
                    'being kept until it can.', details, admin, action=action)
    # The acquisition's own rates arrive through the listener: a port taken by
    # another program means no rate history at all, though the store opens.
    problem = metrics.receiving_problem()
    if problem:
        return item('metrics', 'acquisition', 'Rates and trends', BAD if problem['severe'] else WARN,
                    problem['message'], problem['hint'], details, admin, action=action)
    if not reachable:
        return item('metrics', 'acquisition', 'Rates and trends', BAD,
                    (recovery_entry or {}).get('detail') or 'The built-in store cannot be read.',
                    'Check the disk of the experiment directory, then press "Re-check the trend store".',
                    details, admin, action=action)
    return item('metrics', 'acquisition', 'Rates and trends', OK,
                'Built-in store.' + (f' Last value {human_age(age)} ago.' if age is not None else ''),
                '', details, admin)


# ── The whole report ─────────────────────────────────────────────────────────

def _safe(check: Callable[[], Any], ident: str, group: str, title: str) -> List[Dict[str, Any]]:
    """A check that fails says so on its own line; the others still answer."""
    try:
        found = check()
    except Exception as e:
        logger.warning(f'diagnostics: {ident} could not be checked: {e}', exc_info=True)
        return [item(ident, group, title, UNKNOWN, f'This could not be checked: {type(e).__name__}: {e}',
                     'Say so when asking for help: it is a fault of the diagnostics, not of the DAQ.')]
    return found if isinstance(found, list) else [found]


def build(directory: str = '.', live: bool = True, browser_ms: Optional[float] = None,
          scrub: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
    """Every check, once. Seconds at most: the slowest is asking a Graphite
    server that does not answer."""
    items: List[Dict[str, Any]] = []
    items += _safe(lambda: check_instruments(live), 'acquisition', 'acquisition', 'Acquisition')
    items += _safe(lambda: check_disk(directory), 'disk', 'storage', 'Disk space for the data')
    items += _safe(lambda: check_database(directory), 'database', 'storage', 'Run database')
    items += _safe(check_conf_files, 'conf_files', 'storage', 'Settings files')
    items += _safe(lambda: check_backup(directory, live), 'backup', 'storage', 'Backups')
    items += _safe(lambda: check_version(live), 'version', 'installation', 'Version')
    items += _safe(lambda: check_modules(live), 'caendaq', 'installation', 'Acquisition modules')
    items += _safe(check_plugins, 'plugins', 'installation', 'Plug-ins')
    if live:
        items += _safe(check_start, 'start', 'installation', 'How the server runs')
    else:
        items.append(item('start', 'installation', 'How the server runs', UNKNOWN,
                          'Made from a terminal: the server is not what answered.',
                          'If it does not start, the reason is in the last lines of the server log.'))
    items += _safe(lambda: check_clock(browser_ms), 'clock', 'installation', 'Clock')
    items += _safe(check_updates, 'updates', 'installation', 'Updates')
    items += _safe(lambda: check_log(scrub), 'log', 'log', 'Recent warnings and errors')
    return {'generated_at': _iso(time.time()), 'live': live,
            'experiment': os.path.basename(os.path.abspath(directory)),
            'overall': worst([i['status'] for i in items]),
            'groups': [{'id': ident, 'title': title} for ident, title in GROUPS],
            'items': items}


# The header of every open page asks every minute: one report serves them all.
CACHE_S = 20.0
_cache_lock = threading.Lock()
_cached: Optional[Tuple[float, Dict[str, Any]]] = None


def forget() -> None:
    """After something that changes the answer (a setting, a check)."""
    global _cached
    _cached = None


def report(fresh: bool = False) -> Dict[str, Any]:
    """The live report, at most CACHE_S old. Without the clock comparison,
    which belongs to whoever asks (see `for_reader`)."""
    global _cached
    with _cache_lock:
        if not fresh and _cached and time.monotonic() - _cached[0] < CACHE_S:
            return _cached[1]
        made = build(live=True)
        _cached = (time.monotonic(), made)
        return made


# What each kind of reader is shown. Operators and viewers: what is wrong and
# what to do. Administrators also: paths, addresses, the update check.
ADMIN_ONLY_ITEMS = frozenset({'updates'})


def for_reader(full: Dict[str, Any], admin: bool, operator: bool,
               browser_ms: Optional[float] = None) -> Dict[str, Any]:
    """A copy of the report for one reader: with their clock compared, and
    without what their role is not shown."""
    items = []
    for entry in full['items']:
        if entry['id'] in ADMIN_ONLY_ITEMS and not admin:
            continue
        if entry['id'] == 'clock':
            entry = check_clock(browser_ms)
        entry = dict(entry)
        if not admin:
            entry['admin'] = {}
        if entry['id'] == 'log' and not operator:
            # The log is for operators, as it is in the server's own log view.
            entry['entries'] = []
        if not operator:
            entry['action'] = None
        items.append(entry)
    return {**full, 'items': items, 'overall': worst([i['status'] for i in items]),
            'detail': 'full' if admin else 'operator' if operator else 'viewer'}


def summary(full: Dict[str, Any]) -> Dict[str, Any]:
    """For the header: whether anything is red or amber, and what."""
    shown = [i for i in full['items'] if i['id'] not in ADMIN_ONLY_ITEMS and i['id'] != 'clock']
    bad = [i for i in shown if i['status'] == BAD]
    warn = [i for i in shown if i['status'] == WARN]
    return {'overall': worst([i['status'] for i in shown]), 'bad': len(bad), 'warn': len(warn),
            'problems': [{'id': i['id'], 'title': i['title'], 'status': i['status'], 'summary': i['summary']}
                         for i in (bad + warn)[:6]],
            'generated_at': full['generated_at']}


# ── As text ──────────────────────────────────────────────────────────────────

_MARK = {OK: 'OK     ', WARN: 'WARNING', BAD: 'PROBLEM', UNKNOWN: 'UNKNOWN'}


def as_text(full: Dict[str, Any]) -> str:
    """The report as plain text: what goes into a support bundle and what the
    terminal command prints."""
    lines = [f"WebDAQ diagnostics, {full.get('generated_at')}",
             f"Experiment: {full.get('experiment')}",
             'Made by the running server.' if full.get('live') else
             'Made from a terminal, without the running server.',
             f"Overall: {_MARK.get(full.get('overall'), '?').strip()}", '']
    titles = {g['id']: g['title'] for g in full.get('groups', [])}
    for group in titles:
        entries = [i for i in full['items'] if i['group'] == group]
        if not entries:
            continue
        lines += [titles[group], '-' * len(titles[group])]
        for entry in entries:
            lines.append(f"[{_MARK.get(entry['status'], '?')}] {entry['title']}: {entry['summary']}")
            if entry.get('advice'):
                lines.append(f"            What to do: {entry['advice']}")
            for key, value in {**entry.get('details', {}), **entry.get('admin', {})}.items():
                lines.append(f'            {key}: {value}')
            for line in entry.get('entries') or []:
                lines.append(f"            {line.get('last') or '':19} {line['level']:8} x{line['count']:<5} "
                             f"{line['source']}: {line['message']}")
        lines.append('')
    return '\n'.join(lines)
