"""
Install WebDAQ as a service, the way doc/installation.md says, and use it.

    python server/tests/smoke_service.py [--simulated-run] [--login NAME:PASSWORD]
    python server/tests/smoke_service.py --direct [--simulated-run]

Not a unit test, and not for a computer in use: it installs a Task Scheduler
task (Windows; needs an administrator) or a systemd unit (Linux; run it with
sudo) under a name of its own, on a free port and in a scratch working
directory, and removes it again. Run by the CI on both systems, where it is
the only place the commands scripts/webdaq_deploy.py builds are run for real:

* `service install`, `service start`: the server comes up without a console;
* `standalone.py stop` stops it cleanly — the run it was taking is closed, the
  control token is gone, nothing is left listening — and the service manager
  does not take that for a failure and start it again;
* `service stop` does the same; `service restart` brings another server up;
* `service status` says, in the same words on both systems, whether it is
  installed and running, since when, in which experiment and on which port,
  and afterwards how the last server ended and how often it was started again;
* `service logs` shows the end of the server's log;
* the System page calls it a service, and an administrator restarts it from
  there: the server comes back, the session of before is still good;
* a server that is killed is started again within seconds (by the supervisor
  the service runs, on both systems);
* `service uninstall` leaves nothing behind.

--direct starts the server as a plain process instead (no service is
installed): the same checks of the stop, for trying this script anywhere.

Exits non-zero, with what failed as an annotation the CI's summary shows.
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
REPO = os.path.dirname(SERVER)
STANDALONE = os.path.join(REPO, 'scripts', 'standalone.py')
WINDOWS = os.name == 'nt'
NAME = 'WebDAQ-smoke'


def free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def port_open(port) -> bool:
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=1):
            return True
    except OSError:
        return False


def call(base, path, method='GET', body=None, token=None):
    headers = {}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(base + path, method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=20) as response:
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


def wait_until(condition, timeout, every=1.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(every)
    return condition()


def listening_pids(port):
    try:
        import psutil
        return sorted({c.pid for c in psutil.net_connections(kind='tcp')
                       if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid})
    except Exception:
        return None


def main() -> int:
    # A console that is not UTF-8 (Windows) must not stop the report of a failure.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='backslashreplace')
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser()
    parser.add_argument('--direct', action='store_true', help='no service: start the server as a plain process')
    parser.add_argument('--simulated-run', action='store_true', help='take a run and stop the server in it')
    parser.add_argument('--login', default='ana:a long password 1',
                        help='an account of the installation, NAME:PASSWORD (service mode; --direct makes its own)')
    args = parser.parse_args()

    scratch = tempfile.mkdtemp(prefix='webdaq-service.')
    work = os.path.join(scratch, 'experiment')
    os.makedirs(work)
    port = free_port()
    base = f'http://127.0.0.1:{port}'
    env = dict(os.environ)
    username, _, password = args.login.partition(':')
    if args.direct:
        env.update(WEBDAQ_HOME=os.path.join(scratch, 'home'), WEBDAQ_UI_DIR=os.path.join(scratch, 'no-pages'))
        env.pop('DATABASE_URL', None)
    elif os.name == 'posix' and os.geteuid() == 0 and os.environ.get('SUDO_USER'):
        # The service runs as the account that called sudo: the working
        # directory made here, by root, has to be that account's.
        import pwd
        account = pwd.getpwnam(os.environ['SUDO_USER'])
        for path in (scratch, work):
            os.chown(path, account.pw_uid, account.pw_gid)
    home = env.get('WEBDAQ_HOME') or os.path.join(SERVER, 'instance')
    token_file = os.path.join(home, f'control-{port}.token')

    checks, failed, outputs = [], [], []
    direct = {'process': None}

    def check(what, ok, detail=''):
        checks.append(bool(ok))
        if not ok:
            failed.append(f'{what} [{detail}]' if detail else what)
        print(('  ok   ' if ok else '  FAIL ') + what + (f'  [{detail}]' if detail and not ok else ''), flush=True)
        return bool(ok)

    def command(*arguments, timeout=400):
        """(exit code, output) of scripts/standalone.py with these arguments."""
        try:
            done = subprocess.run([sys.executable, STANDALONE, *arguments], env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
            code, said = done.returncode, done.stdout.decode('utf-8', 'replace').strip()
        except subprocess.TimeoutExpired as e:
            code, said = -1, f'no end after {timeout} s: ' + (e.stdout or b'').decode('utf-8', 'replace').strip()
        outputs.append(f"$ standalone.py {' '.join(arguments)}  -> {code}\n{said}")
        print(f"    $ standalone.py {' '.join(arguments)}  -> {code}\n      " + said.replace('\n', '\n      '), flush=True)
        return code, said

    def service(action, *more):
        if not args.direct:
            return command('service', action, *more, '--name', NAME)
        if action == 'start':
            direct['process'] = subprocess.Popen(
                [sys.executable, '-X', 'utf8', os.path.join(SERVER, 'main.py'), '--dir', work, '--test',
                 '--port', str(port), '--host', '127.0.0.1'],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return (0 if wait_until(lambda: call(base, '/api/server-control')[0] == 200, 120) else 1), ''
        if action == 'stop':
            return command('stop', '--port', str(port))
        return 0, ''

    def log_tail(lines=25):
        try:
            with open(os.path.join(work, 'server.log'), encoding='utf-8', errors='replace') as f:
                return '\n'.join(f.read().strip().splitlines()[-lines:])
        except OSError as e:
            return f'(no server.log: {e})'

    def stopped_cleanly(what):
        check(f'{what}: nothing is left listening on its port', wait_until(lambda: not port_open(port), 20),
              f'pids {listening_pids(port)}')
        check(f'{what}: its control token is removed', wait_until(lambda: not os.path.exists(token_file), 10, 0.5))
        check(f'{what}: its log ends with a clean shutdown', 'Clean shutdown completed' in log_tail(12), log_tail(4))

    def login():
        if args.direct:
            call(base, '/auth/setup', 'POST', {'username': username, 'password': password})
        status, body = call(base, '/login', 'POST', {'username': username, 'password': password})
        return body.get('token') if isinstance(body, dict) else None

    try:
        code, said = service('install', work, '--test', '--port', str(port))
        if not check('the service is installed', code == 0, said[-600:]):
            return 1
        code, said = service('start')
        if not check('it starts, without a console, and answers', code == 0 and call(base, '/api/server-control')[0] == 200,
                     said[-600:]):
            return 1
        status, body = call(base, '/api/server-control')
        check('in the working directory it was installed for',
              isinstance(body, dict) and os.path.normcase(os.path.realpath(str(body.get('currentDirectory'))))
              == os.path.normcase(os.path.realpath(work)), str(body)[:300])
        check('it wrote its control token where an administrator finds it', os.path.isfile(token_file), token_file)
        if not args.direct:
            code, said = service('status')
            check('service status says it runs', code == 0, said[-400:])
            check('and says plainly: installed, running since when, which experiment, which port',
                  'Service: installed' in said and 'Server: running since ' in said
                  and f'Port: {port}' in said and 'Experiment directory: ' in said
                  and os.path.basename(work) in said, said[-600:])
            code, said = service('logs', '--lines', '5')
            check('service logs shows the end of the server\'s log', code == 0 and 'server.log' in said
                  and len(said.splitlines()) >= 3, said[-400:])

        run = None
        if args.simulated_run:
            token = login()
            if not args.direct and token:
                # What the pages are told: a service, which they can restart.
                status, body = call(base, '/diagnostics/restart', token=token)
                check('the server knows it runs as the service, and can be restarted from the System page',
                      status == 200 and body.get('kind') == 'service' and body.get('possible') is True,
                      f'{status} {str(body)[:300]}')
                before = call(base, '/api/server-control')[1].get('instance')
                status, body = call(base, '/diagnostics/restart', 'POST', {}, token=token)
                check('an administrator restarts it from the page', status == 202, f'{status} {str(body)[:300]}')

                def another():
                    now = call(base, '/api/server-control')[1]
                    return isinstance(now, dict) and bool(now.get('instance')) and now.get('instance') != before
                check('and it is back by itself, as another server', wait_until(another, 240, 0.5), log_tail(6))
                check('with the session of before still good',
                      call(base, '/experiment/get_run_metadata', token=token)[0] == 200)
            if check('an account of the installation logs in', bool(token)):
                call(base, '/experiment/add_board', 'POST', token=token, body={
                    'id': 0, 'dpp': 'DPP-PSD', 'link_type': 'USB', 'link_num': 0, 'vme': '0', 'name': 'V1730', 'chan': 16})
                call(base, '/experiment/set_save_data', 'POST', {'value': True}, token=token)
                status, body = call(base, '/experiment/start_run', 'POST', token=token)
                check('a run starts', status == 200, str(body)[:300])
                run = call(base, '/experiment/run_active')[1].get('run')
                time.sleep(4)

        # The clean stop, by this computer: the reason all of this exists.
        code, said = command('stop', '--port', str(port))
        check('the stop command stops it', code == 0, said[-600:])
        stopped_cleanly('after the stop command')
        if run is not None:
            try:
                with open(os.path.join(work, 'data', f'run{run}', 'metadata.json'), encoding='utf-8') as f:
                    stop_time = json.load(f).get('Stop Time')
            except (OSError, ValueError) as e:
                stop_time = None
            check('the run it was taking is closed', bool(stop_time), f'run {run}')
        if not args.direct:
            time.sleep(10)
            check('a clean stop is not taken for a failure: it is not started again', not port_open(port))
            code, said = service('status')
            check('service status says it does not run, and that it was stopped on purpose',
                  code != 0 and 'Server: not running' in said and ', stopped' in said, said[-600:])

        code, said = service('start')
        check('it starts again', code == 0, said[-600:])
        if not args.direct:
            before = call(base, '/api/server-control')[1].get('instance')
            code, said = service('restart')
            now = call(base, '/api/server-control')[1]
            check('service restart stops it cleanly and starts another',
                  code == 0 and isinstance(now, dict) and now.get('instance') not in (None, before), said[-600:])
        code, said = service('stop')
        check('service stop stops it', code == 0, said[-600:])
        stopped_cleanly('after service stop')

        if not args.direct:
            # Killed, as a crash would end it: the supervisor the service runs
            # starts it again after five seconds, on both systems.
            code, said = service('start')
            check('it starts a third time', code == 0, said[-600:])
            pids = listening_pids(port)
            if pids:
                import psutil
                for pid in pids:
                    try:
                        psutil.Process(pid).kill()
                    except Exception as e:
                        print(f'    could not kill {pid}: {e}')
                check('killed, it is gone', wait_until(lambda: not port_open(port), 20))
                began = time.time()
                check('and it is started again',
                      wait_until(lambda: call(base, '/api/server-control')[0] == 200, 240, 1), log_tail(6))
                check('within seconds, not after a minute', time.time() - began < 50, f'{time.time() - began:.0f} s')
                code, said = service('status')
                check('service status says it ended unexpectedly and was started again',
                      code == 0 and 'ended unexpectedly' in said and 'Started again 1 time(s)' in said, said[-600:])
            else:
                check('the process that listens can be found, to kill it', False, f'pids {pids}')

            code, said = service('uninstall')
            check('service uninstall stops and removes it', code == 0, said[-600:])
            check('nothing is left listening', wait_until(lambda: not port_open(port), 20), f'pids {listening_pids(port)}')
            time.sleep(8)
            check('and nothing starts it again', not port_open(port))
            code, said = service('status')
            check('service status says it is not installed', code != 0 and ('not installed' in said or 'no ' in said.lower()),
                  said[-300:])
    finally:
        if args.direct:
            process = direct['process']
            if process is not None and process.poll() is None:
                process.kill()
        else:
            service('remove')
            for pid in listening_pids(port) or []:
                try:
                    import psutil
                    psutil.Process(pid).kill()
                except Exception:
                    pass
        if not all(checks):
            print('\n-- the server\'s log --\n' + log_tail(60))
            if os.environ.get('GITHUB_ACTIONS'):
                message = ('Failed: ' + '; '.join(failed) + '\n' + '\n'.join(outputs[-4:]) + '\n' + log_tail(12))
                encoded = message[:3800].replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
                print(f'::error title=service smoke test ({sys.platform})::{encoded}', flush=True)
        shutil.rmtree(scratch, ignore_errors=True)
    print('\nAll checks passed.' if checks and all(checks) else '\nSome checks FAILED.')
    return 0 if checks and all(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
