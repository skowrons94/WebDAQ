# Adding your own hardware

WebDAQ was written around the instruments of one laboratory. This chapter is
for the next one: how to add **your own beam-current instrument** and **your
own digitizer** as plug-ins, without changing WebDAQ.

---

## 1. A current module of your own

A *current module* is whatever measures the beam current: a picoammeter, a
current integrator, a value read from the accelerator. Four are built in (none,
TetrAMM, RBD 9103, a monitored Graphite value — see
[Beam current and accumulated charge](current-and-charge.md)). Anything else is
a Python file of about sixty lines.

### 1.1 What you write

A class with three methods. Everything else — the sampling thread, trying
again when the instrument does not answer, the plot's history, the accumulated
charge of the run and of the target, the run's `current.txt`, the Settings
page — is inherited.

```python
from app.hardware.current import CurrentModule, SettingField

class Keithley6485(CurrentModule):
    key = 'keithley6485'              # what conf/current.json calls it
    label = 'Keithley 6485'           # what the pages call it
    sample_interval_s = 0.5           # how often read() is called

    settings_schema = [
        SettingField('address', 'Serial port', 'text', default='COM3'),
        SettingField('range', 'Range', 'choice', default='auto',
                     choices=('auto', '2uA', '20uA')),
    ]

    def connect(self):                # open the device; raise if it cannot be opened
        self.port = serial.Serial(self.settings['address'], 9600, timeout=1)

    def read(self):                   # one reading, in µA
        self.port.write(b'READ?\r')
        return float(self.port.readline().split(b',')[0].rstrip(b'A')) * 1e6

    def close(self):                  # let go of it
        self.port.close()
```

`doc/examples/current_module_example.py` is a complete, commented one (a
simulated instrument, so it runs anywhere). Start from a copy of it.

| You declare | Meaning |
|---|---|
| `key` | The module's name in `conf/current.json`: lower-case letters, digits and `_`, starting with a letter. Do not change it once experiments use it. It cannot be one of the built-in keys (`none`, `tetramm`, `rbd9103`, `graphite`). |
| `label`, `description` | What the pages show; `description` is the line in the list of modules. |
| `single_channel` | `True` (the default): `read()` returns one number. `False`: set `channels = N` and return a list of N numbers. |
| `sample_interval_s` | Seconds between two readings. |
| `settings_schema` | The settings the operator can change (below). |
| `graphite_metric` | Optional. When set, every reading is also sent to the Graphite server of Settings → Monitoring under this name (`<name>.ch<N>` per channel for a multi-channel module), and the plot of a long run can reach back further than the server's memory. |

| You implement | Contract |
|---|---|
| `connect()` | Open the device. **Raise** if it cannot be opened: the message appears on the Settings page as *Last error*, and the attempt is repeated every 5 s. The server never stops because of it. Leave it out if there is nothing to open. |
| `read()` | One reading **in µA**. Return `None` for "nothing new this time". **Raise** when the device has failed: it is closed and connected again. A reading that is not a finite number is dropped. |
| `close()` | Let go of the device. It is also called after a fault, and possibly twice: it must not mind a device that is already closed. |
| `settings_changed(changed)` | Optional. Called after the operator saved settings; `self.settings` already holds the new values. Call `self.reset()` here if the change needs a new connection. |
| `acquire()` | Optional, **instead of** `read()`, for an instrument that streams by itself: loop `while not self.stopping():`, hand each reading to `self.add_sample(value, timestamp=None)`, and pause with `self.wait(seconds)` rather than `time.sleep`. |

Units are fixed: µA, seconds, µC. Convert in `read()`.

### 1.2 Settings

A setting is described once and drawn by the Settings page without the page
knowing the module:

```python
SettingField(key, label, type, default=None, unit='', help='',
             choices=(), minimum=None, maximum=None)
```

`type` is `number`, `text`, `choice` (with `choices`) or `boolean`. The server
checks every value against the description before your class sees it — a
number outside `minimum`…`maximum`, a choice that is not offered or a setting
the module does not have is refused with a sentence for the operator, and
nothing is changed. In your code they are simply `self.settings['address']`.

