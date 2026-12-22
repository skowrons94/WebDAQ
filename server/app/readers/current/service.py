"""
The beam current: the module the run's charge is integrated from (the charge
source), the other current monitors, and how both follow the run.

`controller` is the charge source's CurrentModule (registry.py builds it from
conf/current.json); `monitors` are the others (monitors.py). The charge
follows the run through a run-state listener, which stores it with
runs.records.set_charge when the run stops; the run's current.txt is opened
and closed with the run (runs.controller.add_recording). routes.py is what the
pages call; this is what they and the rest of the server use.
"""
import copy
import logging
import os
import threading
import time

from . import monitors as current_monitors, registry as current_modules
from .base import SettingError, changed_settings, life
from ...runs import (controller as run_controller, directories as run_directories,
                     records as run_records, state as run_state)
from ...services import demo, monitoring
from ...utils import conf_files as _conf_files

logger = logging.getLogger(__name__)

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

# The run state, the run number and whether the run saves data.
daq_mgr = run_state.daq()

# The run the charge being integrated belongs to; None when it belongs to none.
# Not 0: 0 is a run number (the first run of an experiment), and every later
# run's charge used to be written over that run's.
current_accumulating_run_number = None
running = False

# The lifetime charge is persisted when it moves by at least this much (µC),
# rather than on every poll. At a typical 10 µA that is a write every few
# seconds; with no beam, none at all.
_TOTAL_SAVE_THRESHOLD_UC = 50.0
_last_saved_total = 0.0

# A usual out-of-the-box TetrAMM address, offered as a starting point; the
# laboratory's own is set under Settings → Current module.
DEFAULT_TETRAMM_IP = current_modules.DEFAULT_TETRAMM_IP

# conf/current.json, or the defaults. One cut short by a crash or a power cut
# (empty, half written) is set aside and the last good copy restored
# (utils/conf_files.py): it used to stop the server from starting at all.
settings = _conf_files.load_json("conf/current.json", None, what='the current module and monitors',
                                 validate=lambda d: None if isinstance(d, dict) else 'not an object')
if settings is None:
    settings = {
        # "none", "tetramm", "rbd9103", "graphite", or the key of a plug-in
        # (registry.py). A new experiment measures
        # no current until it is told with what: no instrument's address is
        # built in. A laboratory sets its own once and saves it as the
        # experiment template (services/site.py).
        # Test mode: the simulated picoammeter. Demo mode (services/demo.py):
        # the simulated beam its boards count with.
        "module_type": ("tetramm" if TEST_FLAG
                        else demo.CURRENT_MODULE if demo.enabled() else "none"),
        "tetramm_ip": DEFAULT_TETRAMM_IP,
        "tetramm_port": 10001,
        "tetramm_charge_channel": 0,
        "rbd9103_port": "",
        "rbd9103_baudrate": 57600,
        "rbd9103_high_speed": False,
        # Beam current read from a monitored Graphite metric instead of from a
        # picoammeter, for setups that take it from the accelerator. 'scale'
        # converts that metric into the µA everything else here works in.
        "graphite_metric": "",
        "graphite_metric_scale": 1.0,
        "graphite_poll_interval_s": 1.0,
        "total_accumulated": 0,
        # No Graphite address here: the samples are pushed to the Carbon port
        # of the one server in conf/stats.json (Settings → Monitoring).
    }
    _conf_files.save_json("conf/current.json", settings, indent=2)

# An older conf/current.json carries the beam current's own Graphite address.
# The one in conf/stats.json wins; the old one stays in the file and is logged,
# so a beam current that used to go elsewhere does not move without a trace.
monitoring.warn_legacy_current_target(settings)


def _push_to_monitoring(ctrl):
    """Point a picoammeter's Carbon push at the one Graphite server."""
    if ctrl is not None and hasattr(ctrl, 'carbon_target'):
        ctrl.carbon_target = monitoring.carbon_target
    return ctrl


# The charge source (see _build), and why the chosen module is not the one
# measuring (a plug-in that was removed or no longer loads), for the status
# and the Settings page. None when it is.
controller = None
module_error = None


