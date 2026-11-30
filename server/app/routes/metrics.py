# app/routes/metrics.py
"""
Sending values to WebDAQ, and what its own store of them is doing.

A laboratory's slow-control script on another computer does not need a
Graphite server to have its readings next to the run: it posts them here,
with a login, and they appear on the Stats page like any other metric.

    POST /metrics/push
    {"metrics": [{"name": "lab.vacuum.pressure", "value": 2.1e-6},
                 {"name": "lab.cooling.flow", "value": 3.4, "timestamp": 1764500000}]}

or one value as {"name": ..., "value": ...}, or Graphite's own lines as plain
text ("lab.vacuum.pressure 2.1e-6 1764500000", one per line). Without a
timestamp a value is stamped on arrival.

The values go where the experiment keeps its series: the built-in store, or
the Graphite server if one is used (so the script is the same either way).
On this computer a script can also write the lines to the listener's port
(Settings → Monitoring), which asks for nothing.
"""

import time

from flask import Blueprint, jsonify, request

from ..services import metric_store, metrics
from ..services.carbon_listener import parse_lines
from ..utils.jwt_utils import jwt_required_custom

bp = Blueprint('metrics', __name__)

# A script that has more than this to say sends it in several requests.
MAX_POINTS = 10000
MAX_BODY_BYTES = 2 * 1024 * 1024


def _refuse(message, status=400, **more):
    return jsonify({'message': message, 'error': message, **more}), status


def _from_json(body):
    """(points, problems) from the JSON forms; raises ValueError for a body
    that is not one of them."""
    if 'metrics' in body:
        items = body['metrics']
        if not isinstance(items, list):
            raise ValueError('"metrics" is a list of {"name", "value"} objects.')
    elif 'name' in body:
        items = [body]
    else:
        raise ValueError('Send {"metrics": [{"name": ..., "value": ...}]}, one {"name", "value"}, '
                         'or Graphite lines as plain text.')
    if len(items) > MAX_POINTS:
        raise ValueError(f'At most {MAX_POINTS} values in one request.')
    points, problems = [], []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            problems.append({'index': index, 'reason': 'not an object'})
            continue
        name, value, stamp = item.get('name'), item.get('value'), item.get('timestamp')
        if not metric_store.valid_name(name):
            problems.append({'index': index, 'reason': 'the name is dotted words of letters, digits, _ and -'})
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value \
                or value in (float('inf'), float('-inf')):
            problems.append({'index': index, 'name': name, 'reason': 'the value is a number'})
            continue
        if stamp is not None and (isinstance(stamp, bool) or not isinstance(stamp, (int, float))
                                  or stamp != stamp or stamp <= 0):
            problems.append({'index': index, 'name': name, 'reason': 'the timestamp is epoch seconds'})
            continue
        if stamp is not None and stamp > time.time() + metric_store.MAX_FUTURE_S:
            problems.append({'index': index, 'name': name, 'reason': 'the timestamp is in the future'})
            continue
        points.append((name, float(value), stamp))
    return points, problems


@bp.route('/metrics/push', methods=['POST'])
@jwt_required_custom
def push():
    """Take values from a script (operators and administrators)."""
    if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
        return _refuse('Too much in one request: send it in several.', 413)

    if request.is_json:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _refuse('The body is a JSON object.')
        try:
            points, problems = _from_json(body)
        except ValueError as e:
            return _refuse(str(e))
    else:
        raw = request.get_data(cache=False)
        if len(raw) > MAX_BODY_BYTES:
            return _refuse('Too much in one request: send it in several.', 413)
        parsed, bad = parse_lines(raw)
        if len(parsed) > MAX_POINTS:
            return _refuse(f'At most {MAX_POINTS} values in one request.')
        points = [p for p in parsed if metric_store.valid_name(p[0])]
        rejected_lines = bad + len(parsed) - len(points)
        problems = [{'reason': f'{rejected_lines} line(s) are not "name value timestamp"'}] if rejected_lines else []

    if not points:
        return _refuse('No value could be used.' if problems else 'Nothing was sent.', rejected=problems[:20])

    try:
        accepted = metrics.write(points)
    except ConnectionError as e:
        # The experiment keeps its series on a Graphite server, and it is down.
        return _refuse(str(e), 503, reason='unreachable', backend=metrics.GRAPHITE)
    except Exception as e:
        return _refuse(f'The values could not be stored: {e}', 503, reason='unreachable')

    if accepted < len(points):
        # Taken by the route, not by the store: its queue is full (a flood) or
        # a time is outside what it keeps.
        problems.append({'reason': f'{len(points) - accepted} value(s) were not taken by the store'})
    return jsonify({'accepted': accepted, 'rejected': problems[:20],
                    'rejected_count': len(problems),
                    'backend': metrics.backend_kind()}), 200


@bp.route('/metrics/status', methods=['GET'])
@jwt_required_custom
def status():
    """Where the series are kept and how the built-in store is doing: its
    file and size, the listener's port and whether it is open, what was
    received and what was turned away."""
    return jsonify(metrics.status()), 200
