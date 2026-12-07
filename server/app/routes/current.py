import os
import copy
import json
import logging
import numpy as np
import threading
import time

from datetime import datetime
from flask import Blueprint, jsonify, request
from ..utils.tetramm import tetram_controller, TetrAMMController
from ..utils.rbd9103 import rbd9103_controller, RBD9103Controller, list_serial_ports
from ..utils.graphite_current import GraphiteCurrentController
from ..utils.no_current import NoCurrentController
from ..hardware.current import registry as current_modules
from ..hardware.current import monitors as current_monitors
from ..hardware.current.base import SettingError, changed_settings
from ..services.daq_manager import get_daq_manager
from ..services.run_metadata_snapshot import sync_run_metadata_file
from ..services import graphite_reader
from ..services import monitoring
from ..services import run_data
from ..services import demo

from app import db
from ..models.run_metadata import RunMetadata
from ..utils.jwt_utils import jwt_required_custom
from ..utils import platform_hints

bp = Blueprint('current', __name__)

logger = logging.getLogger(__name__)

#TEST_FLAG = True
TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

# Initialize DAQ manager for accessing save flag
daq_mgr = get_daq_manager(test_flag=TEST_FLAG)

# Default settings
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

# What the current plot may ask for in one request. `bins` is what the chart
# actually draws (a plot cannot show more points than it has pixels); the raw
# limit only bounds how much of the controller's buffer is reduced into them.
MAX_HISTORY_BINS = 5000
MAX_RAW_HISTORY_POINTS = 200000

# A usual out-of-the-box TetrAMM address, offered as a starting point; the
# laboratory's own is set under Settings → Current module.
DEFAULT_TETRAMM_IP = current_modules.DEFAULT_TETRAMM_IP

# conf/current.json, or the defaults. One cut short by a crash or a power cut
# (empty, half written) is set aside and the last good copy restored
# (utils/conf_files.py): it used to stop the server from starting at all.
from ..utils import conf_files as _conf_files
settings = _conf_files.load_json("conf/current.json", None, what='the current module and monitors',
                                 validate=lambda d: None if isinstance(d, dict) else 'not an object')
