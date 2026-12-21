#!/usr/bin/env python3
"""
Browser tests: the main flows of WebDAQ, done in a real (headless) Chrome
against a real server, so a bug once fixed cannot come back unnoticed.

    python server/tests/e2e/run_browser_tests.py --pages frontend/out

It starts `main.py --dir <scratch> --test` (a simulated V1730 and TetrAMM)
with the built pages, makes an administrator, an operator and a viewer, and
checks, by what the pages show and what the server answers:

* a saved run started with a name, a note, stopped; Recent runs, the run
  page and the Logbook name it, who started and stopped it and its charge; a
  second Stop is "No run is going";
* a viewer sees no Start, Stop or note button and is refused every write;
* slow control with simulated devices: the turbo refused before the fore
  line is pumped, then started; a dangerous Stop needs the device's name;
  the Overview card lists the devices with their state;
* the 12C12C cDAQ setup loaded on a simulated chassis: the TetrAMM power
  cycled from its row; venting refused while the bypass valve is open; the
  scheme drawn, its TetrAMM offering the power cycle;
* a second current monitor on the Overview; the charge source cannot change
  during a run;
* an ELOG logbook imported from a .zip, and imported again without doubles;
* DAQ settings: a threshold saved, and one out of range refused with the
  range shown;
* at phone width (390 px) no page scrolls sideways;
* no console error or uncaught exception on any page.

Needs Chrome or Chromium ($CHROME, or on the PATH), the server's
requirements and the CAEN backend (server/native/caendaq) for the runs.
Exit status 0 when every check passed. --keep leaves the scratch directory
(server log, screenshots of failures) and prints where it is.
"""

import argparse
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import uuid
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
from cdp import Chrome, find_chrome  # noqa: E402

PASSWORD = 'a long password 1'
TIMEOUT = 30


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


# ── The server ───────────────────────────────────────────────────────────────

class Server:
    def __init__(self, pages, scratch):
        self.port = free_port()
        self.base = f'http://127.0.0.1:{self.port}'
        self.scratch = scratch
        self.work = os.path.join(scratch, 'experiment')
        os.makedirs(self.work)
        env = dict(os.environ, WEBDAQ_HOME=os.path.join(scratch, 'home'), PYTHONUNBUFFERED='1',
                   WEBDAQ_UI_DIR=os.path.abspath(pages))
        env.pop('DATABASE_URL', None)
        env.pop('TEST_FLAG', None)
        self.log = open(os.path.join(scratch, 'server.log'), 'ab')
        self.process = subprocess.Popen(
            [sys.executable, '-X', 'utf8', os.path.join(SERVER, 'main.py'), '--dir', self.work, '--test',
             '--host', '127.0.0.1', '--port', str(self.port)],
            env=env, cwd=scratch, stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.time() + 120
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError('The server stopped while starting; see server.log')
            try:
                if self.call('GET', '/auth/status')[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.5)
        raise RuntimeError('The server did not answer within 120 s')

    def call(self, method, path, body=None, token=None, raw=None, content_type=None):
        request = urllib.request.Request(self.base + path, method=method)
        if token:
            request.add_header('Authorization', 'Bearer ' + token)
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            request.add_header('Content-Type', 'application/json')
        elif content_type:
            request.add_header('Content-Type', content_type)
        try:
            with urllib.request.urlopen(request, data, timeout=60) as response:
                text = response.read().decode('utf-8', 'replace')
                status = response.status
        except urllib.error.HTTPError as e:
            text, status = e.read().decode('utf-8', 'replace'), e.code
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, text

    def upload(self, path, files, token, fields=None):
        """multipart/form-data: files is [(field, filename, bytes)]."""
        boundary = uuid.uuid4().hex
        out = io.BytesIO()
        for name, value in (fields or {}).items():
            out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        for field, filename, content in files:
            out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
                      f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode())
            out.write(content)
            out.write(b'\r\n')
        out.write(f'--{boundary}--\r\n'.encode())
        return self.call('POST', path, token=token, raw=out.getvalue(),
                         content_type=f'multipart/form-data; boundary={boundary}')

    def stop(self):
        try:
            self.process.terminate()
            self.process.wait(timeout=30)
        except Exception:
            self.process.kill()
        self.log.close()


# ── Checks ───────────────────────────────────────────────────────────────────

class Checks:
    def __init__(self, scratch):
        self.failed = []
        self.passed = 0
        self.scratch = scratch
        self.browser = None

    def __call__(self, what, ok, detail=''):
        if ok:
            self.passed += 1
            print('  ok   ' + what, flush=True)
        else:
            self.failed.append(f'{what} [{detail}]' if detail else what)
            print('  FAIL ' + what + (f'  [{str(detail)[:400]}]' if detail else ''), flush=True)
            if self.browser is not None:
                name = ''.join(c if c.isalnum() else '_' for c in what)[:60]
                try:
                    self.browser.chrome.screenshot(os.path.join(self.scratch, f'fail-{name}.png'))
                except Exception:
                    pass
        return ok


def wait(condition, timeout=TIMEOUT, step=0.25):
    """The condition's value once it is true, else its last value."""
    deadline = time.time() + timeout
    value = None
    while True:
        try:
            value = condition()
        except Exception:           # a page between two states
            value = None
        if value:
            return value
        if time.time() >= deadline:
            return value
        time.sleep(step)


# ── The browser ──────────────────────────────────────────────────────────────

