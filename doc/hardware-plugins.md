# Adding your own hardware

WebDAQ was written around the instruments of one laboratory. This chapter is
for the next one: how to add **your own beam-current instrument** as a plug-in,
without changing WebDAQ, and what it would take to add **a digitizer of
another make**, which is not a plug-in yet.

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
module now appears under Settings → Current module, with a settings card drawn
from its schema.

A plug-in is code the server runs with all its rights. The plug-in directory is
inside the installation directory for that reason: only somebody who administers
the computer can write there, and there is no page that uploads one.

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

## 2. Digitizers: where things stand

Digitizers are **not** plug-ins. Two makes are supported, CAEN (through the
`caendaq` C++ module) and Struck SIS3316 (through `sis3316daq`), and the second
was added by branching on `board["vendor"] == "sis3316"` where the two differ.
This section records the contract the two fulfil today, every place a third
make would have to be added, and how to get from here to a registry. The
acquisition code was not changed for it.

### 2.1 How a run reaches a board

There is one front: `CaenAcquisition` (`services/caen_acquisition.py`,
`get_caen_acquisition()`). Routes and services talk only to it; it splits the
board list by vendor and hands the SIS3316 boards to `Sis3316Acquisition`
(`services/sis3316_acquisition.py`). A board is a dict in
`conf/settings.json`: `{id, name, chan, dpp, link_type, link_num, vme}` plus
`vendor` for anything that is not CAEN.

Start (`routes/experiment.py`, `_start_run` and the auto-restart):

1. `daq_mgr.prepare_run_start()` — run directory, register snapshot, the CAEN
   recording bits.
2. `current.start_run_recording()`, `stats_manager.start_run()`.
3. `daq_mgr.release_digitizers()` — the CAEN probe connections are closed so
   the acquisition can open the boards.
4. `caen_acq.configure(boards, run, out_dir, max_file_bytes, write)` — SIS3316
   boards first (`sis.configure(...)`), then a fresh `caendaq.DAQ` with one
   `add_board` per CAEN board.
5. `caen_acq.start()` — SIS3316 first (it samples at once; a synchronised CAEN
   chain may still wait for its start signal), then `caendaq`; then the
   coincidence builder and the rate history.
6. `daq_mgr.set_running_state(True)`, `spy_mgr.start_spy()`,
   `daq_mgr.start_board_monitoring()`, the run record.

Stop: `stop_board_monitoring()`, `spy_mgr.stop_spy()`, `caen_acq.stop()`
(`caendaq` first, then SIS3316, then coincidences and rate history), the run
record, `set_running_state(False)`, `reacquire_digitizers()`.

### 2.2 What a backend must do

What `Sis3316Acquisition` provides — the contract a third backend would have to
meet, as it is called today:

| Called | By | Must |
|---|---|---|
| `is_available()` | status | Say whether the vendor module imported. |
| `configure(boards, run, out_dir, max_file_bytes, write, graphite, stats_interval_ms, software)` → bool | front, start | Open the boards, load their settings from `conf/<name>_<id>.json`; never raise. |
| `start()` → bool, `stop()` → bool | front | Start and stop sampling. After a failed start nothing may be left running. |
| `is_running()` | front | |
| `stats()` → one dict per board: `board_id`, `channels` (a list of `{channel, <rates per second>}`), `write_rate`, `failed`, `board_failures` | Stats page, bandwidth, alerts, `stats.csv` | Rates per channel since the last sample; empty outside a run. |
| `diagnostics()` → `{board_id: {buffers_read, bytes_read, bytes_written, blocks_dropped, comm_errors, events_decoded, board_failures, failed}}` | Board Health, stall watch | Cumulative for the run. |
| `health()` → `{board_id: {failed, failures}}` | board monitor → notifications and auto-restart | |
| `board_info(board_id)` → dict | run record (`boards_snapshot`), Board info | Model, serial, firmware, as read from the hardware. |
| `software_version()` | run record | |
| `array(local_index, kind, channel, wave_kind)` for `energy`, `waveform`, `interval` (CAEN also `qshort`, `qlong`, `psd`) | spy, through `_MixedDaq` | The live spectrum or waveform as an array. |
| `take_hits` on the vendor DAQ object | coincidences | Time-stamped hits per channel. |
| `set_graphite(host, port, prefix)`, `set_stats_interval(ms)` | Settings → Monitoring, live | Push its own rates to Carbon. |
| `local_index(board_id)`, `forget(board_id)` | spy, board removal | |
| `load_settings`, `save_settings`, `ensure_settings_file`, `apply_settings` | its settings page, board add | Own its settings file format and validate it. |

