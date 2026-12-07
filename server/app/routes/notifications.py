# app/routes/notifications.py
"""
REST endpoints for notifications: the transports (Telegram, Zulip, e-mail,
webhooks), the alert rules that decide what is worth a message, the alarms
those rules raise, and who gets told.

Who may do what:

* anyone who can open the experiment sees the rules, the alarms and their
  history;
* an operator acknowledges an alarm and mutes the messages — what a shift
  does at three in the morning;
* an administrator of the experiment edits the rules, the transports (they
  hold the credentials) and the routing.

The older /experiment/*_telegram_settings routes still work — the frontend moved
here, but a bookmark or a script pointing at them does not have to.
"""

import re
import os

from flask import Blueprint, g, request, jsonify

from ..utils.jwt_utils import (current_account, current_token, experiment_admin_required,
                               has_experiment_role, jwt_required_custom)
from ..services.daq_manager import get_daq_manager
from ..services.zulip_notifier import get_zulip_notifier
from ..services.email_notifier import EmailSettingsError, get_email_notifier
from ..services.webhook_notifier import (FORMATS as WEBHOOK_FORMATS, SIGNATURE_HEADER,
                                         WebhookSettingsError, get_webhook_notifier)
from ..services.alerting import (ON_CRITICAL, SEVERITIES, TRANSPORTS, get_alert_manager,
                                 AlertConfigError)
from ..services.alert_delivery import DeliveryError
from ..services.alert_log import get_alert_log
from ..services import alarm_rules, alarm_sources, recovery

bp = Blueprint('notifications', __name__)

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

daq_mgr = get_daq_manager(test_flag=TEST_FLAG)
zulip = get_zulip_notifier()
email = get_email_notifier()
webhook = get_webhook_notifier()
alerts = get_alert_manager()

TRANSPORT_LABELS = {'telegram': 'Telegram', 'zulip': 'Zulip', 'email': 'E-mail', 'webhook': 'Webhook'}


def _refuse(message, status=400):
    # Both names: the older routes of this file answer 'error', the rest of
    # the server 'message', and the pages read either.
    return jsonify({'message': message, 'error': message}), status


def _body():
    """The request's JSON object ({} when there is none)."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _who() -> str:
    account = current_account()
    return str(getattr(account, 'username', '') or 'someone')


def alert_log():
    """The process-wide alert log, looked up per request rather than held: the
    log is also reached from the alerting service and from recovery, and binding
    one instance here would mean two objects writing the same file."""
    return get_alert_log()


def _telegram():
    """The Telegram transport, owned by the DAQ manager."""
    return daq_mgr.telegram


@bp.route('/notifications/transports', methods=['GET'])
@jwt_required_custom
def get_transports():
    """Every transport's settings; the secrets are returned masked."""
    return jsonify({
        'telegram': _telegram().get_settings(),
        'zulip': zulip.get_settings(),
        'email': email.get_settings(),
        # The addresses only to who may change them: they are secrets.
        'webhook': webhook.get_settings(with_addresses=has_experiment_role('admin')
                                        and current_token() is None),
    })


@bp.route('/notifications/delivery', methods=['GET'])
@jwt_required_custom
def get_delivery():
    """How alarms are routed to the transports, and how each is doing."""
    return jsonify({
        'routing': alerts.delivery.get_settings(),
        'health': alerts.delivery.health(),
        'ready': alerts.ready_transports(),
        'mute': alerts.mute_state(),
        'labels': TRANSPORT_LABELS,
        'webhook_formats': list(WEBHOOK_FORMATS),
        'signature_header': SIGNATURE_HEADER,
    })