FIND = """(text, selector, exact) => {
  const shown = [...document.querySelectorAll(selector)].filter(e => {
    const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 })
  const labels = e => [e.innerText, e.getAttribute('aria-label'), e.value].map(v => (v || '').trim()).filter(Boolean)
  return shown.find(e => labels(e).some(l => exact ? l === text : l.startsWith(text))) }"""
CLICKABLE = 'button,a,[role=option],[role=menuitem],[role=tab],[role=radio],[role=switch],label'


class Browser:
    def __init__(self, server, port):
        self.server = server
        self.chrome = Chrome(port)
        self.token = None

    def login(self, token):
        self.token = token
        self.chrome.go(self.server.base + '/auth/login')
        wait(lambda: self.chrome.js('document.readyState') == 'complete')
        self.chrome.js(f"localStorage.setItem('authToken', {json.dumps(token)});"
                       f"localStorage.setItem('theme', 'light')")

    def open(self, path, text=None, timeout=TIMEOUT):
        self.chrome.go(self.server.base + path)
        wait(lambda: self.chrome.js('document.readyState') == 'complete')
        if text:
            return wait(lambda: text in self.text(), timeout)
        return True

    def text(self):
        return self.chrome.js('document.body.innerText') or ''

    def has(self, text, selector=CLICKABLE, exact=False):
        return bool(self.chrome.js(f'!!({FIND})({json.dumps(text)}, {json.dumps(selector)}, {json.dumps(exact)})'))

    def enabled(self, text, selector='button', exact=False):
        return self.chrome.js(f'(() => {{ const e = ({FIND})({json.dumps(text)}, {json.dumps(selector)}, '
                              f'{json.dumps(exact)}); return e ? !e.disabled && e.getAttribute("aria-disabled") '
                              f'!== "true" : null }})()')

    def click(self, text, selector=CLICKABLE, exact=False, timeout=TIMEOUT):
        """Click what shows this text, once it is there and enabled."""
        point = wait(lambda: self.chrome.js(
            f'(() => {{ const e = ({FIND})({json.dumps(text)}, {json.dumps(selector)}, {json.dumps(exact)});'
            f' if (!e || e.disabled || e.getAttribute("aria-disabled") === "true") return null;'
            f' e.scrollIntoView({{block: "center"}}); const r = e.getBoundingClientRect();'
            f' return [r.x + r.width / 2, r.y + r.height / 2] }})()'), timeout)
        if not point:
            raise AssertionError(f'nothing to click showing {text!r}')
        self.chrome.click_at(*point)
        return True

    def fill(self, selector, text):
        """Replace the content of a field (React sees it as typing)."""
        ok = self.chrome.js(f'(() => {{ const e = document.querySelector({json.dumps(selector)});'
                            f' if (!e) return false; e.scrollIntoView({{block: "center"}}); e.focus();'
                            f' e.select && e.select(); return true }})()')
        if not ok:
            raise AssertionError(f'no field {selector}')
        self.chrome.key('Delete', 'Delete', 46)
        self.chrome.insert_text(text)

    def blur(self):
        self.chrome.js('document.activeElement && document.activeElement.blur()')

    def sideways(self):
        """How far the page scrolls sideways, in px (0: it does not)."""
        return self.chrome.js('document.documentElement.scrollWidth - window.innerWidth')

    def problems(self, allowed=()):
        return [p for p in self.chrome.problems()
                if not any(a in p for a in allowed)]

    def close(self):
        self.chrome.close()


# The 4xx answers a test provokes on purpose show in the console as a failed
# resource; anything else (an exception, a 5xx, a console.error) is a fault.
EXPECTED = ('the server responded with a status of 4',)


# ── An ELOG logbook to import ────────────────────────────────────────────────

ELOG = """$@MID@$: 1
Date: Mon, 07 Dec 2026 02:10:00 +0100
Author: Anna
Type: Problem
Subject: Chiller alarm e2e
Attachment: 261207_021000_note.txt
Encoding: plain
========================================
Chiller tripped at 02:05.

$@MID@$: 2
Date: Mon, 07 Dec 2026 02:30:00 +0100
In reply to: 1
Author: Luca
Subject: Re: Chiller alarm e2e
Encoding: HTML
========================================
<p>Fixed the <b>pump</b>.</p>
"""


def elog_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('Physics/2026/261207a.log', ELOG)
        archive.writestr('Physics/2026/261207_021000_note.txt', b'flow 3 l/min')
    return buffer.getvalue()


# ── The flows ────────────────────────────────────────────────────────────────

def accounts(server, check):
    status, body = server.call('POST', '/auth/setup', {'username': 'maria', 'password': PASSWORD})
    check('the first account is made', status in (200, 201) and body.get('token'), (status, body))
    admin = body['token']
    server.call('PUT', '/setup/guide', {'status': 'done'}, token=admin)
    tokens = {'admin': admin}
    for name, role in (('olek', 'operator'), ('vera', 'viewer')):
        status, body = server.call('POST', '/users', {'username': name, 'password': PASSWORD, 'role': role},
                                   token=admin)
        check(f'the {role} account is made', status == 201, (status, body))
        status, body = server.call('POST', '/login', {'username': name, 'password': PASSWORD})
        check(f'the {role} logs in', status == 200 and body.get('token'), (status, body))
        tokens[role] = body['token']
    status, body = server.call('POST', '/experiment/add_board', {
        'id': 0, 'name': 'V1730', 'dpp': 'DPP-PHA', 'link_type': 'USB', 'link_num': 0, 'vme': '0'}, token=admin)
    check('a simulated V1730 is added', status in (200, 201), (status, body))
    status, body = server.call('POST', '/experiment/set_save_data', {'value': True}, token=admin)
    check('saving is on', status == 200, (status, body))
    return tokens


