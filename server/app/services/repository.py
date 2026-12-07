"""
Talking to a data repository: a small interface, and Zenodo behind it.

A deposit (services/deposits.py) needs few things of a repository: make a
draft record from a description, have a DOI reserved for it, put files in it,
publish it, and start a new version of a published one. `Repository` is that
list. `InvenioRDM` does it over the REST API of InvenioRDM, the software
Zenodo runs on — so the same class talks to Zenodo, to its sandbox, and to an
institute's own InvenioRDM by changing the address. Another kind of repository
is another class with these methods, named in KINDS.

The calls used, all under <address>/api and all with the token as
`Authorization: Bearer …`:

    GET    /user/records?size=1                    does the token work
    GET    /communities/<slug>                     a community's id
    POST   /records                                a new draft
    GET    /records/<id>/draft                     the draft
    PUT    /records/<id>/draft                     change its description
    POST   /records/<id>/draft/pids/doi            reserve its DOI
    PUT    /records/<id>/draft/review              ask for it to go into a community
    GET    /records/<id>/draft/files               the files it has
    POST   /records/<id>/draft/files               announce a file: [{"key": name}]
    PUT    /records/<id>/draft/files/<key>/content its bytes
    POST   /records/<id>/draft/files/<key>/commit  done; answers with its checksum
    DELETE /records/<id>/draft/files/<key>         take a file out again
    POST   /records/<id>/draft/actions/publish     publish — cannot be undone
    POST   /records/<id>/draft/actions/submit-review   the same through a community
    DELETE /records/<id>/draft                     discard the draft
    POST   /records/<id>/versions                  a draft of a new version
    GET    /records/<id>                           the published record

These were written from the documented API, and are exercised here against a
stand-in server (tests/fake_invenio.py), not against Zenodo: the first deposit
of an installation should go to the sandbox.

A file is sent from the disk a piece at a time, with its length announced, so
it is never in memory and the repository can refuse one that is too large
before it arrives. The MD5 the repository answers with is compared with the
one computed while sending.

The token is sent only to the address it was entered for, never along a
redirect, and only over https (or to this computer, for a test).
"""

import hashlib
import html
import logging
import re
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote, urlsplit

logger = logging.getLogger(__name__)

SANDBOX = 'https://sandbox.zenodo.org'
PRODUCTION = 'https://zenodo.org'

CONNECT_TIMEOUT_S = 15
READ_TIMEOUT_S = 120
CHUNK = 1024 * 1024

# What Zenodo accepts in one record. Said before an upload starts rather than
# found out at the end of it; another repository may allow more or less.
MAX_RECORD_BYTES = 50 * 1024 ** 3
MAX_RECORD_FILES = 100

# How a relation to something else is said (DataCite's relation types, as
# InvenioRDM names them).
RELATIONS = {
    'ispartof': 'is part of', 'issupplementto': 'is supplement to', 'isdescribedby': 'is described by',
    'iscitedby': 'is cited by', 'cites': 'cites', 'references': 'references',
    'isderivedfrom': 'is derived from', 'isnewversionof': 'is a new version of',
    'isdocumentedby': 'is documented by', 'issourceof': 'is the source of',
}

_LOOPBACK = ('localhost', '127.0.0.1', '::1')


class RepositoryError(Exception):
    """
    The repository refused, or could not be reached. `temporary` when trying
    again later may work (the network, a busy server); `status` is the HTTP
    status where there was an answer.
    """

    def __init__(self, message: str, status: Optional[int] = None, temporary: bool = False):
        super().__init__(message)
        self.status = status
        self.temporary = temporary


class Cancelled(Exception):
    """The person asked for the upload to stop."""


def clean_base_url(value: Any) -> str:
    """The address of a repository as it is kept: https://host[:port][/path], no slash at the end."""
    if not isinstance(value, str) or not value.strip():
        raise RepositoryError('Give the address of the repository, like https://sandbox.zenodo.org.')
    text = value.strip().rstrip('/')
    if text.endswith('/api'):
        text = text[:-4]
    parts = urlsplit(text)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.query or parts.fragment \
            or parts.username or parts.password or len(text) > 300:
        raise RepositoryError('The address of the repository is a web address, like https://sandbox.zenodo.org.')
    if parts.scheme == 'http' and parts.hostname not in _LOOPBACK:
        # The token travels with every request.
        raise RepositoryError('The address of the repository must start with https://: the access token '
                              'is sent with every request.')
    return text