def _is_single_channel() -> bool:
    """Whether the active module reports one current rather than a set of channels.

    The module says so itself, in the registry. A chosen module that could not
    be loaded has NoCurrentController standing in, which answers as one current.
    """
    if module_error:
        return True
    return current_modules.is_single_channel(settings.get("module_type", "tetramm"))


def _plugin_settings(key: str) -> dict:
    """A plug-in's settings: conf/current.json, under "plugins", by its key.

    Kept in this file rather than one of their own so that they travel with
    the rest of the current module's configuration — into the experiment
    template, and into a copy of conf/.
    """
    stored = settings.get("plugins")
    return current_modules.plugin_settings(
        key, stored.get(key) if isinstance(stored, dict) else None)


# The settings file of each built-in device module (tetramm.py, rbd9103.py).
DEVICE_FILES = {'tetramm': 'conf/tetram.json', 'rbd9103': 'conf/rbd9103.json'}


def _build(module_type: str):
    """A new controller of this module, from the settings, not yet started.

    Test mode: the simulated picoammeter stands in for the TetrAMM and the RBD
    9103 (simulated.py), so the current readout, the charge and current.txt
    can be exercised. The Graphite module needs no hardware and a plug-in is
    its author's business: both are themselves in test mode too.
    """
    if module_type == "none" or module_type == "graphite":
        ctrl = current_modules.create(module_type, settings)
    elif current_modules.is_plugin(module_type):
        # A plug-in is somebody else's code: one whose constructor fails is
        # reported by the caller, not allowed to take the server with it.
        ctrl = current_modules.create(module_type, _plugin_settings(module_type))
        if module_type != demo.CURRENT_MODULE:
            # A simulated beam is not sent to the laboratory's Graphite.
            _push_to_monitoring(ctrl)
    elif TEST_FLAG:
        from .simulated import TestPicoammeter
        # The device's own settings file, read as its controller reads it: a
        # damaged one is set aside (its last good copy restored) and listed now.
        _conf_files.load_json(DEVICE_FILES[module_type], None, what=f'the {module_type} settings',
                              validate=lambda d: None if isinstance(d, dict) else 'not an object')
        ctrl = TestPicoammeter(single_channel=(module_type == "rbd9103"))
        ctrl.set_charge_channel(settings.get("tetramm_charge_channel", 0))
    else:
        ctrl = _push_to_monitoring(current_modules.create(module_type, settings))
        if module_type == "tetramm":
            ctrl.set_charge_channel(settings.get("tetramm_charge_channel", 0))
    # What an earlier module accumulated is kept for when one is chosen again.
    ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
    return ctrl


def _nothing_measures(reason: str):
    """Stand "no current module" in for one that cannot be used, keeping the choice.

    conf/current.json still names the module, so putting the plug-in back and
    restarting brings it back; until then runs are taken without a current,
    and the pages say why.
    """
    global module_error
    module_error = reason
    logger.error(f"Current module \"{settings.get('module_type')}\": {reason} "
                 f"No beam current is measured until this is fixed.")
    from .none import NoCurrentController
    ctrl = NoCurrentController()
    ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
    return ctrl


def _startup():
    """The charge source of conf/current.json, started. The server starts
    whatever the module does: one that cannot be used is stood in for by
    "none" (_nothing_measures), one that does not answer is tried again by
    /current/connect, supervise() or the next run."""
    module_type = settings.get("module_type", "tetramm")
    if current_modules.get(module_type) is None:
        # A plug-in whose file was removed or no longer loads, or a hand-edited file.
        return _nothing_measures(
            current_modules.why_unavailable(module_type)
            or f"this installation has no current module called \"{module_type}\".")
    ctrl = None
    try:
        ctrl = _build(module_type)
        if module_type != "none":
            life(ctrl, 'initialize')
    except Exception as e:
        if ctrl is None or current_modules.is_plugin(module_type):
            return _nothing_measures(f"it could not be started ({type(e).__name__}: {e}).")
        print(f"Warning: Could not start the current module {module_type} at startup: {e}")
    return ctrl


controller = _startup()