def running(server, token):
    status, body = server.call('GET', '/experiment/get_run_status', token=token)
    return status == 200 and bool(body.get('running') if isinstance(body, dict) else body)


def run_flow(server, browser, tokens, check):
    print('A saved run, its note and its records', flush=True)
    browser.login(tokens['operator'])
    check('the Overview shows Start run',
          browser.open('/dashboard?tab=overview') and wait(lambda: browser.enabled('Start run')))
    # Round 10: opening this dialog crashed the whole page (a port sent as a number).
    browser.click('Acquisition settings')
    check('Acquisition settings opens without an application error',
          wait(lambda: 'Application error' not in browser.text() and browser.has('Close'), 10)
          and 'Application error' not in browser.text())
    browser.chrome.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
    wait(lambda: not browser.has('Close'), 5)
    browser.open('/dashboard?tab=overview')
    wait(lambda: browser.enabled('Start run'))
    browser.fill('#targetName', 'E2E calibration')
    browser.click('Start run')
    check('the run starts from the page', wait(lambda: running(server, tokens['operator']), 60))
    status, body = server.call('GET', '/experiment/get_run_number', token=tokens['operator'])
    run = body if isinstance(body, int) else (body or {}).get('run_number', body)
    run = int(run) if str(run).isdigit() else 0
    check('the run card keeps its name', wait(lambda: 'E2E calibration' in browser.text(), 20))

    browser.click(f'Note for run {run}', selector='button')
    wait(lambda: browser.chrome.js("!!document.querySelector('#quick-note-text')"))
    browser.fill('#quick-note-text', 'Beam retuned by the e2e test')
    browser.click('Add note', selector='[role=dialog] button', exact=True)
    check('the note is added', wait(lambda: 'Beam retuned by the e2e test' in (
        server.call('GET', f'/experiment/get_run_metadata/{run}', token=tokens['operator'])[1] or {}).get('notes', ''),
        20))

    time.sleep(3)   # some charge to integrate
    browser.click('Stop run', selector='button', exact=True)
    # The confirm dialog opens with an animation: a click while it moves can miss.
    for _ in range(3):
        if browser.has(f'Stop run {run}', selector='button', exact=True):
            browser.click(f'Stop run {run}', selector='button', exact=True)
        if wait(lambda: not running(server, tokens['operator']), 20):
            break
    check('the run stops from the page', wait(lambda: not running(server, tokens['operator']), 30))

    status, record = server.call('GET', f'/experiment/get_run_metadata/{run}', token=tokens['operator'])
    check('the record names who started and stopped it',
          status == 200 and record.get('username') == 'olek' and record.get('stopped_by') == 'olek',
          (status, record))
    # The charge is written by a run listener just after the state turns idle.
    def charged():
        nonlocal record
        record = server.call('GET', f'/experiment/get_run_metadata/{run}', token=tokens['operator'])[1] or {}
        return (record.get('accumulated_charge') or 0) > 0
    check('the run has a charge', wait(charged, 10), record.get('accumulated_charge'))

    status, body = server.call('POST', '/experiment/stop_run', token=tokens['operator'])
    check('a second Stop is "No run is going"',
          status == 409 and isinstance(body, dict) and body.get('code') == 'not_running', (status, body))

    check('Recent runs names the run', browser.open('/dashboard?tab=overview', 'E2E calibration'))
    check('the run page names it, who started and stopped it, and its charge',
          browser.open(f'/logbook/run?n={run}', 'E2E calibration')
          and wait(lambda: 'olek' in browser.text() and 'µC' in browser.text().replace('mC', 'µC')))
    check('the Logbook timeline has the run, by whom, and the note',
          browser.open('/logbook', 'started by olek')
          and wait(lambda: 'stopped by olek' in browser.text()
                   and 'Beam retuned by the e2e test' in browser.text()))
    check('no console error in the run flow', not browser.problems(EXPECTED), browser.problems())
    return run


def viewer_flow(server, browser, tokens, check):
    print('A viewer', flush=True)
    browser.login(tokens['viewer'])
    # The installation's address is "/": a saved session goes straight in.
    browser.open('/')
    check('a saved session opens the app from /', wait(
        lambda: browser.chrome.js('location.pathname').startswith('/dashboard')),
        browser.chrome.js('location.href'))
    browser.open('/dashboard?tab=overview', 'Overview')
    wait(lambda: 'Next: run' in browser.text() or 'Run ' in browser.text())
    time.sleep(1)   # the role arrives with /me
    check('a viewer has no Start run', not browser.has('Start run', 'button'))
    check('a viewer has no note button', not browser.chrome.js(
        "!![...document.querySelectorAll('button')].find(b => (b.getAttribute('aria-label') || '')"
        ".startsWith('Note for run'))"))
    for method, path, body in (('POST', '/experiment/start_run', None), ('POST', '/experiment/stop_run', None),
                               ('POST', '/experiment/set_run_number', {'value': 5}),
                               ('POST', '/slow_control/devices', {'label': 'x', 'driver': 'edwards_nxds',
                                                                  'port': 'sim:edwards_nxds:1'})):
        status, _ = server.call(method, path, body, token=tokens['viewer'])
        check(f'a viewer is refused {path}', status == 403, status)
    check('no console error for the viewer', not browser.problems(EXPECTED), browser.problems())