And what it must **write**: its data files in `data/run<N>/` (`.caendat` for
CAEN, `.h5` for the SIS3316 — `run_data.py` lists both), stopping at
`max_file_bytes` per file, with nothing written when `write` is false; and its
rates to Graphite under the configured prefix.

### 2.3 Every place a third vendor would be added

| Where | What is there now |
|---|---|
| `services/caen_acquisition.py` — `_caen_boards`, `_sis_boards`, `configure`, `start`, `stop`, `stats`, `board_info`, `board_diagnostics`, `board_health`, `sync_mode`, `_MixedDaq._route` | The front splits by `is_sis3316` and calls one backend or the other. The main seam. |
| `services/daq_manager.py` `__init__` | No persistent probe connection for an SIS3316. |
| `daq_manager._repair_board_configs` | The settings file is recreated by the vendor's own defaults. |
| `daq_manager.add_board` | Board ids above 31 allowed only for SIS3316; `_add_sis3316_board` identifies it over UDP. |
| `daq_manager.remove_board` | `sis.forget(board_id)`. |
| `daq_manager.prepare_run_start`, `_snapshot_run_registers` | CAEN recording bits and register snapshot skipped for SIS3316. |
| `daq_manager` register read/write | Refused for SIS3316 with a message. |
| `daq_manager.check_board_connectivity`, `is_board_connected`, `_sis3316_connected` | "Connected" asked of the vendor backend. |
| `services/spy_manager.py` — histogram type (`"energy" if dpp in ("DPP-PHA", "SIS3316")`), `_set_sis3316_waveforms`, waveform state | Which spectrum a board has; how waveforms are switched on. |
| `routes/histograms.py` | `available_histograms` by `dpp`. |
| `services/coincidences.py` | Hit export and clock domains per vendor. |
| `routes/experiment.py` | The CAEN sync chain excludes SIS3316 boards. |
| `routes/sis3316.py` | The vendor's own blueprint: probe, settings, on-board histograms, counters, scalers. A new vendor brings its own. |
| `services/run_data.py` | Which file endings are run data. |
| `services/board_scanner.py`, `routes/digitizer.py` | The scan finds CAEN boards only; an SIS3316 is added by address. |
| Frontend: `board.tsx`, `board-info.tsx`, `board-health.tsx`, `param-tuner.tsx`, `histo-`, `wave-`, `psd-`, `caen-`, `coincidences-dashboard.tsx`, `components/sis3316/` | Vendor checks for what to show, and the vendor's own settings pages. |

### 2.4 Recommendation

In this order, each step shippable by itself and checked on the simulated
boards and then on hardware before the next:

1. **One question, one place.** Replace the inline
   `str(board.get('vendor', '')).lower() == 'sis3316'` comparisons (three in
   `daq_manager.py`, two in `spy_manager.py`) and the `is_sis3316` calls by one
   `vendor_of(board)` and a table `vendor → backend accessor`. No behaviour
   changes; it only makes the branches findable.
2. **A backend base class** with the methods of §2.2, and a `CaenBackend` that
   wraps the present `caendaq.DAQ` handling. `CaenAcquisition` becomes the
   vendor-neutral front that loops over the backends of the run instead of
   naming two. `_MixedDaq` becomes the only spy view.
3. **Capabilities instead of names**: a backend declares `spectra`
   (`energy`, `qlong`, …), `has_registers`, `has_probe_connection`,
   `synchronisable`, `data_suffixes`, `max_board_id`. The `daq_manager`,
   spy and histogram branches of §2.3 then ask the capability.
4. **Discovery** like the current modules: entry points
   `webdaq.digitizer_backends`, a blueprint and a settings page supplied by
   the backend.

Step 1 was considered for this change and **not done**: it touches the
acquisition core in five places for no functional gain, and that code takes
data. It should be done together with step 2, with a run on hardware as its
test.
