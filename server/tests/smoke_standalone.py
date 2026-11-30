"""
Start the DAQ server on its own, as an installation would, and use it.

    python server/tests/smoke_standalone.py [--pages <built pages>]

Not a unit test: it starts `main.py --dir <scratch> --test` as a separate
process on a free port, with a scratch installation directory, and talks to it
over HTTP — the first administrator, a login, a page, a route that needs a
session, a note with characters outside any legacy code page — then stops it,
from the page and with `scripts/standalone.py stop`.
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
    # A console that is not UTF-8 (Windows) must not stop the report of a failure.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='backslashreplace')
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser()
    parser.add_argument('--pages', help='the built pages (frontend/out); without them only the DAQ routes are checked')
    parser.add_argument('--simulated-run', action='store_true',
                        help='also take a run with a simulated board (needs the CAEN backend installed)')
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

    def start():
        output = open(log_path, 'ab')
        process = subprocess.Popen(
            [sys.executable, '-X', 'utf8', os.path.join(SERVER, 'main.py'),
             '--dir', work, '--test', '--port', str(port), '--host', '127.0.0.1'],
            env=env, stdout=output, stderr=subprocess.STDOUT)
        output.close()
        deadline = time.time() + 120
        while time.time() < deadline and process.poll() is None:
            try:
                if call(base, '/experiment/run_active')[0] == 200:
                    return process, True
            except OSError:
                pass
            time.sleep(1)
        return process, False

    def run_record(run, token):
        return call(base, f'/experiment/get_run_metadata/{run}', token=token)[1]

    def rate_series(token):
        """The name of one channel's counting rate, found the way the page's
        metric browser does: one level of the tree at a time."""
        prefix = ''
        for _ in range(6):
            status, body = call(base, '/stats/browse?prefix=' + prefix, token=token)
            nodes = body.get('nodes', []) if status == 200 and isinstance(body, dict) else []
            leaves = [n['path'] for n in nodes if n.get('is_leaf') and n['path'].endswith('.totalRate')]
            if leaves:
                return leaves[0]
            branches = [n['path'] for n in nodes if not n.get('is_leaf')]
            if not branches:
                return None
            # Channels before the board's own write rate.
            prefix = next((b for b in branches if '.ch_' in b), branches[0])
        return None

    def rates_of(metric, token, window='-2min'):
        status, body = call(base, f'/stats/metric/{metric}?from={window}', token=token)
        if status != 200 or not isinstance(body, list):
            return []
        return [point[1] for point in body if point[1] is not None]

    server, up = start()
    try:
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

        if args.simulated_run:
            board = {'id': 0, 'dpp': 'DPP-PSD', 'link_type': 'USB', 'link_num': 0, 'vme': '0',
                     'name': 'V1730', 'chan': 16}
            status, body = call(base, '/experiment/add_board', 'POST', board, token=token)
            check('a simulated board is added', status == 200, str(body)[:200])

            # Rates and trends with no Graphite server anywhere: a new
            # experiment keeps them itself. The acquisition sends its rates as
            # Graphite lines to a port of this server; a free one is chosen
            # here, as an administrator would where 2003 is taken.
            status, body = call(base, '/stats/connection', token=token)
            check('a new experiment keeps its trends in the built-in store, and it answers',
                  status == 200 and body.get('backend') == 'builtin' and body.get('reachable') is True, str(body))
            status, body = call(base, '/stats/terminal_voltage', token=token)
            check('a metric nobody sends is "no data", not a server error', status == 200 and body == [],
                  f'{status} {str(body)[:200]}')
            metric_port = free_port()
            status, body = call(base, '/stats/graphite_config', 'POST', {'listener_port': metric_port}, token=token)
            listener = body.get('listener', {}) if isinstance(body, dict) else {}
            check('the port for Graphite lines is set from the page and opens at once',
                  status == 200 and listener.get('listening') is True and listener.get('port') == metric_port,
                  str(body)[:300])
            call(base, '/experiment/set_save_data', 'POST', {'value': True}, token=token)
            status, body = call(base, '/experiment/start_run', 'POST', token=token)
            check('a run starts', status == 200, str(body)[:300])
            run = call(base, '/experiment/run_active')[1].get('run')
            call(base, '/experiment/add_run_metadata', 'POST', token=token, body={
                'run_number': run, 'target_name': 'smoke test', 'run_type': 'calibration',
                'parameters': {'gas_pressure': '0.35'}})
            time.sleep(6)
            status, body = call(base, '/histograms/0/0', token=token)
            check('its spectrum fills and is sent as a plot',
                  status == 200 and isinstance(body, dict) and body.get('_typename') == 'TH1F'
                  and body.get('fEntries', 0) > 0, str(body)[:200])
            rate_metric = rate_series(token)
            check('the acquisition names its rates in the built-in store', bool(rate_metric), str(rate_metric))
            values = rates_of(rate_metric, token) if rate_metric else []
            check('and the run has a rate history there, with counts in it',
                  len(values) >= 2 and max(values, default=0) > 0, f'{rate_metric}: {values[:10]}')
            status, body = call(base, '/metrics/status', token=token)
            store = (body.get('store') or {}) if isinstance(body, dict) else {}
            check('kept in metrics.db in the working directory',
                  status == 200 and (store.get('metrics') or 0) > 0
                  and os.path.isfile(os.path.join(work, 'metrics.db')), str(body)[:300])
            status, body = call(base, '/metrics/push', 'POST', token=token, body={
                'metrics': [{'name': 'smoke.lab.pressure', 'value': 2.5e-6}]})
            check('a script sends a value of its own', status == 200 and body.get('accepted') == 1, str(body)[:200])
            time.sleep(1.5)
            status, body = call(base, '/stats/metric/smoke.lab.pressure/last', token=token)
            check('and it is read back', status == 200 and body.get('value') == 2.5e-6, str(body)[:200])
            # The run's own record of the monitored values (stats.csv) is
            # written from the same store.
            call(base, '/stats/paths', 'POST', token=token, body={
                'path': rate_metric or 'smoke.lab.pressure', 'alias': 'Rate', 'unit': 'counts/s'})
            call(base, '/stats/paths', 'POST', token=token, body={
                'path': 'smoke.lab.pressure', 'alias': 'Pressure', 'unit': 'mbar'})
            status, body = call(base, f'/stats/run/{run}/start', 'POST', token=token)
            check('the statistics of the run start', status == 200, str(body)[:200])
            time.sleep(4)
            status, body = call(base, '/experiment/stop_run', 'POST', token=token)
            check('the run stops', status == 200, str(body)[:300])
            status, body = call(base, f'/data/runs/{run}/stats', token=token)
            samples = body.get('samples', []) if isinstance(body, dict) else []
            check("the run's stats.csv holds the rate and the script's value, read from the built-in store",
                  status == 200 and body.get('available') is True and len(samples) >= 2
                  and any(len(row) == 3 and row[1] > 0 and row[2] == 2.5e-6 for row in samples),
                  str(body)[:400])
            run_dir = os.path.join(work, 'data', f'run{run}')
            check('its data are in the working directory',
                  os.path.isdir(run_dir) and any(n.endswith('.caendat') for n in os.listdir(run_dir)),
                  str(os.listdir(run_dir)) if os.path.isdir(run_dir) else 'no run directory')
            try:
                with open(os.path.join(run_dir, 'metadata.json'), encoding='utf-8') as f:
                    metadata = json.load(f)
            except (OSError, ValueError) as e:
                metadata = {'error': str(e)}
            parameters = {p.get('Key'): p for p in metadata.get('Parameters', [])}
            check('and say who took them, and their parameters with units',
                  metadata.get('User') == 'ana' and parameters.get('gas_pressure', {}).get('Value') == 0.35
                  and parameters.get('gas_pressure', {}).get('Unit') == 'mbar' and bool(metadata.get('Stop Time')),
                  json.dumps(metadata)[:400])

        if args.simulated_run:
            # A server that is killed, or a computer that loses power, in the
            # middle of a run: the next start closes that run and moves on.
            call(base, '/experiment/start_run', 'POST', token=token)
            killed_run = call(base, '/experiment/run_active')[1].get('run')
            time.sleep(4)
            server.kill()
            server.wait(timeout=20)
            server, up = start()
            check('after being killed in a run, the server starts again', up, f'exit code {server.poll()}')
            if not up:
                return 1
            token = call(base, '/login', 'POST', {'username': 'ana', 'password': 'a long password 1'})[1].get('token')
            # The built-in store was being written when the server was
            # killed: it is a database all the same, and holds the first run.
            status, body = call(base, '/metrics/status', token=token)
            listener = (body.get('listener') or {}) if isinstance(body, dict) else {}
            check('after the kill the built-in store opens again, on the port that was set',
                  status == 200 and listener.get('listening') is True and listener.get('port') == metric_port
                  and not (body.get('store') or {}).get('error'), str(body)[:400])
            values = rates_of(rate_metric, token, '-10min') if rate_metric else []
            check('and still has the rates of the runs before it', len(values) >= 2, f'{len(values)} values')
            record = run_record(killed_run, token)
            check('the run it was killed in is closed, with an end time',
                  isinstance(record, dict) and bool(record.get('end_time')), str(record)[:300])
            next_run = call(base, '/experiment/run_active')[1].get('run')
            check('and the next run does not take its number', next_run == killed_run + 1,
                  f'killed in run {killed_run}, next is {next_run}')

            # Stopped from the page in the middle of a run: the way to stop it
            # that works the same on every system, and closes the run.
            call(base, '/experiment/start_run', 'POST', token=token)
            stopped_run = call(base, '/experiment/run_active')[1].get('run')
            time.sleep(4)
            status, body = call(base, '/api/server-control', 'POST', {'action': 'stop'}, token=token)
            check('an operator stops the server from the page', status == 200, str(body)[:200])
            try:
                code = server.wait(timeout=45)
            except subprocess.TimeoutExpired:
                code = None
            check('it stops by itself, cleanly', code == 0, f'exit code {code}')
            try:
                with open(os.path.join(work, 'data', f'run{stopped_run}', 'metadata.json'), encoding='utf-8') as f:
                    stop_time = json.load(f).get('Stop Time')
            except (OSError, ValueError) as e:
                stop_time = None
            check('and the run it was taking is closed', bool(stop_time), f'run {stopped_run}')
            server, up = start()
            check('and it starts again in the same directory', up, f'exit code {server.poll()}')
            if not up:
                return 1
            token = call(base, '/login', 'POST', {'username': 'ana', 'password': 'a long password 1'})[1].get('token')

            # The audit trail of all that: who started and stopped which run,
            # and the server's own stops and starts in between.
            status, body = call(base, f'/audit?run={stopped_run}', token=token)
            said = [(e.get('user'), e.get('summary')) for e in body.get('entries', [])] \
                if isinstance(body, dict) else []
            check('the audit trail says who started that run',
                  status == 200 and ('ana', f'Started run {stopped_run}') in said, str(body)[:300])
            status, body = call(base, '/audit?kind=server', token=token)
            said = [e.get('summary') for e in body.get('entries', [])] if isinstance(body, dict) else []
            check('and that the server was stopped from the page, stopped, and started again',
                  status == 200 and said[:1] != [] and said[0].startswith('Server started in ')
                  and 'Server stopped' in said and 'Stopped the DAQ server from the page' in said,
                  str(said)[:400])
            try:
                with open(os.path.join(work, 'conf', 'audit.jsonl'), encoding='utf-8') as f:
                    trail = f.read()
            except OSError as e:
                trail = f'a long password 1 ({e})'
            check('with no password in it', 'a long password 1' not in trail and bool(trail.strip()))

        # Stopped by this computer without a session: what a service manager,
        # a script or the Task Scheduler does (scripts/standalone.py stop). On
        # Windows it is their only way to stop it that closes the run.
        token_file = os.path.join(env['WEBDAQ_HOME'], f'control-{port}.token')
        check('the server wrote its control token in the installation directory', os.path.isfile(token_file))
        if os.name == 'posix' and os.path.isfile(token_file):
            check('readable by its own account only', (os.stat(token_file).st_mode & 0o077) == 0,
                  oct(os.stat(token_file).st_mode))
        refused = urllib.request.Request(base + '/api/server-control', method='POST',
                                         data=b'{"action": "stop"}',
                                         headers={'Content-Type': 'application/json', 'X-WebDAQ-Control': 'f' * 64})
        try:
            urllib.request.urlopen(refused, timeout=20).close()
            refused_status = 200
        except urllib.error.HTTPError as e:
            refused_status = e.code
        check('a wrong control token stops nothing', refused_status == 401 and server.poll() is None,
              f'HTTP {refused_status}')
        open_run = None
        if args.simulated_run:
            call(base, '/experiment/start_run', 'POST', token=token)
            open_run = call(base, '/experiment/run_active')[1].get('run')
            time.sleep(4)
        stop_command = [sys.executable, os.path.join(os.path.dirname(SERVER), 'scripts', 'standalone.py'),
                        'stop', '--port', str(port)]
        done = subprocess.run(stop_command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        said = done.stdout.decode('utf-8', 'replace').strip()
        check('the stop command stops the server', done.returncode == 0, f'exit code {done.returncode}: {said}')
        try:
            code = server.wait(timeout=45)
        except subprocess.TimeoutExpired:
            code = None
        check('which exits by itself, cleanly', code == 0, f'exit code {code}')
        check('and removes its control token', not os.path.exists(token_file))
        if open_run is not None:
            try:
                with open(os.path.join(work, 'data', f'run{open_run}', 'metadata.json'), encoding='utf-8') as f:
                    stop_time = json.load(f).get('Stop Time')
            except (OSError, ValueError):
                stop_time = None
            check('and the run it was taking is closed', bool(stop_time), f'run {open_run}')
        done = subprocess.run(stop_command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        check('with nothing running, the stop command says so and fails', done.returncode == 1,
              f"exit code {done.returncode}: {done.stdout.decode('utf-8', 'replace').strip()}")
        server, up = start()
        check('and the server starts again in the same directory', up, f'exit code {server.poll()}')
        if not up:
            return 1
        token = call(base, '/login', 'POST', {'username': 'ana', 'password': 'a long password 1'})[1].get('token')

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
        if server.poll() is None:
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