def slow_control_flow(server, browser, tokens, check):
    print('Slow control', flush=True)
    admin, operator = tokens['admin'], tokens['operator']
    devices = {}
    for label, driver, port, extra in (
            ('Scroll pump', 'edwards_nxds', 'sim:edwards_nxds:1', {}),
            ('Turbo', 'pfeiffer_turbo', 'sim:pfeiffer_turbo:1', {'address': 1}),
            ('Chamber gauge', 'pfeiffer_tpg36x', 'sim:pfeiffer_tpg36x:1', {})):
        status, body = server.call('POST', '/slow_control/devices',
                                   {'label': label, 'driver': driver, 'port': port, **extra}, token=admin)
        check(f'{label} is added', status == 201, (status, body))
        devices[label] = (body or {}).get('id')
    check('the devices answer', wait(lambda: all(
        d.get('state') == 'ok' for d in server.call('GET', '/slow_control/devices', token=operator)[1]), 30))

    def act(label, action, body=None):
        return server.call('POST', f'/slow_control/devices/{devices[label]}/actions/{action}', body or {},
                           token=operator)

    status, body = act('Turbo', 'start')
    check('the turbo is refused before the fore line is pumped', status == 502, (status, body))
    status, body = act('Scroll pump', 'start')
    check('the scroll pump starts', status == 200, (status, body))
    check('the turbo starts once the fore line is down',
          wait(lambda: act('Turbo', 'start')[0] == 200, 150, step=5))
    status, body = act('Turbo', 'stop')
    check('a dangerous Stop without the name is refused',
          status == 400 and isinstance(body, dict) and body.get('code') == 'confirm', (status, body))

    browser.login(operator)
    browser.open('/slow-control', 'Turbo')
    wait(lambda: browser.enabled('Stop', 'button', exact=True))
    # The turbo's own Stop (its card is the second): the dialog wants the name.
    browser.chrome.js("""(() => { const card = [...document.querySelectorAll('h2,h3')]
        .find(h => h.innerText.trim() === 'Turbo')?.closest('[class*=rounded]');
        const b = card && [...card.querySelectorAll('button')].find(b => b.innerText.trim() === 'Stop');
        b && b.click() })()""")
    check('the Stop dialog asks for the name', wait(lambda: 'Type' in browser.text() or 'type' in browser.text(), 10))
    check('its Stop is disabled until the name is typed',
          browser.chrome.js("""(() => { const d = document.querySelector('[role=alertdialog],[role=dialog]');
            const b = d && [...d.querySelectorAll('button')].reverse().find(b => /Stop/.test(b.innerText));
            return b ? b.disabled : null })()""") is True)
    browser.chrome.js("""(() => { const i = document.querySelector('[role=alertdialog] input,[role=dialog] input');
        i && i.focus() })()""")
    browser.chrome.insert_text('Turbo')
    check('typing the name enables it', wait(lambda: browser.chrome.js(
        """(() => { const d = document.querySelector('[role=alertdialog],[role=dialog]');
          const b = d && [...d.querySelectorAll('button')].reverse().find(b => /Stop/.test(b.innerText));
          return b ? !b.disabled : false })()"""), 5))
    browser.chrome.key('Escape', 'Escape', 27)

    browser.open('/dashboard?tab=overview', 'Slow control')
    check('the Overview card lists the devices with their state', wait(lambda: all(
        label in browser.text() for label in devices) and 'Reading' in browser.text()))
    check('no console error in slow control', not browser.problems(EXPECTED), browser.problems())


