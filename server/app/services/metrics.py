"""
Where rates and trends are kept, and the one way to read them.

An experiment keeps its time series in one of two places, chosen in
Settings → Monitoring and written in ``conf/stats.json`` (so it lives with the
experiment and travels with the experiment template):

    "metric_backend": "builtin"     WebDAQ's own store, metrics.db in the
                                    experiment directory (metric_store.py).
                                    Nothing to install: what a new experiment
                                    gets.
    "metric_backend": "graphite"    a Graphite server, as before:
                                    graphite_host / graphite_port (its web
                                    API) / carbon_port (where it is written).

A settings file from before the choice existed says neither. If it names a
Graphite host it keeps using Graphite, exactly as it did, so an upgrade
changes nothing for a laboratory that has one.

Reading
-------
Everything that reads a series — the Stats page, the run's stats.csv, the
alert rules, the beam-current history, the monitored-value current module,
"which metrics are alive" — asks ``get_backend()`` for the back-end and uses
the same five calls on it, whichever it is (``MetricBackend`` below).
``utils.graphite.GraphiteClient`` is the Graphite one and was already shaped
like this; ``BuiltinBackend`` gives the same answers from the built-in store.

Writing
-------
* The native acquisition speaks Carbon's line protocol over TCP and is told
  where to send by ``push_target()``: the Graphite server's Carbon port, or
  WebDAQ's own listener on this computer (carbon_listener.py).
* The current modules, which run in this process, are told by
  ``monitoring.carbon_target()``; for the built-in store their points are put
  in its queue directly (utils/carbon.py), with no socket in between.
* A laboratory's own scripts send Carbon lines to the listener, or use the
  HTTP route (routes/metrics.py), which asks for a login.
"""

import logging
import os
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import metric_store
from .carbon_listener import CarbonListener, DEFAULT_HOST as LISTENER_HOST, DEFAULT_PORT as LISTENER_PORT

logger = logging.getLogger(__name__)

STATS_FILE = 'conf/stats.json'

BUILTIN = 'builtin'
GRAPHITE = 'graphite'
BACKENDS = (BUILTIN, GRAPHITE)

# What a writer in this process is given as the "host" of the built-in store
# (utils/carbon.py). Not a name any computer can have.
BUILTIN_HOST = '@builtin'

DEFAULT_GRAPHITE_PORT = 80
DEFAULT_CARBON_PORT = 2003

# Root of the metric tree the acquisition publishes its rates under. A new
# experiment gets a name that says what is below it. The one before it was
# the name of a branch in one laboratory's Graphite; an experiment that has
# been publishing under it goes on doing so (rate_prefix), because a changed
# prefix is a new set of series and the old trends would stop there.
DEFAULT_RATE_PREFIX = 'daq.rates'
LEGACY_RATE_PREFIX = 'ancillary.rates'

# Short by GraphiteClient standards: these sit on dashboard poll paths, where
# a slow answer is worse than no answer.
_GRAPHITE_TIMEOUT_S = 10


class MetricBackend:
    """
    What a back-end answers. Not a base class anything has to inherit from:
    the description of the calls the readers make.

    kind                      'builtin' or 'graphite'
    get_data(target, from_time, until_time='now', max_data_points=None)
                              [(datetime, value or None), ...] for the first
                              series the target matches; [] when there is none
    get_multiple_targets(targets, from_time, until_time='now')
                              {name: [(datetime, value or None), ...]}
    find_metrics(query)       one level of the tree: [{'path', 'is_leaf'}]
    check_connection()        whether a query would be answered now
    breaker_state() / reset_breaker() / available
                              the "known to be down" state (always up for the
                              built-in store)

    ``from_time``/``until_time`` are Graphite's: 'now', '-10s', '-30min',
    '-1h', '-2d', epoch seconds. Both raise when the back-end cannot answer;
    ``explain()`` turns that into a status code and a sentence.
    """


# ── The settings ─────────────────────────────────────────────────────────────

