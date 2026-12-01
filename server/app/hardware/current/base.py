"""
What a current module is: the instrument that measures the beam current.

The routes (routes/current.py), the alert watcher and the run bookkeeping all
talk to "the controller" without knowing which instrument it is. This is what
they call on it, collected from the modules that exist (TetrAMM, RBD 9103, the
monitored Graphite value, the simulated one, "none"):

    lifecycle   initialize()  stop_acquisition()  disconnect()  reset()
                is_connected()  check_thread()  is_acquiring  acquisition_thread
    readout     get_data()        the reading now, µA
                get_data_array()  the last 100 readings
                get_history(since, max_points)   [[unix time, µA], ...] of the
                                  charge channel, oldest first
                acquisition_interval             seconds between readings
    charge      reset_accumulated_charge()  set_accumulating(bool)
                is_accumulating()  get_accumulated_charge()      this run, µC
                get/set_total_accumulated_charge()               lifetime, µC
                get_charge_channel()  uncovered_s
    run log     set_save_data(on, folder)   writes <folder>/current.txt
    settings    settings (a dict)  get_setting(name)  set_setting(name, value)
    diagnosis   last_error  max_sample_age()

The one difference between modules is the SHAPE of a reading. A single-channel
module answers get_data() with a number and get_data_array() with an array; a
multi-channel one (the TetrAMM) answers both with a dict keyed by the channel
number as a string ("0", "1", ...). `single_channel` says which.

`CurrentModule` implements all of the above. An instrument fills in three
methods —

    connect()   open the device (raise if it cannot be opened)
    read()      one reading in µA (a number, or one per channel)
    close()     let go of the device

— and inherits the sampling thread, the reconnection after a fault, the
history, the charge integration, the run's current.txt and the push to
Graphite. An instrument that streams by itself overrides acquire() instead of
read() and hands over each reading with add_sample().

The built-in controllers predate this class and are not derived from it: they
take data at a running laboratory and were left exactly as they are. They are
listed next to the plug-ins by the registry (hardware/current/registry.py).
"""

import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from ...utils.carbon import CarbonPusher

logger = logging.getLogger(__name__)

BUFFER_SAMPLES = 100        # what get_data_array() returns, as every module does
HISTORY_SAMPLES = 100000    # timestamped readings kept for the plots

# The longest a reading is taken to hold for (s): past it the instrument is
# considered silent and that time is not counted as charge. The same limit is
# applied to current.txt on the Data page (services/run_data.py), so the charge
# shown during a run and the one computed from its log agree. An instrument
# read less often than this gets five of its own intervals instead.
MAX_GAP_S = 10.0

# A device that failed is tried again this often, not on every sample: a
# powered-off instrument must not cost a connect timeout per reading.
RECONNECT_EVERY_S = 5.0

MAX_CHANNELS = 16
MAX_TEXT = 200

FIELD_TYPES = ('number', 'text', 'choice', 'boolean')


class SettingError(ValueError):
    """A setting was refused; the message is for the person at the screen."""


