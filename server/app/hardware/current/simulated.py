"""
The simulated current module of demo mode.

Written as any laboratory's own module is (doc/hardware-plugins.md,
doc/examples/current_module_example.py), and offered only while the
experiment is in demo mode (registry.py). It reads the same simulated beam
the simulated boards count with (services/demo_source.py), so the current
plot, the charge of a run and the count rates agree with each other.

Its readings are not sent to the monitoring server: a laboratory's Graphite
must not receive a beam that never existed.
"""

import random

from .base import CurrentModule, SettingField


class SimulatedBeamCurrent(CurrentModule):
    key = 'simulated'
    label = 'Simulated beam current'
    description = 'Simulated beam current (demo mode: no instrument)'
    single_channel = True
    sample_interval_s = 0.2
    # Only offered in demo mode (see registry.get).
    demo_only = True

    settings_schema = [
        SettingField('beam_current', 'Beam current', 'number', default=10.0, unit='µA',
                     minimum=0, maximum=1000,
                     help='The mean of the simulated beam. The count rates of the simulated '
                          'board follow it.'),
    ]

    def connect(self):
        self._apply()

    def settings_changed(self, changed):
        self._apply()

    def _apply(self):
        from ...services import demo_source
        demo_source.set_mean_current(self.settings['beam_current'])

    def read(self):
        from ...services import demo_source
        # The picoammeter's own noise, on top of what the beam does.
        return demo_source.beam_current() * (1.0 + random.gauss(0.0, 0.004))