def read_config(path: str = STATS_FILE) -> Dict[str, Any]:
    # Damage is set aside and the last good copy restored (utils/conf_files.py).
    from ..utils import conf_files
    config = conf_files.load_json(path, {}, what='the monitoring settings')
    return config if isinstance(config, dict) else {}


def rate_prefix(config: Optional[Dict[str, Any]] = None) -> str:
    """The prefix these settings (default: conf/stats.json) publish rates under.

    Settings that exist but name none were written before the prefix could be
    chosen, when it was always the old one. Only an experiment with no
    settings at all (a new one) gets the new default.
    """
    if config is None:
        config = read_config()
    chosen = str(config.get('graphite_prefix') or '').strip()
    if chosen:
        return chosen
    return LEGACY_RATE_PREFIX if config else DEFAULT_RATE_PREFIX


def backend_kind(config: Optional[Dict[str, Any]] = None) -> str:
    """Which back-end these settings (default: conf/stats.json) mean."""
    if config is None:
        config = read_config()
    chosen = config.get('metric_backend')
    if chosen in BACKENDS:
        return chosen
    # From before the choice: a file that names a server meant that server.
    return GRAPHITE if str(config.get('graphite_host') or '').strip() else BUILTIN


def _port(value: Any, default: int) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    return port if 1 <= port <= 65535 else default