if settings is None:
    settings = {
        # "none", "tetramm", "rbd9103", "graphite", or the key of a plug-in
        # (hardware/current/registry.py). A new experiment measures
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


# Initialize controllers
tetramm_ctrl = None
rbd9103_ctrl = None
graphite_ctrl = None
controller = None  # Active controller


# Why the chosen module is not the one measuring (a plug-in that was removed
# or no longer loads), for the status and the Settings page. None when it is.
module_error = None


def _build_graphite_controller() -> GraphiteCurrentController:
    """The Graphite-backed current module, configured from conf/current.json."""
    return current_modules.create("graphite", settings)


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


def _build_plugin_controller(key: str):
    """A plug-in's controller, configured and pointed at the monitoring server.

    A plug-in is somebody else's code: one whose constructor fails must not
    take the server (at startup) or the request (on a switch) with it, so the
    caller is given the reason instead.
    """
    ctrl = current_modules.create(key, _plugin_settings(key))
    if key != demo.CURRENT_MODULE:
        # A simulated beam is not sent to the laboratory's Graphite.
        _push_to_monitoring(ctrl)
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
    ctrl = NoCurrentController()
    ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
    return ctrl


# Initialize the selected module
module_type = settings.get("module_type", "tetramm")

if module_type == "none":
    # This experiment measures no beam current (utils/no_current.py).
    controller = current_modules.create("none", settings)
    # What an earlier module accumulated is kept for when one is chosen again.
    controller.set_total_accumulated_charge(settings.get("total_accumulated", 0))
elif module_type == "graphite":
    # Deliberately not simulated under TEST_FLAG: this module needs no hardware
    # in the first place, so the useful thing in test mode is the real one
    # pointed at a real metric. With no metric configured it simply reports
    # nothing, which is the honest answer.
    graphite_ctrl = _build_graphite_controller()
    graphite_ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
    try:
        graphite_ctrl.initialize()
    except Exception as e:
        print(f"Warning: Could not start the Graphite current module at startup: {e}")
    controller = graphite_ctrl
elif current_modules.get(module_type) is None:
    # Not a module this installation has: a plug-in whose file was removed or
    # no longer loads, or a hand-edited file. The server still has to start.
    controller = _nothing_measures(
        current_modules.why_unavailable(module_type)
        or f"this installation has no current module called \"{module_type}\".")
elif current_modules.is_plugin(module_type):
    # A laboratory's own module (doc/hardware-plugins.md). Like the Graphite
    # one it is itself in test mode too: whether it needs hardware is its
    # author's business, and the simulated picoammeter is not a stand-in for it.
    try:
        controller = _build_plugin_controller(module_type)
        controller.initialize()
    except Exception as e:
        controller = _nothing_measures(f"it could not be started ({type(e).__name__}: {e}).")
elif TEST_FLAG:
    # No picoammeter in test mode. Substitute a simulated one so the current
    # readout, the accumulated charge and the per-run current.txt all behave —
    # otherwise a test-mode run produces no current data at all and the plots
    # and charge integration cannot be exercised.
    from ..utils.mock_current import MockCurrentController
    controller = MockCurrentController(single_channel=(module_type == "rbd9103"))
    controller.set_total_accumulated_charge(settings.get("total_accumulated", 0))
    controller.set_charge_channel(settings.get("tetramm_charge_channel", 0))
    controller.initialize()
    tetramm_ctrl = rbd9103_ctrl = controller   # module_type switching reuses these
elif module_type == "tetramm":
    tetramm_ctrl = _push_to_monitoring(tetram_controller(
        ip=settings["tetramm_ip"],
        port=settings["tetramm_port"],
    ))
    tetramm_ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
    tetramm_ctrl.set_charge_channel(settings.get("tetramm_charge_channel", 0))
    # Initialize at startup
    try:
        tetramm_ctrl.initialize()
    except Exception as e:
        print(f"Warning: Could not initialize TetrAMM at startup: {e}")
    controller = tetramm_ctrl
elif module_type == "rbd9103":
    rbd9103_ctrl = _push_to_monitoring(rbd9103_controller)
    rbd9103_ctrl.set_port(settings.get("rbd9103_port", ""))
    rbd9103_ctrl.set_baudrate(settings.get("rbd9103_baudrate", 57600))
    rbd9103_ctrl.set_high_speed(settings.get("rbd9103_high_speed", False))
    rbd9103_ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
    # Initialize at startup
    try:
        rbd9103_ctrl.initialize()
    except Exception as e:
        print(f"Warning: Could not initialize RBD 9103 at startup: {e}")
    controller = rbd9103_ctrl


# ── The other current monitors (hardware/current/monitors.py) ────────────────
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


def _holding_settings(view):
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
            daq_mgr.claim_run_directory(run)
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
            _persist_run_charge(current_accumulating_run_number,
                                controller.get_accumulated_charge() if measured else None)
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


def _persist_run_charge(run_number: int, charge) -> None:
    """Store the run's accumulated charge in its metadata row, if it has one.

    Time during which the current monitor gave no reading is not in the charge
    (see MAX_GAP_S in the controllers); the run's notes say how much, so the
    number is not mistaken for the full run."""
    app = daq_mgr.flask_app
    if run_number is None or app is None:
        return
    uncovered = float(getattr(controller, "uncovered_s", 0.0) or 0.0)
    # A busy database (a backup holding it, say) refuses a write for a moment:
    # try again before giving up, and say so in the log when it is given up —
    # the run's charge is what its yields are divided by.
    for attempt in range(3):
        try:
            # The note is a read-modify-write of the notes: under their lock.
            with app.app_context(), daq_mgr.notes_lock:
                run_metadata = RunMetadata.query.filter_by(run_number=int(run_number)).first()
                if run_metadata:
                    run_metadata.accumulated_charge = charge
                    note = (f"[charge] The beam current monitor gave no reading for "
                            f"{uncovered:.0f} s of this run: that time is not in the "
                            f"accumulated charge.")
                    if charge is not None and uncovered >= 1.0 and note not in (run_metadata.notes or ''):
                        logger.warning(f"Run {run_number}: {note}")
                        run_metadata.notes = f"{run_metadata.notes}\n{note}" if run_metadata.notes else note
                    db.session.commit()
                    sync_run_metadata_file(run_metadata)
            return
        except Exception as e:
            try:
                with app.app_context():
                    db.session.rollback()
            except Exception:
                pass
            if attempt == 2:
                logger.error(f"Run {run_number}: the accumulated charge ({charge} µC) could not be stored: {e}. "
                             f"It can be integrated again from the run's current.txt.")
            else:
                time.sleep(0.5 * (attempt + 1))


daq_mgr.add_run_state_listener(_on_run_state_changed)
# A server restarted mid-run must not sit there with the integration switched off,
# and must know which run the charge it is about to integrate belongs to.
if controller is not None and daq_mgr.is_running():
    if daq_mgr.get_save_data():
        current_accumulating_run_number = daq_mgr.get_run_number()
    _run_charge_measured = _measures()
    controller.set_accumulating(True)


# Set ip and port
@bp.route('/current/set_ip_port', methods=['POST'])
@jwt_required_custom
@_holding_settings
def set_ip_port():
    """The TetrAMM's address: {"ip": "192.168.0.10", "port": 10001}."""
    global settings
    from ..utils import inputs
    body = inputs.body()
    # An old route of the TetrAMM's. A plug-in has no such thing to set (its
    # address, if it has one, is one of its own settings), and a port that is
    # not a number is a typing mistake, not a server error.
    if current_modules.is_plugin(settings.get("module_type")):
        return jsonify({"message": "An IP address and a port number can only be set for the TetrAMM"}), 400
    ip = inputs.text(body, 'ip', required=True, max_len=253, allow_empty=False,
                     pattern=r"[A-Za-z0-9.\-:\[\]]+", what='The address')
    port = inputs.integer(body, 'port', required=True, lo=1, hi=65535, allow_text=True)
    # The charge of the running run is read from it: not moved mid-run.
    if daq_mgr.is_running() and (ip, port) != (settings.get("tetramm_ip", DEFAULT_TETRAMM_IP),
                                                settings.get("tetramm_port", 10001)):
        return jsonify({"message": "A run is going: change the TetrAMM address once it has stopped.",
                        "code": "run_going"}), 409
    controller.set_ip(ip)
    controller.set_port(port)
    settings["tetramm_ip"] = ip
    settings["tetramm_port"] = port
    _save_settings()
    return jsonify({"message": "IP and port set"}), 200

# Get ip
@bp.route('/current/get_ip', methods=['GET'])
@jwt_required_custom
def get_ip_port():
    global settings
    return jsonify(settings.get("tetramm_ip", DEFAULT_TETRAMM_IP))

# Get port
@bp.route('/current/get_port', methods=['GET'])
@jwt_required_custom
def get_port():
    global settings
    return jsonify(settings.get("tetramm_port", 10001))

# Connect to TetrAMM
@bp.route('/current/connect', methods=['POST'])
@jwt_required_custom
def connect():
    controller.initialize()
    if( controller.is_connected() ):
        return jsonify({"message": "Connected"}), 200
    return jsonify({"message": "Can not connect to TetrAMM"}), 400

# Check if connected
@bp.route('/current/is_connected', methods=['GET'])
@jwt_required_custom
def is_connected():
    if( controller.is_connected() ):
        return jsonify(True)
    return jsonify(False)

# Start acquisition thread
def start_run_recording(run_number):
    """
    Point the current recording at a run: when data is saved, write the
    readings into data/run<N>/. Returns (message, HTTP status).

    Shared by /current/start and the auto-restart, which has to move the
    recording to the new run without a browser.
    """
    global running, current_accumulating_run_number
    if controller is None or not controller.is_connected():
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
            controller.initialize()
        except Exception as e:
            logger.error(f"Could not re-initialise the current module: {e}")
        if not controller.is_acquiring:
            return ("The current module is connected but not sampling, so this run "
                    "records no beam current. The run itself is unaffected."), 200

    # Only save data if save data is enabled in DAQ settings
    if daq_mgr.get_save_data():
        # The first writer of a start claims the directory (an old run's files
        # are moved aside, see DAQManager.claim_run_directory).
        daq_mgr.claim_run_directory(run)
        controller.set_save_data(True, "./data/run{}/".format(run))
    else:
        controller.set_save_data(False, "./")
    running = True
    return "Acquisition started", 200


def stop_run_recording():
    """
    Stop writing current readings to the run and store its charge. Returns
    (message, HTTP status). Needs an application context (it writes the DB).
    """
    global running, current_accumulating_run_number
    if controller is None:
        return "TetrAMM not connected", 200
    # Close the log before anything that needs the device: closing it only
    # clears a flag, and a monitor that is unreachable at stop must not leave
    # it open for the readings that follow its reconnection.
    controller.set_save_data(False, "./")
    running = False
    if not controller.is_connected():
        return "TetrAMM not connected", 200
    run_number = current_accumulating_run_number
    if run_number is None:
        # The run has already ended, and its charge was stored when it did
        # (_on_run_state_changed): there is no run left to write it to.
        return "Acquisition stopped", 200
    run_metadata = RunMetadata.query.filter_by(run_number=run_number).first()
    if run_metadata and (_run_charge_measured or _measures()):
        run_metadata.accumulated_charge = controller.get_accumulated_charge()
        db.session.commit()
        sync_run_metadata_file(run_metadata)
    return "Acquisition stopped", 200


def is_recording_run() -> bool:
    """Whether the current readings are being recorded for a run."""
    return running


@bp.route('/current/start/<int:run_number>', methods=['POST'])
@jwt_required_custom
def start_acquisition(run_number):
    # During a run the server records the current itself (the Start does).
    # Opening the log again would truncate it, and another number would take
    # the run's directory and charge.
    if daq_mgr.is_running():
        if running and current_accumulating_run_number == int(run_number):
            return jsonify({"message": "Already recording this run"}), 200
        return jsonify({"message": f"Run {daq_mgr.get_run_number()} is going: its current recording "
                                   "is started and stopped with the run.", "code": "run_going"}), 409
    message, status = start_run_recording(run_number)
    return jsonify({"message": message}), status

@bp.route('/current/stop', methods=['POST'])
@jwt_required_custom
def stop_acquisition():
    if daq_mgr.is_running():
        return jsonify({"message": "A run is going: its current recording stops with the run.",
                        "code": "run_going"}), 409
    message, status = stop_run_recording()
    return jsonify({"message": message}), status

@bp.route('/current/set/<settings>', methods=['POST'])
@jwt_required_custom
def set_setting(settings):
    """One setting of the current module: {"value": …}."""
    data = request.get_json(silent=True)
    value = data.get('value') if isinstance(data, dict) else None
    if value is None or isinstance(value, (dict, list)) or len(str(value)) > 100:
        return jsonify({"message": "A value is required: a number or a short text."}), 400
    value = str(value)
    known = getattr(controller, 'settings', None)
    if isinstance(known, dict) and known and settings not in known:
        return jsonify({"message": f"The current module has no setting {settings[:40]}."}), 404
    if( not controller.is_connected() ):
        return jsonify({"message": "TetrAMM not connected"}), 200
    if( not controller.is_acquiring):
        return jsonify({"message": "Can not set setting. Device not initialized"}), 400
    controller.set_setting(settings, value)
    return jsonify({"message": "Setting set"}), 200

@bp.route('/current/get/<settings>', methods=['GET'])
@jwt_required_custom
def get_setting(settings):
    if( not controller.is_connected() ):
        return jsonify({"message": "TetrAMM not connected"}), 200
    if( not controller.is_acquiring):
        return jsonify({"message": "Can not get setting. Device not initialized"}), 400
    response = controller.get_setting(settings)
    return jsonify(response)

@bp.route('/current/reset', methods=['POST'])
@jwt_required_custom
def reset_device():
    global running
    if daq_mgr.is_running():
        return jsonify({"message": "A run is going: reset the current module once it has stopped.",
                        "code": "run_going"}), 409
    controller.set_save_data(False, "./")
    controller.reset()
    running = False
    return jsonify({"message": "Device reset"}), 200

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


@bp.route('/current/data', methods=['GET'])
@jwt_required_custom
def get_data():
    return jsonify(_charge_channel_reading())


# The current read when the running run started (see _on_run_state_changed).
_run_start_current = None


def _first_logged_current(run_number: int, column: int):
    """The first reading of a run's current log (data/run<N>/current.txt), or None."""
    path = os.path.join(run_data.run_dir(run_number), run_data.CURRENT_FILE)
    try:
        with open(path, "r") as f:
            for n, line in enumerate(f):
                if n > 50:
                    break
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                try:
                    # The charge channel's own column, or nothing: another
                    # channel's current would be a wrong reference.
                    return float(parts[1 + column]) if len(parts) > 1 + column else None
                except (ValueError, IndexError):
                    continue
    except OSError:
        return None
    return None


@bp.route('/current/run_start', methods=['GET'])
@jwt_required_custom
def get_run_start_current():
    """
    The beam current at the start of the running run, for "± µA since start".

    It used to be the first reading the browser saw, so a reload or another
    device moved the reference. A run that saves data has it in its current
    log; otherwise the reading taken here when the run started. None when
    neither is known (no run, or the server restarted during an unsaved run).
    """
    if not daq_mgr.is_running():
        return jsonify({"current": None, "source": None})
    if daq_mgr.get_save_data():
        value = _first_logged_current(daq_mgr.get_run_number(), _charge_channel_index())
        if value is not None:
            return jsonify({"current": value, "source": "log"})
    if _run_start_current is not None:
        return jsonify({"current": _run_start_current, "source": "start"})
    return jsonify({"current": None, "source": None})

# Legacy: channels 1 and 2 of a multi-channel module under the name they had
# at the laboratory this was first written for (two collimators). The pages do
# not call these; every channel is in /current/data_array. Kept for scripts.
def _collimator(channel: str):
    """A collimator channel, or zero on the modules that have none.

    Only the TetrAMM has these extra inputs. Reporting zero rather than failing
    keeps a dashboard that polls them from filling the log with errors on a
    single-channel setup.
    """
    if _is_single_channel():
        return jsonify(0)
    # A multi-channel module need not have as many inputs as the TetrAMM.
    data = controller.get_data().get(channel, 0)
    if( data < 1e-9 ): data = 0
    return jsonify(data)


@bp.route('/current/collimator/1', methods=['GET'])
@jwt_required_custom
def get_data_1():
    return _collimator("1")

@bp.route('/current/collimator/2', methods=['GET'])
@jwt_required_custom
def get_data_2():
    return _collimator("2")

@bp.route('/current/data_array', methods=['GET'])
@jwt_required_custom
def get_data_array():
    # Real thing
    if _is_single_channel():
        data = controller.get_data_array().tolist()
    else:
        data = controller.get_data_array()["0"].tolist()
    # For test: sample 100 points from normal distribution with mean 100 and std 10
    #data = np.random.normal(100, 10, 100)
    #data = data.tolist()
    return jsonify(data)


def _history_metric(channel: int) -> str:
    """The Graphite metric the active module publishes its current under.

    Every module pushes to Carbon as it samples, so Graphite is a complete
    record of a run even when it is far longer than the in-memory buffer.
    """
    module = settings.get("module_type", "tetramm")
    if module_error or current_modules.is_plugin(module):
        # A plug-in says where it publishes, if it does ('' when it does not).
        name = getattr(controller, "history_metric", None)
        return str(name(channel) or "") if callable(name) else ""
    if module == "graphite":
        return str(settings.get("graphite_metric", "") or "")
    if module == "rbd9103":
        return "rbd9103.current"
    return f"tetram.ch{int(channel)}"


def _bin_samples(samples, start, end, bins):
    """
    Reduce timestamped samples to at most ``bins`` fixed-width bins.

    Returns ``([[time, mean, min, max], ...], bin_width_s)`` with empty bins
    dropped, so a window that outruns the data does not produce a line full of
    holes.

    Striding — keeping every Nth sample — is cheaper, but on a three-day run it
    reduces a 200 ms beam trip to a 4% chance of being drawn at all. Carrying
    the min and max alongside the mean means a trip stays visible however far
    the plot is zoomed out, at four numbers per bin instead of one.
    """
    if not samples:
        return [], None

    times = np.fromiter((s[0] for s in samples), dtype=float, count=len(samples))
    values = np.fromiter((s[1] for s in samples), dtype=float, count=len(samples))

    # One NaN would take its whole bin's mean, min and max with it, so a single
    # hole in the archive would draw as a gap several minutes wide.
    usable = np.isfinite(times) & np.isfinite(values)
    if not usable.all():
        times, values = times[usable], values[usable]
        if times.size == 0:
            return [], None

    span = float(end) - float(start)
    if span <= 0 or bins <= 0:
        return [[float(t), float(v), float(v), float(v)]
                for t, v in zip(times, values)], None

    width = span / bins
    index = np.clip(((times - float(start)) / width).astype(np.int64), 0, bins - 1)

    counts = np.bincount(index, minlength=bins)
    value_sums = np.bincount(index, weights=values, minlength=bins)
    time_sums = np.bincount(index, weights=times, minlength=bins)
    minima = np.full(bins, np.inf)
    maxima = np.full(bins, -np.inf)
    np.minimum.at(minima, index, values)
    np.maximum.at(maxima, index, values)

    filled = counts > 0
    if not filled.any():
        return [], width

    counts = counts[filled]
    rows = np.column_stack((
        time_sums[filled] / counts,     # the bin's own mean time, not its centre
        value_sums[filled] / counts,
        minima[filled],
        maxima[filled],
    ))
    return rows.tolist(), width


@bp.route('/current/history', methods=['GET'])
@jwt_required_custom
def get_current_history():
    """
    Timestamped beam-current history for the rolling and run-start plots.

    Pass ``bins`` to have the window reduced here rather than in the browser.
    That is what makes a three-day run viable: the response is a fixed number of
    points whatever the run's length, so the payload, the parse and the chart
    render all stop growing with it. Rows become ``[time, mean, min, max]``.

    Without ``bins`` the old ``[time, value]`` rows are returned unchanged, so
    existing clients (the mobile app) keep working.
    """
    try:
        max_points = max(100, min(20000, int(request.args.get('max_points', 20000))))
        bins_arg = request.args.get('bins')
        bins = (max(10, min(MAX_HISTORY_BINS, int(bins_arg)))
                if bins_arg is not None else None)
        since_arg = request.args.get('since')
        seconds = None
        if since_arg is not None:
            since = float(since_arg)
        else:
            seconds = max(5.0, min(3600.0, float(request.args.get('seconds', 30))))
            since = time.time() - seconds
    except (TypeError, ValueError):
        return jsonify({"message": "Invalid history range"}), 400

    now = time.time()

    if controller is None:
        return jsonify({
            "samples": [],
            "sampled_at": now,
            "sample_interval_s": None,
            "channel": 0,
            "binned": bool(bins),
            "bin_width_s": None,
            "source": "none",
        })

    try:
        channel = int(controller.get_charge_channel())
    except (AttributeError, TypeError, ValueError):
        channel = 0

    # With binning the reduction happens below, so take the buffer whole rather
    # than letting get_history() stride it first and throw away the extremes.
    try:
        samples = controller.get_history(
            since=since,
            max_points=MAX_RAW_HISTORY_POINTS if bins else max_points)
    except Exception as e:
        print(f"Warning: could not read timestamped current history: {e}")
        return jsonify({"message": "Could not read current history"}), 500

    source = "controller-buffer"
    interval = getattr(controller, 'acquisition_interval', None)

    if not samples and seconds is not None:
        # A relative window — "the last 30 seconds" — is measured against this
        # clock, but a source that publishes through an archive is permanently
        # behind it: a metric written every 10 s reads back around 40 s old, so
        # the whole window falls into that gap and the plot is empty while the
        # readout is perfectly healthy. (Asking for a longer window appeared to
        # fix it, which is how this was found.)
        #
        # Keep the width that was asked for and anchor it on the newest sample
        # instead. Only within the source's own freshness horizon: past that the
        # readout really has stopped, and a 30-second window drawn from an hour
        # ago would be a plot of history labelled as now.
        from ..services.alerting import max_sample_age

        try:
            widened = controller.get_history(
                since=now - seconds - max_sample_age(controller),
                max_points=MAX_RAW_HISTORY_POINTS if bins else max_points)
        except Exception as e:
            print(f"Warning: could not widen the current history window: {e}")
            widened = []
        if widened:
            newest = widened[-1][0]
            samples = [point for point in widened if point[0] >= newest - seconds]

    # The controller's buffer is large but finite — around 14 hours at the
    # TetrAMM's sampling rate. A dashboard opened deep into a long run needs the
    # missing prefix from somewhere else.
    tolerance = max(5.0, 3.0 * (interval or 1.0))
    buffer_misses_start = (
        since_arg is not None
        and daq_mgr.is_running()
        and (not samples or samples[0][0] - since > tolerance)
    )

    if buffer_misses_start:
        # Graphite first: it holds the whole run, it consolidates server-side,
        # and asking it for three days costs the same as asking for three
        # minutes. Reading current.txt instead means parsing every line of a
        # half-million-line file on a dashboard poll.
        metric = _history_metric(channel)
        scale = (float(settings.get("graphite_metric_scale", 1.0) or 1.0)
                 if settings.get("module_type") == "graphite" else 1.0)
        from_graphite = graphite_reader.fetch_series(
            metric,
            from_time=f'-{max(1, int(now - since))}s',
            until_time='now',
            max_points=bins or max_points,
            scale=scale)
        if from_graphite:
            samples = [point for point in from_graphite if point[0] >= since]
            source = "graphite"

    if buffer_misses_start and source != "graphite":
        # No Graphite (unreachable, or the metric is not archived): fall back to
        # the run's own log. Correct, just expensive.
        recorded = run_data.read_current(
            daq_mgr.get_run_number(), max_points=MAX_RAW_HISTORY_POINTS if bins else max_points)
        if recorded.get("available") and recorded.get("start_time"):
            try:
                recorded_start = datetime.fromisoformat(
                    recorded["start_time"]).timestamp()
                from_file = []
                for row in recorded.get("samples", []):
                    if len(row) < 2:
                        continue
                    timestamp = recorded_start + float(row[0])
                    if timestamp < since:
                        continue
                    value_index = min(channel + 1, len(row) - 1)
                    from_file.append([timestamp, float(row[value_index])])
                if from_file:
                    samples = from_file
                    source = "run-log"
            except (TypeError, ValueError):
                pass

    bin_width = None
    if bins and samples:
        # Bin across the data's own extent, not the requested window. A window
        # that reaches back further than the data — a run whose log starts late,
        # a buffer that has only just filled — would otherwise put every sample
        # in the first bin and draw a single point.
        samples, bin_width = _bin_samples(samples, samples[0][0], samples[-1][0], bins)

    return jsonify({
        "samples": samples,
        "sampled_at": now,
        "sample_interval_s": interval,
        "channel": channel,
        "binned": bool(bins),
        "bin_width_s": bin_width,
        "source": source,
    })

@bp.route('/current/accumulated', methods=['GET'])
@jwt_required_custom
def get_accumulated():
    if( not controller.is_connected() ):
        return jsonify(controller.get_accumulated_charge())
    
    # If thread dead, reset controller
    if( not controller.check_thread() ):
        controller.reset( )
    
    # Update accumulated charge in TetrAMM controller
    accumulated_charge = controller.get_accumulated_charge()
    return jsonify(accumulated_charge)

@bp.route('/current/total_accumulated', methods=['GET'])
@jwt_required_custom
@_holding_settings
def get_total_accumulated():
    global settings, _last_saved_total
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

    return jsonify(settings["total_accumulated"])

# Reset total accumulated
@bp.route('/current/reset_total_accumulated', methods=['POST'])
@jwt_required_custom
@_holding_settings
def reset_total_accumulated():
    global settings, _last_saved_total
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

    return jsonify({"message": "Total accumulated reset"}), 200

# Get current module type
@bp.route('/current/module_type', methods=['GET'])
@jwt_required_custom
def get_module_type():
    global settings
    return jsonify({"module_type": settings.get("module_type", "tetramm")})

# Set module type (switch between tetramm and rbd9103)
@bp.route('/current/module_type', methods=['POST'])
@jwt_required_custom
def set_module_type():
    data = request.get_json(silent=True)
    # The module is where the run's charge comes from: not during a run, nor
    # while a start or stop holds the run lock (is_running() reads False then).
    if daq_mgr.is_running():
        return jsonify({"error": "The run's charge comes from this module: change it once the run has stopped.",
                        "code": "run_going"}), 409
    if not daq_mgr.run_lock.acquire(blocking=False):
        return jsonify({"error": "A run is starting or stopping: change the module once it has.",
                        "code": "busy"}), 409
    try:
        body, status = switch_module(data.get('module_type') if isinstance(data, dict) else None)
    finally:
        daq_mgr.run_lock.release()
    return jsonify(body), status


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
    the same kind became the charge source)."""
    global settings, controller, tetramm_ctrl, rbd9103_ctrl, graphite_ctrl, running, module_error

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
                controller.stop_acquisition()
            controller.disconnect()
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
            controller = current_modules.create("none", settings)
            controller.set_total_accumulated_charge(settings.get("total_accumulated", 0))
            return {"message": "This experiment now measures no beam current"}, 200

        if current_modules.is_plugin(new_module_type):
            # A laboratory's own module: always a new controller (the one of
            # an earlier choice was disconnected above and is not kept), and
            # itself in test mode too.
            label = current_modules.get(new_module_type).label
            try:
                controller = _build_plugin_controller(new_module_type)
                controller.initialize()
            except Exception as e:
                # The old module is already disconnected. Leave something
                # that answers in its place rather than a dead controller.
                controller = _nothing_measures(f"it could not be started ({type(e).__name__}: {e}).")
                return {"error": f"{label} could not be started: {e}. No beam current "
                                         f"is measured until this is fixed."}, 500
            controller.set_accumulating(daq_mgr.is_running())
            return {"message": f"Switched to {label}"}, 200

        if new_module_type == "graphite":
            # Needs no hardware, so it is the real module in test mode too.
            if not graphite_ctrl:
                graphite_ctrl = _build_graphite_controller()
            else:
                graphite_ctrl.configure(
                    metric=settings.get("graphite_metric", ""),
                    scale=settings.get("graphite_metric_scale", 1.0),
                    poll_interval_s=settings.get("graphite_poll_interval_s", 1.0))
            graphite_ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
            graphite_ctrl.initialize()
            controller = graphite_ctrl
            controller.set_accumulating(daq_mgr.is_running())
            return {"message": "Switched to the monitored Graphite metric"}, 200

        if TEST_FLAG:
            # Rebuild the simulated module in the shape of the chosen device:
            # the RBD 9103 reports a single current, the TetrAMM four channels.
            from ..utils.mock_current import MockCurrentController
            if controller:
                controller.disconnect()
            controller = MockCurrentController(single_channel=(new_module_type == "rbd9103"))
            controller.set_total_accumulated_charge(settings.get("total_accumulated", 0))
            controller.set_charge_channel(settings.get("tetramm_charge_channel", 0))
            controller.initialize()
            tetramm_ctrl = rbd9103_ctrl = controller
            controller.set_accumulating(daq_mgr.is_running())
            return {"message": f"Switched to simulated {new_module_type}"}, 200

        if new_module_type == "tetramm":
            if not tetramm_ctrl:
                tetramm_ctrl = _push_to_monitoring(current_modules.create("tetramm", settings))
            tetramm_ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
            tetramm_ctrl.set_charge_channel(settings.get("tetramm_charge_channel", 0))
            tetramm_ctrl.initialize()
            controller = tetramm_ctrl
        else:  # rbd9103
            if not rbd9103_ctrl:
                rbd9103_ctrl = _push_to_monitoring(current_modules.create("rbd9103", settings))
            rbd9103_ctrl.set_total_accumulated_charge(settings.get("total_accumulated", 0))
            rbd9103_ctrl.initialize()
            controller = rbd9103_ctrl

        # The new module takes over mid-run as the old one left off.
        controller.set_accumulating(daq_mgr.is_running())

        return {"message": f"Switched to {new_module_type}"}, 200

    except Exception as e:
        return {"error": f"Failed to initialize {new_module_type}: {str(e)}"}, 500

# Get module-specific settings
@bp.route('/current/module_settings', methods=['GET'])
@jwt_required_custom
def get_module_settings():
    global settings

    module_type = settings.get("module_type", "tetramm")

    # Device parameters, from the file first and the live controller on top.
    # The file is what the device was configured with and is always there; the
    # controller only has them once it has initialised (and the simulated module
    # has none at all), so reading the controller alone reports "nothing
    # configured" for a device that is perfectly well configured.
    if module_type == "none":
        return jsonify({"module_type": "none", "settings": {}})

    if module_error:
        # The chosen module is not there: nothing of it to show but the reason.
        return jsonify({"module_type": module_type, "settings": {}, "error": module_error})

    if current_modules.is_plugin(module_type):
        # A plug-in's settings are described by its schema, which is all the
        # page needs to draw them (see also /current/modules/<key>/settings).
        return jsonify(_plugin_settings_body(module_type))

    if module_type == "graphite":
        # No device file: the module IS its configuration.
        return jsonify({
            "module_type": "graphite",
            "metric": settings.get("graphite_metric", ""),
            "scale": settings.get("graphite_metric_scale", 1.0),
            "poll_interval_s": settings.get("graphite_poll_interval_s", 1.0),
            "settings": getattr(controller, 'settings', {}) if controller else {},
        })

    settings_file = 'conf/tetram.json' if module_type == "tetramm" else 'conf/rbd9103.json'
    controller_settings = {}
    try:
        if os.path.exists(settings_file):
            with open(settings_file) as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                controller_settings.update(stored)
    except Exception as e:
        print(f"Error reading {settings_file}: {e}")

    if controller:
        try:
            live = getattr(controller, 'settings', None)
            if isinstance(live, dict):
                controller_settings.update(live)
        except Exception as e:
            print(f"Error accessing controller settings: {e}")

    if module_type == "tetramm":
        return jsonify({
            "module_type": "tetramm",
            "ip": settings.get("tetramm_ip", DEFAULT_TETRAMM_IP),
            "port": settings.get("tetramm_port", 10001),
            "charge_channel": settings.get("tetramm_charge_channel", 0),
            "settings": controller_settings
        })
    else:  # rbd9103
        return jsonify({
            "module_type": "rbd9103",
            "port": settings.get("rbd9103_port", ""),
            "baudrate": settings.get("rbd9103_baudrate", 57600),
            "high_speed": settings.get("rbd9103_high_speed", False),
            "settings": controller_settings
        })

# Update module-specific settings
@bp.route('/current/module_settings', methods=['POST'])
@jwt_required_custom
@_holding_settings
def update_module_settings():
    global settings, controller

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "The settings must be sent as names and values"}), 400
    module_type = settings.get("module_type", "tetramm")
    warning = None
    if module_type == "none":
        return jsonify({"error": "This experiment measures no beam current: choose a current module first"}), 400
    if module_error:
        return jsonify({"error": f"The current module \"{module_type}\" is not available: {module_error}"}), 400
    if current_modules.is_plugin(module_type):
        return _save_plugin_settings(module_type, data)

    # Every field checked before any is applied: a refusal changes nothing
    # (before, an address was set on the device and then int() of the port
    # failed, leaving half a change and a 500).
    from ..utils import inputs
    if module_type == "graphite":
        checked = {
            # Any Graphite target, functions and tags included; only control
            # characters are refused.
            "metric": inputs.text(data, "metric", max_len=300, pattern=r"[^\x00-\x1f\x7f]+"),
            "scale": inputs.number(data, "scale", lo=-1e12, hi=1e12),
            # Below 0.2 s is accepted and read as 0.2 s, as it always was.
            "poll_interval_s": inputs.number(data, "poll_interval_s", lo=0.001, hi=3600),
        }
        if checked["scale"] == 0:
            raise inputs.InputError("scale cannot be 0.", "scale")
    elif module_type == "tetramm":
        checked = {
            "ip": inputs.text(data, "ip", max_len=253, allow_empty=False, pattern=r"[A-Za-z0-9.\-:\[\]]+",
                              what="The address"),
            "port": inputs.integer(data, "port", lo=1, hi=65535, allow_text=True),
            "charge_channel": inputs.integer(data, "charge_channel", lo=0, hi=3, allow_text=True),
            "device_settings": inputs.mapping(data, "device_settings", max_items=50, value_max_len=100),
        }
    else:
        checked = {
            "port": inputs.text(data, "port", max_len=200, allow_empty=False, what="The serial port"),
            "baudrate": inputs.integer(data, "baudrate", lo=300, hi=4000000, allow_text=True),
            "high_speed": inputs.boolean(data, "high_speed"),
            "device_settings": inputs.mapping(data, "device_settings", max_items=50, value_max_len=100),
        }
        if checked["port"] is not None and ('..' in checked["port"] or '\x00' in checked["port"]):
            raise inputs.InputError("The serial port is a device name such as /dev/ttyUSB0 or COM3.", "port")
    data = {k: v for k, v in checked.items() if v is not None}

    # During a run, what decides the run's charge stays as it is: which
    # instrument, channel, metric and scale. Device settings (range,
    # samples) may still change.
    if daq_mgr.is_running():
        # Compared with what is in use: a key missing from an older
        # current.json is its default, as the GET handler shows it.
        stored = {
            "graphite": {"metric": ("graphite_metric", str, ""), "scale": ("graphite_metric_scale", float, 1.0)},
            "tetramm": {"ip": ("tetramm_ip", str, DEFAULT_TETRAMM_IP), "port": ("tetramm_port", int, 10001),
                        "charge_channel": ("tetramm_charge_channel", int, 0)},
        }.get(module_type, {"port": ("rbd9103_port", str, ""), "baudrate": ("rbd9103_baudrate", int, 57600)})
        for field, (key, kind, default) in stored.items():
            if field not in data:
                continue
            in_use = settings.get(key, default)
            try:
                same = kind(data[field]) == kind(in_use)
            except (TypeError, ValueError):
                same = False
            if kind is str:
                same = str(data[field]).strip() == str(in_use or "").strip()
            if not same:
                return jsonify({"error": f"The run's charge comes from this setting ({field}): change it once "
                                         f"the run has stopped.", "code": "run_going"}), 409

    try:
        if module_type == "graphite":
            if "metric" in data:
                settings["graphite_metric"] = str(data["metric"] or "").strip()
            if "scale" in data:
                settings["graphite_metric_scale"] = float(data["scale"])
            if "poll_interval_s" in data:
                settings["graphite_poll_interval_s"] = max(0.2, float(data["poll_interval_s"]))

            # Retarget the live module rather than making the operator restart
            # it: the charge already integrated is kept either way.
            if controller and hasattr(controller, "configure"):
                controller.configure(
                    metric=settings.get("graphite_metric", ""),
                    scale=settings.get("graphite_metric_scale", 1.0),
                    poll_interval_s=settings.get("graphite_poll_interval_s", 1.0))

        elif module_type == "tetramm":
            # Update TetrAMM settings
            if "ip" in data:
                settings["tetramm_ip"] = data["ip"]
                if controller:
                    controller.set_ip(data["ip"])

            if "port" in data:
                settings["tetramm_port"] = int(data["port"])
                if controller:
                    controller.set_port(int(data["port"]))

            # Charge channel is a software-side selection (not a device command),
            # so handle it separately from device_settings.
            if "charge_channel" in data:
                settings["tetramm_charge_channel"] = int(data["charge_channel"])
                if controller and hasattr(controller, "set_charge_channel"):
                    controller.set_charge_channel(int(data["charge_channel"]))

            # Update device-specific settings (CHN, RNG, ASCII, etc.)
            if "device_settings" in data:
                for key, value in data["device_settings"].items():
                    if controller:
                        # Always update local settings first (for persistence)
                        if hasattr(controller, 'settings') and key in controller.settings:
                            controller.settings[key] = value
                            
                        # Try to send to device if we have a socket connection
                        device_updated = False
                        try:
                            if hasattr(controller, 'socket') and controller.socket:
                                # Send command to device and let set_setting handle the file save
                                response = controller._send_command(f'{key}:{value}')
                                device_updated = True
                                print(f"TetrAMM setting sent to device: {key}={value}")
                        except Exception as e:
                            print(f"Failed to send setting to device: {e}")
                            
                        # Always save to file (whether device update succeeded or not)
                        try:
                            controller.write_settings()  # Save to tetram.json
                            if not device_updated:
                                print(f"TetrAMM disconnected, saved setting {key}={value} to file only")
                        except Exception as e:
                            print(f"Failed to save settings to file: {e}")

        else:  # rbd9103
            # Update RBD 9103 settings. Port / baudrate / high_speed all require
            # closing the existing serial connection and reopening with the new
            # parameters, so collect the fact that we changed any of them and
            # call reset() once at the end.
            needs_reconnect = False

            if "port" in data:
                # A port a slow-control device reads is not shared.
                from ..utils.serial_ports import identity
                owner = current_monitors.slow_control_port_owner(identity(data["port"]))
                if owner:
                    return jsonify({"error": f"{data['port']} is used by the slow-control "
                                             f"device \"{owner}\"."}), 409
                settings["rbd9103_port"] = data["port"]
                if controller:
                    controller.set_port(data["port"])
                    needs_reconnect = True

            if "baudrate" in data:
                settings["rbd9103_baudrate"] = int(data["baudrate"])
                if controller:
                    controller.set_baudrate(int(data["baudrate"]))
                    needs_reconnect = True

            if "high_speed" in data:
                settings["rbd9103_high_speed"] = bool(data["high_speed"])
                if controller:
                    controller.set_high_speed(bool(data["high_speed"]))
                    needs_reconnect = True

            if needs_reconnect and controller:
                try:
                    controller.reset()
                except Exception as e:
                    print(f"Failed to reset RBD 9103 after settings change: {e}")
                # The settings are saved either way, but a port that would not
                # open must not be reported as a plain success: say why.
                if isinstance(controller, RBD9103Controller) and not (
                        controller.serial_port and controller.serial_port.is_open):
                    reason = controller.last_error or "unknown error"
                    warning = (f"Settings saved, but {settings['rbd9103_port']} "
                               f"could not be opened: {reason}")
                    # "Permission denied" on Linux and macOS, "Access is
                    # denied" on Windows: the port is there and may not be
                    # opened. What to do about it differs by system.
                    if any(said in reason.lower() for said in ("permission denied", "access is denied",
                                                               "permissionerror")):
                        warning += " — " + platform_hints.serial_permission_hint()

            # Update device-specific settings (range, filter, bias, etc.)
            if "device_settings" in data:
                for key, value in data["device_settings"].items():
                    if controller and controller.is_connected():
                        if key == "range":
                            controller.set_range(value)
                        elif key == "filter":
                            controller.set_filter(value)
                        elif key == "input_mode":
                            controller.set_input_mode(value)
                        elif key == "bias":
                            controller.set_bias(value)

        # Save settings to file
        _save_settings()

        if warning:
            return jsonify({"message": "Settings updated", "warning": warning}), 200
        return jsonify({"message": "Settings updated successfully"}), 200

    except Exception as e:
        return jsonify({"error": f"Failed to update settings: {str(e)}"}), 500

def _plugin_settings_body(key: str) -> dict:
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


def _save_plugin_settings(key: str, changes):
    """Check, store and apply a plug-in's settings. Returns a Flask response.

    Checked against the module's schema as a whole before anything is kept, so
    a refused value leaves both the file and the instrument as they were.
    """
    info = current_modules.get(key)
    try:
        values = changed_settings(info.schema, _plugin_settings(key), changes)
    except SettingError as e:
        return jsonify({"error": str(e)}), 400

    if not isinstance(settings.get("plugins"), dict):
        settings["plugins"] = {}
    settings["plugins"][key] = values
    try:
        _save_settings()
    except OSError as e:
        return jsonify({"error": f"The settings could not be saved to conf/current.json: {e}"}), 500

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
    return jsonify(body), 200


@bp.route('/current/modules', methods=['GET'])
@jwt_required_custom
def list_modules():
    """
    The current modules this installation can use: the built-in ones and the
    laboratory's own, each with its label, whether it reports one current or a
    set of channels, and its settings as a schema. One that could not be loaded
    is listed too, with `available` false and the reason in `error`.
    """
    return jsonify({
        "modules": [info.describe() for info in current_modules.modules()],
        "active": settings.get("module_type", "tetramm"),
        "active_error": module_error,
        "plugins_dir": current_modules.plugins_dir(),
    })


def _plugin_or_refusal(key: str):
    """(None, refusal) when the generic settings routes cannot serve this module."""
    info = current_modules.get(key)
    if info is None:
        reason = current_modules.why_unavailable(key)
        if reason:
            return None, (jsonify({"error": f"The current module \"{key}\" is not available: {reason}"}), 400)
        return None, (jsonify({"error": f"There is no current module called \"{key}\""}), 404)
    if info.builtin:
        return None, (jsonify({"error": f"{info.label} is a built-in module: its settings are read and "
                                        f"written through /current/module_settings while it is the "
                                        f"active one"}), 400)
    return info, None


@bp.route('/current/modules/<key>/settings', methods=['GET'])
@jwt_required_custom
def get_plugin_settings(key):
    """A plug-in's settings, whether or not it is the active module."""
    info, refusal = _plugin_or_refusal(key)
    if refusal:
        return refusal
    return jsonify(_plugin_settings_body(key))


