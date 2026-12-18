"""
The beam-current routes (/current/...): what the pages call. The state and
everything another part of the server needs is in service.py; the plots'
history in history.py.
"""
import logging
import time

from flask import Blueprint, jsonify, request

from . import history as current_history, service
from .base import SettingError, life
from .rbd9103 import RBD9103Controller, list_serial_ports
from ...services import monitoring
from ...utils import conf_files, inputs, platform_hints
from ...utils.jwt_utils import jwt_required_custom

logger = logging.getLogger(__name__)

bp = Blueprint('current', __name__)

# Set ip and port
@bp.route('/current/set_ip_port', methods=['POST'])
@jwt_required_custom
@service.holding_settings
def set_ip_port():
    """The TetrAMM's address: {"ip": "192.168.0.10", "port": 10001}."""
    body = inputs.body()
    # An old route of the TetrAMM's. A plug-in has no such thing to set (its
    # address, if it has one, is one of its own settings), and a port that is
    # not a number is a typing mistake, not a server error.
    if service.current_modules.is_plugin(service.settings.get("module_type")):
        return jsonify({"message": "An IP address and a port number can only be set for the TetrAMM"}), 400
    ip = inputs.text(body, 'ip', required=True, max_len=253, allow_empty=False,
                     pattern=r"[A-Za-z0-9.\-:\[\]]+", what='The address')
    port = inputs.integer(body, 'port', required=True, lo=1, hi=65535, allow_text=True)
    # The charge of the running run is read from it: not moved mid-run.
    if service.daq_mgr.is_running() and (ip, port) != (service.settings.get("tetramm_ip", service.DEFAULT_TETRAMM_IP),
                                                service.settings.get("tetramm_port", 10001)):
        return jsonify({"message": "A run is going: change the TetrAMM address once it has stopped.",
                        "code": "run_going"}), 409
    service.controller.set_ip(ip)
    service.controller.set_port(port)
    service.settings["tetramm_ip"] = ip
    service.settings["tetramm_port"] = port
    service._save_settings()
    return jsonify({"message": "IP and port set"}), 200

# Get ip
@bp.route('/current/get_ip', methods=['GET'])
@jwt_required_custom
def get_ip_port():
    return jsonify(service.settings.get("tetramm_ip", service.DEFAULT_TETRAMM_IP))

# Get port
@bp.route('/current/get_port', methods=['GET'])
@jwt_required_custom
def get_port():
    return jsonify(service.settings.get("tetramm_port", 10001))

# Connect to TetrAMM
@bp.route('/current/connect', methods=['POST'])
@jwt_required_custom
def connect():
    service.reconnect()
    # Connected means readings arrive: give the first one a few seconds.
    deadline = time.monotonic() + 5
    while not service.controller.is_connected() and time.monotonic() < deadline:
        time.sleep(0.2)
    if service.controller.is_connected():
        return jsonify({"message": "Connected"}), 200
    reason = getattr(service.controller, 'last_error', None)
    return jsonify({"message": "No readings" + (f": {reason}" if reason else "")}), 400

# Check if connected
@bp.route('/current/is_connected', methods=['GET'])
@jwt_required_custom
def is_connected():
    if( service.controller.is_connected() ):
        return jsonify(True)
    return jsonify(False)

@bp.route('/current/start/<int:run_number>', methods=['POST'])
@jwt_required_custom
def start_acquisition(run_number):
    # During a run the server records the current itself (the Start does).
    # Opening the log again would truncate it, and another number would take
    # the run's directory and charge.
    if service.daq_mgr.is_running():
        if service.running and service.current_accumulating_run_number == int(run_number):
            return jsonify({"message": "Already recording this run"}), 200
        return jsonify({"message": f"Run {service.daq_mgr.get_run_number()} is going: its current recording "
                                   "is started and stopped with the run.", "code": "run_going"}), 409
    # Between runs: never into a run that exists (its current.txt would be overwritten).
    if service.daq_mgr.get_save_data() and service.run_records.run_exists(run_number):
        return jsonify({"message": f"Run {run_number} already exists: its current log is kept.",
                        "code": "run_exists"}), 409
    message, status = service.start_run_recording(run_number)
    return jsonify({"message": message}), status