# ── The other current monitors (monitors.py) ──────────────────────────────────
# The charge source above is one monitor; the others (collimators, slits, a
# second beam reading) are read alongside it, never integrated.
if not isinstance(settings.get("monitors"), list):
    settings["monitors"] = []


# One change of the settings at a time: a save, a swap of the charge source,
# a module switch and the lifetime-total writer all take it, so none writes
# the file (or reads `settings`) halfway through another's change.
_settings_lock = threading.RLock()


def _save_settings() -> None:
    """Write conf/current.json whole or not at all: a reader (slow control
    looking for the ports in use) never sees half a file."""
    with _settings_lock:
        # Whole or not at all (retried on Windows), and kept as the last good
        # copy, conf/current.json.bak.
        _conf_files.save_json("conf/current.json", settings, indent=2)


def holding_settings(view):
    """Run a route with the settings lock held (see _settings_lock)."""
    from functools import wraps

    @wraps(view)
    def wrapper(*args, **kwargs):
        with _settings_lock:
            return view(*args, **kwargs)
    return wrapper


monitors = current_monitors.Monitors(
    settings["monitors"], _save_settings,
    simulated=lambda: TEST_FLAG or demo.enabled(),
    carbon_target=monitoring.carbon_target)


def _charge_source_for_monitors():
    """(id, module_type, settings, reading, label, sample time) of the charge
    source, for the monitors' alert source and the ports in use."""
    module = settings.get("module_type", "none")
    reading, at = None, None
    try:
        if controller is not None and controller.is_connected():
            data = controller.get_data()
            reading = ({str(k): float(v) for k, v in data.items()} if isinstance(data, dict)
                       else (None if data is None else float(data)))
            at = current_monitors.sample_time(controller)
    except Exception:
        reading = None
    return _main_id(), module, _main_settings(), reading, _main_label(), at


monitors.charge_source = _charge_source_for_monitors
monitors.start_all()


def _on_run_state_changed(running: bool) -> None:
    """
    Follow the run with the charge integration.

    The per-run charge is what the online analysis normalises to, so it must
    cover the run and nothing else. Hanging it off the DAQ's own run state —
    rather than off the client remembering to call /current/start and
    /current/stop — means a closed browser, a run stopped by the auto-restart,
    or a run that saves no data all leave the figure correct. The lifetime total
    is untouched: it keeps counting so it can show how much beam the target has
    seen, run or no run.

    Storing the figure is a separate question from measuring it: only a run that
    saves data has a metadata row to store it in.
    """
    global current_accumulating_run_number
    # The other monitors log into the run directory of a run that saves data.
    try:
        # Even with none yet: one added during the run joins it with a header of
        # its own (Monitors._append).
        if running and daq_mgr.get_save_data():
            run = daq_mgr.get_run_number()
            run_directories.claim(run)
            monitors.start_run(f"./data/run{run}/")
        else:
            monitors.stop_run()
    except Exception as e:
        logger.warning(f"Current monitors not following the run: {e}")
    if controller is None:
        return
    try:
        if running:
            # Which run this charge belongs to is taken from the DAQ, at the
            # moment the run starts. It used to be left to /current/start, which
            # the dashboard calls only when data is being saved: a run started
            # with saving off therefore kept the PREVIOUS run's number here and,
            # on stop, wrote its own charge over that run's record. A 12 h run
            # was once left reading 100 uC.
            #
            # A run that saves nothing has no metadata row to write to, so it
            # claims no run number and stores nothing.
            current_accumulating_run_number = (
                daq_mgr.get_run_number() if daq_mgr.get_save_data() else None)
            # The current at the start, for the dashboard's "± since start".
            # A run that saves also has it as the first line of its current
            # log, which survives a server restart; this covers the others.
            global _run_start_current
            try:
                _run_start_current = _charge_channel_reading()
            except Exception:
                _run_start_current = None
            controller.reset_accumulated_charge()
            controller.set_accumulating(True)
            global _run_charge_measured
            _run_charge_measured = _measures()
        else:
            controller.set_accumulating(False)
            # Record the run's charge here rather than only in /current/stop:
            # the analysis needs it even when the browser that started the run
            # is gone by the time it ends. A run no module measured has no
            # charge (None), not a charge of 0.
            measured = _run_charge_measured or _measures()
            charge = controller.get_accumulated_charge() if measured else None
            uncovered = float(getattr(controller, "uncovered_s", 0.0) or 0.0)
            # A saved run: its current.txt over the record's start and stop, the
            # number the Data page and the ROOT file give (the live total runs
            # a fraction of a second longer: start and stop are not one moment).
            if measured and getattr(controller, "save_data", False) and current_accumulating_run_number is not None:
                from ...runs.files import charge_from_current_file
                found = charge_from_current_file(current_accumulating_run_number, run_records.charge_channel(),
                                                 run_window_only=True)
                if found is not None:
                    charge, uncovered = found
            run_records.set_charge(daq_mgr.flask_app, current_accumulating_run_number, charge, uncovered)
            # Nothing owns the charge until the next run starts.
            current_accumulating_run_number = None
            # The readings stop belonging to the run with it. Leaving this to
            # /current/stop let a stop issued while the monitor was unreachable
            # keep the log open, and later readings were appended to the
            # finished run's current.txt.
            controller.set_save_data(False, "./")
    except Exception as e:
        print(f"Warning: could not update charge accumulation for run state {running}: {e}")