@bp.route('/current/modules/<key>/settings', methods=['POST'])
@jwt_required_custom
def set_plugin_settings(key):
    """Change a plug-in's settings: names and values, checked against its schema."""
    info, refusal = _plugin_or_refusal(key)
    if refusal:
        return refusal
    return _save_plugin_settings(key, request.get_json(silent=True))


@bp.route('/current/graphite_config', methods=['GET'])
@jwt_required_custom
def get_graphite_config():
    """
    Where the beam current is pushed: WebDAQ's own store ('backend':
    'builtin', and no host), or the Carbon port of the one Graphite server
    (Settings → Monitoring). 'legacy' is the address conf/current.json
    used to have for it, when that names a different server, so the page can
    say once where the current used to go.
    """
    from ..services import metrics
    host, port = monitoring.carbon_target()
    builtin = host == metrics.BUILTIN_HOST
    return jsonify({
        "backend": metrics.BUILTIN if builtin else metrics.GRAPHITE,
        "graphite_host": "" if builtin else host,
        "graphite_port": port,
        "legacy": monitoring.legacy_current_target(settings),
    })


@bp.route('/current/graphite_config', methods=['POST'])
@jwt_required_custom
def set_graphite_config():
    """Gone: the beam current follows the Graphite server in Settings → Monitoring."""
    return jsonify({"error": "The beam current goes where the rates go; that is set in "
                             "Settings → Monitoring."}), 410