def cdaq_flow(server, browser, tokens, check):
    print('cDAQ setup', flush=True)
    admin, operator = tokens['admin'], tokens['operator']
    path = os.path.join(os.path.dirname(SERVER), 'doc', 'examples', 'slow_control', '12C12C.json')
    with open(path) as f:
        setup = json.load(f)
    # The chassis and what its rules name that is not here yet (a rule naming a
    # device that is not here is refused).
    status, here = server.call('GET', '/slow_control/devices', token=admin)
    here = {d['label'] for d in (here if isinstance(here, list) else here.get('devices', []))}
    setup['devices'] = [d for d in setup['devices'] if d['driver'] == 'ni_cdaq' or d['label'] not in here]
    setup['devices'][0]['config']['read_only'] = False      # past the read-only first look
    status, body = server.call('POST', '/slow_control/setup?simulated=1', setup, token=admin)
    check('the 12C12C chassis setup loads', status == 200 and 'cDAQ' in body.get('added', []), (status, body))
    cdaq = [d for d in server.call('GET', '/slow_control/devices', token=admin)[1] if d['label'] == 'cDAQ'][0]
    server.call('PUT', f"/slow_control/devices/{cdaq['id']}", {'enabled': True}, token=admin)
    check('the chassis answers', wait(lambda: [d for d in server.call('GET', '/slow_control/devices', token=operator)[1]
                                               if d['id'] == cdaq['id']][0]['state'] == 'ok', 30))
    url = f"/slow_control/devices/{cdaq['id']}/actions/"
    server.call('POST', url + 'bypass_valve_on', {'confirm': 'Bypass valve'}, token=operator)
    status, body = server.call('POST', url + 'venting_valve_on', {'confirm': 'Venting valve'}, token=operator)
    check('venting is refused while the bypass is open',
          status == 409 and isinstance(body, dict) and body.get('code') == 'interlock', (status, body))
    browser.login(operator)
    browser.open('/slow-control', 'Scheme')
    browser.click('Devices', '[role=radio]', exact=True)       # the page opens on the scheme
    wait(lambda: 'TetrAMM power' in browser.text(), 10)
    browser.click('Power cycle', 'button', exact=True)
    check('the power cycle asks first', wait(lambda: 'off, 5 s, on' in browser.text(), 10))
    # Switching the TetrAMM off is dangerous: its name is typed.
    browser.chrome.js("(() => { const i = document.querySelector('[role=dialog] input'); i && i.focus() })()")
    browser.chrome.insert_text('TetrAMM power')
    browser.chrome.js("""(() => { const d = document.querySelector('[role=dialog]');
        const b = d && [...d.querySelectorAll('button')].find(b => b.innerText.trim() === 'Power cycle');
        b && b.click() })()""")
    check('the TetrAMM is power cycled', wait(lambda: 'Power cycle by olek' in browser.text(), 20), browser.text()[-400:])
    # The scheme came with the setup: the page opens on it; a click on the
    # TetrAMM shows the same commands as its row.
    browser.open('/slow-control', 'Scheme')
    check('the scheme is drawn', wait(lambda: (browser.chrome.js(
        "document.querySelectorAll('svg[aria-label=\"Scheme of the setup\"] [role=button]').length") or 0) > 10, 10))
    browser.chrome.js("""(() => { const g = [...document.querySelectorAll('svg [role=button]')]
        .find(x => (x.getAttribute('aria-label') || '').startsWith('TetrAMM'));
        g && g.dispatchEvent(new MouseEvent('click', {bubbles: true})) })()""")
    check('a click on the TetrAMM offers its power cycle', wait(lambda: browser.has('Power cycle', 'button', exact=True), 10))
    check('every device of the drawing is here', 'Not here' not in browser.text())
    # Interlocks: each command with its conditions as they hold now.
    browser.click('Interlocks', '[role=radio]', exact=True)
    check('the interlocks say why the cryo valve may not open',
          wait(lambda: 'Maxi Gauge: Gauge 1 below 0.01' in browser.text() and 'now:' in browser.text(), 10),
          browser.text()[-600:])
    check('the trips are shown with their state', wait(lambda: 'Trips' in browser.text() and any(
        w in browser.text() for w in ('Armed', 'Would trip', 'Danger, released', 'Tripped')), 10),
          browser.text()[-400:])
    trips_flow(server, browser, admin, check)
    drag_flow(server, browser, admin, check)
    channels_flow(server, browser, admin, check)
    check('no console error with the chassis', not browser.problems(EXPECTED), browser.problems())


def trips_flow(server, browser, admin, check):
    """A trip added on the page: what it closes and when; saved, then removed."""
    browser.login(admin)
    browser.open('/slow-control', 'Scheme')
    browser.click('Interlocks', '[role=radio]', exact=True)
    wait(lambda: browser.has('Trip', 'button', exact=True), 10)
    cdaq = [d for d in server.call('GET', '/slow_control/devices', token=admin)[1] if d['label'] == 'cDAQ'][0]
    before = len(server.call('GET', f"/slow_control/devices/{cdaq['id']}/interlocks", token=admin)[1]['protect'])
    browser.click('Trip', 'button', exact=True)
    check('the trip editor opens on what a trip may close', wait(lambda: 'A trip only releases' in browser.text(), 10))
    browser.click('Condition', 'button', exact=True)
    # A condition on the chassis's own IBF signal: "IBF OK is not OK".
    def pick(label, option):
        browser.chrome.js(f"""(() => {{ const t = [...document.querySelectorAll('[role=dialog] [aria-label="{label}"]')].pop(); t && t.click() }})()""")
        time.sleep(0.4)
        browser.chrome.js(f"""(() => {{ const o = [...document.querySelectorAll('[role=option]')].find(x => x.innerText.trim() === {json.dumps(option)}); o && o.click() }})()""")
        time.sleep(0.4)
    pick('Test', 'is not')
    pick('Reading', 'IBF OK')
    browser.chrome.js("""(() => { const i = document.querySelector('[role=dialog] input[aria-label="Value"]'); i && i.focus() })()""")
    browser.chrome.insert_text('OK')
    browser.chrome.js("""(() => { const d = [...document.querySelectorAll('[role=dialog]')].pop();
        const b = [...d.querySelectorAll('button')].find(b => b.innerText.trim() === 'Save'); b && b.click() })()""")
    def saved():
        p = server.call('GET', f"/slow_control/devices/{cdaq['id']}/interlocks", token=admin)[1]['protect']
        return len(p) == before + 1 and p[-1]['when'] == [{'reading': 'ibf_ok', 'is_not': 'OK'}]
    check('a trip made on the page is saved', wait(saved, 10),
          server.call('GET', f"/slow_control/devices/{cdaq['id']}/interlocks", token=admin)[1]['protect'][-1:])
    protect = server.call('GET', f"/slow_control/devices/{cdaq['id']}/interlocks", token=admin)[1]['protect'][:before]
    server.call('PUT', f"/slow_control/devices/{cdaq['id']}/protect", {'protect': protect}, token=admin)


