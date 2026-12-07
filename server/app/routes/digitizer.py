# app/routes/digitizer.py
import os
import json
from functools import wraps

from flask import Blueprint, request, jsonify

from ..utils.jwt_utils import jwt_required_custom
from ..services.daq_manager import get_daq_manager
from ..services.board_scanner import get_board_scanner, detect_a4818_pids
from ..utils.safe_registers import safe_register_names
from ..utils import register_maps
from ..utils.board_files import BOARD_FILE_LOCK, write_json_atomic

bp = Blueprint('digitizer', __name__)

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

# Initialize DAQ manager
daq_mgr = get_daq_manager(test_flag=TEST_FLAG)

# Board discovery ("what is plugged in?"), shared process-wide: one scan at a time
scanner = get_board_scanner(test_flag=TEST_FLAG)


# Every route that reads, changes and rewrites a board's JSON file holds
# BOARD_FILE_LOCK (utils/board_files.py) for the whole read-modify-write: the
# server runs several request threads, and two interleaved rewrites lose an
# edit. Writes are atomic (write_json_atomic).


def board_file_locked(fn):
    """Run a board-file read-modify-write route under BOARD_FILE_LOCK."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        with BOARD_FILE_LOCK:
            return fn(*args, **kwargs)
    return wrapper


def load_board_config(board_id: str) -> dict:
    """
    Load configuration for a specific board.
    
    Args:
        board_id: Board ID string
        
    Returns:
        Board configuration dictionary
    """
    board_info = daq_mgr.get_board_info(board_id)
    if not board_info:
        return None
    
    filename = f"conf/{board_info['name']}_{board_info['id']}.json"
    try:
        with open(filename, 'r') as f:
            config = json.load(f)
    except Exception:
        return None
    # One key per register, reg_<address in hex>: older dumps named channel
    # 1 and up in decimal. Saved back in this form on the next change.
    if isinstance(config, dict) and isinstance(config.get('registers'), dict):
        config['registers'] = register_maps.normalise_keys(config['registers'])
    return config


def _register_key(registers: dict, setting: str) -> str:
    """The key of a register a request names: as it is, in other capitals, or
    as an older dump named it (reg_4384 for 0x1120)."""
    if setting in registers:
        return setting
    found = next((k for k in registers if k.lower() == setting.lower()), None)
    if found:
        return found
    digits = setting[4:] if setting.lower().startswith('reg_') else setting
    if digits.isdigit():
        legacy = register_maps.key(int(digits))
        if legacy in registers:
            return legacy
    return setting

def save_board_config(board_id: str, config: dict) -> bool:
    """
    Save configuration for a specific board.
    
    Args:
        board_id: Board ID string
        config: Configuration dictionary
        
    Returns:
        True if successful, False otherwise
    """
    board_info = daq_mgr.get_board_info(board_id)
    if not board_info:
        return False
    
    filename = f"conf/{board_info['name']}_{board_info['id']}.json"
    try:
        # A complete copy swapped in: a reader never sees half a file.
        write_json_atomic(filename, config, backup=True)
        return True
    except Exception:
        return False

@bp.route('/digitizer/boards', methods=['GET'])
@jwt_required_custom
def get_boards():
    """Get list of all configured boards."""
    boards = daq_mgr.get_boards()
    if boards is None:
        return jsonify(-1)
    return jsonify(boards)

@bp.route('/digitizer/connectivity', methods=['GET'])
@jwt_required_custom
def get_board_connectivity():
    """Get connectivity status of all boards."""
    try:
        connectivity = daq_mgr.check_board_connectivity()
        return jsonify(connectivity)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@bp.route('/digitizer/scan', methods=['POST'])
@jwt_required_custom
def start_board_scan():
    """
    Scan the links for digitizers.

    Probing opens boards, so it cannot happen during a run: while the DAQ is
    running the boards belong to caendaq, and a probe would either fail or
    disturb the acquisition.
    """
    if daq_mgr.is_running():
        return jsonify({'message': 'Cannot scan for boards while a run is in progress. '
                                   'Stop the run first.'}), 409

    options = request.get_json(silent=True) or {}

    # Not while a run is starting or stopping either: the run lock is held then.
    if not daq_mgr.run_lock.acquire(blocking=False):
        return jsonify({'message': 'A run is starting or stopping: scan once it has.'}), 409
    try:
        if daq_mgr.is_running():
            return jsonify({'message': 'Cannot scan for boards while a run is in progress. '
                                       'Stop the run first.'}), 409
        status = scanner.start(options, daq_mgr.get_boards())
    except ValueError as e:
        # Bad options (an impossible VME range, nothing enabled) — the message
        # says what to change.
        return jsonify({'message': str(e)}), 400
    except RuntimeError as e:
        return jsonify({'message': str(e)}), 409
    finally:
        daq_mgr.run_lock.release()

    return jsonify(status), 202


@bp.route('/digitizer/scan', methods=['GET'])
@jwt_required_custom
def get_board_scan_status():
    """Progress and results of the current or last scan."""
    return jsonify(scanner.get_status())


@bp.route('/digitizer/scan/cancel', methods=['POST'])
@jwt_required_custom
def cancel_board_scan():
    """Stop a running scan after the probe in flight."""
    cancelled = scanner.cancel()
    if not cancelled:
        return jsonify({'message': 'No scan is running.'}), 409
    return jsonify(scanner.get_status())


@bp.route('/digitizer/scan/a4818', methods=['GET'])
@jwt_required_custom
def get_a4818_pids():
    """PIDs of A4818 adapters found on the USB bus, to pre-fill the scan options."""
    return jsonify({'pids': detect_a4818_pids()})


@bp.route('/digitizer/polarity/<id>/<channel>', methods=['GET'])
@jwt_required_custom
def get_polarity(id, channel):
    """Get input polarity setting for a specific channel."""
    if not str(channel).isdigit():
        return jsonify(-1)
    key = register_maps.key(0x1080 + int(channel) * 0x100)

    config = load_board_config(id)
    if not config:
        return jsonify(-1)

    try:
        value = config['registers'][key]['value']
        value = int(value, 16)
        value = (value >> 16) & 1
        return jsonify(value)
    except Exception:
        return jsonify(-1)

def _bit_value():
    """The 0 or 1 of a POST body {"value": …} (also true/false), or None."""
    value = (request.get_json(silent=True) or {}).get('value')
    if isinstance(value, bool):
        return int(value)
    return int(value) if str(value) in ('0', '1') else None


def _refused(message, status=400):
    """A refusal as every route words it: {"message"}; the old -1 kept beside
    it for scripts written against the bare answer."""
    return jsonify({'message': message, 'error': message, 'result': -1}), status


def _channel_count(id, config) -> int:
    """How many channels the board has: from its configuration, else from the
    board list; 64 at most (the widest CAEN board)."""
    try:
        n = int((config.get('board') or {}).get('NbChannels') or 0)
    except (TypeError, ValueError):
        n = 0
    if not n:
        info = daq_mgr.get_board_info(str(id)) or {}
        try:
            n = int(info.get('chan') or 0)
        except (TypeError, ValueError):
            n = 0
    return min(n, 64) if n > 0 else 64


def _set_channel_bit(id, channel, key_of, shift_of, what):
    value = _bit_value()
    if value is None:
        return _refused('The value is 0 or 1.')
    if not str(channel).isdigit():
        return _refused(f'"{channel}" is not a channel number.')
    config = load_board_config(id)
    if not config or 'registers' not in config:
        return _refused(f'No configuration for board {id}.', 404)
    n = _channel_count(id, config)
    ch = int(channel)
    if ch >= n:
        return _refused(f'Board {id} has channels 0 to {n - 1}.')
    key = key_of(ch)
    register = config['registers'].get(key)
    if register is None:
        return _refused(f'Board {id} has no {what} register for channel {ch}.', 404)
    try:
        previous = int(str(register['value']), 16)
    except (KeyError, ValueError):
        return _refused(f'The {what} register of board {id} holds no number.', 409)
    bit = shift_of(ch)
    register['value'] = hex((previous & ~(1 << bit)) | (value << bit))
    if not save_board_config(id, config):
        return _refused('Could not save the configuration.', 500)
    return jsonify(0)


@bp.route('/digitizer/polarity/<id>/<channel>', methods=['POST'])
@jwt_required_custom
@board_file_locked
def set_polarity(id, channel):
    """Set input polarity for a specific channel: {"value": 0 (positive) or 1 (negative)}."""
    return _set_channel_bit(id, channel, lambda ch: register_maps.key(0x1080 + ch * 0x100),
                            lambda ch: 16, 'polarity')

@bp.route('/digitizer/channel/<id>/<channel>', methods=['GET'])
@jwt_required_custom
def get_channel_enable(id, channel):
    """Get channel enable status."""
    key = register_maps.key(0x8120)

    config = load_board_config(id)
    if not config:
        return jsonify(-1)

    try:
        value = config['registers'][key]['value']
        value = int(value, 16)
        value = (value >> int(channel)) & 1
        return jsonify(value)
    except Exception:
        return jsonify(-1)

@bp.route('/digitizer/channel/<id>/<channel>', methods=['POST'])
@jwt_required_custom
@board_file_locked
def set_channel_enable(id, channel):
    """Switch a channel on or off: {"value": 0 or 1}."""
    return _set_channel_bit(id, channel, lambda ch: register_maps.key(0x8120),
                            lambda ch: ch, 'channel enable')

@bp.route('/digitizer/<id>/<setting>', methods=['GET'])
@jwt_required_custom
def get_setting(id, setting):
    """Get a generic register setting."""
    config = load_board_config(id)
    if not config:
        return jsonify(-1)

    try:
        key = _register_key(config['registers'], f"reg_{setting}")
        value = config['registers'][key]['value']
        value = int(value, 16)
        return jsonify(value)
    except Exception:
        return jsonify(-1)

@bp.route('/digitizer/<id>/setting/<setting>', methods=['POST'])
@jwt_required_custom
def set_setting_online(id, setting):
    """
    Change a register, optionally writing it straight to the board.

    Without 'online' this is the plain configuration edit: the value lands in
    the board's JSON and takes effect the next time a run configures the board.
    With 'online' the value is *also* written to the board itself, so the effect
    is immediate — the point of tuning while watching a spectrum.

    The configuration is always updated, even when the board write is refused or
    fails, so the two never drift apart: what you see in the tuner is what the
    next run will apply.
    """
    data = request.get_json(silent=True) or {}
    if 'value' not in data:
        return jsonify({'message': 'A value is required.'}), 400

    raw = data['value']
    value = None
    if isinstance(raw, int) and not isinstance(raw, bool):
        value = raw
    elif isinstance(raw, float) and raw.is_integer():
        value = int(raw)
    elif isinstance(raw, str):
        try:
            value = int(raw.strip(), 0)      # 144, 0x90
        except ValueError:
            value = None
    if value is None:
        return jsonify({'message': f"'{raw}' is not a whole number (write 144 or 0x90)."}), 400
    if not 0 <= value <= 0xFFFFFFFF:
        return jsonify({'message': 'A register holds 0 to 4294967295 (0xFFFFFFFF).'}), 400

    online = bool(data.get('online', False))

    # The file under the lock; the board write (which may be slow, or hang on
    # a board that does not answer) after it, outside the lock.
    with BOARD_FILE_LOCK:
        config = load_board_config(id)
        if not config or 'registers' not in config:
            return jsonify({'message': 'No register configuration for this board.'}), 404
        # reg_106c and reg_106C are one register; reg_4384 is 0x1120 in an older dump.
        setting = _register_key(config['registers'], setting)
        if setting not in config['registers']:
            return jsonify({'message': f"Board has no register '{setting}'."}), 404

        register = config['registers'][setting]
        config['registers'][setting]['value'] = hex(value)
        if not save_board_config(id, config):
            return jsonify({'message': 'Could not save the configuration.'}), 500

    result = {'saved': True, 'written': False,
              'reason': '' if online else 'Saved for the next run; not written to the board (online was not asked).',
              'via': '',
              'address': register.get('address', ''), 'value': hex(value)}

    if online:
        try:
            address = int(str(register.get('address', '0')), 16)
        except ValueError:
            result['reason'] = 'This register has no usable address in the configuration.'
            return jsonify(result)
        result.update(daq_mgr.write_board_register(str(id), address, value))

    return jsonify(result)


@bp.route('/digitizer/<id>/online_registers', methods=['GET'])
@jwt_required_custom
def get_online_registers(id):
    """
    The registers of this board that may be written while it is acquiring.

    The tuner asks for this once so it can mark which fields are tunable online
    before the operator changes anything, rather than finding out per write.
    """
    board_info = daq_mgr.get_board_info(id)
    if not board_info:
        return jsonify({'message': 'Board not found'}), 404
    dpp = board_info.get('dpp', 'DPP-PSD')
    return jsonify({'dpp': dpp, 'registers': safe_register_names(
        dpp, board_info.get('name'), board_info.get('amc_firmware'))})


@bp.route('/digitizer/<id>/info', methods=['GET'])
@jwt_required_custom
def get_board_info(id):
    """Get detailed information about a specific board."""
    board_info = daq_mgr.get_board_info(id)
    if board_info:
        return jsonify(board_info)
    else:
        return jsonify({'message': 'Board not found'}), 404

@bp.route('/digitizer/<id>/config', methods=['GET'])
@jwt_required_custom
def get_full_config(id):
    """Get complete configuration for a board."""
    config = load_board_config(id)
    if config:
        return jsonify(config)
    else:
        return jsonify({'message': 'Configuration not found'}), 404

@bp.route('/digitizer/<id>/config', methods=['POST'])
@jwt_required_custom
@board_file_locked
def set_full_config(id):
    """Set complete configuration for a board."""
    new_config = request.get_json(silent=True)

    # What every reader of the file expects; anything else would replace a
    # working configuration with one no run could apply.
    if not isinstance(new_config, dict) or not isinstance(new_config.get('registers'), dict):
        return jsonify({'message': 'Invalid configuration: an object with its registers is expected.'}), 400
    if not daq_mgr.get_board_info(id):
        return jsonify({'message': 'Board not found'}), 404

    if save_board_config(id, new_config):
        return jsonify({'message': 'Configuration updated successfully'})
    else:
        return jsonify({'message': 'Failed to update configuration'}), 500

@bp.route('/digitizer/<id>/registers', methods=['GET'])
@jwt_required_custom
def get_all_registers(id):
    """Get all register values for a board."""
    config = load_board_config(id)
    if not config or 'registers' not in config:
        return jsonify({'message': 'Registers not found'}), 404
    return jsonify(_registers_view(config['registers']))


@bp.route('/digitizer/<id>/run_registers', methods=['GET'])
@jwt_required_custom
def get_run_registers(id):
    """
    The registers that produced the live spectra: during a run, the ones the
    run started with; between runs, the saved configuration, which the next
    run will use.

    During a run, 'scale_changed' lists per channel the energy-scale fields
    (fine gain, rescaling, decimation, rise and decay time) written to the
    board since the start: that channel's spectrum then mixes two scales.

    {'source': 'run' | 'saved', 'run': <run number>, 'registers': {...},
     'scale_changed': {<channel>: [<field>, ...]}}
    """
    running = daq_mgr.run_registers(id)
    if running is not None:
        return jsonify({'source': 'run', 'run': daq_mgr.get_run_number(),
                        'registers': _registers_view(register_maps.normalise_keys(running)),
                        'scale_changed': {str(ch): f for ch, f in daq_mgr.run_scale_changes(id).items()}})
    config = load_board_config(id)
    if not config or 'registers' not in config:
        return jsonify({'message': 'Registers not found'}), 404
    return jsonify({'source': 'saved', 'run': daq_mgr.get_run_number(),
                    'registers': _registers_view(config['registers']), 'scale_changed': {}})


def _registers_view(raw_registers: dict) -> dict:
    """A register dump with each value in hex and decimal, for the frontend."""
    registers = {}
    for reg_name, reg_data in raw_registers.items():
        try:
            registers[reg_name] = {
                'value_hex': reg_data['value'],
                'value_dec': int(reg_data['value'], 16),
                'name': reg_data.get('name', 'No description'),
                'channel': reg_data.get('channel', 0),
                'address': reg_data.get('address', 'N/A')
            }
        except Exception:
            registers[reg_name] = {
                'value_hex': reg_data['value'],
                'value_dec': 0,
                'name': reg_data.get('name', 'No description'),
                'channel': reg_data.get('channel', 0),
                'address': reg_data.get('address', 'N/A')
            }
    return registers

@bp.route('/digitizer/available_settings', methods=['GET'])
@jwt_required_custom
def get_available_settings():
    """Get list of available register settings."""
    # Per board model and DPP when asked (?model=V1724&dpp=DPP-PHA), else the
    # x725/x730 maps every board without a known family gets.
    model = (request.args.get('model') or '')[:40]
    dpp = request.args.get('dpp') or ''
    amc = (request.args.get('amc_firmware') or '')[:40]
    if dpp:
        maps = {dpp: register_maps.register_map(model or None, dpp, amc or None)}
    else:
        maps = {kind: register_maps.register_map(model or None, kind, amc or None)
                for kind in ('DPP-PHA', 'DPP-PSD')}
    return jsonify({
        'common_registers': {kind: {f'0x{addr:04X}': name for addr, name in regs.items()}
                             for kind, regs in maps.items()},
        'description': 'Register addresses (channel 0 or board) and names, per DPP firmware',
    })