# Get comprehensive status including module type
@bp.route('/current/serial_ports', methods=['GET'])
@jwt_required_custom
def get_serial_ports():
    """List serial ports detected on the host so the UI can offer a pick-list."""
    # 'example': what a port is called on the server's system (COM3,
    # /dev/ttyUSB0, ...), for the field where one is typed by hand.
    return jsonify({"ports": list_serial_ports(),
                    "example": platform_hints.serial_port_example()})


@bp.route('/current/status', methods=['GET'])
@jwt_required_custom
def get_status():
    global settings, controller, running

    if not controller:
        return jsonify({
            "module_type": settings.get("module_type", "tetramm"),
            "connected": False,
            "running": False,
            "acquiring": False,
            "thread_alive": False
        })

    try:
        # Get basic status without calling potentially hanging methods
        module_type = settings.get("module_type", "tetramm")
        
        # Safely check basic controller state without socket operations
        basic_status = {
            "module_type": module_type,
            "running": running,
            "acquiring": getattr(controller, 'is_acquiring', False),
            "thread_alive": False,
            "connected": False,
            "settings": getattr(controller, 'settings', {})
        }
        if module_error:
            # The chosen module is not the one answering (see _nothing_measures).
            basic_status["module_error"] = module_error
        
        # Safely check thread status
        try:
            if hasattr(controller, 'acquisition_thread') and controller.acquisition_thread:
                basic_status["thread_alive"] = controller.acquisition_thread.is_alive()
        except:
            pass
            
        # Try to get connection status with timeout protection
        try:
            # For RBD 9103, defer to is_connected() which also checks that the
            # device is producing valid samples — a bare open serial port can
            # mean nothing (wrong /dev/ttyUSB, silent device, etc).
            if module_type == "tetramm":
                # A live socket is the quick answer, but a controller without a
                # 'socket' attribute is not therefore disconnected — asking it
                # directly is what /current/is_connected does, and the two
                # endpoints disagreeing about the same device is worse than
                # either answer.
                if getattr(controller, 'socket', None):
                    basic_status["connected"] = True
                else:
                    basic_status["connected"] = bool(controller.is_connected())
            elif module_type == "graphite":
                # "Connected" here means the metric is arriving, not that the
                # server answers — a reachable Graphite with a dead metric is
                # not a working current readout.
                basic_status["connected"] = controller.is_connected()
                basic_status["metric"] = getattr(controller, 'metric', '')
                basic_status["latest_measurement"] = float(controller.get_data())
            elif not module_error and current_modules.is_plugin(module_type):
                # Why it is not connected, in the instrument's own words.
                basic_status["last_error"] = getattr(controller, 'last_error', None)
                basic_status["connected"] = bool(controller.is_connected())
                if basic_status["connected"]:
                    basic_status["latest_measurement"] = float(_charge_channel_reading())
            elif module_type == "rbd9103":
                basic_status["connected"] = controller.is_connected()
                # Report whether the configured serial device file exists at all,
                # so the UI can distinguish "unplugged/missing port" from
                # "present but not yet producing samples".
                if hasattr(controller, 'port_exists'):
                    basic_status["port_exists"] = controller.port_exists()
                    basic_status["port"] = getattr(controller, 'port_name', None)
            # The reading the Overview shows (/current/data), for the modules
            # whose branch above did not give one.
            if basic_status["connected"] and "latest_measurement" not in basic_status:
                try:
                    if module_type == "tetramm" and not _is_single_channel():
                        basic_status["latest_measurements"] = {
                            str(k): float(v) for k, v in controller.get_data().items()}
                    else:
                        basic_status["latest_measurement"] = float(_charge_channel_reading())
                except Exception:
                    pass  # no reading yet; still connected
        except:
            basic_status["connected"] = False

        return jsonify(basic_status)
        
    except Exception as e:
        print(f"Error getting controller status: {e}")
        # Return default status if controller fails
        return jsonify({
            "module_type": settings.get("module_type", "tetramm"),
            "connected": False,
            "running": False,
            "acquiring": False,
            "thread_alive": False,
            "error": str(e)
        })


