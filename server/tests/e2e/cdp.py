"""
A minimal Chrome DevTools client, standard library only, for the browser
tests (run_browser_tests.py). It starts a headless Chrome, talks to its one
page over the DevTools WebSocket and keeps the console errors it sees.

Chrome is found as $CHROME, else google-chrome, chromium or chromium-browser
on the PATH (GitHub's Ubuntu runners have google-chrome).
"""

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request


def find_chrome():
    for name in (os.environ.get('CHROME'), 'google-chrome', 'google-chrome-stable', 'chromium',
                 'chromium-browser'):
        if name and shutil.which(name):
            return shutil.which(name)
    return None


class Chrome:
    def __init__(self, port, size=(1440, 900)):
        binary = find_chrome()
        if binary is None:
            raise RuntimeError('No Chrome or Chromium found: set $CHROME.')
        self.profile = tempfile.mkdtemp(prefix='webdaq-e2e-chrome.')
        self.process = subprocess.Popen(
            [binary, '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
             f'--remote-debugging-port={port}', f'--user-data-dir={self.profile}',
             f'--window-size={size[0]},{size[1]}', '--no-first-run', '--disable-background-networking',
             'about:blank'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        page = None
        for _ in range(120):
            try:
                pages = json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/json', timeout=2))
                page = next(p for p in pages if p['type'] == 'page')
                break
            except Exception:
                time.sleep(0.5)
        if page is None:
            self.close()
            raise RuntimeError('Chrome did not start.')
        path = page['webSocketDebuggerUrl'].split(f':{port}', 1)[1]
        self.sock = socket.create_connection(('127.0.0.1', port))
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f'GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n'
                           f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n'
                           f'Sec-WebSocket-Version: 13\r\n\r\n').encode())
        buf = b''
        while b'\r\n\r\n' not in buf:
            buf += self.sock.recv(4096)
        self.buf = buf.split(b'\r\n\r\n', 1)[1]
        self.id = 0
        self.events = []
        for domain in ('Runtime', 'Page', 'Log', 'DOM'):
            self.cmd(domain + '.enable')
        self.size(*size)

    # ── WebSocket framing ───────────────────────────────────────────────────
    def _send(self, text):
        data = text.encode()
        mask = os.urandom(4)
        n = len(data)
        if n < 126:
            head = b'\x81' + bytes([0x80 | n])
        elif n < 65536:
            head = b'\x81' + bytes([0x80 | 126]) + struct.pack('>H', n)
        else:
            head = b'\x81' + bytes([0x80 | 127]) + struct.pack('>Q', n)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _need(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError('Chrome closed the connection')
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _recv(self):
        text = b''
        while True:
            head = self._need(2)
            fin, op, n = head[0] & 0x80, head[0] & 0x0f, head[1] & 0x7f
            if n == 126:
                n = struct.unpack('>H', self._need(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', self._need(8))[0]
            data = self._need(n)
            if op in (0, 1):
                text += data
            if fin and op in (0, 1):
                return json.loads(text)

    def cmd(self, method, **params):
        self.id += 1
        mine = self.id
        self._send(json.dumps({'id': mine, 'method': method, 'params': params}))
        while True:
            message = self._recv()
            if message.get('id') == mine:
                return message.get('result', message)
            self.events.append(message)

    # ── What the tests use ──────────────────────────────────────────────────
    def size(self, width, height):
        self.cmd('Emulation.setDeviceMetricsOverride', width=width, height=height,
                 deviceScaleFactor=1, mobile=False)

    def js(self, expression):
        result = self.cmd('Runtime.evaluate', expression=expression, awaitPromise=True, returnByValue=True)
        if 'exceptionDetails' in result:
            raise RuntimeError('JavaScript failed: ' + json.dumps(result['exceptionDetails'])[:400])
        return result.get('result', {}).get('value')

    def go(self, url):
        self.cmd('Page.navigate', url=url)

    def set_files(self, selector, paths):
        root = self.cmd('DOM.getDocument', depth=1)['root']['nodeId']
        node = self.cmd('DOM.querySelector', nodeId=root, selector=selector).get('nodeId')
        if not node:
            raise RuntimeError(f'No {selector} on the page')
        self.cmd('DOM.setFileInputFiles', nodeId=node, files=list(paths))

    def click_at(self, x, y):
        for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
            self.cmd('Input.dispatchMouseEvent', type=kind, x=x, y=y, button='left', clickCount=1)

    def insert_text(self, text):
        self.cmd('Input.insertText', text=text)

    def key(self, key, code=None, keycode=0):
        for kind in ('keyDown', 'keyUp'):
            self.cmd('Input.dispatchKeyEvent', type=kind, key=key, code=code or key,
                     windowsVirtualKeyCode=keycode)

    def screenshot(self, path):
        data = self.cmd('Page.captureScreenshot', format='png')
        with open(path, 'wb') as f:
            f.write(base64.b64decode(data['data']))

    def problems(self):
        """Console errors and uncaught exceptions since the last call."""
        try:
            self.cmd('Runtime.evaluate', expression='0')   # collect what is queued
        except Exception:
            pass
        out = []
        for event in self.events:
            method, params = event.get('method'), event.get('params', {})
            if method == 'Runtime.exceptionThrown':
                details = params.get('exceptionDetails', {})
                out.append('exception: ' + (details.get('exception', {}).get('description')
                                            or details.get('text', ''))[:300])
            elif method == 'Runtime.consoleAPICalled' and params.get('type') == 'error':
                out.append('console.error: ' + ' '.join(
                    str(a.get('value', a.get('description', '')))[:200] for a in params.get('args', [])))
            elif method == 'Log.entryAdded' and params.get('entry', {}).get('level') == 'error':
                entry = params['entry']
                out.append('log: ' + entry.get('text', '')[:200] + ' ' + entry.get('url', ''))
        self.events = []
        return out

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass
        try:
            self.process.terminate()
            self.process.wait(timeout=10)
        except Exception:
            try:
                self.process.kill()
            except Exception:
                pass
        shutil.rmtree(getattr(self, 'profile', ''), ignore_errors=True)