The values are stored with the experiment, in `conf/current.json` under
`"plugins"`, by module key:

```json
{ "module_type": "keithley6485",
  "plugins": { "keithley6485": { "address": "COM3", "range": "auto" } } }
```

They are therefore copied with the rest of `conf/`, and become part of the
experiment template when an administrator saves one.

A multi-channel module that lets the operator choose which input is the beam
declares a `choice` setting called `charge_channel` (`'0'`, `'1'`, …); the
readout, the history and the charge follow it.

### 1.3 Installing it

Either of:

* **A file.** Copy it into `plugins/current/` of the *installation directory*
  — `server/instance/plugins/current/` unless `WEBDAQ_HOME` says otherwise.
  The directory is created the first time the server lists its modules.
  Files whose name starts with `_` are not loaded, so a plug-in can keep
  helpers next to itself.
* **A package.** Install it into the server's Python environment with an entry
  point in the group `webdaq.current_modules` that names the class (or a list
  of classes, or a module containing them):

  ```toml
  [project.entry-points."webdaq.current_modules"]
  keithley6485 = "lab_meters.keithley:Keithley6485"
  ```

Then **restart the server**. Plug-ins are looked for once, at start: the code
that measures the beam is not exchanged under a running acquisition. The
module now appears under Settings → Current monitors, with a settings card drawn
from its schema.

A plug-in is code the server runs with all its rights. The plug-in directory is
inside the installation directory for that reason: only somebody who administers
the computer can write there. An administrator of the installation can also
install the file from the Settings page (§3), where a new file is loaded
without a restart.

**When it does not load** — a syntax error, a package that is not installed, a
key already in use — the server starts as always, the reason is in the server
log, and the Settings page lists the file under *Added to this installation but
not loaded* with that reason. If the experiment's chosen module is the one that
is missing, runs are taken without a beam current until it is fixed (the choice
is kept, so putting the file back and restarting restores it).

**Test mode** (`TEST_FLAG`) replaces the TetrAMM and the RBD 9103 by a
simulated picoammeter. A plug-in is not replaced: it runs as itself.

### 1.4 Testing it

Without the server, in a Python prompt started in `server/`:

```python
from app.hardware.current import registry
registry.load_plugins()
[(m.key, m.available, m.error) for m in registry.modules()]

meter = registry.create('keithley6485', {'address': 'COM3'})
meter.initialize()                 # connects and starts reading
meter.is_connected(), meter.last_error
meter.get_data()                   # µA
meter.get_history()[-3:]           # [[unix time, µA], ...]
meter.disconnect()
```

With the server, the routes the pages use (all need a session token):

| Route | |
|---|---|
| `GET /current/modules` | Every module with its label, `single_channel`, settings `schema`, and for one that did not load `available: false` and the `error`. |
| `POST /current/module_type` `{"module_type": key}` | Choose it. |
| `GET /current/status` | `connected`, `acquiring`, `last_error`, `latest_measurement`. |
| `GET /current/data`, `/current/history?seconds=30` | The reading and the plot's samples. |
| `GET`, `POST /current/modules/<key>/settings` | Read and change a plug-in's settings (also before it is chosen). |

`server/tests/test_current_plugins.py` drives the example through exactly these
and is a template for a test of your own module's arithmetic: `add_sample(value,
timestamp)` lets a test feed readings with exact times.

### 1.5 What you inherit, precisely

* **Charge.** Readings are joined by straight lines. The run's charge covers
  the run from start to stop: the first reading is held back to the start, the
  last one up to the stop. A silence longer than 10 s (or five sampling
  intervals, if that is longer) is not filled in; it is counted as time without
  a measurement and noted on the run. These are the rules of the built-in
  modules and of the Data page, so the three figures agree.
* **`current.txt`.** The same file every module writes
  (`# Time(s)	Current(uA)`, or one column per channel), so the Data page and
  the analysis read it unchanged.
* **Faults.** A failed `read()` closes the device and reconnects every 5 s; the
  fault is logged once, not once per attempt.
* **Stopping.** A `read()` that blocks is waited for 2 s on disconnect, then
  left to end by itself. Give your device a timeout.