# Whether a current module was connected when the run started: if it was not,
# and is not at the stop either, the run's charge was not measured.
_run_charge_measured = False


def _measures() -> bool:
    try:
        return bool(controller is not None and controller.is_connected())
    except Exception:
        return False


daq_mgr.add_run_state_listener(_on_run_state_changed)
# A server restarted mid-run must not sit there with the integration switched off,
# and must know which run the charge it is about to integrate belongs to.
if controller is not None and daq_mgr.is_running():
    if daq_mgr.get_save_data():
        current_accumulating_run_number = daq_mgr.get_run_number()
    _run_charge_measured = _measures()
    controller.set_accumulating(True)


def start_run_recording(run_number):
    """
    Point the current recording at a run: when data is saved, write the
    readings into data/run<N>/. Returns (message, HTTP status).

    Shared by /current/start and the auto-restart, which has to move the
    recording to the new run without a browser.
    """
    global running, current_accumulating_run_number
    if controller is None:
        return "The current module is not connected", 200
    if not controller.is_connected():
        # A TetrAMM power-cycled or an RBD unplugged since the last run: try once.
        try:
            reconnect()
        except Exception as e:
            logger.error(f"Could not connect the current module again: {e}")
        if not controller.is_connected():
            return "The current module is not connected", 200

    # The charge is not reset here: the run-state listener resets it once, as
    # the integration starts (_on_run_state_changed). A second reset here came
    # after the acquisition was running and lost the run's first moments; from
    # /current/start mid-run it lost the charge so far.
    current_accumulating_run_number = int(run_number)
    run = int(run_number)

    # A current module that is connected but not sampling used to be a 400 here,
    # which the dashboard turned into an aborted run: it awaits this call BEFORE
    # starting the DAQ, so a 4xx meant the acquisition never started at all and
    # the operator saw only "Failed to start the run". Beam time was lost to a
    # monitor. Try to bring it back, and if that fails say so WITHOUT failing the
    # request — the run matters more than its current log.
    if not controller.is_acquiring:
        logger.warning("Current module is connected but not sampling; re-initialising it")
        try:
            reconnect()
        except Exception as e:
            logger.error(f"Could not re-initialise the current module: {e}")
        if not controller.is_acquiring:
            return ("The current module is connected but not sampling, so this run "
                    "records no beam current. The run itself is unaffected."), 200

    # Only save data if save data is enabled in DAQ settings
    if daq_mgr.get_save_data():
        run_directories.claim(run)
        controller.set_save_data(True, "./data/run{}/".format(run))
    else:
        controller.set_save_data(False, "./")
    running = True
    return "Acquisition started", 200


