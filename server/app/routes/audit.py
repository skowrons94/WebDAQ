# app/routes/audit.py
"""
Reading the audit trail (app/services/audit.py): who did what, and when.

    GET /audit                the experiment's entries      operators, administrators
    GET /audit/installation   the installation's entries    administrators
    GET /audit/export         either, as CSV                the same as the two above

Not for viewers: the trail names people and where they connected from. All
three are reads, so asking is itself not recorded.
"""
import csv
import io
import os
import re
from datetime import datetime

from flask import Blueprint, Response, jsonify, request

from ..services import audit
from ..utils.jwt_utils import (current_account, has_experiment_role, is_installation_admin,
                               jwt_required_custom)

bp = Blueprint('audit', __name__)


@bp.errorhandler(audit.QueryError)
def _bad_query(error):
    return jsonify({'error': str(error)}), 400


def _refuse(scope: str):
    """None when this account may read `scope`, otherwise the refusal."""
    # The experiment's trail: for those who operate THIS experiment (the role
    # its access list gives them). The installation's: for its administrators.
    needed = 'admin' if scope == 'installation' else 'operator'
    allowed = is_installation_admin() if scope == 'installation' else has_experiment_role('operator')
    if current_account() is None or not allowed:
        whom = 'an administrator' if needed == 'admin' else 'an operator or an administrator'
        return jsonify({'message': f'Only {whom} can read this: it shows who did what.',
                        'code': 'audit_role'}), 403
    return None


def _listing(scope: str):
    refusal = _refuse(scope)
    if refusal:
        return refusal
    filters = audit.parse_filters(request.args)
    limit = audit.parse_limit(request.args.get('limit'))
    cursor = audit.parse_cursor(request.args.get('cursor'))
    entries, next_cursor = audit.search(scope, filters, limit=limit, cursor=cursor)
    return jsonify({'entries': entries, 'next_cursor': next_cursor, 'scope': scope,
                    'kinds': list(audit.KINDS)}), 200


@bp.route('/audit', methods=['GET'])
@jwt_required_custom
def list_entries():
    """The experiment's entries, newest first. Filters: since, until (ISO
    times), user, action (start of the machine key), kind, run, q (any text),
    refused=1; limit (at most 500) and cursor (from the answer before) page."""
    return _listing('experiment')


@bp.route('/audit/installation', methods=['GET'])
@jwt_required_custom
def list_installation_entries():
    """The same for the installation's file: accounts, logins, its settings."""
    return _listing('installation')


def _day(ts) -> str:
    return datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d')


def _export_name(scope: str, filters, entries) -> str:
    """audit-<experiment>-<first day>_<last day>.csv: what it is, of what, for when."""
    if scope == 'installation':
        subject = 'installation'
    else:
        # The working directory is the experiment; its name is what the shift
        # calls it.
        subject = re.sub(r'[^A-Za-z0-9._-]+', '-', os.path.basename(os.getcwd())).strip('-.')
        subject = subject[:60] or 'experiment'
    try:
        times = [e['ts'] for e in entries if isinstance(e.get('ts'), (int, float))]
        first = filters['since'] if filters['since'] is not None else (min(times) if times else None)
        last = filters['until'] if filters['until'] is not None else (max(times) if times else None)
        if first is None or last is None:
            period = _day(datetime.now().timestamp())
        else:
            period = _day(first) if _day(first) == _day(last) else f'{_day(first)}_{_day(last)}'
    except (ValueError, OverflowError, OSError):
        period = 'period'
    return f'audit-{subject}-{period}.csv'


@bp.route('/audit/export', methods=['GET'])
@jwt_required_custom
def export_entries():
    """Everything the filters match, as a CSV file. ?scope=installation for
    the installation's entries (administrators)."""
    scope = (request.args.get('scope') or 'experiment').strip().lower()
    if scope not in ('experiment', 'installation'):
        return jsonify({'error': "'scope' is 'experiment' or 'installation'."}), 400
    refusal = _refuse(scope)
    if refusal:
        return refusal
    filters = audit.parse_filters(request.args)
    # The page sends the same query as for its list: checked the same, though
    # the file is everything the filters match, from the newest.
    audit.parse_limit(request.args.get('limit'))
    audit.parse_cursor(request.args.get('cursor'))
    entries, _ = audit.search(scope, filters, limit=None)

    out = io.StringIO(newline='')
    writer = csv.writer(out, lineterminator='\r\n')
    for row in audit.csv_rows(entries):
        writer.writerow(row)
    name = _export_name(scope, filters, entries)
    # With a byte-order mark: Excel otherwise reads the names as Latin-1.
    return Response('﻿' + out.getvalue(), content_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{name}"',
                             'Access-Control-Expose-Headers': 'Content-Disposition',
                             'Cache-Control': 'no-store'})
