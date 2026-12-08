import os
from datetime import datetime
from typing import Dict, Any
from flask import Blueprint, jsonify, request

from ..services.stats_manager import StatsManager
from ..services.pinned_metrics import PinnedMetricError
from ..services import metric_store, metrics
from ..services.daq_manager import get_daq_manager
from ..utils.jwt_utils import jwt_required_custom
from ..runs import controller as run_controller, records as run_records, state as run_state

bp = Blueprint('stats', __name__)

# Initialize StatsManager with single Graphite client
stats_manager = StatsManager(graphite_host='localhost', graphite_port=80)

# Initialize DAQ manager for accessing save flag
TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')
daq_mgr = get_daq_manager(test_flag=TEST_FLAG)

DEBUG = os.getenv('DEBUG', False)


def _run_recording_started(run_number):
    """stats.csv of a saved run that has just started (runs/controller.py):
    what did not start, in words, or None. Not opened twice for one run."""
    if stats_manager.collecting and stats_manager.current_run_number == int(run_number):
        return None
    if not stats_manager.start_run(int(run_number)):
        return 'metrics are not recorded'
    return None


def _run_recording_ended():
    if stats_manager.collecting:
        stats_manager.stop_run()


run_controller.add_recording(_run_recording_started, _run_recording_ended)


def _client():
    """What the series are read from: the built-in store or the Graphite
    server, whichever the experiment uses (services/metrics.py)."""
    return stats_manager.metric_client


def _metric_failure(error, client=None):
    """
    A query the back-end could not answer, as something a page can show.

    503 when the Graphite server (or the store's file) is not answering, 400
    when the question itself was wrong, never 500: a metric server that is
    down is not a fault of this one, and the pages show it as "no answer".
    """
    try:
        status, body = metrics.explain(error, client if client is not None else _client())
    except Exception:
        status, body = 503, {'error': 'The metric back-end could not be read.',
                             'message': 'The metric back-end could not be read.',
                             'reason': 'unreachable', 'backend': stats_manager.get_backend_kind()}
    return jsonify(body), status


def _series(metric, scale=None):
    """The answer of the routes that return one metric over a window:
    [[time, value], ...], empty when the metric has no data (yet)."""
    from_time = request.args.get('from', '-10s')
    until_time = request.args.get('until', 'now')
    client = _client()
    try:
        data = client.get_data(metric, from_time, until_time)
    except Exception as e:
        return _metric_failure(e, client)
    if scale is not None:
        data = [(moment, None if value is None else value * scale) for moment, value in data]
    # The back-ends give the server's local clock without a zone; sent as is,
    # a JSON date calls it GMT and a page off UTC read every sample an hour or
    # more away from when it was taken (and a fresh reading as stale).
    data = [(_aware(moment), value) for moment, value in data]
    return jsonify(data), 200


def _aware(moment):
    """A naive datetime is the server's local time: give it that zone."""
    if isinstance(moment, datetime) and moment.tzinfo is None:
        return moment.astimezone()
    return moment

# Configuration Management Endpoints

@bp.route('/stats/graphite_config', methods=['GET'])
@jwt_required_custom
def get_graphite_config():
    """Get current Graphite server configuration."""
    try:
        config = stats_manager.get_config_info()
        current = metrics.settings(stats_manager.stats_config)
        return jsonify({
            'graphite_host': config['graphite_host'],
            'graphite_port': config['graphite_port'],
            'graphite_prefix': config['graphite_prefix'],
            # Where the DAQ writes its rates (Carbon, plaintext); the port
            # above is the web API that reads them back.
            'carbon_port': int(stats_manager.stats_config.get('carbon_port', 2003) or 2003),
            # Where the series are kept: 'builtin' (WebDAQ's own store) or
            # 'graphite' (the server above), and the built-in store's settings.
            'metric_backend': config['metric_backend'],
            'listener_enabled': current['listener_enabled'],
            'listener_host': current['listener_host'],
            'listener_port': current['listener_port'],
            'retention': current['retention'],
            'retention_limits': {key: list(limits) for key, limits in
                                 metric_store.RETENTION_LIMITS.items()},
        }), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/graphite_config', methods=['POST'])
