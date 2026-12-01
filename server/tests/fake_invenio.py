"""
A stand-in for an InvenioRDM repository (Zenodo), on this computer only.

The tests must never reach the network, least of all Zenodo. This is a small
HTTP server on 127.0.0.1 that answers the calls services/repository.py makes,
in the shape the InvenioRDM REST API documents them — written from the
documentation and from memory of the real service, NOT recorded from it. What
it gets right is what the client relies on; whether the real service agrees in
every field is for a deposit to the sandbox to show.

    with FakeInvenio() as repo:
        repo.url            http://127.0.0.1:<port>
        repo.token          the only token it accepts
        repo.records        {id: record}: metadata, files (bytes kept as their
                            MD5 and size, never the content), published or not
        repo.fail_upload_after = 1000   break the connection of the next file
                            upload after that many bytes (once)
        repo.fail_next = (503, 'busy')  answer the next request with this

It is strict where the real one is: no token, no answer; a published record
takes no files; a file must be announced before its content arrives and
committed afterwards; publishing a draft without files is refused.
"""

import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

TOKEN = 'test-token-of-the-fake-repository'
PREFIX = '10.5072'          # the prefix DataCite keeps for tests, as Zenodo's sandbox uses


class FakeInvenio:
    def __init__(self, token: str = TOKEN):
        self.token = token
        self.records = {}
        self.communities = {'luna': {'id': 'c0ffee00-0000-4000-8000-000000000001', 'slug': 'luna'}}
        self.requests = []          # (method, path) of every request, in order
        self.fail_upload_after = None
        self.fail_next = None
        self.max_file_bytes = None
        self._next = 1000
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _answer(self, status, body=None):
                data = b'' if body is None else json.dumps(body).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _json(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length) if length else b''
                try:
                    return json.loads(raw.decode('utf-8')) if raw else None
                except ValueError:
                    return None

            def _handle(self, method):
                path = urlsplit(self.path).path
                with owner._lock:
                    owner.requests.append((method, path))
                    failing, owner.fail_next = owner.fail_next, None
                if self.headers.get('Authorization') != f'Bearer {owner.token}':
                    self._drain()
                    return self._answer(401, {'status': 401, 'message': 'The server could not verify that you '
                                                                         'are authorized to access the URL requested.'})
                if failing:
                    self._drain()
                    return self._answer(failing[0], {'status': failing[0], 'message': failing[1]})
                try:
                    owner._route(self, method, path)
                except ConnectionError:
                    raise
                except Exception as error:      # a mistake of the stand-in must be seen
                    self._answer(500, {'status': 500, 'message': f'fake repository: {error!r}'})

            def _drain(self):
                length = int(self.headers.get('Content-Length') or 0)
                while length > 0:
                    block = self.rfile.read(min(length, 65536))
                    if not block:
                        break
                    length -= len(block)

            def do_GET(self):
                self._handle('GET')

            def do_POST(self):
                self._handle('POST')

            def do_PUT(self):
                self._handle('PUT')

            def do_DELETE(self):
                self._handle('DELETE')

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass                    # a connection dropped on purpose is not worth a traceback

        self._server = Server(('127.0.0.1', 0), Handler)
        self._server.daemon_threads = True
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    # ── What a record looks like ─────────────────────────────────────────────

    def _new_id(self) -> str:
        with self._lock:
            self._next += 1
            return str(self._next)

    def _shown(self, record, draft=True):
        base = f"{self.url}/api/records/{record['id']}"
        body = {
            'id': record['id'],
            'is_published': record['published'],
            'is_draft': not record['published'],
            'status': 'published' if record['published'] else ('in_review' if record.get('submitted') else 'draft'),
            'metadata': record['metadata'],
            'access': record.get('access', {}),
            'files': {'enabled': True},
            'pids': {'doi': {'identifier': record['doi'], 'provider': 'datacite'}} if record.get('doi') else {},
            'parent': {'id': record['parent'],
                       'pids': {'doi': {'identifier': f"{PREFIX}/zenodo.{record['parent']}"}}},
            'versions': {'index': record['version_index'], 'is_latest': True},
            'links': {
                'self': base + ('/draft' if not record['published'] else ''),
                'self_html': f"{self.url}/{'records' if record['published'] else 'uploads'}/{record['id']}",
                'files': base + '/draft/files',
                'publish': base + '/draft/actions/publish',
            },
        }
        return body

    def _file(self, record, key):
        entry = record['files'][key]
        shown = {'key': key, 'status': entry['status']}
        if entry['status'] == 'completed':
            shown.update(size=entry['size'], checksum=f"md5:{entry['md5']}")
        return shown

    @staticmethod
    def _problems(metadata):
        problems = []
        if not isinstance(metadata, dict):
            return [{'field': 'metadata', 'messages': ['Missing data for required field.']}]
        for field in ('title', 'publication_date', 'resource_type', 'creators'):
            if not metadata.get(field):
                problems.append({'field': f'metadata.{field}', 'messages': ['Missing data for required field.']})
        for n, creator in enumerate(metadata.get('creators') or []):
            person = (creator or {}).get('person_or_org') or {}
            if person.get('type') == 'personal' and not person.get('family_name'):
                problems.append({'field': f'metadata.creators.{n}.person_or_org.family_name',
                                 'messages': ['Family name must be filled.']})
        for n, right in enumerate(metadata.get('rights') or []):
            if 'id' in right and right['id'] not in ('cc-by-4.0', 'cc0-1.0', 'cc-by-sa-4.0', 'cc-by-nc-4.0'):
                problems.append({'field': f'metadata.rights.{n}', 'messages': [f"Invalid value {right['id']}."]})
        return problems

    # ── The routes ───────────────────────────────────────────────────────────

    def _route(self, h, method, path):
        if not path.startswith('/api/'):
            h._drain()
            return h._answer(404, {'status': 404, 'message': 'Not found.'})
        path = path[4:]
        if method == 'GET' and path == '/user/records':
            return h._answer(200, {'hits': {'hits': [], 'total': 0}})
        found = re.fullmatch(r'/communities/([^/]+)', path)
        if found and method == 'GET':
            community = self.communities.get(unquote(found.group(1)))
            return h._answer(200, community) if community else h._answer(404, {'status': 404, 'message': 'Not found.'})
        if method == 'POST' and path == '/records':
            body = h._json() or {}
            # A new draft may be incomplete: problems come back with it, not as a refusal.
            record_id = self._new_id()
            record = {'id': record_id, 'parent': self._new_id(), 'version_index': 1, 'published': False,
                      'metadata': body.get('metadata') or {}, 'access': body.get('access') or {},
                      'files': {}, 'doi': None}
            self.records[record_id] = record
            shown = self._shown(record)
            problems = self._problems(record['metadata'])
            if problems:
                shown['errors'] = problems
            return h._answer(201, shown)

        found = re.fullmatch(r'/records/([^/]+)(/.*)?', path)
        if not found:
            h._drain()
            return h._answer(404, {'status': 404, 'message': 'Not found.'})
        record = self.records.get(unquote(found.group(1)))
        rest = found.group(2) or ''
        if record is None:
            h._drain()
            return h._answer(404, {'status': 404, 'message': 'The persistent identifier does not exist.'})

        if rest == '' and method == 'GET':
            if not record['published']:
                return h._answer(404, {'status': 404, 'message': 'The persistent identifier does not exist.'})
            return h._answer(200, self._shown(record))
        if rest == '/versions' and method == 'POST':
            if not record['published']:
                return h._answer(404, {'status': 404, 'message': 'Not found.'})
            new_id = self._new_id()
            metadata = dict(record['metadata'])
            metadata.pop('publication_date', None)
            metadata.pop('version', None)
            self.records[new_id] = {'id': new_id, 'parent': record['parent'],
                                    'version_index': record['version_index'] + 1, 'published': False,
                                    'metadata': metadata, 'access': record['access'], 'files': {}, 'doi': None}
            return h._answer(201, self._shown(self.records[new_id]))

        # Everything below is about the draft.
        if record['published']:
            h._drain()
            if rest == '/draft' and method == 'GET':
                return h._answer(404, {'status': 404, 'message': 'The persistent identifier does not exist.'})
            return h._answer(403, {'status': 403, 'message': 'Permission denied.'})
        if rest == '/draft' and method == 'GET':
            return h._answer(200, self._shown(record))
        if rest == '/draft' and method == 'PUT':
            body = h._json() or {}
            record['metadata'] = body.get('metadata') or {}
            shown = self._shown(record)
            problems = self._problems(record['metadata'])
            if problems:
                shown['errors'] = problems
            return h._answer(200, shown)
        if rest == '/draft' and method == 'DELETE':
            del self.records[record['id']]
            return h._answer(204)
        if rest == '/draft/pids/doi' and method == 'POST':
            record['doi'] = record['doi'] or f"{PREFIX}/zenodo.{record['id']}"
            return h._answer(201, self._shown(record))
        if rest == '/draft/review' and method == 'PUT':
            body = h._json() or {}
            community = (body.get('receiver') or {}).get('community')
            if community not in [c['id'] for c in self.communities.values()]:
                return h._answer(400, {'status': 400, 'message': 'A validation error occurred.'})
            record['review'] = community
            return h._answer(200, {'receiver': {'community': community}, 'type': 'community-submission'})
        if rest == '/draft/actions/submit-review' and method == 'POST':
            h._json()
            if not record.get('review'):
                return h._answer(400, {'status': 400, 'message': 'No review request.'})
            record['submitted'] = True
            return h._answer(202, {'id': 'request-1', 'status': 'submitted'})
        if rest == '/draft/actions/publish' and method == 'POST':
            h._drain()
            problems = self._problems(record['metadata'])
            done = [k for k, f in record['files'].items() if f['status'] == 'completed']
            if record.get('review'):
                return h._answer(400, {'status': 400, 'message': 'The draft is part of a review: submit the review.'})
            if problems or not done or len(done) != len(record['files']):
                return h._answer(400, {'status': 400, 'message': 'A validation error occurred.',
                                       'errors': problems or [{'field': 'files.enabled', 'messages': [
                                           'Missing uploaded files. To disable files for this record please '
                                           'mark it as metadata-only.']}]})
            record['published'] = True
            record['doi'] = record['doi'] or f"{PREFIX}/zenodo.{record['id']}"
            return h._answer(202, self._shown(record))
        if rest == '/draft/files' and method == 'GET':
            return h._answer(200, {'enabled': True,
                                   'entries': [self._file(record, key) for key in sorted(record['files'])]})
        if rest == '/draft/files' and method == 'POST':
            body = h._json()
            if not isinstance(body, list) or not all(isinstance(i, dict) and i.get('key') for i in body):
                return h._answer(400, {'status': 400, 'message': 'A validation error occurred.'})
            for item in body:
                if item['key'] in record['files']:
                    return h._answer(400, {'status': 400, 'message': f"File with key {item['key']} already exists."})
                record['files'][item['key']] = {'status': 'pending', 'size': None, 'md5': None}
            return h._answer(201, {'enabled': True,
                                   'entries': [self._file(record, key) for key in sorted(record['files'])]})
        found = re.fullmatch(r'/draft/files/([^/]+)(/content|/commit)?', rest)
        if found:
            key, action = unquote(found.group(1)), found.group(2)
            entry = record['files'].get(key)
            if entry is None:
                h._drain()
                return h._answer(404, {'status': 404, 'message': 'File not found.'})
            if action == '/content' and method == 'PUT':
                return self._content(h, record, key)
            if action == '/commit' and method == 'POST':
                h._drain()
                if entry.get('received') is None:
                    return h._answer(400, {'status': 400, 'message': 'The file has no content.'})
                entry.update(status='completed', size=entry['received'], md5=entry['received_md5'])
                return h._answer(200, self._file(record, key))
            if action is None and method == 'DELETE':
                del record['files'][key]
                return h._answer(204)
            if action is None and method == 'GET':
                return h._answer(200, self._file(record, key))
        h._drain()
        return h._answer(404, {'status': 404, 'message': 'Not found.'})

    def _content(self, h, record, key):
        length = h.headers.get('Content-Length')
        if length is None:
            return h._answer(411, {'status': 411, 'message': 'Length required.'})
        length = int(length)
        if self.max_file_bytes is not None and length > self.max_file_bytes:
            # Read what was sent first, as a real server in front of the
            # repository does: an answer written over an unread body reaches
            # the sender as a broken connection on Windows.
            h._drain()
            h.close_connection = True
            return h._answer(413, {'status': 413, 'message': 'The file is larger than the repository allows.'})
        digest = hashlib.md5()
        received = 0
        breaking, self.fail_upload_after = self.fail_upload_after, None
        while received < length:
            block = h.rfile.read(min(65536, length - received))
            if not block:
                break
            digest.update(block)
            received += len(block)
            if breaking is not None and received >= breaking:
                # The network went away in the middle of a file.
                h.close_connection = True
                h.connection.close()
                raise ConnectionError('the fake repository dropped the connection')
        entry = record['files'][key]
        entry.update(received=received, received_md5=digest.hexdigest())
        return h._answer(200, {'key': key, 'status': 'pending'})
