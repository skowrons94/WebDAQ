"""
An example current module: a simulated picoammeter.

Copy this file to <installation directory>/plugins/current/ (by default
server/instance/plugins/current/), restart the server, and "Example
picoammeter" appears under Settings → Current module. Replace the three
methods with your instrument's and you have a driver; doc/hardware-plugins.md
explains the rest.
"""

import math
import time

from app.hardware.current import CurrentModule, SettingField


class ExamplePicoammeter(CurrentModule):
    # What conf/current.json calls this module. Lower case, never changed
    # once experiments use it.
    key = 'example'
    # What the pages call it, and one line for the list of modules.
    label = 'Example picoammeter'
    description = 'Example picoammeter (simulated, one channel)'

    # One current, not a set of channels: read() returns a number. For a
    # multi-channel instrument set single_channel = False and channels = N,
    # and return a list of N numbers.
    single_channel = True

    # Seconds between two calls of read().
    sample_interval_s = 0.2

    # The settings the operator can change. The Settings page draws this list
    # and the server checks what is entered against it (type, limits, choices)
    # before this class ever sees a value.
    settings_schema = [
        SettingField('beam_current', 'Simulated current', 'number', default=10.0, unit='µA',
                     minimum=0, maximum=1000, help='The mean of the simulated beam.'),
        SettingField('ripple', 'Ripple', 'choice', default='small', choices=('none', 'small', 'large'),
                     help='How much the reading moves around the mean.'),
        SettingField('address', 'Address', 'text', default='simulated',
                     help='Where a real instrument would be found (unused here).'),
        SettingField('fail', 'Pretend the instrument is off', 'boolean', default=False,
                     help='To see what a missing instrument looks like on the pages.'),
    ]

    def connect(self):
        # Open the device here: a socket, a serial port, a VISA resource. The
        # settings are in self.settings, already checked. Raise if it cannot be
        # opened — the message is shown on the page ("last error") and the
        # server tries again every few seconds; it never stops because of it.
        if self.settings['fail']:
            raise ConnectionError(f"no instrument answers at {self.settings['address']}")
        self._opened_at = time.time()

    def read(self):
        # One reading, in µA. Called every sample_interval_s by a thread the
        # base class runs. Everything else follows from the value returned
        # here: the plots, the accumulated charge of the run, the run's
        # current.txt. Raising means the device failed: it is closed and
        # connected again. Returning None means "nothing new this time".
        if self.settings['fail']:
            raise ConnectionError('the instrument stopped answering')
        swing = {'none': 0.0, 'small': 0.02, 'large': 0.2}[self.settings['ripple']]
        phase = (time.time() - self._opened_at) * 2.0
        return self.settings['beam_current'] * (1.0 + swing * math.sin(phase))

    def close(self):
        # Let go of the device. Also called after a failed read, and possibly
        # twice: it must not mind a device that is already closed.
        self._opened_at = None

    # Not needed here, because read() looks at self.settings every time. An
    # instrument whose address is a setting reconnects when it changes:
    #
    # def settings_changed(self, changed):
    #     if 'address' in changed:
    #         self.reset()