@dataclass(frozen=True)
class SettingField:
    """
    One setting of a module, described well enough for the Settings page to
    draw it and for the server to check what comes back.

        key      what the module calls it (self.settings[key])
        label    what people call it
        type     number | text | choice | boolean
        default  the value before anyone sets one
        unit     for a number (V, s, ...), shown next to the label
        help     one sentence under the field
        choices  for a choice
        minimum, maximum   for a number
        group    a heading the field is drawn under, for a long list (the
                 settings of a digitizer); fields without one come first
    """
    key: str
    label: str
    type: str = 'text'
    default: Any = None
    unit: str = ''
    help: str = ''
    choices: Tuple[str, ...] = ()
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    group: str = ''

    def __post_init__(self):
        # A wrong definition is the author's mistake: said at once, when the
        # plug-in is loaded, rather than when somebody opens the page.
        if not isinstance(self.key, str) or not self.key.isidentifier():
            raise ValueError(f'a setting key must be a plain name, not {self.key!r}')
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError(f'setting {self.key!r} needs a label')
        if self.type not in FIELD_TYPES:
            raise ValueError(f'setting {self.key!r}: type must be one of {", ".join(FIELD_TYPES)}')
        object.__setattr__(self, 'choices', tuple(str(c) for c in (self.choices or ())))
        if self.type == 'choice' and not self.choices:
            raise ValueError(f'setting {self.key!r} is a choice with nothing to choose from')
        if self.default is None:
            object.__setattr__(self, 'default', {
                'number': 0.0, 'text': '', 'boolean': False,
                'choice': self.choices[0] if self.choices else '',
            }[self.type])
        try:
            object.__setattr__(self, 'default', self.clean(self.default))
        except SettingError as e:
            raise ValueError(f'the default of setting {self.key!r} is not a value it accepts: {e}')

    def clean(self, value: Any) -> Any:
        """The value as the module will see it, or SettingError saying why not."""
        if self.type == 'boolean':
            if isinstance(value, bool):
                return value
            raise SettingError(f'{self.label} is either on or off.')
        if self.type == 'number':
            if isinstance(value, bool):
                raise SettingError(f'{self.label} must be a number.')
            if isinstance(value, str):
                try:
                    value = float(value.strip().replace(',', '.'))
                except ValueError:
                    raise SettingError(f'{self.label} must be a number.')
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise SettingError(f'{self.label} must be a number.')
            unit = f' {self.unit}' if self.unit else ''
            if self.minimum is not None and value < self.minimum:
                raise SettingError(f'{self.label} cannot be below {self.minimum:g}{unit}.')
            if self.maximum is not None and value > self.maximum:
                raise SettingError(f'{self.label} cannot be above {self.maximum:g}{unit}.')
            return value
        if self.type == 'choice':
            # Compared as text: a page sends "2" for the channel a file holds as 2.
            if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value) in self.choices:
                return str(value)
            raise SettingError(f'{self.label} must be one of: {", ".join(self.choices)}.')
        if not isinstance(value, str):
            raise SettingError(f'{self.label} must be text.')
        value = value.strip()
        if len(value) > MAX_TEXT:
            raise SettingError(f'{self.label} is longer than {MAX_TEXT} characters.')
        return value

    def to_dict(self) -> Dict[str, Any]:
        described = {'key': self.key, 'label': self.label, 'type': self.type,
                     'default': self.default, 'unit': self.unit, 'help': self.help}
        if self.type == 'choice':
            described['choices'] = list(self.choices)
        if self.minimum is not None:
            described['minimum'] = self.minimum
        if self.maximum is not None:
            described['maximum'] = self.maximum
        if self.group:
            described['group'] = self.group
        return described


def default_settings(schema: Sequence[SettingField]) -> Dict[str, Any]:
    return {field.key: field.default for field in schema}


def stored_settings(schema: Sequence[SettingField], stored: Any) -> Dict[str, Any]:
    """
    A module's settings as read back from a file: the defaults, with every
    stored value that is still acceptable on top.

    A file is edited by hand, or was written for an older version of the
    plug-in. A value that no longer fits is dropped for its default rather than
    stopping the module from loading; a key the module no longer has is ignored.
    """
    values = default_settings(schema)
    if isinstance(stored, dict):
        for field in schema:
            if field.key in stored:
                try:
                    values[field.key] = field.clean(stored[field.key])
                except SettingError as e:
                    logger.warning(f'Stored setting {field.key!r} ignored: {e}')
    return values


def changed_settings(schema: Sequence[SettingField], current: Dict[str, Any], changes: Any) -> Dict[str, Any]:
    """
    The settings after `changes` (what a page sent) are applied to `current`.

    All or nothing: one refused value refuses the request, so a module is never
    left half reconfigured. A key the module does not have is refused too — it
    is a typing mistake or a page written for another module, and accepting it
    silently would look like a setting that does nothing.
    """
    if not isinstance(changes, dict):
        raise SettingError('The settings must be given as names and values.')
    fields = {field.key: field for field in schema}
    unknown = sorted(str(key) for key in changes if key not in fields)
    if unknown:
        raise SettingError(f'This module has no setting called {", ".join(unknown[:5])}.')
    values = dict(current)
    for key, value in changes.items():
        values[key] = fields[key].clean(value)
    return values


Reading = Union[float, int, Sequence[float]]