# ── A sampling thread that stopped ────────────────────────────────────────────
# Restarted here, by one thread with a growing wait. It used to be restarted by
# GET /current/accumulated: every page or app that read the charge reset the
# module (stop, disconnect, initialise), each of them, during runs too.
SUPERVISE_S = 15.0
_MAX_WAIT_S = 300.0
_restart = {'at': 0.0, 'wait': 0.0}


def supervise(now=None) -> bool:
    """Starts the charge source again when it is connected but its sampling
    thread has stopped; waits longer after each try (15 s up to 5 min).
    Returns whether it tried."""
    now = time.monotonic() if now is None else now
    ctrl = controller
    if ctrl is None or not ctrl.is_connected() or ctrl.check_thread():
        _restart.update(at=0.0, wait=0.0)
        return False
    if now < _restart['at']:
        return False
    # A module being switched or set holds the lock: not in its way.
    if not _settings_lock.acquire(timeout=1.0):
        return False
    try:
        if ctrl is controller:
            logger.warning("The current module stopped sampling: starting it again")
            life(ctrl, 'reset')
    except Exception as e:
        logger.warning(f"Restarting the current module: {e}")
    finally:
        _settings_lock.release()
        _restart['wait'] = min(_MAX_WAIT_S, max(SUPERVISE_S, _restart['wait'] * 2))
        _restart['at'] = now + _restart['wait']
    return True


def _supervise_loop():
    while True:
        time.sleep(SUPERVISE_S)
        try:
            supervise()
        except Exception as e:
            logger.warning(f"Current module supervisor: {e}")


threading.Thread(target=_supervise_loop, name='current-supervisor', daemon=True).start()


def reconnect(ctrl=None) -> None:
    """Connect the charge source (or `ctrl`) again: let go of the device first. A second
    exclusive open of a serial port fails (and its error path closed the port
    the reader was still using); a second TetrAMM socket left the first open."""
    ctrl = controller if ctrl is None else ctrl
    try:
        life(ctrl, 'disconnect')
    except Exception as e:
        logger.warning(f"Disconnecting the current module before reconnecting: {e}")
    life(ctrl, 'initialize')


def stop_run_recording():
    """
    Stop writing current readings to the run. Returns (message, HTTP status).
    The charge is stored when the run stops (_on_run_state_changed).
    """
    global running
    if controller is None:
        return "TetrAMM not connected", 200
    # Close the log before anything that needs the device: closing it only
    # clears a flag, and a monitor that is unreachable at stop must not leave
    # it open for the readings that follow its reconnection.
    controller.set_save_data(False, "./")
    running = False
    if not controller.is_connected():
        return "TetrAMM not connected", 200
    return "Acquisition stopped", 200


def _run_recording_started(run_number):
    """The current log of a saved run that has just started (runs/controller.py):
    what did not start, in words, or None. Not opened twice for one run."""
    if running and current_accumulating_run_number == int(run_number):
        return None
    message, status = start_run_recording(run_number)
    logger.info(f'Beam current for run {run_number}: {message}')
    if status >= 400 or (message != 'Acquisition started' and (settings or {}).get('module_type', 'tetramm') != 'none'):
        return 'beam current is not recorded'
    return None


def _run_recording_ended():
    if running:
        stop_run_recording()


def is_recording_run() -> bool:
    """Whether the current readings are being recorded for a run."""
    return running


# The current log follows each saved run; the startup recovery integrates on
# the charge channel.
run_controller.add_recording(_run_recording_started, _run_recording_ended)
run_records.charge_channel = lambda: _charge_channel_index()


def _charge_channel_index() -> int:
    """Which input carries the beam current that is integrated (0 on a single-channel module)."""
    if _is_single_channel() or not hasattr(controller, "get_charge_channel"):
        return 0
    try:
        return int(controller.get_charge_channel())
    except (TypeError, ValueError):
        return 0


def _charge_channel_reading() -> float:
    """The beam current now, on the integrated channel, in uA."""
    if _is_single_channel():
        data = controller.get_data()
    else:
        all_data = controller.get_data()
        data = all_data.get(str(_charge_channel_index()), all_data["0"])
    if( data < 1e-9 ): data = 0
    return data