@jwt_required_custom
def set_graphite_config():
    """Update where the rates and trends are kept, and how.

    Every field is optional and they are independent:

    * 'metric_backend': 'builtin' (WebDAQ's own store) or 'graphite';
    * 'graphite_host' + 'graphite_port' (+ 'carbon_port'): the Graphite server;
    * 'listener_enabled', 'listener_host', 'listener_port': the port on which
      the built-in store takes Graphite (Carbon) lines;
    * 'retention': {'raw_days', 'minute_days', 'ten_minute_days'} of the
      built-in store;
    * 'graphite_prefix': the root of the metric tree caendaq publishes rates
      under. It names the experiment ('daq.rates.12c12c'), not a board.
      Sending it alone is allowed, so switching campaign does not mean
      re-entering the server.
    """
    try:
        data = request.get_json(silent=True) or {}
        graphite_host = data.get('graphite_host')
        graphite_port = data.get('graphite_port')
        graphite_prefix = data.get('graphite_prefix')
        store_fields = ('metric_backend', 'listener_enabled', 'listener_host', 'listener_port',
                        'retention')

        if (graphite_prefix is None and not any(name in data for name in store_fields)
                and (not graphite_host or not graphite_port)):
            return jsonify({'error': 'Missing graphite_host or graphite_port'}), 400

        # Everything is checked before anything is saved: a bad field must not
        # leave half of the change applied.
        if graphite_host is not None and not isinstance(graphite_host, str):
            return jsonify({'error': 'The Graphite host is a name or an address'}), 400
        if graphite_host:
            graphite_host = str(graphite_host).strip()
            for scheme in ('http://', 'https://'):
                if graphite_host.lower().startswith(scheme):
                    graphite_host = graphite_host[len(scheme):]
            graphite_host = graphite_host.rstrip('/')
            if not graphite_host or any(c in graphite_host for c in ' /:'):
                return jsonify({'error': 'The Graphite host is a name or an address, without http:// or a port'}), 400
        changes = {}
        try:
            for name in ('graphite_port', 'carbon_port', 'listener_port'):
                if data.get(name) is not None:
                    changes[name] = metrics.check_port(data[name], name)
            if 'metric_backend' in data:
                if data['metric_backend'] not in metrics.BACKENDS:
                    raise ValueError("metric_backend is 'builtin' or 'graphite'")
                changes['metric_backend'] = data['metric_backend']
            if 'listener_enabled' in data:
                if not isinstance(data['listener_enabled'], bool):
                    raise ValueError('listener_enabled is true or false')
                changes['listener_enabled'] = data['listener_enabled']
            if 'listener_host' in data:
                changes['listener_host'] = metrics.check_listener_host(data['listener_host'])
            if 'retention' in data:
                changes['retention'] = metric_store.check_retention(data['retention'])
            if graphite_prefix is not None:
                graphite_prefix = stats_manager.normalize_prefix(graphite_prefix)
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        if graphite_host and 'graphite_port' in changes:
            changes['graphite_host'] = graphite_host
        else:
            # The server is a host and its port together, as before.
            changes.pop('graphite_port', None)
        if (changes.get('metric_backend') == metrics.GRAPHITE and 'graphite_host' not in changes
                and not str(stats_manager.stats_config.get('graphite_host') or '').strip()):
            return jsonify({'error': 'To use a Graphite server, give its host and web port.'}), 400

        if 'graphite_host' in changes:
            # Update the stats_manager's graphite client
            stats_manager.graphite_client.host = changes['graphite_host']
            stats_manager.graphite_client.port = changes['graphite_port']
            # IMPORTANT: Update base_url as well since it's cached
            stats_manager.graphite_client.base_url = (
                f"http://{changes['graphite_host']}:{changes['graphite_port']}")
            # A new address has no history of failures.
            if hasattr(stats_manager.graphite_client, 'reset_breaker'):
                stats_manager.graphite_client.reset_breaker()

        if changes:
            stats_manager.stats_config.update(changes)
            if graphite_prefix is None and not stats_manager._save_config(stats_manager.stats_config):
                return jsonify({'error': 'The settings could not be written to conf/stats.json.'}), 500

        if graphite_prefix is not None:
            try:
                graphite_prefix = stats_manager.set_graphite_prefix(graphite_prefix)
            except ValueError as e:
                return jsonify({'error': str(e)}), 400

        # The listener and the store's retention follow the file at once.
        try:
            metrics.apply()
        except Exception as e:
            stats_manager.logger.error(f'The metric settings were saved but not applied: {e}')

        # Push the new settings to a running acquisition so caendaq's rate
        # publisher retargets immediately: the Graphite server's Carbon port,
        # or the built-in store's listener on this computer.
        try:
            from ..services.caen_acquisition import get_caen_acquisition
            host, port = metrics.push_target(stats_manager.stats_config)
            get_caen_acquisition(TEST_FLAG).set_graphite(
                host, port=port, prefix=stats_manager.get_graphite_prefix())
        except Exception:
            pass

        return jsonify({'message': 'Monitoring configuration updated',
                        'graphite_prefix': stats_manager.get_graphite_prefix(),
                        'metric_backend': stats_manager.get_backend_kind(),
                        'listener': metrics.listener_status()}), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/sampling', methods=['GET'])
