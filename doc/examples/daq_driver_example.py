"""
An example digitizer driver: list-mode events from a text file or a TCP socket.

It needs no hardware, so anyone can try it:

    python daq_driver_example.py make events.txt      # write a file of events

then install this file under Settings → Digitizer drivers (or copy it to
<installation directory>/plugins/daq/), add a board of "Example list-mode
reader" on the Boards page with the path of events.txt, and start a run.
Replace probe(), connect(), read() and disconnect() with your digitizer's and
you have a driver; doc/hardware-plugins.md explains the rest.

The events it reads are lines of text, one event per line:

    <channel> <energy>                  or
    <timestamp in ns> <channel> <energy>

from a file (replayed at a chosen rate) or from a TCP server that sends such
lines (try: `python daq_driver_example.py serve 5005 events.txt`).
"""

import os
import socket
import sys
import time

try:
    from app.boards.drivers import Capabilities, EventDriver, SettingField
except ImportError:
    # Run by itself, outside the server: only "make" and "serve" at the end of
    # this file are used then, and they need nothing of WebDAQ.
    if __name__ != '__main__':
        raise
    EventDriver = object
    Capabilities = SettingField = lambda *args, **kwargs: None


class ExampleListModeReader(EventDriver):
    # What conf/settings.json calls this driver. Lower case, never changed
    # once experiments use it.
    key = 'example_listmode'
    # What the pages call it, and one line for the list of drivers.
    label = 'Example list-mode reader'
    description = 'Example: list-mode events from a text file or a TCP socket'
    # Recorded with every run taken through this driver. Raise it when the
    # data it produces change meaning.
    version = '1.0'

    # The energy axis: 0 .. energy_bins - 1 ADC channels.
    energy_bins = 4096
    # Channels of a board when probe() does not say.
    default_channels = 2

    # What it offers. The pages show only what is there: this driver has
    # energy spectra, rates and list-mode files (the defaults), no waveforms,
    # and its settings can be changed while a run is going.
    capabilities = Capabilities(online_settings=True)

    # How a board is reached: asked in the "add a board" form.
    connection_schema = [
        SettingField('source', 'Read from', 'choice', default='file', choices=('file', 'tcp'),
                     help='A text file on the server, or a TCP server sending lines.'),
        SettingField('path', 'File', 'text', default='events.txt',
                     help='For "file": the path of the events file on the DAQ computer.'),
        SettingField('host', 'Host', 'text', default='127.0.0.1', help='For "tcp".'),
        SettingField('port', 'Port', 'number', default=5005, minimum=1, maximum=65535, help='For "tcp".'),
    ]
    # One value per board, and one per channel: the board's settings page is
    # drawn from these two lists, under the headings given as `group`.
    board_schema = [
        SettingField('replay_rate', 'Replay rate', 'number', default=500, unit='events/s',
                     minimum=1, maximum=100000, group='Replay',
                     help='How fast a file is read. Not used for a TCP source.'),
        SettingField('loop', 'Start again at the end of the file', 'boolean', default=True, group='Replay'),
    ]
    channel_schema = [
        SettingField('threshold', 'Threshold', 'number', default=0, unit='ADC channels',
                     minimum=0, maximum=4095, help='Events below it are dropped.'),
    ]

    # ── finding the device ───────────────────────────────────────────────────

    def probe(self, board):
        # "Is it there, and what is it?" Called from a web request when a
        # board is added and when the pages ask whether it is connected: answer
        # within probe_timeout_s (5 s), and RAISE when nothing is there — the
        # message is shown to the operator. board['connection'] holds the
        # values of connection_schema, already checked.
        where = board['connection']
        if where['source'] == 'file':
            if not os.path.isfile(where['path']):
                raise FileNotFoundError(f"there is no file {where['path']} on the DAQ computer")
            return {'model': 'ListFile', 'channels': 2, 'serial': os.path.basename(where['path'])}
        with socket.create_connection((where['host'], int(where['port'])), timeout=2):
            pass
        return {'model': 'ListSocket', 'channels': 2, 'serial': f"{where['host']}:{int(where['port'])}"}

    # ── a run ────────────────────────────────────────────────────────────────
    # The base class runs one thread per board and calls these from it:
    # connect() once, then read() over and over, then disconnect().

    def connect(self, board):
        # Open the device for a run. Raise if it cannot be opened: at a start
        # the run is refused with the message; after a fault the base class
        # tries again every few seconds.
        where = board['connection']
        state = {'pass': 0, 'last_stamp': 0, 'offset': 0, 'pending': b''}
        if where['source'] == 'file':
            state['file'] = open(where['path'], 'r', encoding='utf-8')
        else:
            state['socket'] = socket.create_connection((where['host'], int(where['port'])), timeout=2)
            state['socket'].settimeout(0.5)     # read() must not wait long (see there)
        self._open = getattr(self, '_open', {})
        self._open[board['id']] = state

    def read(self, board):
        # The next events, as rows of (timestamp in ns, channel, energy), or
        # None when there are none yet. This is the only place that may wait
        # for the device — but for a second at most, or a Stop would hang.
        # Raising means the device failed: the board is flagged on the pages
        # (and the board-failure alert is raised), it is closed, and connect()
        # is tried again every few seconds.
        state = self._open[board['id']]
        settings = self.settings_of(board)       # {'board': {...}, 'channels': [{...}, ...]}
        if 'socket' in state:
            lines = self._lines_from_socket(state)
        else:
            lines = self._lines_from_file(state, settings['board'])
        events = []
        for line in lines:
            numbers = line.split()
            if len(numbers) == 3:
                stamp, channel, energy = int(numbers[0]), int(numbers[1]), int(numbers[2])
                stamp += state['offset']                 # a looped file keeps counting up
            elif len(numbers) == 2:
                channel, energy = int(numbers[0]), int(numbers[1])
                stamp = self.run_elapsed_ns()            # no clock in the data: ours
            else:
                continue                                 # an empty or a comment line
            state['last_stamp'] = max(state['last_stamp'], stamp)
            if 0 <= channel < len(settings['channels']) and \
                    energy >= settings['channels'][channel]['threshold']:
                events.append((stamp, channel, energy))
        return events or None

    def _lines_from_file(self, state, board_settings):
        # A tenth of a second's worth of lines, then a pause of that length:
        # self.wait() sleeps, but wakes at once when the run is stopped.
        count = max(1, int(board_settings['replay_rate'] / 10))
        lines = []
        for _ in range(count):
            line = state['file'].readline()
            if not line:                                 # the end of the file
                if not board_settings['loop']:
                    break
                state['file'].seek(0)
                state['offset'] = state['last_stamp'] + 1
                continue
            lines.append(line)
        self.wait(0.1)
        return lines

    def _lines_from_socket(self, state):
        try:
            data = state['socket'].recv(65536)
        except socket.timeout:
            return []                                    # nothing new this time
        if not data:
            raise ConnectionError('the server closed the connection')
        *lines, state['pending'] = (state['pending'] + data).split(b'\n')
        return [line.decode('ascii', 'replace') for line in lines]

    def disconnect(self, board):
        # Let go of the device. Also called after a failed read, and possibly
        # twice: it must not mind a device that is already closed.
        state = getattr(self, '_open', {}).pop(board['id'], None) or {}
        for handle in (state.get('file'), state.get('socket')):
            if handle is not None:
                handle.close()

    # Not needed here, because read() looks at the settings every time. A
    # driver that has to program its device when a setting changes does it in
    #
    # def settings_changed(self, board, settings):
    #     self.device_of(board).set_threshold(...)
    #
    # which is called between runs, and during one because this driver says
    # capabilities.online_settings.