# The current read when the running run started (see _on_run_state_changed).
_run_start_current = None


def total_accumulated() -> float:
    """The lifetime charge, kept in conf/current.json."""
    global _last_saved_total
    # Polled once a second per page: it never waits behind a module being
    # switched or reset (which holds the lock while it talks to the device).
    if not _settings_lock.acquire(timeout=0.5):
        return controller.get_total_accumulated_charge()
    try:
        settings["total_accumulated"] = controller.get_total_accumulated_charge()
        # In test mode the charge is simulated. Writing it to conf/current.json
        # would leave a real setup carrying a lifetime total that no beam ever
        # produced, so the value is reported but not persisted.
        if not TEST_FLAG:
            # The dashboard polls this once a second per client. Rewriting the
            # configuration file that often wears the disk for nothing and risks a
            # truncated file if the server dies mid-write, so only write when the
            # number has actually moved by something worth recording.
            total = settings["total_accumulated"]
            if abs(total - _last_saved_total) >= _TOTAL_SAVE_THRESHOLD_UC:
                try:
                    _save_settings()
                    _last_saved_total = total
                except Exception as e:
                    print(f"Warning: could not save the accumulated charge: {e}")
        return settings["total_accumulated"]
    finally:
        _settings_lock.release()


def reset_total_accumulated() -> None:
    global _last_saved_total
    with _settings_lock:
        settings["total_accumulated"] = 0
        controller.set_total_accumulated_charge(0)
        # Persist immediately. This used to depend on the next poll writing the
        # file, so a reset followed by a restart brought the old total back — and
        # now that polls only write when the value has moved, nothing would have
        # written it at all.
        _last_saved_total = 0.0
        try:
            _save_settings()
        except Exception as e:
            print(f"Warning: could not save the reset accumulated charge: {e}")


def demo_mode_changed(enabled: bool) -> None:
    """Follow demo mode with the current module (services/demo.py): switched
    on in an experiment that measures no current, the simulated beam is
    chosen; switched off, the simulated beam stops being measured. Any other
    choice is the laboratory's and is left alone."""
    chosen = settings.get("module_type")
    if enabled and chosen == "none":
        switch_module(demo.CURRENT_MODULE)
    elif not enabled and chosen == demo.CURRENT_MODULE:
        switch_module("none")


def switch_module(new_module_type, force: bool = False):
    """Change the current module, with the settings lock held (see _switch_module)."""
    with _settings_lock:
        return _switch_module(new_module_type, force)


def _switch_module(new_module_type, force: bool = False):
    """Change the current module. Returns (body, status) as the route answers.
    `force`: rebuild it even when the type is the same (another instrument of
    the same kind became the charge source). The module is built again from
    the settings, whatever was chosen before."""
    global controller, running, module_error

    # The registry knows what there is to choose from: the built-in modules
    # and the laboratory's own.
    if current_modules.get(new_module_type) is None:
        reason = current_modules.why_unavailable(new_module_type)
        if reason:
            return {"error": f"The current module \"{new_module_type}\" cannot be used: {reason}"}, 400
        valid = ", ".join(f"'{key}'" for key in current_modules.keys())
        return {"error": f"Invalid module type. Must be one of {valid}"}, 400

    # A chosen module that failed to load is not "already set": choosing it
    # again is how it is tried again.
    if new_module_type == settings.get("module_type") and not module_error and not force:
        return {"message": "Module type already set"}, 200

    # Stop current controller if running
    if controller:
        try:
            if running:
                controller.set_save_data(False, "./")
                running = False
            if controller.is_acquiring:
                life(controller, 'stop_acquisition')
            life(controller, 'disconnect')
        except Exception as e:
            print(f"Error stopping current controller: {e}")

    # Save total accumulated charge before switching
    if controller:
        settings["total_accumulated"] = controller.get_total_accumulated_charge()

    # Update settings
    settings["module_type"] = new_module_type
    module_error = None
    _save_settings()

    # Initialize new controller
    try:
        if new_module_type == "none":
            controller = _build("none")
            return {"message": "This experiment now measures no beam current"}, 200

        if current_modules.is_plugin(new_module_type):
            # A laboratory's own module: always a new controller, and itself
            # in test mode too.
            label = current_modules.get(new_module_type).label
            try:
                controller = _build(new_module_type)
                life(controller, 'initialize')
            except Exception as e:
                # The old module is already disconnected. Leave something
                # that answers in its place rather than a dead controller.
                controller = _nothing_measures(f"it could not be started ({type(e).__name__}: {e}).")
                return {"error": f"{label} could not be started: {e}. No beam current "
                                 f"is measured until this is fixed."}, 500
            controller.set_accumulating(daq_mgr.is_running())
            return {"message": f"Switched to {label}"}, 200

        controller = _build(new_module_type)
        life(controller, 'initialize')
        # The new module takes over mid-run as the old one left off.
        controller.set_accumulating(daq_mgr.is_running())
        if new_module_type == "graphite":
            return {"message": "Switched to the monitored Graphite metric"}, 200
        if TEST_FLAG:
            return {"message": f"Switched to simulated {new_module_type}"}, 200
        return {"message": f"Switched to {new_module_type}"}, 200

    except Exception as e:
        return {"error": f"Failed to initialize {new_module_type}: {str(e)}"}, 500


