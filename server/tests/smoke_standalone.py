"""
Start the DAQ server on its own, as an installation would, and use it.

    python server/tests/smoke_standalone.py [--pages <built pages>]

Not a unit test: it starts `main.py --dir <scratch> --test` as a separate
process on a free port, with a scratch installation directory, and talks to it
over HTTP — the first administrator, a login, a page, a route that needs a
session, a note with characters outside any legacy code page — then stops it
with `scripts/standalone.py stop` (no page can), and runs it under the
supervisor every installation uses: killed, hung, restarted from the System
page and stopped on purpose.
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


def upload(base, path, name, content, token):
    """(status, parsed JSON) of a form upload of one file under "file"."""
    boundary = 'webdaq-smoke-boundary'
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f'Content-Type: text/x-python\r\n\r\n').encode() + content + f'\r\n--{boundary}--\r\n'.encode()
    request = urllib.request.Request(base + path, method='POST', data=body, headers={
        'Content-Type': f'multipart/form-data; boundary={boundary}', 'Authorization': f'Bearer {token}'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        return status, json.loads(raw.decode('utf-8', 'replace'))
    except ValueError:
        return status, raw.decode('utf-8', 'replace')


def driver_run(check, base, token, work, scratch) -> None:
    """A laboratory's own digitizer: the example driver is installed through
    the Settings route, a board of it is added, and a run is taken with it
    next to the CAEN board — two drivers, each on its own clock."""
    example_path = os.path.join(os.path.dirname(SERVER), 'doc', 'examples', 'daq_driver_example.py')
    with open(example_path, 'rb') as f:
        source = f.read()
    status, body = upload(base, '/site/plugins/daq', 'daq_driver_example.py', source, token)
    provides = (body.get('installed') or {}).get('provides') if isinstance(body, dict) else None
    check('driver: the example driver is installed from a file and loaded without a restart',
          status == 200 and provides == [{'key': 'example_listmode', 'label': 'Example list-mode reader'}],
          str(body)[:300])
    events = os.path.join(scratch, 'events.txt')
    subprocess.run([sys.executable, example_path, 'make', events], check=True, stdout=subprocess.DEVNULL,
                   env=dict(os.environ, PYTHONPATH=SERVER))
    status, body = call(base, '/experiment/add_board', 'POST', {
        'id': 7, 'driver': 'example_listmode', 'connection': {'source': 'file', 'path': events}}, token=token)
    mine = [b for b in body if b.get('id') == 7] if status == 200 else []
    check('driver: a board of it is added, with the driver and its version',
          bool(mine) and mine[0].get('driver') == 'example_listmode' and mine[0].get('driver_version') == '1.0',
          str(body)[:300])
    status, body = call(base, '/daq/boards/7/settings', 'PUT', {'board': {'replay_rate': 2000}}, token=token)
    check('driver: its settings are changed through its schema',
          status == 200 and body.get('settings', {}).get('board', {}).get('replay_rate') == 2000, str(body)[:300])
    status, body = call(base, '/daq/boards', token=token)
    check('driver: the page is told the boards are not time-synchronised',
          status == 200 and 'not synchronised' in str(body.get('mixed_drivers_notice')), str(body)[:300])
    run = call(base, '/experiment/get_run_number', token=token)[1]
    status, body = call(base, '/experiment/start_run', 'POST', token=token)
    check('driver: a run starts with both kinds of board', status == 200, str(body)[:300])
    time.sleep(4)
    status, histogram = call(base, '/histograms/7/0/energy?raw=1', token=token)
    shown = histogram.get('fArray', [])[1:-1] if isinstance(histogram, dict) else []
    check("driver: the example board's spectrum fills", status == 200 and sum(shown) > 500, f'{sum(shown)} counts')
    status, body = call(base, '/experiment/stats', token=token)
    rates = {str(b.get('webdaq_id')): b for b in body} if status == 200 else {}
    check('driver: the statistics have both boards', '0' in rates and '7' in rates
          and rates['7']['channels'][0].get('event_rate', 0) > 100, str(body)[:300])
    status, body = call(base, '/experiment/stop_run', 'POST', token=token)
    check('driver: the run stops', status == 200, str(body)[:300])
    run_dir = os.path.join(work, 'data', f'run{run}')
    names = sorted(os.listdir(run_dir)) if os.path.isdir(run_dir) else []
    listmode = [n for n in names if n.endswith('.wdlm')]
    check('driver: the run holds the files of both drivers and the settings of both boards',
          len(listmode) == 1 and any(n.endswith('.caendat') for n in names) and 'ListFile_7.json' in names,
          str(names))
    try:
        # Read as the documentation says, with nothing of WebDAQ.
        import numpy
        with open(os.path.join(run_dir, listmode[0]), 'rb') as f:
            magic = f.readline().strip()
            header = json.loads(f.readline())
            saved = numpy.fromfile(f, dtype=[('timestamp', '<u8'), ('channel', '<u2'),
                                             ('flags', '<u2'), ('energy', '<u4')])
        status, histogram = call(base, '/histograms/7/0/energy?raw=1', token=token)
        shown = [int(v) for v in histogram.get('fArray', [])[1:-1]]
        from_file = numpy.bincount(saved['energy'][saved['channel'] == 0], minlength=len(shown)).tolist()
        check('driver: the saved events are the ones the spectrum showed',
              magic == b'WDLM1' and header.get('driver') == 'example_listmode' and len(saved) > 500
              and shown == from_file, f'{len(saved)} events, {sum(shown)} shown')
        with open(os.path.join(run_dir, 'metadata.json'), encoding='utf-8') as f:
            boards = json.load(f)['Acquisition']['Boards']
        drivers = {str(b.get('board_id')): (b.get('driver'), b.get('driver_version')) for b in boards}
        check("driver: the run's record names each board's driver and version",
              drivers.get('7') == ('example_listmode', '1.0') and (drivers.get('0') or ('',))[0] == 'caen',
              str(drivers))
        with open(os.path.join(run_dir, 'ro-crate-metadata.json'), encoding='utf-8') as f:
            crate = f.read()
        check('driver: and its RO-Crate describes the list-mode file',
              'WDLM1' in crate and 'WebDAQ driver' in crate, crate[:200])
    except Exception as e:
        check('driver: the run can be read back', False, f'{type(e).__name__}: {e}')
    status, body = call(base, '/experiment/remove_board', 'POST', {'id': 7}, token=token)
    check('driver: the board is removed again', status == 200 and all(b.get('id') != 7 for b in body), str(body)[:200])


def demo_mode(check, env, scratch) -> None:
    """
    The product's own switch, without TEST_FLAG: `main.py --demo` in a new
    experiment directory of the same installation. A simulated board is added
    like a real one, a run shows the simulated spectrum, and the run says it
    was simulated wherever it is recorded.
    """
    work = os.path.join(scratch, 'demo-experiment')
    port = free_port()
    base = f'http://127.0.0.1:{port}'
    env = {key: value for key, value in env.items() if key != 'TEST_FLAG'}
    log_path = os.path.join(scratch, 'demo-output.log')
    with open(log_path, 'ab') as output:
        server = subprocess.Popen(
            [sys.executable, '-X', 'utf8', os.path.join(SERVER, 'main.py'),
             '--dir', work, '--demo', '--port', str(port), '--host', '127.0.0.1'],
            env=env, stdout=output, stderr=subprocess.STDOUT)
    try:
        up = False
        deadline = time.time() + 120
        while time.time() < deadline and server.poll() is None and not up:
            try:
                up = call(base, '/experiment/run_active')[0] == 200
            except OSError:
                time.sleep(1)
        check('demo: a server started with --demo answers', up, f'exit code {server.poll()}')
        if not up:
            return
        token = call(base, '/login', 'POST', {'username': 'ana', 'password': 'a long password 1'})[1].get('token')
        status, body = call(base, '/experiment/demo', token=token)
        check('demo: the experiment is in demo mode, without TEST_FLAG',
              status == 200 and body.get('enabled') is True and body.get('test_mode') is False, str(body))
        status, body = call(base, '/current/module_type', token=token)
        check('demo: its current module is the simulated beam',
              status == 200 and body.get('module_type') == 'simulated', str(body))
        status, body = call(base, '/experiment/add_board', 'POST', token=token, body={
            'id': 1, 'dpp': 'DPP-PHA', 'link_type': 'USB', 'link_num': '0', 'vme': '0'})
        check('demo: a real board is refused', status == 409, f'{status} {str(body)[:200]}')
        status, body = call(base, '/experiment/add_board', 'POST', {'id': 0, 'simulated': True}, token=token)
        check('demo: a simulated board is added and marked',
              status == 200 and body and body[0].get('simulated') is True
              and body[0].get('link_type') == 'Simulated', str(body)[:300])
        call(base, '/experiment/set_save_data', 'POST', {'value': True}, token=token)
        run = call(base, '/experiment/get_run_number', token=token)[1]
        status, body = call(base, '/experiment/start_run', 'POST', token=token)
        check('demo: a run starts', status == 200, str(body)[:300])
        time.sleep(4)
        status, histogram = call(base, '/histograms/0/0/energy?raw=1', token=token)
        counts = histogram.get('fArray', []) if isinstance(histogram, dict) else []
        # 27Al(p,p'γ) at 1014 keV of the model, 8 MeV over 32768 channels.
        line = int(1014.4 / 8000.0 * 32768) + 1
        check('demo: the spectrum fills, with the lines of the model',
              status == 200 and sum(counts) > 500 and sum(counts[line - 12:line + 12]) > 20,
              f'{sum(counts)} counts, {sum(counts[line - 12:line + 12])} in the line')
        status, body = call(base, '/experiment/stats', token=token)
        rate = body[0]['channels'][0].get('event_rate') if status == 200 and body else None
        check('demo: the statistics have values', bool(rate) and rate > 100, str(body)[:200])
        status, body = call(base, '/current/data', token=token)
        check('demo: the simulated beam current is read', status == 200 and isinstance(body, (int, float))
              and body > 1, str(body)[:100])
        status, body = call(base, '/experiment/stop_run', 'POST', token=token)
        check('demo: the run stops', status == 200, str(body)[:300])
        status, runs = call(base, '/experiment/get_run_metadata', token=token)
        listed = [r for r in runs if r.get('run_number') == run] if status == 200 else []
        check('demo: the run list says the run was simulated',
              bool(listed) and listed[0].get('simulated') is True, str(listed)[:200])
        try:
            with open(os.path.join(work, 'data', f'run{run}', 'metadata.json'), encoding='utf-8') as f:
                said = json.load(f).get('Simulated')
        except (OSError, ValueError) as e:
            said = str(e)
        check('demo: and so does its metadata.json', said is True, str(said))
        try:
            # The saved events are the ones the screen showed, in the
            # list-mode format the documentation gives a reader for.
            import numpy
            run_dir = os.path.join(work, 'data', f'run{run}')
            names = [n for n in os.listdir(run_dir) if n.endswith(('.wdlm', '.caendat'))]
            with open(os.path.join(run_dir, names[0]), 'rb') as f:
                magic = f.readline().strip()
                header = json.loads(f.readline())
                saved = numpy.fromfile(f, dtype=[('timestamp', '<u8'), ('channel', '<u2'),
                                                 ('flags', '<u2'), ('energy', '<u4')])
            status, histogram = call(base, '/histograms/0/0/energy?raw=1', token=token)
            shown = [int(v) for v in histogram.get('fArray', [])[1:-1]]
            from_file = numpy.bincount(saved['energy'][saved['channel'] == 0], minlength=len(shown)).tolist()
            check('demo: the saved events are the ones the spectrum showed, and are marked simulated',
                  len(names) == 1 and magic == b'WDLM1' and header.get('simulated') is True
                  and len(saved) > 500 and shown == from_file, f'{names}, {len(saved)} events')
        except Exception as e:
            check('demo: the saved events can be read back', False, f'{type(e).__name__}: {e}')
        status, body = call(base, '/experiment/demo', 'PUT', {'enabled': False}, token=token)
        check('demo: switched off, the board stays and its runs do not start',
              status == 200 and body.get('simulated_boards') == 1
              and call(base, '/experiment/start_run', 'POST', token=token)[0] == 409, str(body))
        status, runs = call(base, '/experiment/get_run_metadata', token=token)
        check('demo: and the run is still marked simulated',
              status == 200 and any(r.get('run_number') == run and r.get('simulated') is True for r in runs))
    finally:
        if server.poll() is None:
            server.terminate()
        try:
            server.wait(timeout=45)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=10)
        check('demo: the server stops when told to', server.poll() is not None)
        try:
            with open(log_path, 'r', encoding='utf-8', errors='replace') as f:
                demo_mode.output = f.read()
        except OSError:
            demo_mode.output = ''


demo_mode.output = ''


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
                        help='also take a run with a simulated board, and one in demo mode '
                             '(needs the CAEN backend installed)')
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

    def start(where='--dir', supervised=False, environment=None):
        """--dir: this experiment only. --open / --default-dir: one the page
        can leave. supervised: under what the service runs on every system,
        which starts the server again when it fails, hangs or asks for it."""
        output = open(log_path, 'ab')
        command = ['-X', 'utf8', os.path.join(SERVER, 'main.py'),
                   where, work, '--test', '--port', str(port), '--host', '127.0.0.1']
        if supervised:
            command = [os.path.join(os.path.dirname(SERVER), 'scripts', 'webdaq_deploy.py'),
                       'supervise', '--as', 'service'] + command
        process = subprocess.Popen(
            [sys.executable] + command,
            env=dict(env, **(environment or {})), stdout=output, stderr=subprocess.STDOUT)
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
        check('the server tells the page it is there, in test mode, and which server it is',
              status == 200 and body.get('running') is True and body.get('testMode') is True
              and bool(body.get('instance')), str(body))
        status, body = call(base, '/healthz')
        check('whether it answers is asked without a session, and says nothing else',
              status == 200 and str(body).strip() == 'ok', f'{status} {str(body)[:80]}')
        status, body = call(base, '/diagnostics/restart', token=token)
        check('started by hand, it says it cannot be restarted from the page and how to install the service',
              status == 200 and body.get('possible') is False and body.get('kind') == 'hand'
              and 'service install' in str(body.get('command')), str(body)[:300])
        check('and refuses to try', call(base, '/diagnostics/restart', 'POST', {}, token=token)[0] == 409)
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
            # written from the same store. The values to record are chosen
            # before a run (a run's stats.csv keeps the columns it started
            # with), so they are chosen now and a second run records them.
            call(base, '/stats/paths', 'POST', token=token, body={
                'path': rate_metric or 'smoke.lab.pressure', 'alias': 'Rate', 'unit': 'counts/s'})
            call(base, '/stats/paths', 'POST', token=token, body={
                'path': 'smoke.lab.pressure', 'alias': 'Pressure', 'unit': 'mbar'})
            status, body = call(base, '/experiment/stop_run', 'POST', token=token)
            check('the first run stops', status == 200, str(body)[:300])
            status, body = call(base, '/experiment/start_run', 'POST', token=token)
            check('a second run starts, recording the chosen values', status == 200, str(body)[:300])
            run = call(base, '/experiment/run_active')[1].get('run')
            call(base, '/experiment/add_run_metadata', 'POST', token=token, body={
                'run_number': run, 'target_name': 'smoke test', 'run_type': 'calibration',
                'parameters': {'gas_pressure': '0.35'}})
            status, body = call(base, f'/stats/run/{run}/start', 'POST', token=token)
            check('asking again for the running run changes nothing', status == 200, str(body)[:200])
            for _ in range(4):
                call(base, '/metrics/push', 'POST', token=token, body={
                    'metrics': [{'name': 'smoke.lab.pressure', 'value': 2.5e-6}]})
                time.sleep(1.5)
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

            driver_run(check, base, token, work, scratch)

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

            # Nobody stops the server from a page any more: it runs as a
            # service, and a page that stopped it could not start it again.
            call(base, '/experiment/start_run', 'POST', token=token)
            stopped_run = call(base, '/experiment/run_active')[1].get('run')
            time.sleep(4)
            status, body = call(base, '/api/server-control', 'POST', {'action': 'stop'}, token=token)
            time.sleep(2)
            check('an administrator\'s session does not stop the server from a page',
                  status == 401 and server.poll() is None
                  and call(base, '/experiment/run_active')[1].get('running') is True, f'{status} {str(body)[:200]}')
            status, body = call(base, '/experiment/stop_run', 'POST', token=token)
            check('and the run it was taking goes on until it is stopped', status == 200, str(body)[:200])

            # The audit trail of all that: who started and stopped which run,
            # and the server's own stops and starts in between.
            status, body = call(base, f'/audit?run={stopped_run}', token=token)
            said = [(e.get('user'), e.get('summary')) for e in body.get('entries', [])] \
                if isinstance(body, dict) else []
            check('the audit trail says who started that run',
                  status == 200 and ('ana', f'Started run {stopped_run}') in said, str(body)[:300])
            status, body = call(base, '/audit?kind=server', token=token)
            said = [e.get('summary') for e in body.get('entries', [])] if isinstance(body, dict) else []
            check('and that the server started, twice (it was killed in between)',
                  status == 200 and len([s for s in said if s.startswith('Server started in ')]) >= 2,
                  str(said)[:400])
            status, body = call(base, '/audit', token=token)
            said = [e.get('summary') for e in body.get('entries', [])] if isinstance(body, dict) else []
            check('and that someone tried to stop it from a page',
                  any('Tried to stop the DAQ server' in s for s in said), str(said)[:400])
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

        # ── An API token: what a script uses instead of the password ──
        status, body = call(base, '/me/tokens', 'POST', token=token,
                            body={'name': 'smoke test', 'role': 'operator', 'expires_in_days': 1})
        api_token = body.get('token') if isinstance(body, dict) else None
        check('an API token is made', status == 201 and str(api_token).startswith('wdq_'), str(body)[:200])
        status, body = call(base, '/data/runs', token=api_token)
        check('a script reads the run list with it', status == 200 and isinstance(body.get('runs'), list), str(body)[:200])
        if status == 200 and body['runs']:
            newest = body['runs'][0]['run_number']
            status, body = call(base, '/experiment/append_run_note', 'POST', token=api_token,
                                body={'run_number': newest, 'text': 'from a script', 'author': 'smoke'})
            check('and pushes a note to a run', status == 200 and 'from a script' in body.get('notes', ''), str(body)[:200])
        check('but cannot make itself another token',
              call(base, '/me/tokens', 'POST', token=api_token, body={'name': 'more'})[0] == 403)

        # ── Another experiment, opened from the page ──
        def experiments():
            return call(base, '/experiments', token=token)[1]

        def wait_for_experiment(ident, seconds=120):
            deadline = time.time() + seconds
            while time.time() < deadline:
                try:
                    status, body = call(base, '/experiments/current', token=token)
                    if status == 200 and body.get('id') == ident:
                        return True
                except OSError:
                    pass                 # between the two servers
                time.sleep(0.5)
            return False

        def labels():
            return [f.get('label') for f in call(base, '/experiment/run_fields', token=token)[1].get('fields', [])]

        def runs():
            return [r['run_number'] for r in call(base, '/data/runs', token=token)[1].get('runs', [])]

        listed = experiments()
        mine = [e for e in listed.get('experiments', []) if e.get('current')]
        check('the experiment the server runs in is on the list', len(mine) == 1 and os.path.samefile(mine[0]['directory'], work), str(listed)[:300])
        check('a server started with --dir says it stays in its experiment',
              listed.get('switching', {}).get('possible') is False and listed['switching'].get('reason') == 'pinned', str(listed.get('switching')))
        status, body = call(base, '/experiments', 'POST', token=token, body={'name': 'Second experiment'})
        second = body.get('experiment', {}) if isinstance(body, dict) else {}
        check('a new experiment is made next to it', status == 201 and os.path.isdir(os.path.join(second.get('directory', scratch + '/none'), 'conf')), str(body)[:300])
        status, body = call(base, f"/experiments/{second.get('id')}/open", 'POST', token=token)
        check('and the pinned server refuses to open it, saying why', status == 409 and '--dir' in str(body), str(body)[:200])
        first_id = mine[0]['id'] if mine else None
        a_runs = runs()

        def there_and_back(how):
            status, body = call(base, f"/experiments/{second.get('id')}/open", 'POST', token=token)
            check(f'{how}: opening the other experiment is accepted', status == 202, str(body)[:300])
            check(f'{how}: the server comes back in it', wait_for_experiment(second.get('id')))
            check(f'{how}: the session is still good, and the runs and settings are the other experiment\'s',
                  runs() == [] and label not in labels(), f'{runs()} {labels()}')
            check(f'{how}: its database and log are in its own directory',
                  os.path.isfile(os.path.join(second['directory'], 'app.db'))
                  and os.path.isfile(os.path.join(second['directory'], 'server.log')))
            check(f'{how}: the API token still works there', call(base, '/data/runs', token=api_token)[0] == 200)
            status, body = call(base, f'/experiments/{first_id}/open', 'POST', token=token)
            check(f'{how}: opening the first one again is accepted', status == 202, str(body)[:300])
            check(f'{how}: the server comes back in it', wait_for_experiment(first_id))
            check(f'{how}: with its runs and its settings', runs() == a_runs and label in labels(), f'{runs()} {labels()}')

        def stop_and_wait():
            subprocess.run(stop_command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
            try:
                return server.wait(timeout=60)
            except subprocess.TimeoutExpired:
                return None

        check('the pinned server stops', stop_and_wait() == 0)

        # Started by hand with --open (a developer). On Linux it replaces
        # itself (the same process throughout); on Windows nothing is there to
        # start it again, and it says so.
        server, up = start('--open')
        check('started with --open, the server starts in the directory named', up and wait_for_experiment(first_id, 10))
        token = call(base, '/login', 'POST', {'username': 'ana', 'password': 'a long password 1'})[1].get('token')
        if os.name == 'posix':
            if args.simulated_run:
                call(base, '/experiment/start_run', 'POST', token=token)
                status, body = call(base, f"/experiments/{second.get('id')}/open", 'POST', token=token)
                check('while a run is going, opening another experiment is refused',
                      status == 409 and 'run' in str(body).lower() and wait_for_experiment(first_id, 5), str(body)[:200])
                call(base, '/experiment/stop_run', 'POST', token=token)
                a_runs = runs()
            pid = server.pid
            there_and_back('by itself')
            check('by itself: it is the same process throughout', server.poll() is None and server.pid == pid)
        else:
            switching = experiments().get('switching', {})
            check('on Windows, a server started by hand says it cannot restart itself',
                  switching.get('possible') is False and switching.get('reason') == 'unsupervised', str(switching))
        check('it stops', stop_and_wait() == 0)

        # Under the supervisor (what the service runs on every system): the
        # server exits asking to be started again. Where a hang can be shown
        # (POSIX, below) its watchdog is set short: half a minute without an
        # answer, and nothing counted during the first minute after a start.
        watchdog = ({'WEBDAQ_WATCHDOG_MINUTES': '0.5', 'WEBDAQ_WATCHDOG_GRACE_MINUTES': '1'}
                    if os.name == 'posix' else {})
        server, up = start('--default-dir', supervised=True, environment=watchdog)
        check('under the supervisor, the server starts where it was last', up and wait_for_experiment(first_id, 10))
        token = call(base, '/login', 'POST', {'username': 'ana', 'password': 'a long password 1'})[1].get('token')
        there_and_back('supervised')
        check('supervised: the supervisor is still the one running it', server.poll() is None)

        # ── The server is a service: it comes back, whatever ends it ──
        state_file = os.path.join(env['WEBDAQ_HOME'], f'supervisor-{port}.json')

        def supervisor_state():
            try:
                with open(state_file, encoding='utf-8') as f:
                    return json.load(f)
            except (OSError, ValueError):
                return {}

        def instance():
            try:
                status, body = call(base, '/api/server-control')
                return body.get('instance') if status == 200 and isinstance(body, dict) else None
            except OSError:
                return None

        def another_server(before, seconds):
            """Seconds until a server other than `before` answers, or None."""
            began = time.time()
            while time.time() - began < seconds:
                now = instance()
                if now and now != before:
                    return time.time() - began
                time.sleep(0.5)
            return None

        def open_a_run():
            if not args.simulated_run:
                return None
            call(base, '/experiment/set_save_data', 'POST', {'value': True}, token=token)
            status, body = call(base, '/experiment/start_run', 'POST', token=token)
            run = call(base, '/experiment/run_active')[1].get('run')
            time.sleep(4)
            return run if status == 200 else None

        def closed(run):
            record = run_record(run, token)
            return isinstance(record, dict) and bool(record.get('end_time'))

        status, body = call(base, '/diagnostics', token=token)
        started = next((i for i in body.get('items', []) if i.get('id') == 'start'), {}) if isinstance(body, dict) else {}
        check('service: the System page says it runs as a service, in green',
              started.get('status') == 'ok' and 'as a service' in started.get('summary', ''), str(started)[:300])
        status, body = call(base, '/diagnostics/restart', token=token)
        check('service: and that it can be restarted from the page',
              status == 200 and body.get('possible') is True and body.get('kind') == 'service', str(body)[:200])

        # Restarted from the System page, during a run: only when confirmed.
        run = open_a_run()
        before = instance()
        if run is not None:
            status, body = call(base, '/diagnostics/restart', 'POST', {}, token=token)
            check('restart: during a run it is refused until confirmed, and the run goes on',
                  status == 409 and body.get('code') == 'run_going'
                  and call(base, '/experiment/run_active')[1].get('running') is True, f'{status} {str(body)[:200]}')
        status, body = call(base, '/diagnostics/restart', 'POST', {'confirm_run': True}, token=token)
        check('restart: an administrator restarts the server from the page', status == 202, f'{status} {str(body)[:200]}')
        took = another_server(before, 120)
        check('restart: the supervisor brings it back', took is not None and server.poll() is None, f'{took}')
        check('restart: the session of before is still good', call(base, '/experiment/get_run_metadata', token=token)[0] == 200)
        if run is not None:
            check('restart: the run that was going was closed properly, and the server is not in a run',
                  closed(run) and call(base, '/experiment/run_active')[1].get('running') is False, f'run {run}')
        status, body = call(base, '/audit', token=token)
        said = [(e.get('user'), e.get('summary')) for e in body.get('entries', [])] if isinstance(body, dict) else []
        check('restart: it is in the audit trail, with who asked',
              any(user == 'ana' and summary.startswith('Restarted the DAQ server') for user, summary in said), str(said)[:300])

        # Killed hard (a crash, the process ended from outside), during a run.
        run = open_a_run()
        before = instance()
        victim = supervisor_state().get('server_pid')
        check('kill: the supervisor wrote down which process the server is', isinstance(victim, int) and victim != server.pid,
              str(supervisor_state())[:200])
        if isinstance(victim, int):
            if os.name == 'nt':
                # /T: with what it started — a virtual environment's python.exe is a
                # small program that runs the real one.
                subprocess.run(['taskkill', '/F', '/T', '/PID', str(victim)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                import signal
                os.kill(victim, signal.SIGKILL)
        took = another_server(before, 120)
        check('kill: a server that was killed is back by itself', took is not None and server.poll() is None, f'{took}')
        check('kill: with the sessions still valid', call(base, '/experiment/get_run_metadata', token=token)[0] == 200)
        if run is not None:
            check('kill: the run that was open is closed, and the next takes another number',
                  closed(run) and call(base, '/experiment/run_active')[1].get('run') == run + 1, f'run {run}')

        # Hung, not crashed: the process is there and answers nothing. Only on
        # POSIX can a process be frozen from outside to show it.
        if os.name == 'posix':
            import signal
            run = open_a_run()
            before = instance()
            victim = supervisor_state().get('server_pid')
            os.kill(victim, signal.SIGSTOP)
            took = another_server(before, 240)
            check('hang: a server that stopped answering is ended and started again',
                  took is not None and server.poll() is None, f'{took}')
            check('hang: not before it had been silent for the half minute set here', took is not None and took >= 25, f'{took}')
            if run is not None:
                check('hang: the run that was open is closed at the next start', closed(run), f'run {run}')
        state = supervisor_state()
        check('the supervisor kept count for "service status"',
              state.get('restarts', 0) >= (5 if os.name == 'posix' else 4) and state.get('marker') == 'service'
              and state.get('running') is True, str(state)[:300])
        status, body = call(base, f"/experiments/{second.get('id')}", 'PATCH', token=token, body={'archived': True})
        check('an experiment is archived', status == 200 and body['experiment']['archived'] is True, str(body)[:200])
        status, body = call(base, f"/experiments/{second.get('id')}/open", 'POST', token=token)
        check('and is not opened while it is', status == 409, str(body)[:200])
        check('nothing of it was removed', os.path.isfile(os.path.join(second['directory'], 'app.db')))
        check('a stop that was asked for ends the supervisor too', stop_and_wait() == 0)
        time.sleep(12)                       # longer than the pause before a crashed server is started again
        check('and a server that was stopped on purpose stays stopped', instance() is None, str(instance()))
        state = supervisor_state()
        check('which the supervisor wrote down',
              state.get('running') is False and (state.get('last_exit') or {}).get('why') == 'stopped', str(state)[:300])
        server, up = start()
        check('and the server starts once more', up, f'exit code {server.poll()}')
        if args.simulated_run:
            demo_mode(check, env, scratch)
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
            if demo_mode.output:
                print('\n-- the output of the server in demo mode --')
                print(demo_mode.output[-4000:])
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