@bp.route('/current/stop', methods=['POST'])
@jwt_required_custom
def stop_acquisition():
    if service.daq_mgr.is_running():
        return jsonify({"message": "A run is going: its current recording stops with the run.",
                        "code": "run_going"}), 409
    message, status = service.stop_run_recording()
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
    known = getattr(service.controller, 'settings', None)
    if isinstance(known, dict) and known and settings not in known:
        return jsonify({"message": f"The current module has no setting {settings[:40]}."}), 404
    if( not service.controller.is_connected() ):
        return jsonify({"message": "TetrAMM not connected"}), 200
    if( not service.controller.is_acquiring):
        return jsonify({"message": "Can not set setting. Device not initialized"}), 400
    try:
        service.controller.set_setting(settings, value)
    except SettingError as e:
        return jsonify({"message": str(e)}), 400
    return jsonify({"message": "Setting set"}), 200

@bp.route('/current/get/<settings>', methods=['GET'])
@jwt_required_custom
def get_setting(settings):
    if( not service.controller.is_connected() ):
        return jsonify({"message": "TetrAMM not connected"}), 200
    if( not service.controller.is_acquiring):
        return jsonify({"message": "Can not get setting. Device not initialized"}), 400
    response = service.controller.get_setting(settings)
    return jsonify(response)

@bp.route('/current/reset', methods=['POST'])
@jwt_required_custom
def reset_device():
    if service.daq_mgr.is_running():
        return jsonify({"message": "A run is going: reset the current module once it has stopped.",
                        "code": "run_going"}), 409
    service.controller.set_save_data(False, "./")
    service.running = False
    try:
        life(service.controller, 'reset')
    except Exception as e:
        return jsonify({"message": str(e)}), 503
    return jsonify({"message": "Device reset"}), 200

@bp.route('/current/data', methods=['GET'])
@jwt_required_custom
def get_data():
    return jsonify(service._charge_channel_reading())

@bp.route('/current/run_start', methods=['GET'])
@jwt_required_custom
def get_run_start_current():
    """The beam current at the start of the running run (history.run_start)."""
    return jsonify(current_history.run_start())

# Legacy: channels 1 and 2 of a multi-channel module under the name they had
# at the laboratory this was first written for (two collimators). The pages do
# not call these; every channel is in /current/data_array. Kept for scripts.
def _collimator(channel: str):
    """A collimator channel, or zero on the modules that have none.

    Only the TetrAMM has these extra inputs. Reporting zero rather than failing
    keeps a dashboard that polls them from filling the log with errors on a
    single-channel setup.
    """
    if service._is_single_channel():
        return jsonify(0)
    # A multi-channel module need not have as many inputs as the TetrAMM.
    data = service.controller.get_data().get(channel, 0)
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
    if service._is_single_channel():
        data = service.controller.get_data_array().tolist()
    else:
        data = service.controller.get_data_array()["0"].tolist()
    # For test: sample 100 points from normal distribution with mean 100 and std 10
    #data = np.random.normal(100, 10, 100)
    #data = data.tolist()
    return jsonify(data)

@bp.route('/current/history', methods=['GET'])
@jwt_required_custom
def get_current_history():
    """Timestamped beam-current history (history.history)."""
    body, status = current_history.history(request.args)
    return jsonify(body), status