def plugin_settings_body(key: str) -> dict:
    """A plug-in's settings and how to draw them."""
    info = current_modules.get(key)
    active = key == settings.get("module_type") and not module_error
    return {
        "module_type": key,
        "label": info.label,
        "schema": [field.to_dict() for field in info.schema],
        "settings": _plugin_settings(key),
        "active": active,
        "last_error": getattr(controller, 'last_error', None) if active else None,
    }


def save_plugin_settings(key: str, changes):
    """Check, store and apply a plug-in's settings. Returns (body, status).

    Checked against the module's schema as a whole before anything is kept, so
    a refused value leaves both the file and the instrument as they were.
    """
    info = current_modules.get(key)
    try:
        values = changed_settings(info.schema, _plugin_settings(key), changes)
    except SettingError as e:
        return {"error": str(e)}, 400

    if not isinstance(settings.get("plugins"), dict):
        settings["plugins"] = {}
    settings["plugins"][key] = values
    try:
        _save_settings()
    except OSError as e:
        return {"error": f"The settings could not be saved to conf/current.json: {e}"}, 500

    body = {"message": "Settings updated successfully", "settings": values}
    if key == settings.get("module_type") and not module_error and hasattr(controller, "update_settings"):
        # The module that is measuring takes them now. What it does with them
        # is its own code: a failure there is reported, not turned into an
        # error page, and the settings stay saved for the next start.
        try:
            controller.update_settings(values)
        except Exception as e:
            logger.error(f"Current module {key}: applying the settings failed: {e}")
            body["message"] = "Settings updated"
            body["warning"] = f"Settings saved, but {info.label} did not take them: {e}"
    return body, 200

# ── Current monitors: the charge source and the others ───────────────────────

def _main_id() -> str:
    return str(settings.get("main_id") or "main")


def _main_label() -> str:
    return str(settings.get("label") or current_monitors.module_label(settings.get("module_type", "none")))


def _main_settings() -> dict:
    module = settings.get("module_type", "none")
    if module in current_monitors.MODULE_KEYS:
        return {k: settings[k] for k in current_monitors.MODULE_KEYS[module] if k in settings}
    stored = settings.get("plugins")
    return dict(stored.get(module) or {}) if isinstance(stored, dict) else {}


def _main_view() -> dict:
    module = settings.get("module_type", "none")
    try:
        connected = bool(controller is not None and controller.is_connected())
    except Exception:
        connected = False
    reading = None
    if connected:
        try:
            data = controller.get_data()
            reading = ({str(k): float(v) for k, v in data.items()} if isinstance(data, dict)
                       else (None if data is None else float(data)))
        except Exception:
            reading = None
    return {
        "id": _main_id(), "label": _main_label(), "module_type": module,
        "module_label": current_monitors.module_label(module),
        "settings": _main_settings(), "enabled": True, "connected": connected,
        "reading": reading, "at": time.time() if reading is not None else None,
        "error": module_error, "unit": "µA", "is_charge_source": True,
        "slug": current_monitors.slug(_main_label()),
        "charge_channel": (settings.get("tetramm_charge_channel", 0) if module == "tetramm" else None),
    }


