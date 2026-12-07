"""
EmailNotifier — alarms by e-mail.

Not every laboratory has a chat; every laboratory has a mail server. The
settings are those of any mail program: the server and its port, how the
connection is protected (STARTTLS, SSL from the first byte, or — for a relay
inside the laboratory's own network — not at all), an account if the server
asks for one, the address the mails come from, and who receives them.

The recipients are chosen per severity: the whole collaboration can get the
critical alarms while only the person responsible for the set-up gets the
informative ones.

The standard library's ``smtplib`` does the talking, with a deadline on every
step. The password lives in conf/email_settings.json like the other
credentials (and is left out of a backup made "without credentials", see
CREDENTIAL_FILES in backup.py); it is never returned to the browser.
"""

import json
import logging
import os
import re
import smtplib
import socket
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Dict, List, Optional

from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

_SETTINGS_FILE = 'conf/email_settings.json'

SECURITY = ('starttls', 'ssl', 'none')
DEFAULT_PORTS = {'starttls': 587, 'ssl': 465, 'none': 25}
SEVERITIES = ('info', 'warning', 'critical')

# A mail server that accepts the connection and then says nothing must not
# hold the delivery thread for long.
_TIMEOUT = 15.0

MAX_RECIPIENTS = 30
# Deliberately loose — the mail server is the judge of an address — but strict
# about what could smuggle a second header into the message.
_ADDRESS = re.compile(r'^[^@\s<>,;:"\\]+@[^@\s<>,;:"\\]+\.[^@\s<>,;:"\\]+$')


class EmailSettingsError(ValueError):
    """A setting the person has to fix. The message is shown as it is."""


def clean_addresses(raw: Any, what: str) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [part for part in re.split(r'[,;\s]+', raw) if part]
    if not isinstance(raw, list) or not all(isinstance(a, str) for a in raw):
        raise EmailSettingsError(f'{what} are a list of e-mail addresses.')
    out: List[str] = []
    for address in raw:
        address = address.strip()
        if not address:
            continue
        if len(address) > 254 or not _ADDRESS.match(address):
            raise EmailSettingsError(f'"{address[:60]}" is not an e-mail address.')
        if address not in out:
            out.append(address)
    if len(out) > MAX_RECIPIENTS:
        raise EmailSettingsError(f'At most {MAX_RECIPIENTS} addresses per severity.')
    return out


def _one_line(text: Any, limit: int = 200) -> str:
    """Header text: one line, whatever was put into an alarm's name."""
    return ' '.join(str(text or '').split())[:limit]