def settings(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The settings of both back-ends, with defaults for what is not set."""
    if config is None:
        config = read_config()
    host = str(config.get('listener_host') or LISTENER_HOST).strip() or LISTENER_HOST
    return {
        'backend': backend_kind(config),
        'graphite_host': str(config.get('graphite_host') or ''),
        'graphite_port': _port(config.get('graphite_port'), DEFAULT_GRAPHITE_PORT),
        'carbon_port': _port(config.get('carbon_port'), DEFAULT_CARBON_PORT),
        'listener_enabled': config.get('listener_enabled', True) is not False,
        'listener_host': host,
        'listener_port': _port(config.get('listener_port'), LISTENER_PORT),
        'retention': metric_store.clean_retention(config.get('retention')),
    }


def check_listener_host(value: Any) -> str:
    """'127.0.0.1' (this computer only) or '0.0.0.0' (every computer that can
    reach this one), or one address of this computer."""
    host = str(value or '').strip()
    if not host or len(host) > 64 or any(c.isspace() or c in '/@' for c in host):
        raise ValueError('The listener address is 127.0.0.1 (this computer only) or 0.0.0.0 '
                         '(other computers too).')
    return host


def check_port(value: Any, what: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f'{what} must be a port number')
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise ValueError(f'{what} must be a port number')
    if not 1 <= port <= 65535:
        raise ValueError(f'{what} must be a port number')
    return port


# ── The built-in back-end ────────────────────────────────────────────────────

class BuiltinBackend:
    """The built-in store behind the calls GraphiteClient has."""

    kind = BUILTIN
    host = 'built-in'
    port = None
    base_url = 'builtin:' + metric_store.FILE_NAME
    available = True

    def _store(self) -> metric_store.MetricStore:
        return _synced_store()

    def get_data(self, target: str, from_time: Any, until_time: Any = 'now', format: str = 'json',
                 max_data_points: Optional[int] = None) -> List[Tuple[datetime, Optional[float]]]:
        rendered = self._store().render([target], from_time, until_time, max_points=max_data_points)
        if not rendered:
            return []
        return [(datetime.fromtimestamp(stamp), value) for value, stamp in rendered[0]['datapoints']]

    def get_multiple_targets(self, targets: Sequence[str], from_time: Any,
                             until_time: Any = 'now') -> Dict[str, List[Tuple[datetime, Optional[float]]]]:
        rendered = self._store().render(list(targets), from_time, until_time)
        return {series['target']: [(datetime.fromtimestamp(stamp), value)
                                   for value, stamp in series['datapoints']]
                for series in rendered}

    def find_metrics(self, query: str = '*') -> List[Dict[str, Any]]:
        try:
            return self._store().find(query)
        except metric_store.MetricStoreError as e:
            logger.error(f"Error finding metrics for '{query}': {e}")
            return []

    def get_metrics_list(self, query: str = '*') -> List[str]:
        return [node['path'].rsplit('.', 1)[-1] for node in self.find_metrics(query) if node['is_leaf']]

    def check_connection(self) -> bool:
        return self._store().readable()

    def breaker_state(self) -> Dict[str, Any]:
        return {'available': True, 'consecutive_failures': 0, 'retry_in_s': None, 'last_error': None}

    def reset_breaker(self) -> None:
        return None

    def get_connection_info(self) -> Dict[str, Any]:
        started = time.time()
        connected = self.check_connection()
        info = {'host': self.host, 'port': None, 'base_url': self.base_url, 'connected': connected,
                'response_time_ms': round((time.time() - started) * 1000, 2), 'error': None}
        info.update(self.breaker_state())
        return info


_lock = threading.Lock()
_builtin = BuiltinBackend()
_graphite_client = None
_graphite_mtime: Any = object()        # sentinel: never equal to a real mtime
_retention_mtime: Any = object()


def _config_mtime() -> Optional[float]:
    try:
        return os.path.getmtime(STATS_FILE)
    except OSError:
        return None


def _synced_store() -> metric_store.MetricStore:
    """The experiment's store, with the retention the settings say now."""
    global _retention_mtime
    store = metric_store.get_store()
    mtime = (_config_mtime(), store.path)
    if mtime != _retention_mtime:
        store.set_retention(settings()['retention'])
        _retention_mtime = mtime
    return store


def builtin_backend() -> BuiltinBackend:
    return _builtin


def _file_graphite_client():
    """A Graphite client for the server conf/stats.json names, rebuilt when
    the file changes so that a new address needs no restart."""
    global _graphite_client, _graphite_mtime
    from ..utils.graphite import GraphiteClient

    mtime = _config_mtime()
    with _lock:
        if _graphite_client is None or mtime != _graphite_mtime:
            config = settings()
            _graphite_client = GraphiteClient(config['graphite_host'] or 'localhost',
                                              config['graphite_port'], timeout=_GRAPHITE_TIMEOUT_S)
            _graphite_mtime = mtime
        return _graphite_client


def get_backend(graphite_client: Any = None, config: Optional[Dict[str, Any]] = None):
    """
    The back-end this experiment reads its series from.

    graphite_client: the caller's own client for the Graphite case, where it
    keeps one (the statistics manager does, with its own timeout); otherwise
    one is made from conf/stats.json.
    config: the settings to decide by, where the caller holds them in memory.
    """
    if backend_kind(config) == BUILTIN:
        return _builtin
    return graphite_client if graphite_client is not None else _file_graphite_client()


def kind_of(backend: Any) -> str:
    return getattr(backend, 'kind', GRAPHITE)


def describe(backend: Any) -> str:
    """How a page names the back-end: 'the built-in store', 'Graphite at host:80'."""
    if kind_of(backend) == BUILTIN:
        return 'the built-in store'
    return f"Graphite at {getattr(backend, 'host', '?')}:{getattr(backend, 'port', '?')}"


# ── Failures, as something a page can show ───────────────────────────────────

def explain(error: BaseException, backend: Any = None) -> Tuple[int, Dict[str, Any]]:
    """
    (HTTP status, body) for a failed query.

    400  the query itself cannot be answered (a time that is not a time);
    503  the back-end is not answering: the Graphite server is down or
         unreachable, the store's file cannot be read;
    502  something answered on the Graphite address, but not Graphite.

    Never 500: none of these is a fault of this server, and a page shows
    them as "no answer", not as an error.
    """
    import requests
    from ..utils.graphite import GraphiteUnavailable

    kind = kind_of(backend) if backend is not None else backend_kind()
    where = describe(backend) if backend is not None else (
        'the built-in store' if kind == BUILTIN else 'the Graphite server')
    detail = str(error).split('\n')[0][:300]

    def body(reason: str, message: str) -> Dict[str, Any]:
        return {'error': message, 'message': message, 'reason': reason, 'backend': kind}

    if isinstance(error, metric_store.MetricStoreError):
        return 503, body('unreachable', f'The built-in store cannot be read ({detail}).')
    if kind == BUILTIN and isinstance(error, ValueError):
        return 400, body('bad_request', detail)
    if isinstance(error, GraphiteUnavailable):
        return 503, body('unreachable', f'{where[:1].upper()}{where[1:]} is not answering.')
    # GraphiteClient wraps what requests raised; the original says which it was.
    seen, cause = set(), error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        response = getattr(cause, 'response', None)
        status = getattr(response, 'status_code', None)
        if isinstance(status, int) and 400 <= status < 500:
            return 400, body('bad_request', f'Graphite did not accept the query ({detail}).')
        cause = cause.__cause__ or cause.__context__
    if isinstance(error, (requests.RequestException, TimeoutError, OSError)):
        return 503, body('unreachable', f'{where[:1].upper()}{where[1:]} is not answering.')
    if isinstance(error, ValueError):
        return 502, body('bad_answer', f'{where[:1].upper()}{where[1:]} answered, but not with data ({detail}).')
    return 503, body('unreachable', f'{where[:1].upper()}{where[1:]} could not be read ({detail}).')


# ── Writing ──────────────────────────────────────────────────────────────────

_listener: Optional[CarbonListener] = None
_services_started = False
_http_pusher = None


def push_target(config: Optional[Dict[str, Any]] = None) -> Tuple[str, int]:
    """
    (host, port) that speaks Carbon's line protocol for this experiment: what
    the native acquisition is given. Host '' means "send nothing".
    """
    current = settings(config)
    if current['backend'] == GRAPHITE:
        return current['graphite_host'], current['carbon_port']
    if not current['listener_enabled']:
        return '', current['listener_port']
    host = current['listener_host']
    # Listening on every address is reached through this computer's own.
    return ('127.0.0.1' if host in ('0.0.0.0', '') else '::1' if host == '::' else host,
            current['listener_port'])


def local_target(config: Optional[Dict[str, Any]] = None) -> Tuple[str, int]:
    """(host, port) for a writer inside this process (utils/carbon.py)."""
    current = settings(config)
    if current['backend'] == GRAPHITE:
        return current['graphite_host'], current['carbon_port']
    return BUILTIN_HOST, current['listener_port']


def write_builtin(points: Sequence[Sequence[Any]]) -> int:
    """Queue points in the built-in store; how many were taken."""
    return _synced_store().add_many(points)


def write(points: Sequence[Sequence[Any]]) -> int:
    """
    Send ``(name, value, timestamp)`` points to wherever this experiment
    keeps them. Returns how many were taken; raises ConnectionError when the
    Graphite server does not take them.
    """
    points = list(points)
    current = settings()
    if current['backend'] == BUILTIN:
        return write_builtin(points)
    global _http_pusher
    from ..utils.carbon import CarbonPusher, send_lines
    if _http_pusher is None:
        _http_pusher = CarbonPusher('http-push')
    host, port = current['graphite_host'], current['carbon_port']
    if not host:
        raise ConnectionError('No Graphite server is set.')
    now = time.time()
    lines = [(str(name), float(value), now if stamp is None else float(stamp))
             for name, value, stamp in points]
    if not send_lines(_http_pusher, host, port, lines):
        raise ConnectionError(f'The Graphite server at {host}:{port} did not take the values.')
    return len(lines)


# ── The listener and the store, for the running server ───────────────────────

def start() -> None:
    """Called once by the server (main.py), not by importing the application:
    tests and terminal commands open no port."""
    global _services_started
    _services_started = True
    apply()


def apply() -> None:
    """Bring the listener and the store in line with conf/stats.json. Called
    after the settings change; does nothing about the listener unless the
    server started it."""
    global _listener
    current = settings()
    if current['backend'] == BUILTIN:
        try:
            _synced_store()
        except Exception as e:
            logger.error(f'The built-in metric store could not be prepared: {e}')
    if not _services_started:
        return
    wanted = ((current['listener_host'], current['listener_port'])
              if current['backend'] == BUILTIN and current['listener_enabled'] else None)
    with _lock:
        listener = _listener
        if listener is not None and (wanted is None or (listener.host, listener.port) != wanted):
            listener.stop()
            listener = _listener = None
        if wanted is not None and listener is None:
            listener = _listener = CarbonListener(write_builtin, wanted[0], wanted[1])
            listener.start()


def stop() -> None:
    """At shutdown: close the port, write what is queued, let go of the file."""
    global _listener, _services_started
    with _lock:
        listener, _listener = _listener, None
        _services_started = False
    if listener is not None:
        listener.stop()
    metric_store.close_store()


def listener_status() -> Dict[str, Any]:
    current = settings()
    with _lock:
        listener = _listener
    wanted = current['backend'] == BUILTIN and current['listener_enabled']
    if listener is not None:
        state = listener.status()
    else:
        state = {'listening': False, 'host': current['listener_host'], 'port': current['listener_port'],
                 'error': None, 'connections': 0, 'last_point': None, 'lines': 0, 'accepted': 0,
                 'rejected': 0, 'connections_total': 0, 'connections_refused': 0}
    state['enabled'] = bool(wanted)
    # Whether this process is the server at all (not a test, not a command).
    state['running'] = _services_started
    return state


# A run going this long with no rate arriving is worth a word.
NO_RATES_AFTER_S = 60.0


def _run_publishes_rates(daq) -> bool:
    """Whether the run's boards send rates to the store: real CAEN boards and
    SIS3316s do; plug-in driver boards do not, and simulated or demo boards
    have their sending switched off on purpose."""
    try:
        from . import demo
        if getattr(daq, 'test_flag', False) or demo.enabled():
            return False
        from ..hardware.daq import registry as daq_drivers
        from .sis3316_acquisition import is_sis3316
        for board in daq.get_boards():
            if board.get('simulated') or demo.is_simulated(board):
                continue
            if is_sis3316(board) or daq_drivers.driver_key(board) == daq_drivers.CAEN:
                return True
    except Exception:
        return True
    return False


def receiving_problem() -> Optional[Dict[str, Any]]:
    """Why the built-in store is not receiving the acquisition's rates, or None.

    The acquisition sends its rates to the listener (push_target), so a port
    taken by another program (often a Graphite server) means no rate history,
    no rate alerts and empty trends, although the store itself opens fine.
    'severe' is True for that; a run going with nothing arriving for a minute
    is only a warning (a run of boards that publish no rates is possible)."""
    current = settings()
    if current['backend'] != BUILTIN:
        return None
    state = listener_status()
    if not state.get('enabled'):
        return None
    if not state.get('running'):
        return None                          # not the server (a test, a command)
    port = state.get('port')
    if not state.get('listening'):
        why = state.get('error') or f'port {port} is not open'
        return {'severe': True, 'message': f'The built-in store is not receiving rates: {why[:1].lower()}{why[1:]}',
                'hint': 'Choose another port in Settings, Monitoring, or stop the program that holds it.'}
    try:
        from .daq_manager import get_daq_manager
        daq = get_daq_manager()
        if not daq.is_running() or not _run_publishes_rates(daq):
            return None
        started = daq.get_start_time()
        from datetime import datetime
        began = datetime.fromisoformat(str(started)).timestamp() if started else None
    except Exception:
        return None
    now = time.time()
    if began is None or now - began < NO_RATES_AFTER_S:
        return None
    last = state.get('last_point')
    if last is None or now - float(last) > NO_RATES_AFTER_S:
        quiet = int(now - max(float(last or 0), began))
        return {'severe': False,
                'message': f'No rates have reached the built-in store for {quiet} s while a run is going.',
                'hint': f'Check that nothing else answers on port {port}, and the board health page.'}
    return None


def status() -> Dict[str, Any]:
    """What Settings → Monitoring shows about where the series are kept."""
    current = settings()
    out: Dict[str, Any] = {'backend': current['backend'], 'settings': current,
                           'listener': listener_status(), 'store': None}
    if current['backend'] == BUILTIN:
        try:
            out['store'] = _synced_store().info()
        except Exception as e:
            out['store'] = {'error': str(e)}
    return out