@bp.route('/notifications/transports/email', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_email():
    """Update the e-mail settings. An empty password keeps the stored one."""
    before, delivering = alerts.configured_transports(), alerts.delivering_transports()
    try:
        email.set_settings(_body())
    except EmailSettingsError as e:
        return _refuse(str(e))
    return jsonify({'message': 'E-mail settings updated', 'settings': email.get_settings(),
                    'routed': alerts.route_orphans_to('email', before, delivering)})


@bp.route('/notifications/transports/webhook', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_webhook():
    """Update the webhooks. An empty secret keeps the stored one of that webhook."""
    before, delivering = alerts.configured_transports(), alerts.delivering_transports()
    try:
        webhook.set_settings(_body())
    except WebhookSettingsError as e:
        return _refuse(str(e))
    return jsonify({'message': 'Webhook settings updated', 'settings': webhook.get_settings(),
                    'routed': alerts.route_orphans_to('webhook', before, delivering)})


@bp.route('/notifications/routing', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_routing():
    """Which severities each transport takes, its quiet hours, its most
    messages per hour; and whether alarms are written to the logbook."""
    try:
        alerts.delivery.set_settings(_body())
    except DeliveryError as e:
        return _refuse(str(e))
    return jsonify({'message': 'Routing updated', 'routing': alerts.delivery.get_settings()})


@bp.route('/notifications/transports/telegram', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_telegram():
    """Update Telegram. An empty bot token keeps the stored one."""
    from ..utils import inputs
    data = inputs.body()
    chat = data.get('chat_id')
    if isinstance(chat, int) and not isinstance(chat, bool):
        chat = str(chat)
    if chat is not None and not isinstance(chat, str):
        return jsonify({'message': 'The chat ID is a number (e.g. -1001234567890) or a @channelname.'}), 400
    if chat not in (None, '') and not re.fullmatch(r'-?\d+|@\w{5,}', chat.strip()):
        return jsonify({'message': 'The chat ID is a number (e.g. -1001234567890) or a @channelname.'}), 400
    # Everything checked before anything is kept.
    values = dict(
        enabled=inputs.boolean(data, 'enabled'),
        bot_token=inputs.text(data, 'bot_token', max_len=200, pattern=r'[A-Za-z0-9:_\-]+',
                              what='The bot token'),
        chat_id=chat,
        clear_bot_token=inputs.boolean(data, 'clear_bot_token', default=False),
    )
    before, delivering = alerts.configured_transports(), alerts.delivering_transports()
    _telegram().set_settings(**values)
    return jsonify({'message': 'Telegram settings updated',
                    'settings': _telegram().get_settings(),
                    'routed': alerts.route_orphans_to('telegram', before, delivering)})


@bp.route('/notifications/transports/zulip', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_zulip():
    """Update Zulip. An empty API key keeps the stored one."""
    from ..utils import inputs
    data = inputs.body()
    # Everything checked before anything is kept.
    values = dict(
        enabled=inputs.boolean(data, 'enabled'),
        site=inputs.text(data, 'site', max_len=300, pattern=r'[^\s{}<>"]+', what='The Zulip address'),
        bot_email=inputs.text(data, 'bot_email', max_len=200, pattern=r'[^\s@]+@[^\s@]+', what='The bot e-mail'),
        api_key=inputs.text(data, 'api_key', max_len=200, pattern=r'[A-Za-z0-9_\-]+', what='The API key'),
        stream=inputs.text(data, 'stream', max_len=100),
        topic=inputs.text(data, 'topic', max_len=100),
        clear_api_key=inputs.boolean(data, 'clear_api_key', default=False),
    )
    before, delivering = alerts.configured_transports(), alerts.delivering_transports()
    zulip.set_settings(**values)
    return jsonify({'message': 'Zulip settings updated', 'settings': zulip.get_settings(),
                    'routed': alerts.route_orphans_to('zulip', before, delivering)})


@bp.route('/notifications/transports/<transport>/test', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def test_transport(transport):
    """Send a test message through one transport. For e-mail, `to` names one
    address (otherwise every recipient gets it); for webhooks, `endpoint` one
    of them (otherwise all)."""
    data = _body()
    if transport == 'telegram':
        result = _telegram().test_connection()
    elif transport == 'zulip':
        result = zulip.test_connection()
    elif transport == 'email':
        to = data.get('to')
        if to is not None and not isinstance(to, str):
            return _refuse('"to" is one e-mail address.')
        result = email.test_connection(to or None)
    elif transport == 'webhook':
        endpoint = data.get('endpoint')
        if endpoint is not None and not isinstance(endpoint, str):
            return _refuse('"endpoint" is the id of one webhook.')
        result = webhook.test_connection(endpoint or None)
    else:
        return jsonify({'success': False, 'message': f'Unknown transport {transport!r}'}), 400
    # A test that fails counts like a message that did: the Alerts page shows
    # the transport as failing until something gets through. A transport not
    # set up yet ('setup') has not failed.
    if not result.pop('setup', False):
        alerts.delivery.note(transport, bool(result.get('success')), str(result.get('message') or ''))
    return jsonify(result)


@bp.route('/notifications/rules', methods=['GET'])
@jwt_required_custom
def get_rules():
    """The alert rules, the types available, and what each rule currently thinks."""
    return jsonify({
        'rules': alerts.get_rules(),
        'types': alerts.get_rule_types(),
        'status': alerts.get_status(),
    })


def _boards():
    """The boards a rate or link rule can name."""
    boards = []
    try:
        for board in daq_mgr.get_state().get('boards') or []:
            boards.append({'id': str(board.get('id')), 'name': str(board.get('name') or ''),
                           'channels': int(board.get('chan') or 0)})
    except Exception:
        pass
    return boards


@bp.route('/notifications/rules/options', methods=['GET'])
@jwt_required_custom
def get_rule_options():
    """Everything the rule builder offers: what can be watched and how, the
    experiment's boards and run types, and the ready-made rules."""
    from ..services import run_fields
    try:
        run_types = [{'value': t['value'], 'label': t['label']} for t in run_fields.load_run_types()]
    except Exception:
        run_types = []
    return jsonify({
        'sources': [dict(spec, key=key) for key, spec in alarm_rules.SOURCES.items()],
        'conditions': list(alarm_rules.CONDITIONS),
        'severities': list(SEVERITIES),
        'applies': list(alarm_rules.APPLIES),
        'on_critical': list(ON_CRITICAL),
        'rates': list(alarm_rules.RATE_KINDS),
        'transports': [{'key': key, 'label': TRANSPORT_LABELS[key]} for key in TRANSPORTS],
        'defaults': dict(alarm_rules.DEFAULT_PARAMS),
        'message_fields': [{'key': key, 'meaning': meaning} for key, meaning in alarm_rules.MESSAGE_FIELDS],
        'templates': alarm_rules.TEMPLATES,
        'boards': _boards(),
        'run_types': run_types,
    })


@bp.route('/notifications/rules/preview', methods=['POST'])
@jwt_required_custom
def preview_rule():
    """"With the last 24 hours of data this rule would have fired N times":
    the rule in the request, walked through what is stored. Saves nothing."""
    body, error = _rule_body()
    if error:
        return error
    hours = body.pop('hours', 24)
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 1 <= hours <= 7 * 24:
        return _refuse('"hours" is a number between 1 and 168.')
    import time
    now = time.time()
    try:
        result = alerts.preview(body, hours=float(hours),
                                runs=alarm_sources.runs_between(now - hours * 3600.0, now))
    except AlertConfigError as e:
        return _refuse(str(e))
    except alarm_sources.NoHistory as e:
        # Not a failure of the rule: there is simply no past to try it on.
        return jsonify({'available': False, 'reason': str(e)})
    result['available'] = True
    return jsonify(result)


def _rule_body():
    """The request body as a rule object, or (None, error response)."""
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return None, (jsonify({'error': 'Expected the rule as a JSON object'}), 400)
    if 'params' in body and body['params'] is not None \
            and not isinstance(body['params'], dict):
        return None, (jsonify({'error': "'params' has to be a JSON object"}), 400)
    if 'transports' in body and body['transports'] is not None \
            and not isinstance(body['transports'], (list, str)):
        return None, (jsonify({'error': "'transports' has to be a list"}), 400)
    return body, None


@bp.route('/notifications/rules', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def add_rule():
    body, error = _rule_body()
    if error:
        return error
    try:
        rule = alerts.add_rule(body)
    except AlertConfigError as e:
        return jsonify({'error': str(e)}), 400
    g.audit_extra = {'rule': rule['name']}
    return jsonify({'message': 'Alert rule added', 'rule': rule}), 201


@bp.route('/notifications/rules/<rule_id>', methods=['PUT'])
@jwt_required_custom
@experiment_admin_required
def update_rule(rule_id):
    body, error = _rule_body()
    if error:
        return error
    try:
        rule = alerts.update_rule(rule_id, body)
    except AlertConfigError as e:
        return jsonify({'error': str(e)}), 400
    g.audit_extra = {'rule': rule['name']}
    return jsonify({'message': 'Alert rule updated', 'rule': rule})


@bp.route('/notifications/rules/<rule_id>', methods=['DELETE'])
@jwt_required_custom
@experiment_admin_required
def delete_rule(rule_id):
    for rule in alerts.get_rules():
        if rule['id'] == rule_id:
            g.audit_extra = {'rule': rule['name']}
    try:
        alerts.delete_rule(rule_id)
    except AlertConfigError as e:
        return jsonify({'error': str(e)}), 404
    return jsonify({'message': 'Alert rule deleted'})


@bp.route('/notifications/settings', methods=['POST'])
@jwt_required_custom
@experiment_admin_required
def set_settings():
    """Settings that apply to every rule (currently: announce a recovery)."""
    data = request.get_json() or {}
    if 'notify_recovery' in data:
        alerts.set_notify_recovery(bool(data['notify_recovery']))
    return jsonify({'message': 'Notification settings updated',
                    'status': alerts.get_status()})


@bp.route('/notifications/status', methods=['GET'])
@jwt_required_custom
def get_status():
    """Whether the watcher is running and which rules are currently alerting."""
    return jsonify(alerts.get_status())


# ── What happened while nobody was looking ───────────────────────────────────

def _who():
    """The account asking, for its own unread markers (None: shared ones)."""
    account = current_account()
    return getattr(account, 'username', None) or None


@bp.route('/notifications/events', methods=['GET'])
@jwt_required_custom
def get_events():
    """The alert history, newest first, with how many nobody has looked at yet."""
    try:
        limit = int(request.args.get('limit', 100))
    except (TypeError, ValueError):
        return jsonify({'error': 'limit has to be a number'}), 400
    kind = request.args.get('kind', '')
    unseen_only = request.args.get('unseen') in ('1', 'true', 'yes')
    return jsonify({
        'events': alert_log().list_events(limit=limit, kind=kind, unseen_only=unseen_only, who=_who()),
        'summary': alert_log().summary(_who()),
    })


@bp.route('/notifications/events/summary', methods=['GET'])
@jwt_required_custom
def get_events_summary():
    """Just the counts — what the bell in the header polls."""
    return jsonify(alert_log().summary(_who()))


@bp.route('/notifications/events/seen', methods=['POST'])
@jwt_required_custom
def mark_events_seen():
    """Mark events as seen; no ids means all of them."""
    data = request.get_json(silent=True) or {}
    ids = data.get('ids')
    if ids is not None:
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return jsonify({'error': 'ids has to be a list of event ids'}), 400
    # For this account only: a viewer's "Mark read" leaves the operators' bell alone.
    return jsonify({'marked': alert_log().mark_seen(ids, _who()), 'summary': alert_log().summary(_who())})


@bp.route('/notifications/events', methods=['DELETE'])
@jwt_required_custom
@experiment_admin_required
def clear_events():
    """Delete the history: the messages, and the alarms that are over. An
    alarm that is still on stays."""
    return jsonify({'removed': alert_log().clear(), 'alarms_removed': alerts.alarms.clear_history()})


# ── Alarms: what is wrong now, and who has taken it ──────────────────────────

@bp.route('/notifications/alarms', methods=['GET'])
@jwt_required_custom
def get_alarms():
    """The alarms that are on, the ones that are over (newest first), whether
    the messages are muted, and how each transport is doing."""
    try:
        limit = max(1, min(300, int(request.args.get('limit', 100))))
    except (TypeError, ValueError):
        return _refuse('limit has to be a number')
    listed = alerts.list_alarms(history=limit)
    listed.update({'mute': alerts.mute_state(), 'health': alerts.delivery.health(),
                   'ready': alerts.ready_transports(), 'labels': TRANSPORT_LABELS,
                   'failure_threshold': alerts.delivery.failure_threshold,
                   'watching': alerts.is_watching()})
    return jsonify(listed)


@bp.route('/notifications/alarms/summary', methods=['GET'])
@jwt_required_custom
def get_alarms_summary():
    """What the header of every page polls: the alarms that are on."""
    return jsonify(alerts.summary())


@bp.route('/notifications/alarms/<alarm_id>/acknowledge', methods=['POST'])
@jwt_required_custom
def acknowledge_alarm(alarm_id):
    """Take an alarm: its repeats stop, it stays listed until it clears."""
    comment = _body().get('comment', '')
    if not isinstance(comment, str):
        return _refuse('The comment is text.')
    comment = ' '.join(comment.split())
    if len(comment) > 500:
        return _refuse('The comment is at most 500 characters.')
    alarm = alerts.acknowledge(alarm_id, _who(), comment)
    if alarm is not None:
        g.audit_extra = {'alarm': alarm['title'], 'comment': comment or None}
    if alarm is None:
        return _refuse('This alarm is not active any more.', 404)
    return jsonify({'message': 'Alarm acknowledged', 'alarm': alarm})


@bp.route('/notifications/mute', methods=['POST'])
@jwt_required_custom
def mute_alarms():
    """Hold the messages back for `minutes`, or `until_run_end`. The alarms
    are still raised, shown and recorded."""
    data = _body()
    until_run_end = data.get('until_run_end', False)
    if not isinstance(until_run_end, bool):
        return _refuse('"until_run_end" is true or false.')
    reason = data.get('reason', '')
    if not isinstance(reason, str):
        return _refuse('The reason is text.')
    try:
        mute = alerts.mute(_who(), minutes=data.get('minutes'), until_run_end=until_run_end,
                           reason=reason)
    except DeliveryError as e:
        return _refuse(str(e))
    return jsonify({'message': 'Alarm messages muted', 'mute': mute})


@bp.route('/notifications/unmute', methods=['POST'])
@jwt_required_custom
def unmute_alarms():
    alerts.delivery.unmute()
    return jsonify({'message': 'Alarm messages are sent again', 'mute': None})


# ── Recovery: the fix offered next to the problem ────────────────────────────

@bp.route('/recovery/actions', methods=['GET'])
@jwt_required_custom
def get_recovery_actions():
    """Each recovery action, and whether its subsystem currently looks healthy."""
    return jsonify({'actions': recovery.actions()})


@bp.route('/recovery/actions/<name>', methods=['POST'])
@jwt_required_custom
def run_recovery_action(name):
    """Run one recovery action. Nothing here runs by itself."""
    result = recovery.run_action(name)
    return jsonify(result), 200 if result.get('success') else 400


@bp.route('/notifications/watcher', methods=['POST'])
@jwt_required_custom
def set_watcher():
    """Start or stop the alert watcher.

    It is normally started by main.py, but a backend launched another way (a bare
    `flask run`, a WSGI server) would leave the rules configured and never
    evaluated. The settings page shows whether it is watching, so it also has to
    offer the way to start it rather than leaving the operator stuck.
    """
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    action = data.get('action', 'start')
    if action not in ('start', 'stop'):
        return jsonify({'error': "action has to be 'start' or 'stop'",
                        'message': "action has to be 'start' or 'stop'"}), 400
    if action == 'start':
        alerts.start()
        return jsonify({'message': 'Alert watcher started', 'status': alerts.get_status()})
    # Stopping it silences every alarm: an administrator's decision, not an
    # operator's (operators acknowledge and mute).
    from ..utils.jwt_utils import experiment_role, current_token
    if current_token() is not None or experiment_role() != 'admin':
        return jsonify({'error': 'Only an administrator can stop the alert watcher.',
                        'message': 'Only an administrator can stop the alert watcher.',
                        'code': 'admin_only'}), 403
    alerts.stop()
    return jsonify({'message': 'Alert watcher stopped', 'status': alerts.get_status()})