class EmailNotifier:
    name = 'email'
    label = 'E-mail'

    def __init__(self, path: str = _SETTINGS_FILE):
        self.path = path
        self.enabled = False
        self.host = ''
        self.port = DEFAULT_PORTS['starttls']
        self.security = 'starttls'
        self.verify_certificate = True
        self.username = ''
        self.password = ''
        self.sender = ''
        self.recipients: Dict[str, List[str]] = {s: [] for s in SEVERITIES}
        self.last_error = ''
        self._load()

    # --------------------------------------------------------------- settings
    def _load(self) -> None:
        if not (os.path.exists(self.path) or os.path.exists(self.path + '.bak')):
            return
        try:
            # Damage is set aside and the last good copy restored (utils/conf_files.py).
            from ..utils import conf_files
            s = conf_files.load_object(self.path, what='email notifier settings')
            self.enabled = bool(s.get('enabled', False))
            self.host = str(s.get('host') or '')
            self.security = s.get('security') if s.get('security') in SECURITY else 'starttls'
            try:
                self.port = int(s.get('port') or DEFAULT_PORTS[self.security])
            except (TypeError, ValueError):
                self.port = DEFAULT_PORTS[self.security]
            self.verify_certificate = s.get('verify_certificate', True) is not False
            self.username = str(s.get('username') or '')
            self.password = str(s.get('password') or '')
            self.sender = str(s.get('sender') or '')
            stored = s.get('recipients') if isinstance(s.get('recipients'), dict) else {}
            for severity in SEVERITIES:
                try:
                    self.recipients[severity] = clean_addresses(stored.get(severity), 'The recipients')
                except Exception:  # odd stored addresses: none for that severity
                    self.recipients[severity] = []
        except Exception as e:
            logger.error(f'Error loading the e-mail settings: {e}')

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
            from ..utils.board_files import write_private_json
            write_private_json(self.path, {'enabled': self.enabled, 'host': self.host, 'port': self.port,
                                           'security': self.security,
                                           'verify_certificate': self.verify_certificate,
                                           'username': self.username, 'password': self.password,
                                           'sender': self.sender, 'recipients': self.recipients})
        except Exception as e:
            logger.error(f'Error saving the e-mail settings: {e}')

    def is_configured(self) -> bool:
        return bool(self.host and self.sender and any(self.recipients.values()))

    def get_settings(self) -> Dict[str, Any]:
        return {
            'enabled': self.enabled, 'host': self.host, 'port': self.port,
            'security': self.security, 'verify_certificate': self.verify_certificate,
            'username': self.username,
            # That one is set, never what it is.
            'password': '*' * 8 if self.password else '',
            'sender': self.sender,
            'recipients': {s: list(self.recipients[s]) for s in SEVERITIES},
            'configured': self.is_configured(),
        }

    def set_settings(self, data: Dict[str, Any]) -> None:
        """Change what is given. An empty password keeps the stored one."""
        # Everything is checked before anything is stored.
        enabled = self.enabled if data.get('enabled') is None else bool(data.get('enabled'))
        host = self.host
        if data.get('host') is not None:
            host = str(data['host']).strip()
            if len(host) > 253 or any(c.isspace() or c in '/@' for c in host):
                raise EmailSettingsError('The mail server is a name or an address, like smtp.example.org.')
        security = self.security
        if data.get('security') is not None:
            if data['security'] not in SECURITY:
                raise EmailSettingsError(f"The protection is one of: {', '.join(SECURITY)}.")
            security = data['security']
        port = self.port
        if data.get('port') not in (None, ''):
            value = data['port']
            if isinstance(value, bool):
                raise EmailSettingsError('The port is a number between 1 and 65535.')
            try:
                port = int(value)
            except (TypeError, ValueError):
                raise EmailSettingsError('The port is a number between 1 and 65535.')
            if not 1 <= port <= 65535:
                raise EmailSettingsError('The port is a number between 1 and 65535.')
        elif data.get('security') is not None and data.get('port') == '':
            port = DEFAULT_PORTS[security]
        verify = self.verify_certificate if data.get('verify_certificate') is None \
            else bool(data.get('verify_certificate'))
        username = self.username if data.get('username') is None else str(data['username']).strip()[:200]
        password = self.password
        if data.get('clear_password'):
            password = ''
        elif data.get('password'):
            password = str(data['password'])
        sender = self.sender
        if data.get('sender') is not None:
            sender = str(data['sender']).strip()
            if sender and not _ADDRESS.match(sender):
                raise EmailSettingsError('The sender is one e-mail address, like daq@example.org.')
        recipients = {s: list(self.recipients[s]) for s in SEVERITIES}
        if data.get('recipients') is not None:
            if not isinstance(data['recipients'], dict):
                raise EmailSettingsError('The recipients are given per severity.')
            for severity in SEVERITIES:
                if severity in data['recipients']:
                    recipients[severity] = clean_addresses(
                        data['recipients'][severity], f'The recipients of {severity} alarms')

        self.enabled, self.host, self.port, self.security = enabled, host, port, security
        self.verify_certificate, self.username, self.password = verify, username, password
        self.sender, self.recipients = sender, recipients
        self._save()
        logger.info(f'E-mail settings updated: enabled={self.enabled}, server={self.host}:{self.port}')

    # --------------------------------------------------------------- delivery
    def recipients_for(self, severity: str) -> List[str]:
        return list(self.recipients.get(severity if severity in SEVERITIES else 'critical', []))

    def _context(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        if not self.verify_certificate:
            # The person's own choice, for a laboratory relay with its own
            # certificate; the connection is still encrypted.
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        return context

    def _deliver(self, message: EmailMessage, recipients: List[str]) -> None:
        """One SMTP conversation. Raises with a reason."""
        if self.security == 'ssl':
            server = smtplib.SMTP_SSL(self.host, self.port, timeout=_TIMEOUT, context=self._context())
        else:
            server = smtplib.SMTP(self.host, self.port, timeout=_TIMEOUT)
        try:
            server.ehlo()
            if self.security == 'starttls':
                if not server.has_extn('starttls'):
                    # Never fall back to sending the password in the clear.
                    raise smtplib.SMTPException(
                        'the server does not offer STARTTLS; choose SSL, or "none" for a relay '
                        'inside your own network')
                server.starttls(context=self._context())
                server.ehlo()
            if self.username:
                server.login(self.username, self.password)
            refused = server.send_message(message, from_addr=self.sender, to_addrs=recipients)
            if refused:
                raise smtplib.SMTPRecipientsRefused(refused)
        finally:
            try:
                server.quit()
            except Exception:
                server.close()

    def _describe(self, error: Exception) -> str:
        if isinstance(error, smtplib.SMTPAuthenticationError):
            return 'the mail server refused the user name or password'
        if isinstance(error, smtplib.SMTPRecipientsRefused):
            return f"the mail server refused the recipient(s) {', '.join(list(error.recipients)[:3])}"
        if isinstance(error, ssl.SSLError):
            return f'the encrypted connection failed ({error.reason or error})'
        # smtplib wraps a deadline that passed mid-conversation in its own
        # "connection closed"; the person needs to hear which it was.
        if isinstance(error, (socket.timeout, TimeoutError)) or (
                isinstance(error, smtplib.SMTPServerDisconnected) and 'timed out' in str(error)):
            return f'{self.host}:{self.port} did not answer in time'
        if isinstance(error, OSError) and not isinstance(error, smtplib.SMTPException):
            return f'{self.host}:{self.port} cannot be reached ({error.strerror or error})'
        return str(error)[:300]

    def _mail(self, subject: str, body: str, recipients: List[str]) -> bool:
        message = EmailMessage()
        message['Subject'] = _one_line(subject)
        message['From'] = self.sender
        message['To'] = ', '.join(recipients)
        message['Date'] = formatdate(localtime=True)
        message['Message-ID'] = make_msgid(domain=self.sender.rsplit('@', 1)[-1] or 'webdaq')
        # Tells a mail program this was not written by a person, so nobody's
        # holiday auto-reply answers the DAQ.
        message['Auto-Submitted'] = 'auto-generated'
        message.set_content(body)
        try:
            self._deliver(message, recipients)
            self.last_error = ''
            return True
        except Exception as e:
            self.last_error = self._describe(e)
            logger.error(f'Error sending e-mail: {self.last_error}')
            return False

    def send_alert(self, alert: Dict[str, Any]) -> Optional[bool]:
        """True sent, False failed, None when nobody is to get this severity."""
        if not self.enabled:
            return False
        if not (self.host and self.sender):
            self.last_error = 'the mail server or the sender is not set'
            return False
        recipients = self.recipients_for(alert.get('severity', 'critical'))
        if not recipients:
            return None
        severity = str(alert.get('severity') or '').upper()
        where = f" [{alert['experiment']}]" if alert.get('experiment') else ''
        subject = f"WebDAQ{where} {severity}: {alert.get('title', 'Alarm')}"
        lines = [alert.get('title', 'Alarm'), ''] + [str(line) for line in alert.get('lines') or [] if line]
        lines += ['', '-- ', 'Sent by WebDAQ. Who receives these mails is set under '
                             'Settings, Notifications.']
        return self._mail(subject, '\n'.join(lines), recipients)

    def send_message(self, message: str) -> bool:
        """A plain text to everyone who gets critical alarms (the shape of the
        other transports; alarms themselves go through send_alert)."""
        result = self.send_alert({'severity': 'critical', 'title': message.split('\n', 1)[0],
                                  'lines': message.split('\n')[1:]})
        return bool(result)

    def test_connection(self, to: Optional[str] = None) -> Dict[str, Any]:
        """Send a test mail, whatever the switch says: to one address, or to
        everyone who would receive an alarm."""
        if not (self.host and self.sender):
            return {'success': False, 'setup': True, 'message': 'Set the mail server and the sender first.'}
        try:
            recipients = clean_addresses(to, 'The address') if to else \
                list(dict.fromkeys(a for s in SEVERITIES for a in self.recipients[s]))
        except EmailSettingsError as e:
            return {'success': False, 'setup': True, 'message': str(e)}
        if not recipients:
            return {'success': False, 'setup': True, 'message': 'Add at least one recipient first.'}
        ok = self._mail('WebDAQ test message',
                        'E-mail notifications are working.\n\nThis message was sent with '
                        '"Send a test" under Settings, Notifications.', recipients)
        if not ok:
            return {'success': False, 'message': f'The test mail was not sent: {self.last_error}.'}
        sent_to = recipients[0] if len(recipients) == 1 else f'{len(recipients)} addresses'
        if not self.enabled:
            return {'success': True,
                    'message': f'Test mail sent to {sent_to}. E-mail is switched off, so no alarm '
                               'will be sent until you switch it on.'}
        return {'success': True, 'message': f'Test mail sent to {sent_to}.'}


_notifier: Optional[EmailNotifier] = None


def get_email_notifier() -> EmailNotifier:
    """Get or create the process-wide e-mail notifier."""
    global _notifier
    if _notifier is None:
        _notifier = EmailNotifier()
    return _notifier