def channels_flow(server, browser, admin, check):
    """The chassis's channels: a relay renamed in the editor is saved, the rest kept."""
    browser.open('/slow-control', 'Scheme')
    browser.click('Devices', '[role=radio]', exact=True)
    browser.chrome.js("""(() => { const b = document.querySelector('[aria-label="Settings of cDAQ"]'); b && b.click() })()""")
    check('the chassis settings offer its channels', wait(lambda: browser.has('Channels…', 'button', exact=True), 10))
    browser.click('Channels…', 'button', exact=True)
    if not wait(lambda: 'Relays (6)' in browser.text(), 5):     # a slow machine: the click came early
        browser.click('Channels…', 'button', exact=True)
    check('the channel editor lists the relays', wait(lambda: 'Relays (6)' in browser.text(), 10), browser.text()[-300:])
    renamed = browser.chrome.js("""(() => { const i = [...document.querySelectorAll('[role=dialog] input')].find(x => x.value === 'TetrAMM power');
        if (!i) return false; i.focus(); i.select(); return true })()""")
    typed = lambda: browser.chrome.js("""[...document.querySelectorAll('[role=dialog] input')]
        .some(x => x.value === 'TetrAMM supply')""") is True
    for _ in range(2):              # the text goes where the focus is: typed again if it went elsewhere
        if renamed and not typed():
            renamed = browser.chrome.js("""(() => { const i = [...document.querySelectorAll('[role=dialog] input')]
                .find(x => x.value === 'TetrAMM power'); if (!i) return false; i.focus(); i.select(); return true })()""")
            if renamed:
                browser.chrome.insert_text('TetrAMM supply')
                wait(typed, 3)
    browser.chrome.js("""(() => { const d = [...document.querySelectorAll('[role=dialog]')].pop();
        const b = d && [...d.querySelectorAll('button')].find(b => b.innerText.trim() === 'Save'); b && b.click() })()""")
    def saved():
        cdaq = [d for d in server.call('GET', '/slow_control/devices', token=admin)[1] if d['label'] == 'cDAQ'][0]
        config = server.call('GET', f"/slow_control/devices/{cdaq['id']}/config", token=admin)[1]['config']
        labels = [o['label'] for o in config['outputs']]
        return 'TetrAMM supply' in labels and len(labels) == 6 and config['supply']
    check('a renamed relay is saved, the rest kept', bool(renamed) and wait(saved, 10),
          (renamed, running(server, admin), browser.text()[-300:]))
    # Read only and back, from the card.
    def read_only():
        cdaq = [d for d in server.call('GET', '/slow_control/devices', token=admin)[1] if d['label'] == 'cDAQ'][0]
        return cdaq.get('read_only')
    for button, want in (('Read only', True), ('Allow commands', False)):
        browser.open('/slow-control', 'Scheme')
        browser.click('Devices', '[role=radio]', exact=True)
        wait(lambda: browser.has(button, 'button', exact=True), 10)
        browser.click(button, 'button', exact=True)
        browser.chrome.js(f"""(() => {{ const d = [...document.querySelectorAll('[role=alertdialog],[role=dialog]')].pop();
            const b = d && [...d.querySelectorAll('button')].find(b => b.innerText.trim() === {json.dumps(button)}); b && b.click() }})()""")
        check(f'"{button}" on the card sets read only to {want}', wait(lambda: read_only() is want, 10), read_only())


def drag_flow(server, browser, admin, check):
    """The scheme editor: a real mouse drag moves the TetrAMM relay; Save keeps it."""
    browser.login(admin)
    browser.open('/slow-control', 'Scheme')
    browser.click('Scheme', '[role=radio]', exact=True)
    browser.click('Edit scheme', 'button', exact=True)
    box = None
    for _ in range(20):
        box = browser.chrome.js("""(() => { const g = [...document.querySelectorAll('svg[aria-label="Scheme editor"] g.cursor-move')]
            .find(x => (x.textContent || '').includes('TetrAMM')); if (!g) return null;
            const r = g.querySelector('rect').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2] })()""")
        if box:
            break
        time.sleep(0.5)
    check('the editor draws the scheme', bool(box))
    if not box:
        return
    x, y = box
    c = browser.chrome
    c.cmd('Input.dispatchMouseEvent', type='mouseMoved', x=x, y=y)
    c.cmd('Input.dispatchMouseEvent', type='mousePressed', x=x, y=y, button='left', clickCount=1)
    for k in range(1, 6):
        c.cmd('Input.dispatchMouseEvent', type='mouseMoved', x=x - 12 * k, y=y + 12 * k, button='left', buttons=1)
    c.cmd('Input.dispatchMouseEvent', type='mouseReleased', x=x - 60, y=y + 60, button='left', clickCount=1)
    check('a dragged item is chosen', wait(lambda: 'relay' in browser.text().lower() and 'Turned' in browser.text(), 5))
    before = [i for i in server.call('GET', '/slow_control/scheme', token=admin)[1]['scheme']['items'] if i.get('reading') == 'tetramm_power'][0]['at']
    browser.click('Save', 'button', exact=True)
    def moved():
        items = server.call('GET', '/slow_control/scheme', token=admin)[1]['scheme']['items']
        at = [i for i in items if i.get('reading') == 'tetramm_power'][0]['at']
        return at[0] < before[0] and at[1] > before[1] and at[0] % 10 == 0 and at[1] % 10 == 0
    check('the drag is saved on the grid', wait(moved, 10))