@bp.route('/current/accumulated', methods=['GET'])
@jwt_required_custom
def get_accumulated():
    if( not service.controller.is_connected() ):
        return jsonify(service.controller.get_accumulated_charge())
    
    # If thread dead, reset controller
    if( not service.controller.check_thread() ):
        try:
            life(service.controller, 'reset')
        except Exception as e:
            logger.warning(f"Restarting the current module: {e}")
    
    # Update accumulated charge in TetrAMM controller
    accumulated_charge = service.controller.get_accumulated_charge()
    return jsonify(accumulated_charge)

@bp.route('/current/total_accumulated', methods=['GET'])
@jwt_required_custom
def get_total_accumulated():
    return jsonify(service.total_accumulated())


# Reset total accumulated
@bp.route('/current/reset_total_accumulated', methods=['POST'])
@jwt_required_custom
def reset_total_accumulated():
    service.reset_total_accumulated()
    return jsonify({"message": "Total accumulated reset"}), 200

# Get current module type
@bp.route('/current/module_type', methods=['GET'])
@jwt_required_custom
def get_module_type():
    return jsonify({"module_type": service.settings.get("module_type", "tetramm")})

# Set module type (switch between tetramm and rbd9103)
@bp.route('/current/module_type', methods=['POST'])
@jwt_required_custom
def set_module_type():
    data = request.get_json(silent=True)
    # The module is where the run's charge comes from: not during a run, nor
    # while a start or stop holds the run lock (is_running() reads False then).
    if service.daq_mgr.is_running():
        return jsonify({"error": "The run's charge comes from this module: change it once the run has stopped.",
                        "code": "run_going"}), 409
    if not service.daq_mgr.run_lock.acquire(blocking=False):
        return jsonify({"error": "A run is starting or stopping: change the module once it has.",
                        "code": "busy"}), 409
    try:
        body, status = service.switch_module(data.get('module_type') if isinstance(data, dict) else None)
    finally:
        service.daq_mgr.run_lock.release()
    return jsonify(body), status

# Get module-specific settings
@bp.route('/current/module_settings', methods=['GET'])
@jwt_required_custom
def get_module_settings():

    module_type = service.settings.get("module_type", "tetramm")

    # Device parameters, from the file first and the live controller on top.
    # The file is what the device was configured with and is always there; the
    # controller only has them once it has initialised (and the simulated module
    # has none at all), so reading the controller alone reports "nothing
    # configured" for a device that is perfectly well configured.
    if module_type == "none":
        return jsonify({"module_type": "none", "settings": {}})

    if service.module_error:
        # The chosen module is not there: nothing of it to show but the reason.
        return jsonify({"module_type": module_type, "settings": {}, "error": service.module_error})

    if service.current_modules.is_plugin(module_type):
        # A plug-in's settings are described by its schema, which is all the
        # page needs to draw them (see also /current/modules/<key>/settings).
        return jsonify(service.plugin_settings_body(module_type))

    if module_type == "graphite":
        # No device file: the module IS its configuration.
        return jsonify({
            "module_type": "graphite",
            "metric": service.settings.get("graphite_metric", ""),
            "scale": service.settings.get("graphite_metric_scale", 1.0),
            "poll_interval_s": service.settings.get("graphite_poll_interval_s", 1.0),
            "settings": getattr(service.controller, 'settings', {}) if service.controller else {},
        })

    settings_file = service.DEVICE_FILES.get(module_type, 'conf/rbd9103.json')
    controller_settings = {}
    controller_settings.update(conf_files.load_json(
        settings_file, {}, what=f'the {module_type} settings',
        validate=lambda d: None if isinstance(d, dict) else 'not an object'))

    if service.controller:
        try:
            live = getattr(service.controller, 'settings', None)
            if isinstance(live, dict):
                controller_settings.update(live)
        except Exception as e:
            print(f"Error accessing controller settings: {e}")

    if module_type == "tetramm":
        return jsonify({
            "module_type": "tetramm",
            "ip": service.settings.get("tetramm_ip", service.DEFAULT_TETRAMM_IP),
            "port": service.settings.get("tetramm_port", 10001),
            "charge_channel": service.settings.get("tetramm_charge_channel", 0),
            "settings": controller_settings
        })
    else:  # rbd9103
        return jsonify({
            "module_type": "rbd9103",
            "port": service.settings.get("rbd9103_port", ""),
            "baudrate": service.settings.get("rbd9103_baudrate", 57600),
            "high_speed": service.settings.get("rbd9103_high_speed", False),
            "settings": controller_settings
        })

