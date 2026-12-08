"""
The simulated current modules: the beam of demo mode, and the picoammeter of
test mode (TEST_FLAG).

The demo one:

Written as any laboratory's own module is (doc/hardware-plugins.md,
doc/examples/current_module_example.py), and offered only while the
experiment is in demo mode (registry.py). It reads the same simulated beam
the simulated boards count with (services/demo_source.py), so the current
plot, the charge of a run and the count rates agree with each other.

Its readings are not sent to the monitoring server: a laboratory's Graphite
must not receive a beam that never existed.

The test-mode one stands in for the TetrAMM or the RBD 9103 when TEST_FLAG is
set, so the current readout, the accumulated charge and the run's current.txt
work without a picoammeter. The signal is beam-like rather than random: a slow
decay with ripple, drift and the occasional dip.
"""

import logging
import math
import random
import time

from .base import CurrentModule, SettingField

logger = logging.getLogger(__name__)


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


class TestPicoammeter(CurrentModule):
    """A synthetic picoammeter (test mode). `single_channel` gives the RBD
    9103 shape (one current) rather than the TetrAMM's four channels."""

    key = 'tetramm'
    label = 'Simulated picoammeter'
    sample_interval_s = 0.1   # 10 Hz, comparable to the hardware's logging rate

    def __init__(self, channels: int = 4, single_channel: bool = False, base_current_uA: float = 12.0):
        self.single_channel = single_channel
        self.channels = channels
        super().__init__()
        self.base_current = base_current_uA
        self._t0 = time.time()
        logger.info(f"Simulated current module active "
                    f"({'RBD 9103, 1 channel' if single_channel else f'TetrAMM, {self.channels} channels'})")

    def connect(self) -> None:
        self._t0 = time.time()

    def read(self) -> list:
        """One reading per channel, in µA."""
        t = time.time() - self._t0
        # Slow exponential decay of the source, a little drift, mains-ish ripple.
        decay = math.exp(-t / 900.0)
        drift = 1.0 + 0.03 * math.sin(t / 120.0)
        ripple = 0.25 * math.sin(t * 2.0) + 0.10 * math.sin(t * 7.3)
        noise = random.gauss(0.0, 0.05)

        beam = self.base_current * decay * drift + ripple + noise
        # Occasional short dips, as when the beam trips.
        if int(t / 37.0) % 11 == 10 and (t % 37.0) < 2.0:
            beam *= 0.15
        beam = max(beam, 0.0)

        if self.single_channel:
            return [beam]
        # Channel 0 is the beam; 1 and 2 are collimator-like fractions; 3 idles.
        return [
            beam,
            beam * 0.10 + random.gauss(0.0, 0.01),
            beam * 0.02 + random.gauss(0.0, 0.005),
            max(random.gauss(0.001, 0.0005), 0.0),
        ][:self.channels]

    def __getattr__(self, name: str):
        """Accept the hardware setters a route calls on the device it thinks
        it has (set_ip, set_range, …) as no-ops."""
        if name.startswith("set_") or name.startswith("get_"):
            def _noop(*args, **kwargs):
                logger.debug(f"Simulated current module: ignoring {name}{args}")
                return 0
            return _noop
        raise AttributeError(name)