@jwt_required_custom
def get_sampling():
    """Rate sampling cadence, in ms, plus the range the backend accepts.

    'active_interval_ms' is what the RUNNING collector is using, which differs
    from the stored value only in the window between changing the setting and
    starting the next run (or when no run is active, where it is null).
    """
    try:
        sampling = stats_manager.get_sampling()
        try:
            from ..services.caen_acquisition import get_caen_acquisition
            sampling['active_interval_ms'] = get_caen_acquisition(TEST_FLAG).stats_interval()
        except Exception:
            sampling['active_interval_ms'] = None
        return jsonify(sampling), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/sampling', methods=['POST'])
@jwt_required_custom
def set_sampling():
    """Set the rate sampling cadence and apply it to a live run.

    One number drives three things, because caendaq does them in one tick: how
    often rates are recomputed, the window they are averaged over, and how often
    they reach Graphite. It is persisted to conf/stats.json so the next run
    starts with it, AND pushed to a running collector, which applies it to the
    tick already in flight.

    Body: {"stats_interval_ms": 10000, "stats_first_interval_ms": 2000}
    Either field may be sent alone.
    """
    try:
        data = request.get_json(silent=True) or {}
        interval = data.get('stats_interval_ms')
        first = data.get('stats_first_interval_ms')
        if interval is None and first is None:
            return jsonify({'error': 'Missing stats_interval_ms or stats_first_interval_ms'}), 400

        try:
            sampling = stats_manager.set_sampling(interval, first)
        except ValueError as e:
            return jsonify({'error': str(e)}), 400

        # Apply to a live run so the operator sees the page change pace now,
        # rather than only from the next run. Changing only the first-tick pacing
        # has nothing to apply — it is consumed when a collector is created.
        active = None
        if interval is not None:
            try:
                from ..services.caen_acquisition import get_caen_acquisition
                active = get_caen_acquisition(TEST_FLAG).set_stats_interval(
                    sampling['stats_interval_ms'])
            except Exception:
                active = None
        sampling['active_interval_ms'] = active
        return jsonify(sampling), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/paths', methods=['GET'])
@jwt_required_custom
def get_paths():
    """Get all configured metric paths."""
    try:
        paths = stats_manager.get_paths()
        return jsonify(paths), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/paths', methods=['POST'])
