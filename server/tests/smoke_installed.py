"""
Use a WebDAQ that an installer put on this computer, the way a laboratory
would on the first day and after an upgrade.

    python smoke_installed.py first    --port 5055 --version v0.0.1
    python smoke_installed.py upgraded --port 5055 --version v0.0.2
    python smoke_installed.py from-page --port 5055 --version v0.0.2 --file <release> --sums SHA256SUMS
    python smoke_installed.py removed  --port 5055 --program <folder> --data <folder>

Not a unit test, and it installs nothing itself: the CI's package jobs run the
real installer (the silent Windows installer; install.sh on Linux) and call
this between the steps.

    first     the service answers on its port as the version installed; the
              pages are served; the first administrator is created through
              the API; in demo mode a simulated board is added and a run is
              taken; the System page's information says how it is installed
    upgraded  the service answers as the new version; the account still logs
              in; the run taken before is still in the logbook
    from-page the release is uploaded and installed through the API, as the
              Updates page does it on a computer without internet; then the
              checks of `upgraded`
    removed   nothing answers on the port, the program folder is gone, and
              the data — the accounts, the experiment with its run — is there

Standard library only: it runs on whatever Python the runner has.
"""
import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

ACCOUNT = {'username': 'ana', 'password': 'a long password 1'}
failures = []


def check(what: str, ok: bool, detail: str = '') -> bool:
    print(f"  {'+' if ok else 'x'} {what}" + (f'   [{detail}]' if detail and not ok else ''), flush=True)
    if not ok:
        failures.append(what)
        if os.environ.get('GITHUB_ACTIONS'):
            text = f'{what}: {detail}'[:900].replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
            print(f'::error title=installed WebDAQ::{text}', flush=True)
    return ok


