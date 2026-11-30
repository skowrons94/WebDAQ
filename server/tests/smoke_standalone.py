"""
Start the DAQ server on its own, as an installation would, and use it.

    python server/tests/smoke_standalone.py [--pages <built pages>]

Not a unit test: it starts `main.py --dir <scratch> --test` as a separate
process on a free port, with a scratch installation directory, and talks to it
over HTTP — the first administrator, a login, a page, a route that needs a
session, a note with characters outside any legacy code page — then stops it.
Run by the CI on Linux and on Windows; exits non-zero with the server's log
when anything is not as it should be.
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def call(base, path, method='GET', body=None, token=None, accept=None):
    """(status, parsed JSON or text)."""
    headers = {}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    if token:
        headers['Authorization'] = f'Bearer {token}'
    if accept:
        headers['Accept'] = accept
    request = urllib.request.Request(base + path, method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    text = raw.decode('utf-8', 'replace')
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--pages', help='the built pages (frontend/out); without them only the DAQ routes are checked')
    args = parser.parse_args()

    scratch = tempfile.mkdtemp(prefix='webdaq-smoke.')
    port = free_port()
    base = f'http://127.0.0.1:{port}'
    env = dict(os.environ, WEBDAQ_HOME=os.path.join(scratch, 'home'), PYTHONUNBUFFERED='1')
    env.pop('DATABASE_URL', None)
    env['WEBDAQ_UI_DIR'] = os.path.abspath(args.pages) if args.pages else os.path.join(scratch, 'no-pages')
    work = os.path.join(scratch, 'experiment')
    log_path = os.path.join(scratch, 'output.log')
    checks = []

    failed = []

    def check(what, ok, detail=''):
        checks.append(ok)
        if not ok:
            failed.append(f'{what} [{detail}]' if detail else what)
        print(('  ok   ' if ok else '  FAIL ') + what + (f'  [{detail}]' if detail and not ok else ''), flush=True)

    with open(log_path, 'wb') as output:
        server = subprocess.Popen(
            [sys.executable, '-X', 'utf8', os.path.join(SERVER, 'main.py'),
             '--dir', work, '--test', '--port', str(port), '--host', '127.0.0.1'],
            env=env, stdout=output, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 120
        up = False
        while time.time() < deadline and server.poll() is None:
            try:
                up = call(base, '/experiment/run_active')[0] == 200
                if up:
                    break
            except OSError:
                pass
            time.sleep(1)
        check('the server starts and answers', up, f'exit code {server.poll()}')
        if not up:
            return 1

        check('the working directory was created', all(os.path.isdir(os.path.join(work, d)) for d in ('conf', 'calib', 'data')))
        check('its run database is in it, not next to the code', os.path.isfile(os.path.join(work, 'app.db')))
        check('a route that needs a session is closed', call(base, '/experiment/get_run_metadata')[0] == 401)
        status, body = call(base, '/auth/status')
        check('a new installation asks for its administrator', status == 200 and body.get('setup_required') is True, str(body))
        status, body = call(base, '/auth/setup', 'POST', {'username': 'ana', 'password': 'a long password 1'})
        check('the administrator is created from this computer', status == 201 and body.get('role') == 'admin', str(body))
        status, body = call(base, '/login', 'POST', {'username': 'ana', 'password': 'a long password 1'})
        token = body.get('token') if isinstance(body, dict) else None
        check('logging in gives a session', status == 200 and bool(token), str(body))
        check('the session opens the routes', call(base, '/experiment/get_run_metadata', token=token)[0] == 200)
        check('the built-in account of old installations does not exist',
              call(base, '/login', 'POST', {'username': 'luna', 'password': 'assergi'})[0] == 401)

        # Text outside any legacy code page must survive being saved: the run
        # types and parameters are written to a file in the working directory.
        label = 'Druck — 圧力 ✓'
        status, body = call(base, '/experiment/run_fields', 'PUT', token=token, body={
            'fields': [{'key': 'gas_pressure', 'label': label, 'type': 'number', 'unit': 'mbar'}]})
        check('a setting with any characters is saved', status == 200, str(body))
        status, body = call(base, '/experiment/run_fields', token=token)
        check('and read back as it was', status == 200 and body['fields'][0]['label'] == label, str(body)[:200])

        status, body = call(base, '/api/server-control')
        check('the server tells the page it was started on its own',
              status == 200 and body.get('standalone') is True and body.get('testMode') is True, str(body))
        check('its log is written in the working directory', os.path.getsize(os.path.join(work, 'server.log')) > 0)

        if args.pages:
            status, body = call(base, '/', accept='text/html')
            check('the pages are served', status == 200 and '<html' in str(body).lower(), str(body)[:120])
            status, body = call(base, '/auth/login', accept='text/html')
            check('the login page is served', status == 200 and '<html' in str(body).lower())
            status, body = call(base, '/api/jsroot')
            check('the plotting library is served', status == 200 and len(str(body)) > 100000)
        else:
            check('without built pages, a page address is a 404', call(base, '/dashboard', accept='text/html')[0] == 404)
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=10)
        stopped = server.poll() is not None
        check('the server stops when told to', stopped)
        if not all(checks):
            with open(log_path, 'r', encoding='utf-8', errors='replace') as f:
                output_text = f.read()
            print('\n-- the server\'s output --')
            print(output_text[-6000:])
            if os.environ.get('GITHUB_ACTIONS'):
                # Where the run's summary shows it, without opening the log.
                message = 'Failed: ' + '; '.join(failed) + '\n' + '\n'.join(output_text.strip().splitlines()[-25:])
                encoded = message[:3500].replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
                print(f'::error title=standalone smoke test::{encoded}', flush=True)
        shutil.rmtree(scratch, ignore_errors=True)
    print('\nAll checks passed.' if all(checks) else '\nSome checks FAILED.')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