def monitor_flow(server, browser, tokens, check):
    print('Current monitors', flush=True)
    admin = tokens['admin']
    status, body = server.call('POST', '/current/monitors', {
        'label': 'Collimator', 'module_type': 'rbd9103', 'settings': {'rbd9103_port': '/dev/ttyUSB1'}}, token=admin)
    check('a second current monitor is added', status in (200, 201), (status, body))
    monitor = ((body or {}).get('monitor') or {}).get('id')
    browser.login(tokens['operator'])
    browser.open('/dashboard?tab=overview', 'Other currents')
    check('the Overview lists it with its state',
          wait(lambda: 'Collimator' in browser.text() and 'Reading' in browser.text(), 30))
    status, body = server.call('POST', '/experiment/start_run', token=admin)
    check('a run starts', status == 200, (status, body))
    status, body = server.call('POST', '/current/charge_source', {'id': monitor}, token=admin)
    check('the charge source cannot change during a run', status == 409, (status, body))
    status, body = server.call('POST', '/experiment/stop_run', token=admin)
    check('the run stops', status == 200, (status, body))
    check('no console error with the monitors', not browser.problems(EXPECTED), browser.problems())


def coincidence_histograms_flow(server, browser, tokens, check):
    print('Coincidence spectra on Histograms', flush=True)
    admin = tokens['admin']
    status, cfg = server.call('GET', '/coincidences/config', token=admin)
    gate = {'id': 'e2e', 'name': 'E2E gate', 'enabled': True, 'mode': 'coincidence',
            'channels': [{'board': '0', 'channel': 0}], 'partners': [{'board': '0', 'channel': 1}],
            'min_partners': 1, 'window_ns': 500.0, 'sum': True}
    body = {**{k: v for k, v in (cfg or {}).items() if k != 'revision'}, 'gates': [gate],
            'baseRevision': (cfg or {}).get('revision')}
    status, saved = server.call('PUT', '/coincidences/config', body, token=admin)
    check('a gate is saved', status == 200, (status, saved))
    browser.login(tokens['operator'])
    browser.open('/dashboard?tab=histograms', 'Singles')
    browser.click('Coincidences', selector='[role=radio]', exact=True)
    check('the Coincidences tab shows the gate\'s spectra',
          wait(lambda: 'E2E gate: sum' in browser.text() and 'E2E gate:' in browser.text().replace('E2E gate: sum', ''), 20),
          browser.text()[:400])
    status, roi = server.call('POST', '/histograms/config/histograms/coinc_e2e_sum/rois',
                              {'name': 'Sum ROI', 'low': 0, 'high': 10000}, token=admin)
    check('an ROI is added to the sum spectrum', status == 201, (status, roi))
    check('the card shows it', wait(lambda: 'Sum ROI' in browser.text(), 20))
    status, body = server.call('POST', '/experiment/start_run', token=admin)
    check('a run starts with the gate', status == 200, (status, body))

    def counted():
        rows = (server.call('GET', '/histograms/roi_integrals', token=admin)[1] or {}).get('results', [])
        row = next((r for r in rows if r.get('roiId') == (roi or {}).get('id')), None)
        return row is not None and not row['unread']
    check('its integral is read from the gate', wait(counted, 20))
    server.call('POST', '/experiment/stop_run', token=admin)
    status, body = server.call('PUT', '/coincidences/config',
                               {**{k: v for k, v in (saved or {}).items() if k != 'revision'}, 'gates': [],
                                'baseRevision': (saved or {}).get('revision')}, token=admin)
    check('the gate is removed', status == 200, (status, body))
    browser.open('/dashboard?tab=histograms')
    check('the tab goes with it, the ROI is kept', wait(lambda: not browser.has('Coincidences', selector='[role=radio]', exact=True), 20)
          and any(r['id'] == (roi or {}).get('id') for h in (server.call('GET', '/histograms/config', token=admin)[1] or {}).get('histograms', [])
                  for r in h.get('rois', [])))
    check('no console error with coincidence spectra', not browser.problems(EXPECTED), browser.problems())


def elog_flow(server, browser, tokens, check, scratch):
    print('ELOG import', flush=True)
    path = os.path.join(scratch, 'Physics.zip')
    with open(path, 'wb') as f:
        f.write(elog_zip())
    browser.login(tokens['admin'])
    browser.open('/logbook?tab=exports', 'Import from ELOG')
    browser.chrome.set_files('input[type=file][accept=".zip,.log"]', [path])
    check('the import ends', wait(lambda: (server.call('GET', '/elog/import', token=tokens['admin'])[1] or {})
                                  .get('state') in ('done', 'failed'), 60))
    state = server.call('GET', '/elog/import', token=tokens['admin'])[1]
    check('both entries are imported', state.get('state') == 'done' and state.get('imported') == 2, state)
    check('the page says so', wait(lambda: 'entries imported' in browser.text(), 20))
    check('the Logbook shows them, as a thread', browser.open('/logbook', 'Chiller alarm e2e')
          and wait(lambda: 'Fixed the' in browser.text() or '1 answer' in browser.text()))
    status, body = server.upload('/elog/import', [('files', 'Physics.zip', elog_zip())], tokens['admin'])
    check('a second import is taken', status == 202, (status, body))
    wait(lambda: (server.call('GET', '/elog/import', token=tokens['admin'])[1] or {}).get('state') != 'running', 60)
    state = server.call('GET', '/elog/import', token=tokens['admin'])[1]
    check('a second import doubles nothing', state.get('imported') == 0 and state.get('skipped') == 2, state)
    status, _ = server.upload('/elog/import', [('files', 'Physics.zip', elog_zip())], tokens['operator'])
    check('an operator cannot import', status == 403, status)
    check('no console error in the import', not browser.problems(EXPECTED), browser.problems())