def call(base, path, method='GET', body=None, token=None):
    """(status, parsed JSON or text); (0, error) when nothing answers."""
    headers = {}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(base + path, method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except OSError as e:
        return 0, str(e)
    text = raw.decode('utf-8', 'replace')
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def wait_for_version(base, version, seconds=240):
    deadline = time.time() + seconds
    body = None
    while time.time() < deadline:
        status, body = call(base, '/api/server-control')
        if status == 200 and isinstance(body, dict) and body.get('version') == version:
            return True, body
        time.sleep(2)
    return False, body


def login(base):
    status, body = call(base, '/login', 'POST', ACCOUNT)
    return body.get('token') if status == 200 and isinstance(body, dict) else None


def runs(base, token):
    status, body = call(base, '/experiment/get_run_metadata', token=token)
    return body if status == 200 and isinstance(body, list) else []


def first(args) -> None:
    base = f'http://127.0.0.1:{args.port}'
    up, body = wait_for_version(base, args.version)
    if not check(f'the service answers on port {args.port} as {args.version}', up, str(body)[:300]):
        return
    check('the experiment is in the data folder, not in the program folder',
          'first-experiment' in str(body.get('currentDirectory')), str(body.get('currentDirectory')))
    status, page = call(base, '/')
    check('the pages are served (HTTP 200)', status == 200 and '<html' in str(page).lower(), f'{status}')
    status, body = call(base, '/auth/setup', 'POST', ACCOUNT)
    check('the first administrator is created through the API', status in (200, 201), f'{status} {str(body)[:200]}')
    token = login(base)
    if not check('and logs in', bool(token)):
        return

    status, body = call(base, '/site/updates', token=token)
    install = body.get('install', {}) if isinstance(body, dict) else {}
    # On Linux the program belongs to root (the server's account must not be
    # able to change what root runs): updates are `sudo webdaq update`, so the
    # server itself cannot install one there. Elsewhere it can.
    can_install = install.get('can_install') is True or sys.platform.startswith('linux')
    check('the installation knows it was installed by an installer'
          + ('' if sys.platform.startswith('linux') else ' and can update itself'),
          status == 200 and install.get('kind') == 'managed' and can_install
          and install.get('current') == args.version and body.get('running') == args.version,
          str(body)[:500])

    # Demo mode: what a person without hardware does on the first day.
    status, body = call(base, '/experiment/demo', 'PUT', {'enabled': True}, token=token)
    check('demo mode is switched on', status == 200 and body.get('enabled') is True, f'{status} {str(body)[:200]}')
    status, body = call(base, '/experiment/add_board', 'POST', {'id': 0, 'simulated': True}, token=token)
    check('a simulated board is added', status == 200, f'{status} {str(body)[:300]}')
    call(base, '/experiment/set_save_data', 'POST', {'value': True}, token=token)
    status, body = call(base, '/experiment/start_run', 'POST', token=token)
    started = check('a run starts', status == 200, f'{status} {str(body)[:300]}')
    if started:
        time.sleep(5)
        status, histogram = call(base, '/histograms/0/0/energy?raw=1', token=token)
        counts = histogram.get('fArray', []) if isinstance(histogram, dict) else []
        check('its spectrum fills', status == 200 and sum(counts) > 100, f'{status}, {sum(counts)} counts')
        status, body = call(base, '/experiment/stop_run', 'POST', token=token)
        check('the run stops', status == 200, f'{status} {str(body)[:300]}')
    listed = runs(base, token)
    check('the run is in the logbook, marked as simulated',
          len(listed) >= 1 and listed[-1].get('simulated') is True, str(listed)[:300])

    status, body = call(base, '/diagnostics/summary', token=token)
    check('the System page has its information', status == 200, f'{status} {str(body)[:200]}')


def upgraded(args) -> None:
    base = f'http://127.0.0.1:{args.port}'
    up, body = wait_for_version(base, args.version)
    if not check(f'after the upgrade the service answers as {args.version}', up, str(body)[:300]):
        return
    token = login(base)
    if not check('the account made before the upgrade still logs in', bool(token)):
        return
    listed = runs(base, token)
    check('the run taken before the upgrade is still in the logbook', len(listed) >= 1, str(listed)[:300])
    status, body = call(base, '/experiment/demo', token=token)
    check('the experiment is the same one, with its settings',
          status == 200 and body.get('enabled') is True, f'{status} {str(body)[:200]}')
    # The supervisor calls it done once the new version has stayed up for a
    # short while: wait for its verdict.
    deadline = time.time() + 90
    while True:
        status, body = call(base, '/site/updates', token=token)
        install = body.get('install', {}) if isinstance(body, dict) else {}
        if (install.get('last') or {}).get('to') == args.version or time.time() > deadline:
            break
        time.sleep(3)
    if args.previous:
        check(f'{args.previous} is kept for going back',
              install.get('previous') == args.previous and install.get('current') == args.version, str(install)[:400])
    last = install.get('last') or {}
    check('the change of version is recorded as done', last.get('result') == 'done' and last.get('to') == args.version,
          str(last))


def from_page(args) -> None:
    """
    What an administrator does on the Updates page of a DAQ computer without
    internet: gives it the release file and its SHA256SUMS, then presses
    Install. The server checks and unpacks, makes its backups, and restarts
    into the new version through its supervisor.
    """
    base = f'http://127.0.0.1:{args.port}'
    token = login(base)
    if not check('an administrator is logged in', bool(token)):
        return
    with open(args.file, 'rb') as f:
        archive = f.read()
    with open(args.sums, 'rb') as f:
        sums = f.read()
    boundary = 'webdaq-smoke-boundary-7d1c2f'
    parts = []
    for field, name, content in (('file', os.path.basename(args.file), archive), ('sums', 'SHA256SUMS', sums)):
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{name}"\r\n'
                      'Content-Type: application/octet-stream\r\n\r\n').encode() + content + b'\r\n')
    body = b''.join(parts) + f'--{boundary}--\r\n'.encode()
    request = urllib.request.Request(base + '/site/updates/upload', method='POST', data=body, headers={
        'Authorization': f'Bearer {token}', 'Content-Type': f'multipart/form-data; boundary={boundary}'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=600) as response:
            status, answer = response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as e:
        status, answer = e.code, e.read().decode('utf-8', 'replace')
    if sys.platform.startswith('linux'):
        # The Linux package belongs to root: the server's account cannot
        # install a version (a taken-over server must not change what root
        # runs). The page refuses and says how: sudo webdaq update --from.
        said = json.dumps(answer) if isinstance(answer, dict) else str(answer)
        check('the page refuses to install on the Linux package and says to use sudo webdaq update',
              status in (403, 409) and 'sudo' in said and 'webdaq update' in said, f'{status} {said[:400]}')
        return
    ok = status == 200 and isinstance(answer, dict) and answer.get('uploaded', {}).get('version') == args.version
    if not check(f'the release brought as a file is checked and unpacked ({args.version})', ok,
                 f'{status} {str(answer)[:400]}'):
        return
    check('and offered for installing', args.version in answer['install'].get('staged', []), str(answer['install'])[:300])
    status, answer = call(base, '/site/updates/install', 'POST', {'version': args.version}, token=token)
    if not check('Install is accepted', status == 202, f'{status} {str(answer)[:400]}'):
        return
    upgraded(args)
    backups = os.path.join(args.data, 'experiments', 'first-experiment', 'backups') if args.data else None
    if backups:
        try:
            made = [n for n in os.listdir(backups) if n.endswith('.zip')]
        except OSError as e:
            made = []
            print(f'    ({e})')
        check('a backup of the experiment was made before the update', bool(made), backups)


def removed(args) -> None:
    try:
        with socket.create_connection(('127.0.0.1', args.port), timeout=3):
            listening = True
    except OSError:
        listening = False
    check(f'nothing listens on port {args.port} any more', not listening)
    left = []
    if os.path.isdir(args.program):
        for folder, _, files in os.walk(args.program):
            left += [os.path.join(folder, name) for name in files]
    check('the program folder is gone', not left, f'{len(left)} files left, e.g. {left[:5]}')
    home = os.path.join(args.data, 'home') if os.path.isdir(os.path.join(args.data, 'home')) else args.data
    check('the accounts are kept', os.path.isfile(os.path.join(home, 'accounts.db')), str(os.listdir(home))
          if os.path.isdir(home) else f'{home} is gone')
    experiment = os.path.join(args.data, 'experiments', 'first-experiment')
    check('the experiment is kept, with its run database',
          os.path.isfile(os.path.join(experiment, 'app.db')), experiment)
    data = os.path.join(experiment, 'data')
    check('and the run that was taken', os.path.isdir(data) and any(n.startswith('run') for n in os.listdir(data)),
          str(os.listdir(data)) if os.path.isdir(data) else 'no data folder')


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('step', choices=('first', 'upgraded', 'from-page', 'removed'))
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--version')
    parser.add_argument('--previous')
    parser.add_argument('--program')
    parser.add_argument('--data')
    parser.add_argument('--file', help='from-page: the release file to upload')
    parser.add_argument('--sums', help='from-page: the SHA256SUMS of its release')
    args = parser.parse_args()
    print(f'Installed WebDAQ: {args.step}')
    {'first': first, 'upgraded': upgraded, 'from-page': from_page, 'removed': removed}[args.step](args)
    if failures:
        print(f'\n{len(failures)} check(s) failed.')
        return 1
    print('\nAll as it should be.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