# ── Current monitors: the charge source and the others ───────────────────────
# GET lists them all, the charge source first. Adding, changing and removing
# a monitor, and choosing which one the charge is integrated from, are the
# same people's as the module settings today (Settings → Current monitors).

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


def _monitor_refusal(e: current_monitors.MonitorError):
    return jsonify({"message": str(e)}), e.status


@bp.route('/current/monitors', methods=['GET'])
@jwt_required_custom
def list_monitors():
    items = []
    if settings.get("module_type", "none") != "none":
        items.append(_main_view())
    items += [monitors.view(c) for c in monitors.configs]
    return jsonify({"monitors": items, "charge_source": (_main_id() if items and items[0]["is_charge_source"] else None),
                    "running": daq_mgr.is_running()})


@bp.route('/current/monitors', methods=['POST'])
@jwt_required_custom
def add_monitor():
    """{label, module_type, settings}. The first monitor of an experiment that
    measures no current becomes its charge source."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"message": "Expected a JSON object."}), 400
    module = str(data.get("module_type") or "")
    try:
        s = current_monitors.clean_settings(module, data.get("settings"))
        label = monitors.check(data.get("label"), module, s, _all_monitors())
        taken = [m[0] for m in _all_monitors()] + [_main_id()]
        config = monitors.add(label, module, s, taken)
    except current_monitors.MonitorError as e:
        return _monitor_refusal(e)
    if settings.get("module_type", "none") == "none" and not daq_mgr.is_running():
        body, status = _make_charge_source(config["id"])
        if status >= 400:
            # Not added after all: a monitor that was to give the charge and
            # cannot is not left behind as an ordinary one.
            try:
                monitors.remove(config["id"])
            except current_monitors.MonitorError:
                pass
            return jsonify(body), status
    return jsonify({"monitor": monitors.view(config) if monitors.get(config["id"]) else _main_view()}), 201


@bp.route('/current/monitors/<monitor_id>', methods=['PUT'])
@jwt_required_custom
def update_monitor(monitor_id):
    """{label?, settings?, enabled?, stats?}. The charge source's label only: its
    instrument is set in its own card below the list."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"message": "Expected a JSON object."}), 400
    # The run's log file and stats.csv column carry the name the run started
    # with: a rename waits for the run to end.
    current_label = _main_label() if monitor_id == _main_id() else (monitors.get(monitor_id) or {}).get("label")
    if "label" in data and current_label is not None and daq_mgr.is_running() \
            and " ".join(str(data["label"] or "").split()) != current_label:
        return jsonify({"message": "Rename it once the run has stopped."}), 409
    try:
        if monitor_id == _main_id():
            if "label" in data:
                module = settings.get("module_type", "none")
                settings["label"] = monitors.check(data["label"], module, _main_settings(),
                                                   _all_monitors(), exclude=monitor_id)
                _save_settings()
            return jsonify({"monitor": _main_view()})
        config = monitors.get(monitor_id)
        if config is None:
            return jsonify({"message": "No such monitor."}), 404
        changes = {}
        module = config["module_type"]
        s = current_monitors.clean_settings(module, data["settings"]) if "settings" in data else config.get("settings") or {}
        label = data.get("label", config["label"])
        changes["label"] = monitors.check(label, module, s, _all_monitors(), exclude=monitor_id)
        if "settings" in data:
            changes["settings"] = s
        if "enabled" in data:
            changes["enabled"] = bool(data["enabled"])
        if "stats" in data:
            changes["stats"] = bool(data["stats"])
        config = monitors.update(monitor_id, changes)
    except current_monitors.MonitorError as e:
        return _monitor_refusal(e)
    return jsonify({"monitor": monitors.view(config)})