# ── helpers to try it without hardware (not part of the driver) ──────────────

def write_example_file(path, events=20000, seed=1):
    """A file of events: two channels, each a peak on a falling background."""
    import random
    rng = random.Random(seed)
    stamp = 0
    with open(path, 'w', encoding='utf-8') as f:
        for _ in range(events):
            stamp += int(rng.expovariate(1 / 2e6))       # about 500 events per second
            channel = rng.randrange(2)
            if rng.random() < 0.4:
                energy = rng.gauss(1200 if channel == 0 else 2400, 12 if channel == 0 else 60)
            else:
                energy = rng.expovariate(1 / 600.0)
            f.write(f'{stamp} {channel} {min(4095, max(1, int(energy)))}\n')


def serve(port, path, rate=500):
    """Send the lines of a file to whoever connects, over and over."""
    with socket.create_server(('127.0.0.1', int(port))) as server:
        print(f'sending {path} on port {port}; Ctrl-C to stop')
        while True:
            client, _ = server.accept()
            try:
                while True:
                    with open(path, 'rb') as f:
                        for line in f:
                            client.sendall(b' '.join(line.split()[-2:]) + b'\n')   # channel, energy
                            time.sleep(1 / rate)
            except OSError:
                client.close()


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'make':
        write_example_file(sys.argv[2])
        print(f'wrote {sys.argv[2]}')
    elif len(sys.argv) == 4 and sys.argv[1] == 'serve':
        serve(sys.argv[2], sys.argv[3])
    else:
        print(__doc__)