def threshold(server, token):
    """Channel 0's trigger threshold as the board's settings file holds it."""
    status, body = server.call('GET', '/digitizer/0/registers', token=token)
    found = []

    def walk(node):
        if isinstance(node, dict):
            name = str(node.get('name', ''))
            if name.startswith('Trigger Threshold') and node.get('channel') in (0, '0') and 'value_dec' in node:
                found.append(int(node['value_dec']))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(body)
    return found[0] if found else (status, str(body)[:200])


def daq_settings_flow(server, browser, tokens, check):
    print('DAQ settings', flush=True)
    browser.login(tokens['admin'])
    browser.open('/DAQ', 'Trigger')
    selector = 'input[aria-label="Trigger Threshold, channel 0"]'
    field = wait(lambda: browser.chrome.js(f'!!document.querySelector({json.dumps(selector)})'), 30)
    if not check('a threshold field is on the page', field):
        return
    maximum = browser.chrome.js(f'document.querySelector({json.dumps(selector)}).getAttribute("max")')
    browser.fill(selector, '99999')
    check('an out-of-range threshold shows its range',
          wait(lambda: f'0–{maximum}' in browser.text() or '0–16383' in browser.text(), 5), maximum)
    browser.blur()
    check('and it is not kept', wait(lambda: 'not kept' in browser.text(), 5))
    check('the board still holds its threshold', threshold(server, tokens['admin']) == 100,
          threshold(server, tokens['admin']))
    browser.fill(selector, '123')
    browser.blur()
    browser.click('Save 1 change', selector='button')
    check('a threshold in range is saved', wait(lambda: threshold(server, tokens['admin']) == 123, 20),
          threshold(server, tokens['admin']))
    check('no console error in DAQ settings', not browser.problems(EXPECTED), browser.problems())


def phone_flow(server, browser, tokens, check):
    print('Phone width (390 px)', flush=True)
    browser.login(tokens['admin'])
    browser.chrome.size(390, 844)
    for path, text in (('/dashboard?tab=overview', 'Overview'), ('/slow-control', 'Slow control'),
                       ('/settings?view=current', 'Current monitors'), ('/logbook', 'Logbook')):
        browser.open(path, text)
        time.sleep(1.5)   # let the polled cards fill
        over = browser.sideways()
        check(f'{path} does not scroll sideways at 390 px', over is not None and over <= 0, f'{over} px')
    browser.chrome.size(1440, 900)
    check('no console error at phone width', not browser.problems(EXPECTED), browser.problems())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--pages', default=os.path.join(os.path.dirname(SERVER), 'frontend', 'out'),
                        help='the built pages (default: frontend/out)')
    parser.add_argument('--keep', action='store_true', help='keep the scratch directory')
    args = parser.parse_args()
    if not os.path.isfile(os.path.join(args.pages, 'index.html')):
        print(f'No built pages in {args.pages}: run `npm run build:static` in frontend/ first.')
        return 2
    if find_chrome() is None:
        print('No Chrome or Chromium found: install one or set $CHROME.')
        return 2

    started = time.time()
    scratch = tempfile.mkdtemp(prefix='webdaq-e2e.')
    check = Checks(scratch)
    server = browser = None
    try:
        server = Server(args.pages, scratch)
        print(f'Server on {server.base}', flush=True)
        tokens = accounts(server, check)
        browser = Browser(server, free_port())
        check.browser = browser
        for flow in (run_flow, viewer_flow, slow_control_flow, cdaq_flow, monitor_flow, coincidence_histograms_flow,
                     lambda *a: elog_flow(*a, scratch), daq_settings_flow, phone_flow):
            if running(server, tokens['admin']):
                server.call('POST', '/experiment/stop_run', token=tokens['admin'])
            try:
                flow(server, browser, tokens, check)
            except Exception as e:
                check(f'{getattr(flow, "__name__", "a flow")} ran to the end', False,
                      ''.join(traceback.format_exception_only(type(e), e)).strip())
    except Exception as e:
        check('the tests could start', False, ''.join(traceback.format_exception_only(type(e), e)).strip())
    finally:
        if browser is not None:
            browser.close()
        if server is not None:
            server.stop()
    print(f'\n{check.passed} passed, {len(check.failed)} failed in {time.time() - started:.0f} s')
    for failure in check.failed:
        print('  - ' + failure)
        if os.environ.get('GITHUB_ACTIONS'):
            # Annotations can be read without signing in; the log cannot.
            print('::error title=browser check::' + failure[:900].replace('%', '%25').replace('\n', '%0A'))
    if check.failed or args.keep:
        print(f'Kept: {scratch} (server.log, screenshots of failures)')
    else:
        shutil.rmtree(scratch, ignore_errors=True)
    return 1 if check.failed else 0


if __name__ == '__main__':
    sys.exit(main())