# Update module-specific settings
@bp.route('/current/module_settings', methods=['POST'])
@jwt_required_custom
@service.holding_settings
def update_module_settings():

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "The settings must be sent as names and values"}), 400
    module_type = service.settings.get("module_type", "tetramm")
    warning = None
    if module_type == "none":
        return jsonify({"error": "This experiment measures no beam current: choose a current module first"}), 400
    if service.module_error:
        return jsonify({"error": f"The current module \"{module_type}\" is not available: {service.module_error}"}), 400
    if service.current_modules.is_plugin(module_type):
        body, status = service.save_plugin_settings(module_type, data)
        return jsonify(body), status

    # Every field checked before any is applied: a refusal changes nothing
    # (before, an address was set on the device and then int() of the port
    # failed, leaving half a change and a 500).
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
    if service.daq_mgr.is_running():
        # Compared with what is in use: a key missing from an older
        # current.json is its default, as the GET handler shows it.
        stored = {
            "graphite": {"metric": ("graphite_metric", str, ""), "scale": ("graphite_metric_scale", float, 1.0)},
            "tetramm": {"ip": ("tetramm_ip", str, service.DEFAULT_TETRAMM_IP), "port": ("tetramm_port", int, 10001),
                        "charge_channel": ("tetramm_charge_channel", int, 0)},
        }.get(module_type, {"port": ("rbd9103_port", str, ""), "baudrate": ("rbd9103_baudrate", int, 57600)})
        for field, (key, kind, default) in stored.items():
            if field not in data:
                continue
            in_use = service.settings.get(key, default)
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
                service.settings["graphite_metric"] = str(data["metric"] or "").strip()
            if "scale" in data:
                service.settings["graphite_metric_scale"] = float(data["scale"])
            if "poll_interval_s" in data:
                service.settings["graphite_poll_interval_s"] = max(0.2, float(data["poll_interval_s"]))

            # Retarget the live module rather than making the operator restart
            # it: the charge already integrated is kept either way.
            if service.controller and hasattr(service.controller, "configure"):
                service.controller.configure(
                    metric=service.settings.get("graphite_metric", ""),
                    scale=service.settings.get("graphite_metric_scale", 1.0),
                    poll_interval_s=service.settings.get("graphite_poll_interval_s", 1.0))

        elif module_type == "tetramm":
            # Update TetrAMM settings
            if "ip" in data:
                service.settings["tetramm_ip"] = data["ip"]
                if service.controller:
                    service.controller.set_ip(data["ip"])

            if "port" in data:
                service.settings["tetramm_port"] = int(data["port"])
                if service.controller:
                    service.controller.set_port(int(data["port"]))

            # Charge channel is a software-side selection (not a device command),
            # so handle it separately from device_settings.
            if "charge_channel" in data:
                service.settings["tetramm_charge_channel"] = int(data["charge_channel"])
                if service.controller and hasattr(service.controller, "set_charge_channel"):
                    service.controller.set_charge_channel(int(data["charge_channel"]))

            # Device-specific settings (CHN, RNG, ASCII, etc.): kept in
            # conf/tetram.json and sent to the device (tetramm.py).
            if "device_settings" in data and service.controller:
                service.controller.set_device_settings(data["device_settings"])

        else:  # rbd9103
            # Update RBD 9103 settings. Port / baudrate / high_speed all require
            # closing the existing serial connection and reopening with the new
            # parameters, so collect the fact that we changed any of them and
            # call reset() once at the end.
            needs_reconnect = False

            # Store the device settings (range, filter, bias, input) before any
            # reconnect: initialize() sends the stored ones. Sent only to a device
            # reporting is_connected(), which a reconnect makes False until its
            # first sample, a save from the page (it always reconnects) dropped
            # them and restored the old ones.
            device_settings = {key: value for key, value in (data.get("device_settings") or {}).items()
                               if key in ("range", "filter", "input_mode", "bias")}
            if device_settings and service.controller and isinstance(getattr(service.controller, "settings", None), dict):
                service.controller.settings.update(device_settings)
                service.controller.write_settings()

            if "port" in data:
                # A port a slow-control device reads is not shared.
                from ...utils.serial_ports import identity
                owner = service.current_monitors.slow_control_port_owner(identity(data["port"]))
                if owner:
                    return jsonify({"error": f"{data['port']} is used by the slow-control "
                                             f"device \"{owner}\"."}), 409
                service.settings["rbd9103_port"] = data["port"]
                if service.controller:
                    service.controller.set_port(data["port"])
                    needs_reconnect = True

            if "baudrate" in data:
                service.settings["rbd9103_baudrate"] = int(data["baudrate"])
                if service.controller:
                    service.controller.set_baudrate(int(data["baudrate"]))
                    needs_reconnect = True

            if "high_speed" in data:
                service.settings["rbd9103_high_speed"] = bool(data["high_speed"])
                if service.controller:
                    service.controller.set_high_speed(bool(data["high_speed"]))
                    needs_reconnect = True

            if needs_reconnect and service.controller:
                try:
                    life(service.controller, 'reset')
                except Exception as e:
                    print(f"Failed to reset RBD 9103 after settings change: {e}")
                # The settings are saved either way, but a port that would not
                # open must not be reported as a plain success: say why.
                if isinstance(service.controller, RBD9103Controller) and not (
                        service.controller.serial_port and service.controller.serial_port.is_open):
                    reason = service.controller.last_error or "unknown error"
                    warning = (f"Settings saved, but {service.settings['rbd9103_port']} "
                               f"could not be opened: {reason}")
                    # "Permission denied" on Linux and macOS, "Access is
                    # denied" on Windows: the port is there and may not be
                    # opened. What to do about it differs by system.
                    if any(said in reason.lower() for said in ("permission denied", "access is denied",
                                                               "permissionerror")):
                        warning += " — " + platform_hints.serial_permission_hint()

            # Without a reconnect, send them to an open port now; after one,
            # initialize() has already sent them.
            elif device_settings and service.controller and service.controller.is_connected():
                setters = {"range": service.controller.set_range, "filter": service.controller.set_filter,
                           "input_mode": service.controller.set_input_mode, "bias": service.controller.set_bias}
                for key, value in device_settings.items():
                    setters[key](value)

        # Save settings to file
        service._save_settings()

        if warning:
            return jsonify({"message": "Settings updated", "warning": warning}), 200
        return jsonify({"message": "Settings updated successfully"}), 200

    except Exception as e:
        return jsonify({"error": f"Failed to update settings: {str(e)}"}), 500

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
        "modules": [info.describe() for info in service.current_modules.modules()],
        "active": service.settings.get("module_type", "tetramm"),
        "active_error": service.module_error,
        "plugins_dir": service.current_modules.plugins_dir(),
    })