@bp.route('/current/monitors/<monitor_id>', methods=['DELETE'])
@jwt_required_custom
def remove_monitor(monitor_id):
    if monitor_id == _main_id():
        return jsonify({"message": "This monitor gives the charge. Choose another one for the charge first."}), 409
    # An alert rule watching it would go quiet without a word: say which, and
    # remove it only when asked again with ?force=1.
    if request.args.get("force") not in ("1", "true"):
        users = _rules_watching(monitor_id)
        if users:
            names = ", ".join(f'"{n}"' for n in users[:3]) + (" and others" if len(users) > 3 else "")
            return jsonify({"message": f"Used by the alert rule {names}.", "code": "used_by_rules",
                            "rules": users}), 409
    try:
        monitors.remove(monitor_id)
    except current_monitors.MonitorError as e:
        return _monitor_refusal(e)
    return jsonify({"message": "Removed"})


@bp.route('/current/monitors/<monitor_id>/rules', methods=['GET'])
@jwt_required_custom
def monitor_rules(monitor_id):
    """The alert rules watching this monitor: the page asks before removing it."""
    return jsonify({"rules": _rules_watching(monitor_id)})


def _rules_watching(monitor_id: str) -> list:
    """The names of the alert rules that watch this monitor."""
    try:
        from ..services.alerting import get_alert_manager
        rules = list(get_alert_manager().rules)
    except Exception:
        return []
    return [r.get("name") or r.get("id") for r in rules
            if (r.get("params") or {}).get("source") == "current_monitor"
            and (r.get("params") or {}).get("monitor") == monitor_id]


def _make_charge_source(monitor_id: str):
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
    global tetramm_ctrl, rbd9103_ctrl, graphite_ctrl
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
    tetramm_ctrl = rbd9103_ctrl = graphite_ctrl = None
    try:
        body, status = switch_module(module, force=True)
    except Exception as e:
        body, status = {"error": f"{type(e).__name__}: {e}"}, 500
    if status >= 400:
        # Back as it was: the old charge source, the chosen monitor as a monitor.
        reason = body.get("error") or body.get("message") or "it could not be started"
        settings.clear()
        settings.update(saved)
        tetramm_ctrl = rbd9103_ctrl = graphite_ctrl = None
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


@bp.route('/current/charge_source', methods=['POST'])
@jwt_required_custom
def set_charge_source():
    """{id}: the monitor the charge is integrated from."""
    data = request.get_json(silent=True)
    monitor_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(monitor_id, str) or not monitor_id:
        return jsonify({"message": "Give the id of a monitor."}), 400
    body, status = _make_charge_source(monitor_id)
    return jsonify(body), status