@jwt_required_custom
def add_path():
    """Add a new metric path to the configuration."""
    from ..utils import inputs
    from ..services.stats_manager import path_problem
    data = inputs.body()
    problem = path_problem(data.get('path')) if data.get('path') is not None else 'Missing required field: path'
    if problem:
        return jsonify({'error': problem, 'message': problem, 'field': 'path'}), 400
    path = data['path'].strip()
    alias = inputs.text(data, 'alias', max_len=100)
    unit = inputs.text(data, 'unit', max_len=30)
    try:
        if stats_manager.add_path(path, alias, unit):
            return jsonify({'message': 'Path added successfully', 'path': path}), 201
        else:
            return jsonify({'error': 'Failed to add path or path already exists'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/paths', methods=['DELETE'])
@jwt_required_custom
def remove_path_by_body():
    """Remove a monitored path named in the body: {"path": "..."} as stored, or
    {"index": n}, its place in GET /stats/paths. For a path too long or too odd
    to put in an address."""
    from ..utils import inputs
    data = inputs.body()
    paths = stats_manager.get_paths()
    if 'index' in data:
        n = inputs.integer(data, 'index', lo=0, hi=max(len(paths) - 1, 0), required=True)
        if not paths:
            return jsonify({'error': 'No path to remove.', 'message': 'No path to remove.'}), 404
        target = paths[n].get('path')
    else:
        target = data.get('path')
    if not isinstance(target, str) or not stats_manager.remove_path(target):
        return jsonify({'error': 'Path not found', 'message': 'Path not found'}), 404
    return jsonify({'message': 'Path removed successfully'}), 200


@bp.route('/stats/paths/<path:path>', methods=['DELETE'])
@jwt_required_custom
def remove_path(path):
    """Remove a metric path from the configuration."""
    try:
        if stats_manager.remove_path(path):
            return jsonify({'message': 'Path removed successfully'}), 200
        else:
            return jsonify({'error': 'Path not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/paths/<path:path>', methods=['PUT'])
@jwt_required_custom
def update_path(path):
    """Update a metric path configuration."""
    from ..utils import inputs
    data = inputs.body()
    alias = inputs.text(data, 'alias', max_len=100)
    enabled = inputs.boolean(data, 'enabled')
    unit = inputs.text(data, 'unit', max_len=30)
    try:

        if stats_manager.update_path(path, alias, enabled, unit):
            return jsonify({'message': 'Path updated successfully'}), 200
        else:
            return jsonify({'error': 'Path not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# Pinned metrics: the readings an experiment puts at the top of the Stats page.

@bp.route('/stats/pinned', methods=['GET'])
@jwt_required_custom
def get_pinned():
    """The pinned cards, in order: [{path, label, unit, decimals, enabled}]."""
    try:
        return jsonify({'pinned': stats_manager.get_pinned()}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/pinned', methods=['PUT', 'POST'])
@jwt_required_custom
def set_pinned():
    """Replace the pinned list.

    Body: {"pinned": [{"path": "...", "decimals": 2}, "another.path"]}. Every
    path is one of the monitored metrics (/stats/paths), which is where a
    card's label and unit come from.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'pinned' not in data:
        return jsonify({'error': 'Send the pinned metrics as {"pinned": [...]}.'}), 400
    try:
        return jsonify({'pinned': stats_manager.set_pinned(data['pinned'])}), 200
    except PinnedMetricError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# Run Management Endpoints

@bp.route('/stats/run/<int:run_number>/start', methods=['POST'])
@jwt_required_custom
def start_stats_run(run_number):
    """Start statistics collection for a new run."""
    try:
        # Only start stats collection if save data is enabled
        if not daq_mgr.get_save_data():
            return jsonify({'error': 'Cannot start stats collection when save data is disabled'}), 400
        # During a run: only for that run, and a second start is not a restart.
        if run_state.is_running():
            if int(run_number) != int(daq_mgr.get_run_number()):
                message = f'Run {daq_mgr.get_run_number()} is going: stats.csv cannot be started for run {run_number}.'
                return jsonify({'error': message, 'message': message}), 409
            if stats_manager.collecting and stats_manager.current_run_number == int(run_number):
                return jsonify({'message': 'Already collecting for this run', 'run_number': run_number}), 200
        elif run_records.run_exists(run_number):
            # Between runs: never into a run that exists (its stats.csv would be overwritten).
            message = f'Run {run_number} already exists: its stats.csv is kept.'
            return jsonify({'error': message, 'message': message, 'code': 'run_exists'}), 409

        if stats_manager.start_run(run_number):
            return jsonify({
                'message': 'Stats collection started',
                'run_number': run_number
            }), 200
        else:
            return jsonify({'error': 'Failed to start stats collection'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/run/stop', methods=['POST'])
@jwt_required_custom
def stop_stats_run():
    """Stop statistics collection for current run."""
    try:
        if stats_manager.stop_run():
            return jsonify({'message': 'Stats collection stopped'}), 200
        # Already stopped (the run's stop closes it on the server too): the
        # caller wanted it stopped, and it is.
        return jsonify({'message': 'Stats collection was not running'}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bp.route('/stats/run/status', methods=['GET'])
@jwt_required_custom
def get_stats_run_status():
    """Get current stats collection status."""
    try:
        info = stats_manager.get_config_info()
        return jsonify(info), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# Data Retrieval Endpoints

@bp.route('/stats/connection', methods=['GET'])
@jwt_required_custom
def get_connection_status():
    """
    Is what the series are read from answering?

    The metrics page shows this as a light: without it, a server that is down
    looks exactly like a set of metrics that happen to have no data.
    'backend' says which it is ('builtin' or 'graphite') and 'label' how to
    name it on a page.
    """
    config = stats_manager.get_config_info()
    client = _client()
    builtin = metrics.kind_of(client) == metrics.BUILTIN
    answer = {
        'backend': metrics.kind_of(client),
        'label': 'Built-in store' if builtin else f"{config.get('graphite_host')}:{config.get('graphite_port')}",
        'host': 'built-in' if builtin else config.get('graphite_host'),
        'port': None if builtin else config.get('graphite_port'),
    }
    try:
        reachable = client.check_connection()
    except Exception as e:
        return jsonify({**answer, 'reachable': False, 'error': str(e)}), 200

    if reachable:
        error = ''
    elif builtin:
        error = 'The built-in store (metrics.db in the experiment directory) cannot be read.'
    else:
        error = 'No answer from the Graphite server.'
    # Readable is not receiving: the light says so when no rate arrives.
    problem = metrics.receiving_problem() if builtin and reachable else None
    return jsonify({**answer, 'reachable': bool(reachable), 'error': error,
                    'receiving_error': problem['message'] if problem else '',
                    # A warning (a run sending nothing for a minute) is not "down".
                    'receiving_severe': bool(problem and problem.get('severe'))}), 200


@bp.route('/stats/browse', methods=['GET'])
@jwt_required_custom
def browse_metrics():
    """
    One level of the metric tree, for picking metrics instead of typing their
    paths.

    Query parameters:
    - prefix: the branch to open ('' for the root, 'accelerator' for its children)
    - search: match anywhere in the tree instead of walking it level by level

    Returns {'nodes': [{'path', 'is_leaf'}], 'prefix': str}.
    """
    prefix = (request.args.get('prefix') or '').strip('.')
    search = (request.args.get('search') or '').strip()
    client = _client()

    try:
        if search:
            # Graphite matches one level at a time, so a free-text search has to
            # be asked for at each depth. Three levels covers the trees in use
            # here and keeps this to a few quick queries.
            nodes = []
            seen = set()
            for depth in range(3):
                pattern = '.'.join(['*'] * depth + [f'*{search}*']) if depth else f'*{search}*'
                for node in client.find_metrics(pattern):
                    if node['path'] not in seen:
                        seen.add(node['path'])
                        nodes.append(node)
            nodes.sort(key=lambda n: n['path'])
            return jsonify({'nodes': nodes, 'prefix': ''}), 200

        query = f'{prefix}.*' if prefix else '*'
        return jsonify({
            'nodes': client.find_metrics(query),
            'prefix': prefix,
        }), 200
    except Exception as e:
        return _metric_failure(e, client)


@bp.route('/stats/recent', methods=['GET'])
@jwt_required_custom
def recent_metrics_route():
    """Metrics with a value in the last hour (?window=-1h), latest value and a
    short trend each, leaving out this DAQ's own rates. ?refresh=1 skips the
    one-minute cache."""
    from ..services.metric_discovery import recent_metrics
    from ..services.caen_acquisition import _graphite_from_stats
    window = request.args.get('window', '-1h')
    if not window.startswith('-') or len(window) > 8:
        return jsonify({'error': 'window must look like -1h or -30min'}), 400
    try:
        metric_store.parse_offset(window)
    except ValueError:
        return jsonify({'error': 'window must look like -1h or -30min'}), 400
    refresh = request.args.get('refresh', '').lower() in ('1', 'true', 'yes')
    client = _client()
    try:
        _, _, prefix = _graphite_from_stats()
        return jsonify(recent_metrics(client, [prefix, metrics.DEFAULT_RATE_PREFIX, metrics.LEGACY_RATE_PREFIX], window, refresh)), 200
    except Exception as e:
        return _metric_failure(e, client)


@bp.route('/stats/metric/<path:metric>', methods=['GET'])
@jwt_required_custom
def get_metric(metric):
    """
    Get data for a specific metric.

    Query parameters:
    - from: Start time (default: '-10s')
    - until: End time (default: 'now')

    A metric that does not exist, or has no data yet, is an empty list. When
    the back-end is not answering the status is 503 and the body says why
    ('reason': 'unreachable').
    """
    if DEBUG:
        return jsonify([]), 200
    return _series(metric)


@bp.route('/stats/metric/<path:metric>/last', methods=['GET'])
@jwt_required_custom
def get_metric_last_value(metric):
    """Get the last non-null value for a metric."""
    try:
        from_time = request.args.get('from', '-10s')
        if stats_manager.get_backend_kind() == metrics.BUILTIN:
            try:
                metric_store.parse_time(from_time, 0)
            except ValueError as e:
                return _metric_failure(e)
        value, timestamp = stats_manager.get_last_value(metric, from_time)

        if value is None:
            return jsonify({
                'value': None,
                'timestamp': None
            }), 200

        return jsonify({
            'value': value,
            'timestamp': _aware(timestamp).isoformat() if timestamp else None
        }), 200
    except Exception as e:
        return _metric_failure(e)


# ── Legacy routes ────────────────────────────────────────────────────────────
#
# Everything from here to the error handlers reads metrics by the names ONE
# laboratory gave them: three readings of its accelerator, and the rates of a
# board under the prefix and board names its DAQ once published. The pages no
# longer call any of them (a dashboard card that carries one of the old names
# is read through /stats/metric, see seriesRoute in the pages' metric-store).
# They stay only for scripts written against them, and can be removed together.
# Nothing new goes here: /stats/metric/<path> works for any experiment.
#
# All of them go through the experiment's back-end like every other reader,
# and answer as /stats/metric does: [] when there is no such metric or no
# data, 503 with a reason when the back-end is not answering.

@bp.route('/stats/terminal_voltage', methods=['GET'])
def get_terminal_voltage():
    """Get terminal voltage (legacy endpoint)."""
    return _series('accelerator.terminal_voltage')


@bp.route('/stats/extraction_voltage', methods=['GET'])
def get_extraction_voltage():
    """Get extraction voltage (legacy endpoint)."""
    return _series('accelerator.extraction_voltage')


@bp.route('/stats/column_current', methods=['GET'])
def get_column_current():
    """Get column current (legacy endpoint)."""
    return _series('accelerator.upcharge_current')


def _board_rate(leaf, scale=None):
    """One of a board's rate series, by the names the DAQ used to publish
    them under (the board's name, not its id)."""
    board_id = request.args.get('board_id')
    board_name = request.args.get('board_name')
    channel = request.args.get('channel')
    if not all([board_id, board_name, channel]):
        return jsonify({'error': 'Missing required parameters: board_id, board_name, or channel'}), 400
    return _series(f'{metrics.LEGACY_RATE_PREFIX}.{board_name}.ch_{channel}.{leaf}', scale)


@bp.route('/stats/board_rates', methods=['GET'])
def get_board_rates():
    """Get board total rate (legacy endpoint)."""
    return _board_rate('totalRate')


@bp.route('/stats/board_rates_pu', methods=['GET'])
def get_board_rates_pu():
    """Get board pile-up rate (legacy endpoint)."""
    return _board_rate('pileRate')


@bp.route('/stats/board_rates_satu', methods=['GET'])
def get_board_rates_satu():
    """Get board saturation rate (legacy endpoint)."""
    return _board_rate('satuRate')


@bp.route('/stats/board_rates_lost', methods=['GET'])
def get_board_rates_lost():
    """Get board lost rate (legacy endpoint)."""
    return _board_rate('lostRate')


@bp.route('/stats/board_rates_dt', methods=['GET'])
def get_board_rates_dt():
    """Get board dead time, as a percentage (legacy endpoint)."""
    return _board_rate('deadTime', scale=100)


@bp.errorhandler(404)
def not_found(error):
    return jsonify({'error': 'Not found'}), 404


@bp.errorhandler(500)
def internal_error(error):
    return jsonify({'error': 'Internal server error'}), 500