The built-in controllers (`server/app/utils/tetramm.py`, `rbd9103.py`,
`graphite_current.py`) are older than this base class and are deliberately not
derived from it: they are listed by the same registry
(`server/app/hardware/current/registry.py`) but their device code and their
hand-written settings cards are unchanged.

---

## 2. Writing a driver for your digitizer

A *driver* is what reads one kind of digitizer: another vendor's board, a
list-mode MCA, a sound-card-like ADC, an oscilloscope. Three are built in —
CAEN boards (through the `caendaq` module), the Struck SIS3316, and the
simulated board of demo mode. Anything else is a Python file, added without
changing WebDAQ.

A board of an added driver is a board like any other: it is added on the
Boards page, takes part in runs, shows its spectra, rates and (if it has them)
waveforms, raises the board-failure alert, and its data, its settings and the
name and version of its driver are recorded with every run.

### 2.1 What you write

For almost every device, a class with four methods, derived from
`EventDriver`. Everything else — one reader thread per board, the energy
spectra, the count rates, the list-mode file of a saved run, the failure flag
behind the alerts and the automatic restart, reconnecting after a fault, the
settings page — is inherited.

```python
from app.hardware.daq import EventDriver, SettingField

class MyDigitizer(EventDriver):
    key = 'mydigitizer'               # what conf/settings.json calls it
    label = 'My digitizer'            # what the pages call it
    version = '1.0'                   # recorded with every run
    energy_bins = 16384               # the energy axis: 0 .. 16383
    default_channels = 8

    connection_schema = [             # how a board is reached: the "add a board" form
        SettingField('address', 'IP address', 'text', default='192.168.0.20'),
    ]
    channel_schema = [                # one value per channel: the settings page
        SettingField('threshold', 'Threshold', 'number', default=50, unit='mV',
                     minimum=0, maximum=2000),
    ]

    def probe(self, board):           # is it there, and what is it? raise if not
        dev = mylib.open(board['connection']['address'], timeout=2)
        try:
            return {'model': dev.model, 'serial': dev.serial, 'channels': dev.channels}
        finally:
            dev.close()

    def connect(self, board):         # open it for a run; raise if it cannot be opened
        self.dev = mylib.open(board['connection']['address'])
        for ch, values in enumerate(self.settings_of(board)['channels']):
            self.dev.set_threshold(ch, values['threshold'])

    def read(self, board):            # the next events; wait a second at most
        return [(e.time_ns, e.channel, e.energy) for e in self.dev.read(timeout=0.5)]

    def disconnect(self, board):      # let go of it
        self.dev.close()
```

`doc/examples/daq_driver_example.py` is a complete, commented driver that
reads events from a text file or a TCP socket, so it runs anywhere. Start from
a copy of it.