def _all_monitors():
    """(id, module_type, settings, label) of every monitor, the charge source included."""
    out = []
    if settings.get("module_type", "none") != "none":
        out.append((_main_id(), settings.get("module_type"), _main_settings(), _main_label()))
    out += [(c["id"], c["module_type"], c.get("settings") or {}, c["label"]) for c in monitors.configs]
    return out


def make_charge_source(monitor_id: str):
    """Integrate the charge from this monitor: it and the charge source change
    places. Returns (body, status). Holds the run lock, so no run starts while
    the instruments change hands, and puts everything back if the chosen one
    cannot be started."""
    if monitor_id == _main_id():
        return {"message": "Already used for the charge"}, 200
    if not daq_mgr.run_lock.acquire(timeout=5):
        return {"message": "A run is starting or stopping: try again in a moment."}, 409
    try:
        if daq_mgr.is_running():
            return {"message": "A run is going: the charge source can be changed once it has stopped."}, 409
        chosen = monitors.get(monitor_id)
        if chosen is None:
            return {"message": "No such monitor."}, 404
        # No other change of the settings (a module switch, the lifetime
        # total's save) in the middle of the swap or of its rollback.
        with _settings_lock:
            return _swap_charge_source(chosen)
    finally:
        daq_mgr.run_lock.release()


def _swap_charge_source(chosen: dict):
    old_type = settings.get("module_type", "none")
    old = None
    if old_type != "none":
        old = {"id": _main_id(), "label": _main_label(), "module_type": old_type,
               "settings": _main_settings(), "enabled": True}
    saved = {k: (copy.deepcopy(v) if k != "monitors" else v) for k, v in settings.items()}
    try:
        total_before = controller.get_total_accumulated_charge() if controller is not None else None
    except Exception:
        total_before = None
    # Free its port before the charge source opens it (waits for a
    # connection still being made).
    monitors.stop(chosen["id"])
    module = chosen["module_type"]
    if module in current_monitors.MODULE_KEYS:
        for key, value in (chosen.get("settings") or {}).items():
            settings[key] = value
    else:
        plugins = settings.get("plugins") if isinstance(settings.get("plugins"), dict) else {}
        plugins[module] = dict(chosen.get("settings") or {})
        settings["plugins"] = plugins
    settings["label"] = chosen["label"]
    settings["main_id"] = chosen["id"]
    # Built again from the new settings (another address, another port).
    try:
        body, status = switch_module(module, force=True)
    except Exception as e:
        body, status = {"error": f"{type(e).__name__}: {e}"}, 500
    if status >= 400:
        # Back as it was: the old charge source, the chosen monitor as a monitor.
        reason = body.get("error") or body.get("message") or "it could not be started"
        settings.clear()
        settings.update(saved)
        try:
            back, back_status = switch_module(old_type, force=True)
        except Exception as e:
            back, back_status = {"error": str(e)}, 500
        # The lifetime charge is the old source's, whatever the failed start left.
        if total_before is not None and controller is not None:
            try:
                controller.set_total_accumulated_charge(total_before)
                settings["total_accumulated"] = total_before
            except Exception:
                pass
        _save_settings()
        monitors._start(chosen)
        message = f"{chosen['label']} could not be used for the charge: {reason}"
        if back_status >= 400:
            message += f" Restarting {old['label'] if old else 'the old source'} failed too: " \
                       f"{back.get('error') or back.get('message')}"
        else:
            message += f" The charge stays with {old['label'] if old else 'no monitor'}."
        return {"message": message, "error": message}, status
    # The old charge source becomes a monitor where the chosen one was.
    monitors.replace(chosen["id"], old)
    if old is not None:
        monitors._start(old)
    return {"message": f"The charge is now integrated from {chosen['label']}"}, status