def is_test_address(base_url: str) -> bool:
    """Whether this is a repository for trying things out: its DOIs are not real."""
    host = (urlsplit(base_url).hostname or '').lower()
    return host in _LOOPBACK or host.startswith('sandbox.') or '.sandbox.' in host or host.startswith('test.')


def split_name(name: str) -> Dict[str, str]:
    """
    A person's name in the two parts a repository asks for. "Rossi, Maria" is
    taken as written; "Maria Rossi" at its last space. One word is a family name.
    """
    text = ' '.join((name or '').split())
    if ',' in text:
        family, _, given = text.partition(',')
        return {'family_name': family.strip(), 'given_name': given.strip()}
    given, _, family = text.rpartition(' ')
    return {'family_name': family.strip(), 'given_name': given.strip()}


def _scheme(identifier: str) -> str:
    if re.match(r'^10\.\d{4,9}/\S+$', identifier):
        return 'doi'
    if identifier.lower().startswith('urn:'):
        return 'urn'
    if re.match(r'^arxiv:', identifier, flags=re.IGNORECASE):
        return 'arxiv'
    return 'url'


class Repository:
    """What a deposit needs of a repository. Records are answered as `summary` gives them."""

    kind = ''

    def check(self) -> Dict[str, Any]:
        raise NotImplementedError

    def create_draft(self, form: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

    def update_draft(self, record_id: str, form: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

    def reserve_doi(self, record_id: str) -> Dict[str, Any]:
        raise NotImplementedError

    def draft(self, record_id: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def published(self, record_id: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def files(self, record_id: str) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def upload(self, record_id: str, name: str, stream, size: int,
               progress: Optional[Callable[[int], None]] = None,
               cancelled: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        raise NotImplementedError

    def delete_file(self, record_id: str, name: str) -> None:
        raise NotImplementedError

    def publish(self, record_id: str, through_community: bool = False) -> Dict[str, Any]:
        raise NotImplementedError

    def new_version(self, record_id: str) -> Dict[str, Any]:
        raise NotImplementedError

    def discard(self, record_id: str) -> None:
        raise NotImplementedError


class _Sending:
    """A file being sent: read a piece at a time, counted, hashed, and stoppable."""

    def __init__(self, stream, size: int, progress, cancelled):
        self._stream, self._size = stream, size
        self._progress, self._cancelled = progress, cancelled
        self.md5 = hashlib.md5()
        self.sent = 0

    def __len__(self) -> int:
        return self._size

    def read(self, amount: int = -1) -> bytes:
        if self._cancelled is not None and self._cancelled():
            raise Cancelled()
        block = self._stream.read(CHUNK if amount is None or amount < 0 else min(amount, CHUNK))
        if block:
            self.md5.update(block)
            self.sent += len(block)
            if self._progress is not None:
                self._progress(len(block))
        return block


class InvenioRDM(Repository):
    kind = 'invenio_rdm'

    def __init__(self, base_url: str, token: str, session=None):
        self.base_url = clean_base_url(base_url)
        self._token = token or ''
        self._session = session

    # ── The wire ─────────────────────────────────────────────────────────────

    def _http(self):
        if self._session is None:
            import requests
            self._session = requests.Session()
        return self._session

    def _url(self, path: str) -> str:
        return f'{self.base_url}/api{path}'

    def _call(self, method: str, path: str, json_body: Any = None, data: Any = None,
              headers: Optional[Dict[str, str]] = None, expect=(200, 201, 202, 204),
              missing_ok: bool = False, timeout: Optional[float] = None) -> Any:
        import requests
        if not self._token:
            raise RepositoryError('No access token is set for the repository (Settings, Data repository).')
        send = {'Authorization': f'Bearer {self._token}', 'Accept': 'application/json'}
        send.update(headers or {})
        try:
            response = self._http().request(
                method, self._url(path), json=json_body, data=data, headers=send,
                timeout=(CONNECT_TIMEOUT_S, timeout or READ_TIMEOUT_S), allow_redirects=False)
        except Cancelled:
            raise
        except requests.exceptions.SSLError as e:
            raise RepositoryError(f'The connection to {self.base_url} is not trusted: {_short(e)}')
        except requests.exceptions.Timeout:
            raise RepositoryError(f'{_host(self.base_url)} did not answer in time.', temporary=True)
        except requests.exceptions.ConnectionError:
            # Not the library's text: a page of socket errors says less than this.
            raise RepositoryError(f'{_host(self.base_url)} could not be reached: no network, a wrong address, or it went away.',
                                  temporary=True)
        except requests.exceptions.RequestException as e:
            raise RepositoryError(f'The request to {self.base_url} failed: {_short(e)}', temporary=True)
        status = response.status_code
        if status == 404 and missing_ok:
            return None
        if status in expect:
            if status == 204 or not response.content:
                return {}
            try:
                return response.json()
            except ValueError:
                raise RepositoryError(f'{self.base_url} answered something that is not JSON: is this the '
                                      f'address of an InvenioRDM repository?', status)
        raise RepositoryError(self._explain(response), status,
                              temporary=status in (408, 425, 429, 500, 502, 503, 504))

    def _explain(self, response) -> str:
        status = response.status_code
        said = ''
        try:
            body = response.json()
            if isinstance(body, dict):
                said = str(body.get('message') or '')
                problems = []
                for item in body.get('errors') or []:
                    if isinstance(item, dict):
                        messages = item.get('messages')
                        text = '; '.join(str(m) for m in messages) if isinstance(messages, list) else str(messages or '')
                        problems.append(f"{item.get('field', '?')}: {text}")
                if problems:
                    said = (said + ' ' if said else '') + '(' + ' | '.join(problems[:8]) + ')'
        except ValueError:
            pass
        said = said[:600]
        if status in (301, 302, 303, 307, 308):
            return (f'{self.base_url} sends the request on to another address '
                    f"({response.headers.get('Location', '?')[:200]}). Give that address instead: the "
                    f'access token is not sent along.')
        if status == 401:
            return f'The repository does not accept the access token. {said}'.strip()
        if status == 403:
            return (f'The access token may not do this. A token needs the permission to deposit '
                    f'(on Zenodo: the scopes deposit:write and deposit:actions). {said}').strip()
        if status == 404:
            return f'The repository does not know this record (or the address is not an InvenioRDM). {said}'.strip()
        if status == 429:
            return 'The repository asks for fewer requests: wait a few minutes and go on.'
        if status >= 500:
            return f'The repository has a problem of its own (status {status}). Try again later. {said}'.strip()
        return f'The repository refused (status {status}): {said or "no reason given"}'

    # ── Records ──────────────────────────────────────────────────────────────

    @staticmethod
    def summary(record: Dict[str, Any]) -> Dict[str, Any]:
        """What is kept of a record: its id, its DOI, where to look at it, whether it is published."""
        record = record if isinstance(record, dict) else {}
        pids = record.get('pids') if isinstance(record.get('pids'), dict) else {}
        doi = (pids.get('doi') or {}).get('identifier') if isinstance(pids.get('doi'), dict) else None
        parent = record.get('parent') if isinstance(record.get('parent'), dict) else {}
        parent_pids = parent.get('pids') if isinstance(parent.get('pids'), dict) else {}
        links = record.get('links') if isinstance(record.get('links'), dict) else {}
        return {
            'id': str(record.get('id')) if record.get('id') is not None else None,
            'doi': doi or None,
            'all_versions_doi': (parent_pids.get('doi') or {}).get('identifier')
            if isinstance(parent_pids.get('doi'), dict) else None,
            'html_url': links.get('self_html') or links.get('record_html') or None,
            'published': bool(record.get('is_published')) or record.get('status') == 'published',
            'state': record.get('status'),
        }

    def check(self) -> Dict[str, Any]:
        self._call('GET', '/user/records?size=1', expect=(200,))
        return {'ok': True}

    def community_id(self, slug: str) -> str:
        found = self._call('GET', f"/communities/{quote(slug, safe='')}", expect=(200,), missing_ok=True)
        if not found or not found.get('id'):
            raise RepositoryError(f'The repository has no community called "{slug}".', 404)
        return str(found['id'])

    def _body(self, form: Dict[str, Any]) -> Dict[str, Any]:
        return {'access': {'record': 'public', 'files': 'public'}, 'files': {'enabled': True},
                'metadata': to_invenio(form)}

    def _complete(self, record: Dict[str, Any], discard: bool) -> Dict[str, Any]:
        """
        A draft is saved even when its description is not good enough to be
        published; the answer then lists what is wrong. Said now, while the
        form is still open, and not when someone presses Publish.
        """
        problems = []
        for item in record.get('errors') or [] if isinstance(record, dict) else []:
            if isinstance(item, dict):
                messages = item.get('messages')
                text = '; '.join(str(m) for m in messages) if isinstance(messages, list) else str(messages or '')
                problems.append(f"{str(item.get('field', '?')).replace('metadata.', '')}: {text}")
        if not problems:
            return self.summary(record)
        if discard and record.get('id') is not None:
            try:
                self.discard(str(record['id']))
            except RepositoryError:
                pass
        raise RepositoryError('The repository does not accept the description: ' + ' | '.join(problems[:8]), 400)

    def create_draft(self, form):
        return self._complete(self._call('POST', '/records', json_body=self._body(form), expect=(201,)),
                              discard=True)

    def update_draft(self, record_id, form):
        return self._complete(self._call('PUT', f'/records/{_q(record_id)}/draft', json_body=self._body(form),
                                         expect=(200,)), discard=False)

    def reserve_doi(self, record_id):
        draft = self.draft(record_id)
        if draft and draft.get('doi'):
            return draft
        return self.summary(self._call('POST', f'/records/{_q(record_id)}/draft/pids/doi', expect=(200, 201)))

    def draft(self, record_id):
        found = self._call('GET', f'/records/{_q(record_id)}/draft', expect=(200,), missing_ok=True)
        return self.summary(found) if found else None

    def published(self, record_id):
        found = self._call('GET', f'/records/{_q(record_id)}', expect=(200,), missing_ok=True)
        if not found:
            return None
        return dict(self.summary(found), published=True)

    def request_community(self, record_id: str, slug: str) -> None:
        self._call('PUT', f'/records/{_q(record_id)}/draft/review',
                   json_body={'receiver': {'community': self.community_id(slug)}, 'type': 'community-submission'},
                   expect=(200,))

    # ── Files ────────────────────────────────────────────────────────────────

    def files(self, record_id):
        found = self._call('GET', f'/records/{_q(record_id)}/draft/files', expect=(200,))
        out = []
        for entry in found.get('entries') or []:
            if isinstance(entry, dict) and entry.get('key'):
                checksum = entry.get('checksum') or ''
                out.append({'name': entry['key'], 'bytes': entry.get('size'),
                            'md5': checksum[4:] if checksum.startswith('md5:') else None,
                            'complete': entry.get('status') == 'completed'})
        return out

    def upload(self, record_id, name, stream, size, progress=None, cancelled=None):
        base = f'/records/{_q(record_id)}/draft/files'
        self._call('POST', base, json_body=[{'key': name}], expect=(201,))
        sending = _Sending(stream, size, progress, cancelled)
        key = quote(name, safe='')
        try:
            # However long it takes: the limit is on the silence between pieces.
            self._call('PUT', f'{base}/{key}/content', data=sending,
                       headers={'Content-Type': 'application/octet-stream'}, expect=(200,), timeout=600)
            committed = self._call('POST', f'{base}/{key}/commit', expect=(200,))
        except BaseException:
            # Half a file must not stay in the draft under the file's name.
            try:
                self.delete_file(record_id, name)
            except Exception:
                pass
            raise
        checksum = str(committed.get('checksum') or '')
        md5 = sending.md5.hexdigest()
        if sending.sent != size or (checksum.startswith('md5:') and checksum[4:] != md5) \
                or (committed.get('size') is not None and committed.get('size') != size):
            try:
                self.delete_file(record_id, name)
            except Exception:
                pass
            raise RepositoryError(f'{name} did not arrive whole at the repository (its size or checksum '
                                  f'differs). It was taken out again; go on to send it once more.', temporary=True)
        return {'name': name, 'bytes': size, 'md5': md5}

    def delete_file(self, record_id, name):
        self._call('DELETE', f"/records/{_q(record_id)}/draft/files/{quote(name, safe='')}",
                   expect=(204, 200), missing_ok=True)

    # ── Publishing, versions ─────────────────────────────────────────────────

    def publish(self, record_id, through_community=False):
        if through_community:
            # The record appears when the community's curators accept it.
            self._call('POST', f'/records/{_q(record_id)}/draft/actions/submit-review',
                       json_body={'payload': {'content': 'Submitted from WebDAQ.', 'format': 'html'}},
                       expect=(200, 202))
            return dict(self.draft(record_id) or {'id': record_id}, published=False, submitted=True)
        return dict(self.summary(self._call('POST', f'/records/{_q(record_id)}/draft/actions/publish',
                                            expect=(202, 200))), published=True)

    def new_version(self, record_id):
        return self.summary(self._call('POST', f'/records/{_q(record_id)}/versions', expect=(201,)))

    def discard(self, record_id):
        self._call('DELETE', f'/records/{_q(record_id)}/draft', expect=(204, 200), missing_ok=True)


def _q(record_id: Any) -> str:
    return quote(str(record_id), safe='')


def _host(url: str) -> str:
    from urllib.parse import urlparse
    try:
        return urlparse(url).netloc or url
    except ValueError:
        return url


def _short(error: Exception) -> str:
    text = str(error)
    return text if len(text) <= 200 else text[:200] + '…'


def to_invenio(form: Dict[str, Any]) -> Dict[str, Any]:
    """A deposit's form (services/deposits.py, clean_form) as InvenioRDM's `metadata`."""
    from . import experiment_info
    creators = []
    for creator in form.get('creators') or []:
        person: Dict[str, Any] = {'type': 'personal'}
        person.update(split_name(creator['name']) if not creator.get('family_name') else
                      {'family_name': creator['family_name'], 'given_name': creator.get('given_name', '')})
        if not person.get('given_name'):
            person.pop('given_name', None)
        if creator.get('orcid'):
            person['identifiers'] = [{'scheme': 'orcid', 'identifier': creator['orcid']}]
        entry: Dict[str, Any] = {'person_or_org': person}
        if creator.get('affiliation'):
            entry['affiliations'] = [{'name': creator['affiliation']}]
        creators.append(entry)

    paragraphs = [p for p in re.split(r'\n\s*\n', form.get('description') or '') if p.strip()]
    for line in form.get('funding') or []:
        paragraphs.append(f'Funding: {line}')
    description = ''.join(f"<p>{html.escape(p.strip()).replace(chr(10), '<br>')}</p>" for p in paragraphs)

    metadata: Dict[str, Any] = {
        'resource_type': {'id': 'dataset'},
        'title': form['title'],
        'publication_date': form['publication_date'],
        'creators': creators,
    }
    if description:
        metadata['description'] = description
    if form.get('keywords'):
        metadata['subjects'] = [{'subject': keyword} for keyword in form['keywords']]
    if form.get('version'):
        metadata['version'] = form['version']
    if form.get('publisher'):
        metadata['publisher'] = form['publisher']
    license = form.get('license') or ''
    details = experiment_info.license_details(license)
    if details and details['id']:
        metadata['rights'] = [{'id': details['id'].lower()}]
    elif details:
        metadata['rights'] = [{'title': {'en': details['name'][:200]}, 'link': details['url']}]
    elif license:
        metadata['rights'] = [{'title': {'en': license[:200]}}]
    related = []
    for item in form.get('related') or []:
        related.append({'identifier': item['identifier'], 'scheme': _scheme(item['identifier']),
                        'relation_type': {'id': item['relation']}})
    if related:
        metadata['related_identifiers'] = related
    since, until = form.get('collected_from'), form.get('collected_to')
    if since:
        metadata['dates'] = [{'date': f'{since}/{until}' if until and until != since else since,
                              'type': {'id': 'collected'}}]
    return metadata


KINDS = {'invenio_rdm': InvenioRDM}


def connect(settings: Dict[str, Any]) -> Repository:
    """The repository the settings name (services/deposits.py, load_settings with the token)."""
    kind = settings.get('kind') or 'invenio_rdm'
    if kind not in KINDS:
        raise RepositoryError(f'This version does not know the kind of repository "{kind}".')
    return KINDS[kind](settings.get('base_url') or SANDBOX, settings.get('token') or '')