def _plugin_or_refusal(key: str):
    """(None, refusal) when the generic settings routes cannot serve this module."""
    info = service.current_modules.get(key)
    if info is None:
        reason = service.current_modules.why_unavailable(key)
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
    return jsonify(service.plugin_settings_body(key))


@bp.route('/current/modules/<key>/settings', methods=['POST'])
@jwt_required_custom
def set_plugin_settings(key):
    """Change a plug-in's settings: names and values, checked against its schema."""
    info, refusal = _plugin_or_refusal(key)
    if refusal:
        return refusal
    body, status = service.save_plugin_settings(key, request.get_json(silent=True))
    return jsonify(body), status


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
    from ...services import metrics
    host, port = monitoring.carbon_target()
    builtin = host == metrics.BUILTIN_HOST
    return jsonify({
        "backend": metrics.BUILTIN if builtin else metrics.GRAPHITE,
        "graphite_host": "" if builtin else host,
        "graphite_port": port,
        "legacy": monitoring.legacy_current_target(service.settings),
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

    if not service.controller:
        return jsonify({
            "module_type": service.settings.get("module_type", "tetramm"),
            "connected": False,
            "running": False,
            "acquiring": False,
            "thread_alive": False
        })

    try:
        # Get basic status without calling potentially hanging methods
        module_type = service.settings.get("module_type", "tetramm")
        
        # Safely check basic controller state without socket operations
        basic_status = {
            "module_type": module_type,
            "running": service.running,
            "acquiring": getattr(service.controller, 'is_acquiring', False),
            "thread_alive": False,
            "connected": False,
            "settings": getattr(service.controller, 'settings', {})
        }
        if service.module_error:
            # The chosen module is not the one answering (see _nothing_measures).
            basic_status["module_error"] = service.module_error
        
        # Safely check thread status
        try:
            if hasattr(service.controller, 'acquisition_thread') and service.controller.acquisition_thread:
                basic_status["thread_alive"] = service.controller.acquisition_thread.is_alive()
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
                if getattr(service.controller, 'socket', None):
                    basic_status["connected"] = True
                else:
                    basic_status["connected"] = bool(service.controller.is_connected())
            elif module_type == "graphite":
                # "Connected" here means the metric is arriving, not that the
                # server answers — a reachable Graphite with a dead metric is
                # not a working current readout.
                basic_status["connected"] = service.controller.is_connected()
                basic_status["metric"] = getattr(service.controller, 'metric', '')
                basic_status["latest_measurement"] = float(service.controller.get_data())
            elif not service.module_error and service.current_modules.is_plugin(module_type):
                # Why it is not connected, in the instrument's own words.
                basic_status["last_error"] = getattr(service.controller, 'last_error', None)
                basic_status["connected"] = bool(service.controller.is_connected())
                if basic_status["connected"]:
                    basic_status["latest_measurement"] = float(service._charge_channel_reading())
            elif module_type == "rbd9103":
                basic_status["connected"] = service.controller.is_connected()
                if not basic_status["connected"]:
                    basic_status["last_error"] = getattr(service.controller, 'last_error', None)
                # Report whether the configured serial device file exists at all,
                # so the UI can distinguish "unplugged/missing port" from
                # "present but not yet producing samples".
                if hasattr(service.controller, 'port_exists'):
                    basic_status["port_exists"] = service.controller.port_exists()
                    basic_status["port"] = getattr(service.controller, 'port_name', None)
            # The reading the Overview shows (/current/data), for the modules
            # whose branch above did not give one.
            if basic_status["connected"] and "latest_measurement" not in basic_status:
                try:
                    if module_type == "tetramm" and not service._is_single_channel():
                        basic_status["latest_measurements"] = {
                            str(k): float(v) for k, v in service.controller.get_data().items()}
                    else:
                        basic_status["latest_measurement"] = float(service._charge_channel_reading())
                except Exception:
                    pass  # no reading yet; still connected
        except:
            basic_status["connected"] = False

        return jsonify(basic_status)
        
    except Exception as e:
        print(f"Error getting controller status: {e}")
        # Return default status if controller fails
        return jsonify({
            "module_type": service.settings.get("module_type", "tetramm"),
            "connected": False,
            "running": False,
            "acquiring": False,
            "thread_alive": False,
            "error": str(e)
        })

def _monitor_refusal(e: service.current_monitors.MonitorError):
    return jsonify({"message": str(e)}), e.status


@bp.route('/current/monitors', methods=['GET'])
@jwt_required_custom
def list_monitors():
    items = []
    if service.settings.get("module_type", "none") != "none":
        items.append(service._main_view())
    items += [service.monitors.view(c) for c in service.monitors.configs]
    return jsonify({"monitors": items, "charge_source": (service._main_id() if items and items[0]["is_charge_source"] else None),
                    "running": service.daq_mgr.is_running()})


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
        s = service.current_monitors.clean_settings(module, data.get("settings"))
        label = service.monitors.check(data.get("label"), module, s, service._all_monitors())
        taken = [m[0] for m in service._all_monitors()] + [service._main_id()]
        config = service.monitors.add(label, module, s, taken)
    except service.current_monitors.MonitorError as e:
        return _monitor_refusal(e)
    if service.settings.get("module_type", "none") == "none" and not service.daq_mgr.is_running():
        body, status = service.make_charge_source(config["id"])
        if status >= 400:
            # Not added after all: a monitor that was to give the charge and
            # cannot is not left behind as an ordinary one.
            try:
                service.monitors.remove(config["id"])
            except service.current_monitors.MonitorError:
                pass
            return jsonify(body), status
    return jsonify({"monitor": service.monitors.view(config) if service.monitors.get(config["id"]) else service._main_view()}), 201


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
    current_label = service._main_label() if monitor_id == service._main_id() else (service.monitors.get(monitor_id) or {}).get("label")
    if "label" in data and current_label is not None and service.daq_mgr.is_running() \
            and " ".join(str(data["label"] or "").split()) != current_label:
        return jsonify({"message": "Rename it once the run has stopped."}), 409
    try:
        if monitor_id == service._main_id():
            if "label" in data:
                module = service.settings.get("module_type", "none")
                service.settings["label"] = service.monitors.check(data["label"], module, service._main_settings(),
                                                   service._all_monitors(), exclude=monitor_id)
                service._save_settings()
            return jsonify({"monitor": service._main_view()})
        config = service.monitors.get(monitor_id)
        if config is None:
            return jsonify({"message": "No such monitor."}), 404
        changes = {}
        module = config["module_type"]
        s = service.current_monitors.clean_settings(module, data["settings"]) if "settings" in data else config.get("settings") or {}
        label = data.get("label", config["label"])
        changes["label"] = service.monitors.check(label, module, s, service._all_monitors(), exclude=monitor_id)
        if "settings" in data:
            changes["settings"] = s
        if "enabled" in data:
            changes["enabled"] = bool(data["enabled"])
        if "stats" in data:
            changes["stats"] = bool(data["stats"])
        config = service.monitors.update(monitor_id, changes)
    except service.current_monitors.MonitorError as e:
        return _monitor_refusal(e)
    return jsonify({"monitor": service.monitors.view(config)})


@bp.route('/current/monitors/<monitor_id>', methods=['DELETE'])
@jwt_required_custom
def remove_monitor(monitor_id):
    if monitor_id == service._main_id():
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
        service.monitors.remove(monitor_id)
    except service.current_monitors.MonitorError as e:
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
        from ...services.alerting import get_alert_manager
        rules = list(get_alert_manager().rules)
    except Exception:
        return []
    return [r.get("name") or r.get("id") for r in rules
            if (r.get("params") or {}).get("source") == "current_monitor"
            and (r.get("params") or {}).get("monitor") == monitor_id]

@bp.route('/current/charge_source', methods=['POST'])
@jwt_required_custom
def set_charge_source():
    """{id}: the monitor the charge is integrated from."""
    data = request.get_json(silent=True)
    monitor_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(monitor_id, str) or not monitor_id:
        return jsonify({"message": "Give the id of a monitor."}), 400
    body, status = service.make_charge_source(monitor_id)
    return jsonify(body), status