class CurrentModule:
    """
    Base class of a current-module plug-in. See the module text above and
    doc/hardware-plugins.md; doc/examples/current_module_example.py is a
    complete one.

    Everything is in µA and seconds; the charge is in µC.
    """

    # ── what a plug-in declares ──────────────────────────────────────────────
    key = ''                 # what conf/current.json calls it: lower case, no spaces
    label = ''               # what the pages call it
    description = ''         # one line for the list of modules
    single_channel = True    # one current (a number) or a set of channels (a dict)
    channels = 1             # how many, for a multi-channel module
    settings_schema: Sequence[SettingField] = ()
    sample_interval_s = 1.0  # how often read() is called
    # Readings are also sent to Graphite under this name when it is set
    # ("<name>.ch<N>" per channel for a multi-channel module), which lets the
    # plot of a long run reach back further than the memory kept here.
    graphite_metric = ''

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.settings: Dict[str, Any] = stored_settings(self.settings_schema, settings)
        self.channels = 1 if self.single_channel else max(1, min(MAX_CHANNELS, int(self.channels)))
        self.logger = logging.getLogger(f'{__name__}.{self.key or type(self).__name__}')

        self.is_acquiring = False
        self.last_error: Optional[str] = None
        self._connected = False
        self._fault_reported = False

        # One lock for the readings and the charge: both are written by the
        # sampling thread and read by web requests.
        self._lock = threading.RLock()
        self._latest = [0.0] * self.channels
        self._buffers = [deque([0.0] * BUFFER_SAMPLES, maxlen=BUFFER_SAMPLES)
                         for _ in range(self.channels)]
        self._history_times: deque = deque(maxlen=HISTORY_SAMPLES)
        self._history_values = [deque(maxlen=HISTORY_SAMPLES) for _ in range(self.channels)]
        self._charge_channel = 0

        self._accumulated_charge = 0.0      # this run; zeroed when a run starts
        self._total_accumulated = 0.0       # lifetime: what the target has taken
        self._accumulating = False          # True while a run is in progress
        self._run_from = 0.0                # when the run's charge starts counting
        self._last_time: Optional[float] = None    # last reading integrated
        self._last_value: Optional[float] = None
        self.uncovered_s = 0.0              # run time with no reading to integrate

        self.save_data = False
        self.save_folder = ''
        self.run_start_time: Optional[float] = None
        self._log_failed = False

        self._life_lock = threading.Lock()  # initialize/disconnect, one at a time
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

        # Where to push, asked on every sample: routes/current.py points it at
        # the one Graphite server of Settings → Monitoring.
        self.carbon_target: Optional[Callable[[], Tuple[str, int]]] = None
        self._carbon = CarbonPusher(self.key or 'current-plugin')

    # ── what a plug-in writes ────────────────────────────────────────────────

    def connect(self) -> None:
        """Open the device. Raise (anything) if it cannot be opened: the
        message is shown on the page and the attempt is repeated every few
        seconds. An instrument with nothing to open leaves this as it is."""

    def read(self) -> Optional[Reading]:
        """One reading, in µA: a number, or one number per channel for a
        multi-channel module. None means "nothing new this time". Raising means
        the device has failed: it is closed and connected again."""
        raise NotImplementedError

    def close(self) -> None:
        """Let go of the device. Called on disconnect and after a fault; must
        not mind being called twice, or on a device that never opened."""

    def settings_changed(self, changed: Dict[str, Any]) -> None:
        """Called after the operator saved settings; `changed` holds the ones
        that are different now and self.settings already has the new values. A
        module that reads self.settings each time needs nothing here; one whose
        address changed calls self.reset() to connect again."""

    def acquire(self) -> None:
        """
        The sampling loop, run in the module's own thread.

        The default calls read() every sample_interval_s and reconnects after a
        fault. An instrument that streams readings by itself overrides this:
        loop until self.stopping(), call self.add_sample() for each reading,
        and use self.wait() rather than time.sleep() so a stop is not held up.
        """
        retry_at = 0.0
        while not self.stopping():
            started = time.monotonic()
            if not self._connected and time.time() >= retry_at:
                self._open()
                retry_at = time.time() + RECONNECT_EVERY_S
            if self._connected:
                try:
                    reading = self.read()
                    if reading is not None:
                        self.add_sample(reading)
                    self._recovered()
                except Exception as e:
                    self._fault(e)
                    retry_at = time.time() + RECONNECT_EVERY_S
            if self.wait(max(0.01, self.acquisition_interval - (time.monotonic() - started))):
                break

    # ── for a plug-in's own loop ─────────────────────────────────────────────

    def stopping(self) -> bool:
        """Whether the sampling thread asking this should end. A thread that was
        given up on (its read() blocked through a disconnect) and wakes up later
        is told to end too, so two never sample side by side."""
        return threading.current_thread() is not self._thread or self._stop.is_set()

    def wait(self, seconds: float) -> bool:
        """Sleep, but wake at once on a stop. True when it is time to end."""
        if threading.current_thread() is not self._thread:
            return True
        return self._stop.wait(max(0.0, float(seconds)))

    def add_sample(self, reading: Reading, timestamp: Optional[float] = None) -> None:
        """
        Take one reading (µA): into the history, the charge, the run's log and
        Graphite. `timestamp` is when it was measured (unix seconds), for an
        instrument that says so; otherwise now.
        """
        values = self._as_channels(reading)
        if values is None:
            return
        now = float(timestamp) if timestamp is not None else time.time()

        # A reading is the proof that the instrument works again.
        self._recovered()
        with self._lock:
            self._latest = values
            self._history_times.append(now)
            for channel, value in enumerate(values):
                self._buffers[channel].append(value)
                self._history_values[channel].append(value)
            self._integrate(now, values[self._charge_index()])
            log_to = (self.save_folder, self.run_start_time) if (
                self.save_data and self.run_start_time is not None) else None

        # The file and the network are slow and can fail: not under the lock
        # that every page reading the current waits on.
        if log_to:
            self._append_to_log(log_to[0], now - log_to[1], values)
        self._push(values, now)

    # ── lifecycle (inherited) ────────────────────────────────────────────────

    def initialize(self) -> None:
        """Connect and start sampling. Never raises: a device that is not there
        is reported by is_connected() and last_error, and tried again."""
        with self._life_lock:
            if self._thread is not None and self._thread.is_alive():
                self.is_acquiring = True
                return
            self._stop = threading.Event()
            self._open()
            self._thread = threading.Thread(
                target=self._run, name=f'current-{self.key or "plugin"}', daemon=True)
            self.is_acquiring = True
            self._thread.start()

    def stop_acquisition(self) -> None:
        """Stop sampling; the device stays open until disconnect()."""
        with self._life_lock:
            self._end_thread()

    def disconnect(self) -> None:
        with self._life_lock:
            self._end_thread()
            self._close()

    def reset(self) -> None:
        self.disconnect()
        self.initialize()

    def is_connected(self) -> bool:
        return self._connected

    def port_exists(self) -> bool:
        return True

    def check_thread(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    @property
    def acquisition_thread(self) -> Optional[threading.Thread]:
        """The sampling thread, under the name the built-in drivers use (the
        module status reports whether it is alive)."""
        return self._thread

    @property
    def acquisition_interval(self) -> float:
        try:
            return max(0.01, float(self.sample_interval_s))
        except (TypeError, ValueError):
            return 1.0

    def max_sample_age(self) -> float:
        """How old the newest reading may be and still count as one (the alert
        watcher asks): an instrument read once a minute is not silent after
        thirty seconds."""
        return max(30.0, 3.0 * self.acquisition_interval)

    # ── readout (inherited) ──────────────────────────────────────────────────

    def get_data(self) -> Union[float, Dict[str, float]]:
        with self._lock:
            if self.single_channel:
                return float(self._latest[0])
            return {str(c): float(self._latest[c]) for c in range(self.channels)}

    def get_data_array(self) -> Union[np.ndarray, Dict[str, np.ndarray]]:
        with self._lock:
            if self.single_channel:
                return np.array(self._buffers[0], dtype=float)
            return {str(c): np.array(self._buffers[c], dtype=float) for c in range(self.channels)}

    def get_history(self, since: float = 0.0, max_points: int = 20000) -> list:
        """Timestamped readings of the charge channel, oldest first."""
        with self._lock:
            values = self._history_values[self._charge_index()]
            points = [[float(t), float(v)]
                      for t, v in zip(self._history_times, values) if t >= float(since)]
        if len(points) > max_points > 0:
            indices = np.linspace(0, len(points) - 1, max_points, dtype=int)
            points = [points[int(index)] for index in indices]
        return points

    # ── charge (inherited) ───────────────────────────────────────────────────

    @property
    def max_gap_s(self) -> float:
        # The run's current log is integrated again when it is read back
        # (services/run_data.py), by the same rule — there from the spacing of
        # the readings in the file — so that the two figures agree.
        return max(MAX_GAP_S, 5.0 * self.acquisition_interval)

    def _integrate(self, now: float, value: float) -> None:
        """
        Charge up to `now` (lock held), on the rule of the built-in modules:
        readings are joined by straight lines, the first reading of a run is
        held back to its start and the last one held up to its stop, and a
        silence longer than max_gap_s is not filled in — it is counted as time
        without a measurement (uncovered_s) and noted on the run.
        """
        last_time, last_value = self._last_time, self._last_value
        if last_time is None or last_value is None:
            # Nothing before this reading. A run already going holds it back to
            # its start; the lifetime total has no interval to count yet.
            if self._accumulating and now > self._run_from:
                self._add_run_charge(self._run_from, value, now, value)
        elif now > last_time:
            if now - last_time <= self.max_gap_s:
                self._total_accumulated += 0.5 * (last_value + value) * (now - last_time)
            if self._accumulating and now > self._run_from:
                if last_time >= self._run_from:
                    self._add_run_charge(last_time, last_value, now, value)
                else:
                    # The run started between the two readings: from the value
                    # the line has at the start.
                    fraction = (self._run_from - last_time) / (now - last_time)
                    at_start = last_value + fraction * (value - last_value)
                    self._add_run_charge(self._run_from, at_start, now, value)
        else:
            return      # a reading from the past (an instrument's clock): not integrated
        self._last_time, self._last_value = now, value

    def _add_run_charge(self, start: float, start_value: float, end: float, end_value: float) -> None:
        if end - start > self.max_gap_s:
            self.uncovered_s += end - start
        else:
            self._accumulated_charge += 0.5 * (start_value + end_value) * (end - start)   # µA × s = µC

    def reset_accumulated_charge(self) -> None:
        """A run starts: its charge counts from now."""
        with self._lock:
            self._accumulated_charge = 0.0
            self.uncovered_s = 0.0
            self._run_from = time.time()

    def set_accumulating(self, accumulating: bool) -> None:
        """Follow the run (routes/current.py calls this on start and stop)."""
        with self._lock:
            now = time.time()
            if self._accumulating and not accumulating:
                # The run ends now, not at its last reading: hold that one up
                # to the stop.
                if self._last_time is not None and self._last_value is not None and now > self._last_time:
                    self._add_run_charge(max(self._last_time, self._run_from), self._last_value,
                                         now, self._last_value)
            elif accumulating and not self._accumulating:
                self._run_from = now
            self._accumulating = bool(accumulating)

    def is_accumulating(self) -> bool:
        return self._accumulating

    def get_accumulated_charge(self) -> float:
        with self._lock:
            return self._accumulated_charge

    def get_total_accumulated_charge(self) -> float:
        with self._lock:
            return self._total_accumulated

    def set_total_accumulated_charge(self, value: float) -> None:
        try:
            value = float(value or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        with self._lock:
            self._total_accumulated = value if math.isfinite(value) else 0.0

    def get_charge_channel(self) -> int:
        return self._charge_index()

    def set_charge_channel(self, channel: Any) -> None:
        try:
            self._charge_channel = int(channel)
        except (TypeError, ValueError):
            self._charge_channel = 0

    def _charge_index(self) -> int:
        """Which channel is the beam. A multi-channel module that lets the
        operator choose declares a setting called `charge_channel`."""
        if self.single_channel:
            return 0
        try:
            channel = int(self.settings.get('charge_channel', self._charge_channel))
        except (TypeError, ValueError):
            channel = 0
        return channel if 0 <= channel < self.channels else 0

    # ── the run's current.txt (inherited) ────────────────────────────────────

    def set_save_data(self, enable_save: bool, save_folder: str = '') -> None:
        """Start or stop writing current.txt, in the layout every module writes
        (the Data page and the analysis read it without asking which)."""
        with self._lock:
            self._log_failed = False        # a fresh destination deserves a fresh try
            if not (enable_save and save_folder):
                self.save_data = False
                self.save_folder = ''
                self.run_start_time = None
                return
            try:
                os.makedirs(save_folder, exist_ok=True)
                with open(os.path.join(save_folder, 'current.txt'), 'w', encoding='utf-8') as f:
                    f.write(f'### Start time: {datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")} ###\n')
                    if self.single_channel:
                        f.write('# Time(s)\tCurrent(uA)\n')
                    else:
                        f.write('# Time(s)\t' + '\t'.join(f'Ch{c}(uA)' for c in range(self.channels)) + '\n')
                self.run_start_time = time.time()
                self.save_folder = save_folder
                self.save_data = True
            except OSError as e:
                self.logger.error(f'Could not start the current log in {save_folder}: {e}')
                self.save_data = False

    def _append_to_log(self, folder: str, relative_time: float, values: List[float]) -> None:
        try:
            with open(os.path.join(folder, 'current.txt'), 'a', encoding='utf-8') as f:
                f.write(f'{relative_time:.8e}\t' + ''.join(f'{value:.3e}\t' for value in values) + '\n')
        except OSError as e:
            # Said once, not once per reading: a run whose directory had been
            # removed once filled the server log this way. One attempt to bring
            # the directory back; if that fails the log is switched off until
            # the next run. Sampling and the charge are untouched.
            if self._log_failed:
                return
            self._log_failed = True
            self.logger.error(f'Could not write the current log: {e}')
            try:
                os.makedirs(folder, exist_ok=True)
                self._log_failed = False
            except OSError as again:
                self.logger.error(f'Could not recreate {folder} ({again}); the current log '
                                  f'is switched off until the next run starts')
                with self._lock:
                    self.save_data = False

    # ── settings (inherited) ─────────────────────────────────────────────────

    def update_settings(self, values: Dict[str, Any]) -> None:
        """Take settings that were already checked against the schema."""
        changed = {key: value for key, value in values.items() if self.settings.get(key) != value}
        self.settings = dict(values)
        if changed:
            self.settings_changed(changed)

    def get_setting(self, setting: str) -> Any:
        return self.settings.get(str(setting))

    def set_setting(self, setting: str, value: Any) -> None:
        """One setting by name (the old /current/set route). Checked like the
        rest; a refusal is logged rather than raised, as that route cannot say."""
        try:
            self.update_settings(changed_settings(self.settings_schema, self.settings, {str(setting): value}))
        except SettingError as e:
            self.logger.warning(f'Setting {setting!r} not changed: {e}')

    # ── Graphite (inherited) ─────────────────────────────────────────────────

    def history_metric(self, channel: int = 0) -> str:
        """The Graphite name of a channel's readings ('' when not sent)."""
        if not self.graphite_metric:
            return ''
        return self.graphite_metric if self.single_channel else f'{self.graphite_metric}.ch{int(channel)}'

    def _push(self, values: List[float], timestamp: float) -> None:
        target = self.carbon_target
        if not self.graphite_metric or target is None:
            return
        try:
            host, port = target()
            self._carbon.send(host, port,
                              [(self.history_metric(c), value) for c, value in enumerate(values)], timestamp)
        except Exception as e:      # monitoring must never cost a reading
            self.logger.debug(f'Graphite push skipped: {e}')

    # ── the machinery ────────────────────────────────────────────────────────

    def _as_channels(self, reading: Reading) -> Optional[List[float]]:
        """A reading as one number per channel, or None for one that is not a
        measurement (NaN, infinite): integrating it would spoil the charge."""
        if isinstance(reading, (int, float)) and not isinstance(reading, bool):
            values = [float(reading)]
        else:
            try:
                values = [float(value) for value in reading]      # type: ignore[union-attr]
            except (TypeError, ValueError):
                raise ValueError(f'read() must give a number or one per channel, not {reading!r}')
        if len(values) != self.channels:
            raise ValueError(f'read() gave {len(values)} value(s) for a module of {self.channels} channel(s)')
        if not all(math.isfinite(value) for value in values):
            return None
        return values

    def _run(self) -> None:
        try:
            self.acquire()
        except Exception as e:
            # A plug-in's own loop that fell over: said, and visible as a dead
            # reader thread in the module status.
            self._fault(e)
            self.logger.exception('The sampling loop of this current module ended with an error')
        finally:
            if threading.current_thread() is self._thread:
                self.is_acquiring = False

    def _open(self) -> None:
        try:
            self.connect()
            self._connected = True
        except Exception as e:
            self._fault(e)

    def _close(self) -> None:
        self._connected = False
        try:
            self.close()
        except Exception as e:
            self.logger.debug(f'close(): {e}')

    def _fault(self, error: Exception) -> None:
        self.last_error = str(error) or type(error).__name__
        if not self._fault_reported:
            # Once per fault: the retry every few seconds would otherwise write
            # the same line for as long as the instrument is switched off.
            self._fault_reported = True
            self.logger.warning(f'{self.label or self.key}: {self.last_error}')
        self._close()

    def _recovered(self) -> None:
        if self._fault_reported:
            self.logger.info(f'{self.label or self.key} is answering again')
        self._fault_reported = False
        self.last_error = None

    def _end_thread(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2)
            if thread.is_alive():
                # Its read() is blocked. It is disowned: stopping() is True for
                # it from now on, so it ends when the read returns.
                self.logger.warning('The sampling thread did not stop within 2 s; it is left to end by itself')
        self._thread = None
        self.is_acquiring = False
