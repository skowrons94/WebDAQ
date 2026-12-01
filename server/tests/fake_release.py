"""
Fake releases of WebDAQ, and a fake release server, for the tests of updates
and installers (test_update_engine.py, test_update_install.py, test_installer.py).

Nothing here is a real WebDAQ and nothing contacts anybody: a "version" is a
folder with the files an installation looks for (VERSION, MANIFEST.json,
server/main.py, scripts/webdaq_deploy.py, a Python interpreter), where
server/main.py is a few lines that answer /api/server-control with their
version — or do not, to be a version that does not come up. The release server
listens on 127.0.0.1 and answers what the update check and the installer ask
GitHub for.
"""
import base64
import hashlib
import http.server
import json
import os
import socket
import sys
import threading

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(SERVER)
for _path in (SERVER, os.path.join(REPO, 'scripts')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import update_engine as engine          # noqa: E402

# A key made for these tests only (openssl genrsa 2048). The private half is
# here because the tests sign with it; it signs nothing else anywhere.
TEST_KEY_N = int(
    'ad2592e6440073cbcf1909b0ffa3c9f6efeb1a83c71dc28dff369a74089572588bdf73cf741ff4ba1e9170a59115071a'
    '22bdde14d3bdecaba1bec3c084f4b544bb62ed2b669d334fde46ffdf400a560adb17205d9767428ef3a4ed52de545dc0'
    '26a5efcc6e1c05f7a43729f8aa1b8a71e65909007b6d726d13a256ed3332f84eaf2cc2b55359bc231d2b068799f3a545'
    'b6d89b90c5e38b2a07b15ac9e47fafdfee21ca0359aea80b515bef60a519f2176917b340896a3ccdf3ff45757451a47b'
    'd530342a88328b852909364aaa709ba8e368f1e1a593a7fcc47f4e61cf6d89e067381437c15eb57d76875b5a48f72ebd'
    '023d1214d09c5617a2573984cf12f66b', 16)
TEST_KEY_D = int(
    '4f786f7440c1f4641729e6c8d68cd6a60078683313b1151b1788785bc994ce66d5cc39db7df12ce24025810e7d08a9b9'
    'd53850363ef96d275995b54327c3296fe2920549664fc0bd67c82ea8c93bf542064d170dddf0071c95b79d35ebd5cd31'
    'e48b45050f84cd385ca6f51cacf6f71450258d7c2b2a90da7fa8833d5bc28934d25c5182aefc4c0e20b9808a5fcc0d37'
    '16b64d9a3b67884968c8d9540de4dd23cbd97cbbccf269e243c9f335f9669d1652111cffd888d8bc0652295524230a46'
    '46fd758a463fc298bd3e854b580babddf205b3ddf4003a73a2ea3e2e42921132b50199e8c5192bc68d7240ef062e3721'
    'b25b2bc7257abdcedd10ffbf22f54801', 16)
TEST_KEYS = [{'id': 'test', 'n': TEST_KEY_N, 'e': 65537}]

# What stands for the server in a fake version. 'good' answers; 'never' is
# there and never answers; 'crash' ends at once with an error.
FAKE_MAIN = r"""
import http.server, json, os, sys, time
here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
version = open(os.path.join(here, 'VERSION')).read().strip()
behaviour = open(os.path.join(here, 'BEHAVIOUR')).read().strip()
port = int(sys.argv[sys.argv.index('--port') + 1])
if behaviour == 'crash':
    sys.exit(3)
if behaviour == 'never':
    time.sleep(600)

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        body = json.dumps({'running': True, 'version': version,
                           'supervised': os.environ.get('WEBDAQ_UPDATE_SUPERVISOR')}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()
        if self.path == '/restart':
            os._exit(75)
        if self.path == '/stop':
            os._exit(0)

http.server.HTTPServer.allow_reuse_address = True
http.server.HTTPServer(('127.0.0.1', port), Handler).serve_forever()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def make_tree(folder: str, version: str, tag=None, behaviour: str = 'good', windows=None,
              runnable: bool = False) -> str:
    """A fake version in `folder`. With runnable=True (POSIX only) its Python
    is a script that starts the interpreter of the tests."""
    windows = (os.name == 'nt') if windows is None else windows
    os.makedirs(os.path.join(folder, 'server'), exist_ok=True)
    os.makedirs(os.path.join(folder, 'scripts'), exist_ok=True)
    with open(os.path.join(folder, 'VERSION'), 'w', encoding='utf-8') as f:
        f.write(version + '\n')
    with open(os.path.join(folder, 'BEHAVIOUR'), 'w', encoding='utf-8') as f:
        f.write(behaviour + '\n')
    with open(os.path.join(folder, engine.MANIFEST), 'w', encoding='utf-8') as f:
        json.dump({'format': 1, 'name': 'webdaq', 'version': version, 'platform': tag or engine.platform_tag(),
                   'python': '3.12.7', 'built': '2026-12-01T00:00:00Z'}, f)
    with open(os.path.join(folder, 'server', 'main.py'), 'w', encoding='utf-8') as f:
        f.write(FAKE_MAIN)
    with open(os.path.join(folder, 'scripts', 'webdaq_deploy.py'), 'w', encoding='utf-8') as f:
        f.write('# stands for scripts/webdaq_deploy.py\n')
    python = engine.python_of(folder, windows)
    os.makedirs(os.path.dirname(python), exist_ok=True)
    with open(python, 'w', encoding='utf-8') as f:
        f.write(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n' if runnable else 'not a real interpreter\n')
    if os.name != 'nt':
        os.chmod(python, 0o755)
    return folder


def pack(tree: str, out: str, version: str, tag=None) -> str:
    """The fake version as the archive a release would publish for `tag`."""
    import build_release
    os.makedirs(out, exist_ok=True)
    return build_release.pack(tree, out, version, tag or engine.platform_tag())


def sha256(path: str) -> str:
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def sums_for(*paths) -> bytes:
    return ''.join(f'{sha256(p)}  {os.path.basename(p)}\n' for p in paths).encode()


def sign(message: bytes, n: int = TEST_KEY_N, d: int = TEST_KEY_D, key_id='test') -> bytes:
    """SHA256SUMS.sig for `message`, as the release workflow would write it."""
    size = (n.bit_length() + 7) // 8
    tail = bytes.fromhex('3031300d060960864801650304020105000420') + hashlib.sha256(message).digest()
    block = b'\x00\x01' + b'\xff' * (size - len(tail) - 3) + b'\x00' + tail
    raw = pow(int.from_bytes(block, 'big'), d, n).to_bytes(size, 'big')
    return json.dumps({'format': 1, 'signatures': [
        {'key': key_id, 'algorithm': 'rsa-pkcs1v15-sha256', 'signature': base64.b64encode(raw).decode()}]}).encode()


class ReleaseServer:
    """
    What api.github.com and github.com answer for one repository, on
    127.0.0.1. `releases` is a list of {'tag', 'prerelease', 'notes',
    'files': {name: bytes}}; `cut` names files whose download ends halfway.
    Every request is kept in `asked`.
    """

    def __init__(self, repository='skowrons94/WebDAQ'):
        self.repository = repository
        self.releases = []
        self.cut = set()
        self.asked = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                outer.asked.append(self.path)
                api = f'/repos/{outer.repository}/releases'
                download = f'/{outer.repository}/releases/download/'
                if self.path == api + '/latest':
                    stable = [r for r in outer.releases if not r.get('prerelease')]
                    return self._json(200, outer.describe(stable[-1])) if stable else self._json(404, {})
                if self.path.startswith(api + '/tags/'):
                    found = [r for r in outer.releases if r['tag'] == self.path.rsplit('/', 1)[-1]]
                    return self._json(200, outer.describe(found[0])) if found else self._json(404, {})
                if self.path.startswith(api + '?'):
                    return self._json(200, [outer.describe(r) for r in outer.releases])
                if self.path.startswith(download):
                    tag, _, name = self.path[len(download):].partition('/')
                    for release in outer.releases:
                        if release['tag'] == tag and name in release['files']:
                            content = release['files'][name]
                            self.send_response(200)
                            self.send_header('Content-Length', str(len(content)))
                            self.end_headers()
                            self.wfile.write(content[:len(content) // 2] if name in outer.cut else content)
                            return None
                return self._json(404, {})

        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def describe(self, release):
        return {'tag_name': release['tag'], 'draft': False, 'prerelease': bool(release.get('prerelease')),
                'html_url': f'{self.url}/{self.repository}/releases/tag/{release["tag"]}',
                'body': release.get('notes') or '',
                'assets': [{'name': name, 'size': len(content),
                            'browser_download_url': f'{self.url}/{self.repository}/releases/download/'
                                                    f'{release["tag"]}/{name}'}
                           for name, content in release['files'].items()]}

    def publish(self, tag, archive=None, prerelease=False, notes='', sums=None, signature=None, extra=None):
        """Add a release; with an archive, its SHA256SUMS too (unless given)."""
        files = dict(extra or {})
        if archive:
            with open(archive, 'rb') as f:
                files[os.path.basename(archive)] = f.read()
            files[engine.SUMS_NAME] = sums if sums is not None else sums_for(archive)
        if signature is not None:
            files[engine.SIGNATURE_NAME] = signature
        release = {'tag': tag, 'prerelease': prerelease, 'notes': notes, 'files': files}
        self.releases.append(release)
        return release

    def close(self):
        self._server.shutdown()
        self._server.server_close()
