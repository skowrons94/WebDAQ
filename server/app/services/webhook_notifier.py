"""
WebhookNotifier — alarms to whatever the laboratory already uses.

Slack, Mattermost, Microsoft Teams, ntfy, a home-made script on the control
room's computer: each takes an HTTP POST at an address it gives you. So one
transport covers them all — an address, and the format the other side expects:

    json        WebDAQ's own: every field of the alarm, for a script
    slack       {"text": ...}, also understood by Mattermost, Rocket.Chat,
                Discord (with /slack appended) and most "incoming webhooks"
    mattermost  the same with Mattermost's markdown
    teams       a Microsoft Teams message card
    ntfy        a plain-text body with Title, Priority and Tags headers, to
                the address of an ntfy topic

Several addresses can be set (a channel for everything, a phone for the
critical ones), each with the severities it wants.

The other side can check that a call is really ours in two ways: a secret
sent in a header of your choice (``Authorization: Bearer …`` for ntfy and
most gateways), or an HMAC-SHA256 of the body under a shared secret in
``X-WebDAQ-Signature`` (``sha256=<hex>``, as GitHub and Stripe do).

What keeps this from hurting the acquisition: only http and https addresses
are accepted; redirects are not followed (a webhook does not move, and a
redirect is how a request ends up somewhere it was never meant to go); every
call has a deadline; a failed call is tried again a bounded number of times
with growing pauses, and all of it happens on the delivery thread, never on
the one that watches the rules.

The secrets live in conf/webhook_settings.json like the other credentials and
are never returned to the browser.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


logger = logging.getLogger(__name__)

_SETTINGS_FILE = 'conf/webhook_settings.json'

FORMATS = ('json', 'slack', 'mattermost', 'teams', 'ntfy')
SECRET_MODES = ('none', 'header', 'hmac')
SEVERITIES = ('info', 'warning', 'critical')
SIGNATURE_HEADER = 'X-WebDAQ-Signature'

MAX_ENDPOINTS = 8
_TIMEOUT = 8.0
# Three tries in all: at once, after 1 s, after 3 more.
RETRY_PAUSES_S = (1.0, 3.0)

_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
# Headers a secret must not be allowed to replace.
_RESERVED_HEADERS = frozenset({'host', 'content-length', 'content-type', 'transfer-encoding',
                               'connection', SIGNATURE_HEADER.lower()})


class WebhookSettingsError(ValueError):
    """A setting the person has to fix. The message is shown as it is."""


def check_url(value: Any) -> str:
    """An http(s) address, or a refusal that says why."""
    url = str(value or '').strip()
    if not url:
        raise WebhookSettingsError('Give the address the alarms are posted to.')
    if len(url) > 2000 or any(c.isspace() for c in url) or any(ord(c) < 32 for c in url):
        raise WebhookSettingsError('The address cannot contain spaces.')
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        parsed.port          # raises for a port that is not a number
    except ValueError:
        raise WebhookSettingsError('This is not a web address.')
    if parsed.scheme.lower() not in ('http', 'https'):
        raise WebhookSettingsError('The address has to start with http:// or https://.')
    if not host:
        raise WebhookSettingsError('The address names no server.')
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# No proxy from the environment either: the address is the person's, and a
# proxy variable left in a service's environment must not reroute alarms.
_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


def _text(alert: Dict[str, Any]) -> List[str]:
    return [str(line) for line in alert.get('lines') or [] if line]


def _headline(alert: Dict[str, Any]) -> str:
    severity = str(alert.get('severity') or '').upper()
    where = f" [{alert['experiment']}]" if alert.get('experiment') else ''
    return f"{severity}{where}: {alert.get('title', 'Alarm')}" if severity else alert.get('title', 'Alarm')


_TEAMS_COLOURS = {'critical': 'D13438', 'warning': 'FFB900', 'info': '0078D4'}
_NTFY_PRIORITY = {'critical': '5', 'warning': '4', 'info': '3'}
_NTFY_TAGS = {'critical': 'rotating_light', 'warning': 'warning', 'info': 'information_source'}


def build_request(endpoint: Dict[str, Any], alert: Dict[str, Any]) -> Tuple[bytes, Dict[str, str]]:
    """The body and headers one endpoint is sent for one alarm."""
    kind = endpoint.get('format', 'json')
    cleared = alert.get('kind') == 'cleared'
    lines = _text(alert)
    headers = {'User-Agent': 'WebDAQ-alarms'}
    if kind == 'ntfy':
        body = ('\n'.join(lines) or alert.get('title', 'Alarm')).encode('utf-8')
        headers['Content-Type'] = 'text/plain; charset=utf-8'
        # HTTP headers are Latin-1 at best; ntfy shows the title as sent.
        headers['Title'] = _headline(alert).encode('ascii', 'replace').decode('ascii')[:200]
        headers['Priority'] = '2' if cleared else _NTFY_PRIORITY.get(alert.get('severity'), '3')
        headers['Tags'] = 'white_check_mark' if cleared else _NTFY_TAGS.get(alert.get('severity'), 'bell')
    else:
        if kind == 'slack':
            payload: Dict[str, Any] = {'text': '\n'.join([f'*{_headline(alert)}*'] + lines)}
        elif kind == 'mattermost':
            payload = {'text': '\n'.join([f'#### {_headline(alert)}'] + [f'* {line}' for line in lines])}
        elif kind == 'teams':
            payload = {
                '@type': 'MessageCard', '@context': 'http://schema.org/extensions',
                'summary': _headline(alert), 'title': _headline(alert),
                'themeColor': '107C10' if cleared else _TEAMS_COLOURS.get(alert.get('severity'), '0078D4'),
                'text': '\n\n'.join(lines),
            }
        else:
            at = alert.get('at')
            payload = {
                'source': 'WebDAQ', 'experiment': alert.get('experiment') or '',
                'kind': alert.get('kind', 'alarm'), 'severity': alert.get('severity'),
                'title': alert.get('title', ''), 'text': '\n'.join(lines), 'lines': lines,
                'rule': alert.get('rule_name', ''), 'subject': alert.get('subject', ''),
                'run_number': alert.get('run_number'), 'value': alert.get('value'),
                'alarm_id': alert.get('alarm_id'),
                'time': datetime.fromtimestamp(at).astimezone().isoformat(timespec='seconds')
                if isinstance(at, (int, float)) else None,
            }
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json; charset=utf-8'
    secret = endpoint.get('secret') or ''
    mode = endpoint.get('secret_mode', 'none')
    if secret and mode == 'header':
        headers[endpoint.get('header_name') or 'Authorization'] = secret
    elif secret and mode == 'hmac':
        digest = hmac.new(secret.encode('utf-8'), body, hashlib.sha256).hexdigest()
        headers[SIGNATURE_HEADER] = f'sha256={digest}'
    return body, headers


class WebhookNotifier:
    name = 'webhook'
    label = 'Webhook'

    def __init__(self, path: str = _SETTINGS_FILE, sleep=time.sleep,
                 retry_pauses: Tuple[float, ...] = RETRY_PAUSES_S, timeout: float = _TIMEOUT):
        self.path = path
        self.enabled = False
        self.endpoints: List[Dict[str, Any]] = []
        self.last_error = ''
        self._sleep = sleep
        self.retry_pauses = tuple(retry_pauses)
        self.timeout = timeout
        self._load()

    # --------------------------------------------------------------- settings
    def _load(self) -> None:
        if not (os.path.exists(self.path) or os.path.exists(self.path + '.bak')):
            return
        try:
            # Damage is set aside and the last good copy restored (utils/conf_files.py).
            from ..utils import conf_files
            stored = conf_files.load_object(self.path, what='webhook notifier settings')
            self.enabled = bool(stored.get('enabled', False))
            endpoints = []
            for raw in stored.get('endpoints') or []:
                try:
                    endpoints.append(self._clean_endpoint(raw, {}))
                except Exception as e:  # one odd endpoint must not cost the others
                    logger.error(f'Ignoring a webhook in {self.path}: {e}')
            self.endpoints = endpoints[:MAX_ENDPOINTS]
        except Exception as e:
            logger.error(f'Error loading the webhook settings: {e}')

    def _save(self) -> None:
        try:
            # The shared private writer: the address can carry a token (0600),
            # and the .bak it keeps is what a damaged file is restored from.
            from ..utils.board_files import write_private_json
            os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
            write_private_json(self.path, {'enabled': self.enabled, 'endpoints': self.endpoints})
        except Exception as e:
            logger.error(f'Error saving the webhook settings: {e}')

    @staticmethod
    def _clean_endpoint(raw: Any, stored: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        if not isinstance(raw, dict):
            raise WebhookSettingsError('A webhook is an object with an address.')
        ident = str(raw.get('id') or '')
        before = stored.get(ident, {})
        if not re.match(r'^[0-9a-f]{8,32}$', ident):
            ident = uuid.uuid4().hex[:12]
        # An address that comes back as it was shown to someone who may not
        # see it (…) keeps the stored one.
        url = before['url'] if before and raw.get('url_hidden') else check_url(raw.get('url'))
        kind = raw.get('format', 'json')
        if kind not in FORMATS:
            raise WebhookSettingsError(f"The format is one of: {', '.join(FORMATS)}.")
        mode = raw.get('secret_mode', 'none')
        if mode not in SECRET_MODES:
            raise WebhookSettingsError(f"The secret is used as one of: {', '.join(SECRET_MODES)}.")
        header = str(raw.get('header_name') or 'Authorization').strip()
        if not _HEADER_NAME.match(header) or header.lower() in _RESERVED_HEADERS:
            raise WebhookSettingsError(f'"{header[:40]}" cannot be used as the name of the secret header.')
        # An empty secret keeps the stored one: the page is never given it.
        secret = before.get('secret', '')
        if raw.get('clear_secret'):
            secret = ''
        elif raw.get('secret'):
            secret = str(raw['secret'])
            if len(secret) > 1000 or any(ord(c) < 32 or ord(c) > 126 for c in secret):
                raise WebhookSettingsError('The secret is at most 1000 plain characters, without line breaks.')
        if mode != 'none' and not secret:
            raise WebhookSettingsError('Give the secret, or choose "no secret".')
        severities = raw.get('severities', list(SEVERITIES))
        if not isinstance(severities, list) or any(s not in SEVERITIES for s in severities):
            raise WebhookSettingsError(f"The severities are a list of: {', '.join(SEVERITIES)}.")
        name = ' '.join(str(raw.get('name') or '').split())[:60]
        return {'id': ident, 'name': name or urllib.parse.urlsplit(url).hostname or 'Webhook',
                'url': url, 'format': kind, 'enabled': raw.get('enabled', True) is not False,
                'secret_mode': mode, 'header_name': header, 'secret': secret,
                'severities': [s for s in SEVERITIES if s in severities]}

    def is_configured(self) -> bool:
        return any(e['enabled'] for e in self.endpoints)

    @staticmethod
    def _shown(endpoint: Dict[str, Any], with_address: bool) -> Dict[str, Any]:
        shown = {k: v for k, v in endpoint.items() if k != 'secret'}
        shown['secret_set'] = bool(endpoint.get('secret'))
        if not with_address:
            # The address of a Slack or Teams webhook is its password: whoever
            # has it can post there. Only the server is shown.
            parts = urllib.parse.urlsplit(endpoint['url'])
            shown['url'] = f'{parts.scheme}://{parts.hostname}/…'
        shown['url_hidden'] = not with_address
        return shown

    def get_settings(self, with_addresses: bool = True) -> Dict[str, Any]:
        """`with_addresses` False for someone who may see that webhooks are
        set up but not edit them."""
        return {'enabled': self.enabled,
                'endpoints': [self._shown(e, with_addresses) for e in self.endpoints],
                'configured': self.is_configured()}

    def set_settings(self, data: Dict[str, Any]) -> None:
        enabled = self.enabled if data.get('enabled') is None else bool(data.get('enabled'))
        endpoints = self.endpoints
        if data.get('endpoints') is not None:
            if not isinstance(data['endpoints'], list):
                raise WebhookSettingsError('The webhooks are a list.')
            if len(data['endpoints']) > MAX_ENDPOINTS:
                raise WebhookSettingsError(f'At most {MAX_ENDPOINTS} webhooks.')
            stored = {e['id']: e for e in self.endpoints}
            endpoints = [self._clean_endpoint(raw, stored) for raw in data['endpoints']]
            if len({e['id'] for e in endpoints}) != len(endpoints):
                raise WebhookSettingsError('Two webhooks share one id.')
        self.enabled, self.endpoints = enabled, endpoints
        self._save()
        logger.info(f'Webhook settings updated: enabled={self.enabled}, {len(self.endpoints)} address(es)')

    # --------------------------------------------------------------- delivery
    def _post_once(self, endpoint: Dict[str, Any], body: bytes, headers: Dict[str, str]) -> Tuple[bool, bool, str]:
        """(delivered, worth another try, what went wrong)."""
        try:
            # Checked again at the moment of sending: the file can be edited by hand.
            url = check_url(endpoint['url'])
        except WebhookSettingsError as e:
            return False, False, str(e)
        request = urllib.request.Request(url, data=body, headers=headers, method='POST')
        try:
            with _opener.open(request, timeout=self.timeout) as response:
                response.read(4096)
                status = response.status
            if 200 <= status < 300:
                return True, False, ''
            return False, False, f'{endpoint["name"]} answered {status}'
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                return False, False, (f'{endpoint["name"]} answered with a redirect ({e.code}); give the '
                                      'address it finally lives at')
            # A server in trouble or asking us to slow down may take it later;
            # a request it calls wrong will be just as wrong next time.
            return False, e.code >= 500 or e.code in (408, 429), f'{endpoint["name"]} answered {e.code}'
        except Exception as e:
            reason = getattr(e, 'reason', None) or e
            return False, True, f'{endpoint["name"]} cannot be reached ({str(reason)[:200]})'

    def post(self, endpoint: Dict[str, Any], alert: Dict[str, Any]) -> Tuple[bool, str]:
        """One alarm to one address, with the bounded retries."""
        try:
            body, headers = build_request(endpoint, alert)
        except Exception as e:
            return False, f'the message could not be built ({e})'
        error = ''
        for attempt in range(len(self.retry_pauses) + 1):
            ok, again, error = self._post_once(endpoint, body, headers)
            if ok:
                return True, ''
            if not again or attempt >= len(self.retry_pauses):
                break
            self._sleep(self.retry_pauses[attempt])
        return False, error

    def send_alert(self, alert: Dict[str, Any]) -> Optional[bool]:
        """True when every address that wants this severity took it, False
        when one did not, None when no address wants it."""
        if not self.enabled:
            return False
        wanted = [e for e in self.endpoints
                  if e['enabled'] and alert.get('severity', 'critical') in e['severities']]
        if not wanted:
            return None
        errors = []
        for endpoint in wanted:
            ok, error = self.post(endpoint, alert)
            if not ok:
                errors.append(error)
                logger.error(f'Webhook not delivered: {error}')
        self.last_error = '; '.join(errors)
        return not errors

    def send_message(self, message: str) -> bool:
        head, _, rest = message.partition('\n')
        return bool(self.send_alert({'severity': 'critical', 'title': head,
                                     'lines': [line for line in rest.split('\n') if line]}))

    def test_connection(self, endpoint_id: Optional[str] = None) -> Dict[str, Any]:
        """Post a test to one address, or to every one, whatever the switches say."""
        chosen = [e for e in self.endpoints if endpoint_id in (None, '', e['id'])]
        if not chosen:
            return {'success': False, 'setup': True, 'message': 'Add a webhook and save it first.'}
        # The experiment's title, as a real alarm carries it, so the receiver
        # can be checked against what it will get.
        try:
            from .alerting import _experiment_title
            experiment = _experiment_title()
        except Exception:
            experiment = ''
        alert = {'kind': 'test', 'severity': 'info', 'title': 'WebDAQ test message',
                 'lines': ['Webhook notifications are working.'], 'at': time.time(),
                 'experiment': experiment}
        failures = []
        for endpoint in chosen:
            ok, error = self.post(endpoint, alert)
            if not ok:
                failures.append(error)
        if failures:
            self.last_error = '; '.join(failures)
            return {'success': False, 'message': f"The test was not delivered: {'; '.join(failures)}."}
        names = ', '.join(e['name'] for e in chosen)
        note = '' if self.enabled else ' Webhooks are switched off, so no alarm will be sent until you switch them on.'
        return {'success': True, 'message': f'Test message posted to {names}.{note}'}


_notifier: Optional[WebhookNotifier] = None


def get_webhook_notifier() -> WebhookNotifier:
    """Get or create the process-wide webhook notifier."""
    global _notifier
    if _notifier is None:
        _notifier = WebhookNotifier()
    return _notifier