| You declare | Meaning |
|---|---|
| `key` | The driver's name in `conf/settings.json`: lower-case letters, digits and `_`, starting with a letter. Do not change it once experiments use it. Not `caen`, `sis3316` or `demo`. |
| `label`, `description` | What the pages show. |
| `version` | Recorded with every run (in the run's metadata, its RO-Crate and the list-mode file). Raise it when the data change meaning. |
| `energy_bins` | The length of the energy axis. An energy beyond it is counted in the last bin. |
| `default_channels` | Channels of a board when `probe()` does not say. |
| `capabilities` | What the driver offers (§2.3). |
| `connection_schema`, `board_schema`, `channel_schema` | How a board is reached; one value per board; one value per channel (§2.4). |
| `max_board_id` | The largest board id (default 9999). |
| `probe_timeout_s`, `start_timeout_s`, `stop_timeout_s` | How long the pages wait for `probe()`/`scan()`, for a start and for a stop (5, 15 and 15 s). |

| You implement | Contract |
|---|---|
| `probe(board)` | Return `{'model', 'serial', 'firmware', 'channels'}` (any may be missing) or **raise** with a message for the operator. `board['connection']` holds the checked values of `connection_schema`. The model becomes part of the board's file names. |
| `connect(board)` | Open the device for a run and program it from `self.settings_of(board)`. **Raise** if it cannot be opened: at a start the run is refused with your message. |
| `read(board)` | The next events, or `None` when there are none yet. **Raise** when the device failed: the board is flagged *failed* (alert, auto-restart if enabled), closed, and `connect()` is tried again every 5 s. |
| `disconnect(board)` | Let go of the device. Also called after a fault, and possibly twice. |
| `scan()` | Optional (`capabilities.scan`): find boards without being told where; return `[{'label', 'connection': {...}, 'model', 'serial', 'channels'}]`. |
| `settings_changed(board, settings)` | Optional: the operator saved settings. Between runs, and during one only if `capabilities.online_settings`. |
| `board_added(board)`, `board_removed(board)` | Optional hooks. |

**Events** are `(timestamp in ns, channel, energy in ADC channels[, flags])`.
`read()` returns a list of such rows, a tuple of columns
`(timestamps, channels, energies[, flags])` (numpy arrays: use this for high
rates), or a record array from `listmode.events_array`. Flags:
`listmode.FLAG_PILEUP` (1), `listmode.FLAG_SATURATED` (2). Timestamps count
from any origin that stays fixed during the run; hardware without a clock
uses `self.run_elapsed_ns()`. An event with energy 0 is counted but not filled
into the spectrum. The spectra are kept apart by flag, so the Histograms page
can leave pile-up or saturated events out of a run already counted.

**Waveforms**: set `capabilities = Capabilities(waveforms=True)` and call
`self.add_waveform(board, channel, samples, kind)` from `read()` with the
latest trace (`kind` is `'good'`, `'pileup'` or `'saturated'`).

A device that is not a stream of events (a scope, an MCA that only returns
histograms) derives from `DaqDriver` instead and implements the whole
interface of `server/app/hardware/daq/base.py` itself: `open`, `configure`,
`arm`, `start`, `stop`, `close`, `health`, `stats`, `counters`, `spectrum`,
`waveform`, `events`, `board_info`. The text at the top of that file is the
reference. Set `spectra_by_event_class = True` only if your `spectrum()` also
takes `pileup=` and `saturated=` (False: without those events).

### 2.2 The threading rules

Three kinds of caller, and what each may do:

| Called from | Methods | Rule |
|---|---|---|
| **A web request** (somebody's page is waiting) | `probe`, `scan`, `connected`, `reconnect`, `settings_changed`; and, inherited: `spectrum`, `waveform`, `events`, `stats`, `health`, `counters`, `board_info` | Must answer quickly. `probe` and `scan` within `probe_timeout_s`: the server gives up on them after that and tells the operator the driver did not answer. The inherited ones answer from memory — if you override one, **never ask the device in it**. |
| **The run lock** (a start or a stop, one at a time) | `connect` (through `open`), `disconnect` (through `close`), and for a `DaqDriver`: `open`, `configure`, `arm`, `start`, `stop`, `close` | May take what the hardware needs, within `start_timeout_s` / `stop_timeout_s`. |
| **The board's own thread** | `read`, and `connect`/`disconnect` when reconnecting after a fault | The only place that waits for the device. Wait **at most about a second** per call, or a Stop is held up; use `self.wait(seconds)` instead of `time.sleep` (it wakes at once on a stop) and `self.stopping()` in a loop of your own. |

A `read()` that never returns is waited for until `stop_timeout_s` at a stop
and then left to end by itself; the run stops regardless. Give your device a
timeout.

`stop()` and `close()` must be harmless when called twice, before a start, or
after the device disappeared. `EventDriver` sees to that; a `DaqDriver` of
your own has to.

Do not touch the device when the file is imported or in `__init__`: one driver
object is made when the server starts, for all its boards, and a plug-in that
has not finished loading within 10 s is given up on.

### 2.3 Capabilities

```python
from app.hardware.daq import Capabilities
capabilities = Capabilities(waveforms=True, online_settings=True)
```

The pages show only what a driver offers.

| Capability | Default | Meaning |
|---|---|---|
| `energy_spectra` | yes | `spectrum(board, channel, 'energy')`. |
| `psd` | no | Also `'qshort'`, `'qlong'` and the two-dimensional `'psd'`. |
| `time_between_hits` | no | The `'interval'` spectrum. |
| `waveforms`, `waveform_switch` | no | Traces; and whether recording them can be switched on and off. |
| `list_mode_files` | yes | A saved run gets event files. |
| `rates`, `timestamps` | yes | Count rates; events carry a time. |
| `online_settings` | no | Settings may be changed during a run. Otherwise a change made during a run is saved and applies from the next one. |
| `scan` | no | `scan()` finds boards. |
| `free_running` | yes | Its boards can take data next to boards of **other** drivers, each kind on its own clock. |
| `synchronisation` | no | Its own boards can share one time origin. |
| `simulated` | no | The events are generated: its runs are marked *simulated* for good. |
| `variants` | none | Firmware variants a board can be. |

**Mixing drivers in one run.** Boards of different drivers have no common
start signal and no common clock. Such a run is allowed only when every driver
in it says `free_running`, and the run page then says, in so many words, that
the boards are not time-synchronised. Coincidences across kinds of board are
not built.

### 2.4 Settings

Described with the same `SettingField` as a current module's (§1.2), plus
`group=` — a heading the field is drawn under on a long page:

```python
SettingField('gain', 'Gain', 'choice', default='1', choices=('1', '2', '4'), group='Input')
```

* `connection_schema` — asked when a board is added, stored with the board in
  `conf/settings.json` as `"connection"`.
* `board_schema`, `channel_schema` — the board's settings page: the board's
  fields, then a table with one row per channel. Stored in
  `conf/<model>_<id>.json`:

  ```json
  { "driver": "mydigitizer", "driver_version": "1.0",
    "board": { "gain": "2" },
    "channels": [ { "threshold": 50 }, { "threshold": 80 } ] }
  ```

  The file is copied into every saved run next to the data, is part of every
  backup and of the experiment template, and is checked against the schema
  every time it is read: a value that no longer fits (a hand edit, an older
  version of the driver) falls back to its default.

In the driver they are `self.settings_of(board)['board']['gain']` and
`self.settings_of(board)['channels'][3]['threshold']`.

### 2.5 The list-mode file

A saved run of an `EventDriver` board holds
`run_<N>_<model>_<board id>.wdlm` (with `_0001`, `_0002` … when the size limit
splits it). The format is as simple as could be made and is described in the
run's metadata, so the data can be read without WebDAQ:

```
WDLM1                                   the text "WDLM1" and a line feed
{"format": "webdaq-listmode", ...}      one line of JSON (UTF-8)
<16-byte records until the end>         little-endian:
    uint64  timestamp   in ns, counted from the header's "time_origin"
    uint16  channel
    uint16  flags       bit 0 pile-up, bit 1 saturated
    uint32  energy      in ADC channels, 0 .. energy_bins - 1
```

The header names the run, the board, the driver and its version, the number of
channels, `energy_bins`, `time_origin` (ISO 8601), the record layout again
(`record`), the part number, and `simulated` (true for generated events).
Reading it:

```python
import json, numpy as np

with open('run_12_ListFile_3.wdlm', 'rb') as f:
    assert f.readline().strip() == b'WDLM1'
    header = json.loads(f.readline())
    events = np.fromfile(f, dtype=[('timestamp', '<u8'), ('channel', '<u2'),
                                   ('flags', '<u2'), ('energy', '<u4')])

spectrum = np.bincount(events['energy'][events['channel'] == 0],
                       minlength=header['energy_bins'])
```

That `spectrum` is, count for count, what the Histograms page showed for
channel 0 when the run stopped. **A demo run is saved in this format too**: the
simulated board is a driver like yours, and its file holds the very events its
spectra were filled from (`"simulated": true` in the header, and in every
record of the run).

Calibrations (`calib/<model>_<id>.cal`), ROIs and the run's `metadata.json`
work as for any board. Conversion to ROOT (RUReader) is for CAEN data only.

### 2.6 Testing a driver: the conformance kit

`server/app/hardware/daq/testing.py` walks a driver through what the server
does with it and checks what comes back. Run it against the device (or its
simulator) before you install the driver. In `server/`:

```
python -m app.hardware.daq.testing path/to/my_digitizer.py address=192.168.0.20
```

(the `name=value` pairs are the values of `connection_schema`), or from a test
of your own, where more can be said:

```python
from app.hardware.daq.testing import conformance_case
from my_digitizer import MyDigitizer

class MyDigitizerConforms(conformance_case(
        MyDigitizer, {'address': '192.168.0.20'},
        missing_connection={'address': '192.168.0.99'},   # nothing answers there
        break_device=simulator.kill, restore_device=simulator.start)):
    pass                                                  # python -m unittest
```

| It checks | |
|---|---|
| Identity and schemas | Key, label, version; every default is a value its field accepts; the data formats are described. |
| `probe()` | Answers within `probe_timeout_s`; with `missing_connection`, raises — in time — when nothing is there. |
| The lifecycle | `open → configure → arm → start → stop → close` within the stated timeouts; `start()` before `open()` is refused; a second run starts clean. |
| Idempotent stop | `stop()` and `close()` twice, without a start, and after `open()` alone. |
| Shapes | `stats()` (one entry per board, `board_id`, `channels` with `channel` and `event_rate`), `health()`, spectra (one-dimensional, not negative; `events()` at least their sum; `None` for a channel or board that does not exist), waveforms. |
| Files | A saved run leaves files matching `data_formats`; an unsaved one leaves nothing. |
| No blocking | Everything a page asks during a run answers within a second. |
| The device disappears | With `break_device`: the board is flagged failed within 15 s, the pages' questions still answer, and the stop still works in time. |

`expect_events=False` is for hardware with no source connected. The server's
own tests run the kit on the three built-in drivers and on the example
(`server/tests/test_daq_drivers.py`), and on a deliberately careless driver to
see that it is caught.

### 2.7 Shipping it

* **A file**: installed from the Settings page (§3), or copied into
  `plugins/daq/` of the installation directory (`server/instance/plugins/daq/`
  unless `WEBDAQ_HOME` says otherwise). Files whose name starts with `_` are
  not loaded, so a driver can keep helpers next to itself.
* **A package**, for a driver that needs more than one file or is shared
  between laboratories: install it into the server's Python environment with
  an entry point in the group `webdaq.daq_drivers` naming the class (or a list
  of classes, or a module containing them):

  ```toml
  [project.entry-points."webdaq.daq_drivers"]
  mydigitizer = "lab_daq.mydigitizer:MyDigitizer"
  ```

A vendor library the driver imports must be installed in that environment too;
if it is not, the driver is listed as *not loaded* with the import error, and
everything else works.

**Test mode** (`TEST_FLAG`) replaces CAEN and SIS3316 boards by their mock
sources. A plug-in is not replaced: it runs as itself (its `RunContext` says
`test_mode`, should it want to know).

---

## 3. Installing a plug-in from the Settings page

*Settings → Digitizer drivers* (administrators of the installation only) lists
the drivers there are — built in, added, and those that could not be loaded,
with the reason — and the plug-in files of both kinds, digitizer drivers and
current modules.

**Install a plug-in** takes a `.py` file. Read the warning there before you
tick the box: **a plug-in is a program. It runs inside the DAQ server with all
of the server's rights — it can read and change every file the server can.**
Install only files you wrote or trust. For that reason installing is closed to
API tokens and to everyone who does not administer the installation, and every
installation and removal is in the audit trail.

* A **new** file is loaded at once (it is checked to be valid Python first):
  the driver can be chosen on the Boards page straight away.
* A file that **replaces** one already loaded takes effect when the DAQ server
  is restarted — the code that takes data is never exchanged under a running
  acquisition. The same holds for **removing** a file: what it provided stays
  usable until the restart.
* A file that does not load — a syntax error inside a function is found only
  when it runs, a package that is not installed, a key already in use — is
  listed with the reason, here and on the *System* page. The server itself is
  never stopped by a plug-in.

A board whose driver is missing (the file was removed, or the experiment was
copied to an installation without it) stays in the board list with its
settings; the Boards page and the System page say which driver it needs, and a
run does not start until the driver is back or the board is removed.

---

## 4. Boards of an added driver on the pages

* **Boards** — *Add a board* asks which driver, then draws that driver's
  connection fields, with *Check connection* (its `probe()`) and, if the
  driver can, *Find boards* (its `scan()`). Every board shows its driver's
  name and version.
* **Its settings page** is drawn from the driver's schemas: the board's
  fields under their group headings, then one row per channel. A value outside
  its range is refused with a sentence and nothing is changed. During a run the
  page says whether the change is in effect or waits for the next run.
* **Histograms, Rates, Board health, Waveforms** show the board like any
  other, as far as its driver offers them. The CAEN register editor, the tuner
  and the pulse-shape page are for CAEN boards; the SIS3316 page for that
  board.
* **Hardware info** and every run's record (`metadata.json`, the RO-Crate, a
  dataset export) name the driver, its version, the board as `probe()`
  described it, its settings, and the format of its files.
* **The run page** says so when the boards of the run are read by different
  drivers: they are not time-synchronised.

The simulated board of **demo mode** is such a board: two channels, an energy
spectrum each, waveforms, a count rate and a threshold as settings, and a
list-mode file per saved run.

---

## 5. CAEN and SIS3316 behind the interface: where things stand

The driver interface was drawn from what the two existing acquisition paths
and the rest of the program need from "a board". The registry lists `caen`
and `sis3316` next to the others, the pages ask the registry what each offers
and which pages it has, and the conformance kit runs against both (on their
mock sources). **Their acquisition code, however, was not moved**: the two
built-in driver classes (`server/app/hardware/daq/builtin.py`) present
`services/caen_acquisition.py` and `services/sis3316_acquisition.py` through
the interface, while the core still calls that code directly for their boards.
That code takes data at running laboratories; moving it is worth doing only
with a run on hardware as its test.

How a run reaches a board today: routes and services talk to one front,
`CaenAcquisition` (`get_caen_acquisition()`). It splits the board list three
ways — CAEN boards to a `caendaq.DAQ` of its own, SIS3316 boards to
`Sis3316Acquisition`, and **every other board to `services/driver_runs.py`,
which reaches it through the driver interface alone** — and merges what the
three report (`stats`, `board_health`, `board_diagnostics`, `board_info_all`,
and the spy's arrays through `_MixedDaq`), so no caller needs to know which
board is which.

What remains to be moved, in the order it should be done:

1. **`CaenAcquisition` → a neutral front.** Move its `caendaq` half
   (`_construct_daq`, the `add_board` loop, register read/write, the scaling
   of the lost-trigger rates, the energy warnings, the diagnostic counters)
   into `CaenDriver.open/start/stop/stats/counters/...`, and its SIS3316 calls
   into `Sis3316Driver` (which then owns `Sis3316Acquisition`). The front
   keeps only the loop over the drivers of the run that `DriverRuns` already
   is. Tests that reach into `acq.daq`, `acq._caendaq`, `acq._sis()`
   (`test_board_diagnostics`, `test_coincidences`, `test_sis3316_routes`)
   move with it.
2. **`daq_manager`.** `add_board`, `remove_board`, `_repair_board_configs`,
   `check_board_connectivity`, `refresh_board_connection`,
   `release_digitizers`/`reacquire_digitizers` and the register snapshot still
   branch on CAEN / SIS3316 / driver board. They become `board_added`,
   `board_removed`, `connected`, `reconnect` and two new hooks (*before a
   run*, *after a run*) of the two drivers; `DigitizerContainer` becomes
   private to `CaenDriver`.
3. **Hit streams.** `services/coincidences.py` takes hits from the vendor
   objects (`take_hits`). An optional `hits(board)` on the interface would let
   any driver feed coincidences within its own clock domain.
4. **Rates to the metric store.** `caendaq` and `sis3316daq` push their own
   rates to Carbon. A driver board's rates are shown live and kept in the
   run's rate history, but are not pushed; a push from `DriverRuns` would
   close that gap for every driver at once.
5. **Vendor pages as driver pages.** `routes/digitizer.py`, `routes/sis3316.py`
   and the board scanner stay CAEN- and SIS3316-specific blueprints; they
   refuse boards of other drivers.
