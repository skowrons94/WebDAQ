"""Authenticated local tuner dashboard API."""
import os
import threading
from pathlib import Path
from flask import Blueprint, current_app, jsonify, request, send_file
from ..utils.jwt_utils import jwt_required_custom
from ..services.autotune import TunerManager, read_json
from ..boards.manager import get_manager as get_daq_manager
from ..boards.routes_caen import load_board_config

bp = Blueprint('autotune', __name__, url_prefix='/autotune')
_instances = {}
_lock = threading.RLock()


def manager():
    root = Path(current_app.config.get('AUTOTUNE_ROOT') or os.environ.get('AUTOTUNE_ROOT') or Path(__file__).resolve().parents[3] / 'tools' / 'autotune')
    if not (root / 'ui_parameters.py').is_file():
        raise ValueError('Tuner engine is not installed on this server')
    profile = Path.cwd().resolve()
    url = current_app.config.get('AUTOTUNE_API_URL') or os.environ.get('AUTOTUNE_API_URL', 'http://127.0.0.1:5001')
    key = (str(root), str(profile), url)
    with _lock:
        if key not in _instances:
            _instances[key] = TunerManager(root, profile, url)
        _instances[key].api_token=request.headers.get('Authorization','').removeprefix('Bearer ').strip()
        return _instances[key]


def initial_registers(board='0', channel=1):
    m=manager();board,channel=m.schema.validate_target(board,channel)
    config=load_board_config(board) or {}
    result={}
    for key,value in config.get('registers',{}).items():
        raw=value.get('value','0x0');result[key]=dict(value_dec=int(raw,0)if isinstance(raw,str)else int(raw))
    result=m.schema.canonical_registers(result,channel)
    if 'reg_1180'not in result:raise ValueError(f'Configuration B{board}/Ch{channel} unavailable')
    return result


def preflight(targets):
    daq=get_daq_manager()
    if daq.test_flag:raise RuntimeError('Starting is disabled on a simulated backend')
    if daq.is_running():raise RuntimeError('Stop the active run before starting the tuner')
    boards={str(b['id']):b for b in daq.get_boards()};connections=daq.check_board_connectivity()
    for target in targets:
        board=boards.get(target['board']);channel=target['channel']
        if not board or '724'not in board.get('name','') or board.get('dpp')!='DPP-PHA':raise RuntimeError('The engine requires x724 DPP-PHA boards')
        if channel>=int(board.get('chan',0)):raise ValueError('Channel is not present on the selected board')
        state=connections.get(target['board'],{})
        if not state.get('connected') or state.get('failed'):raise RuntimeError(f"Board {target['board']} disconnected or failed")
        mask=initial_registers(target['board'],channel).get('reg_8120',{}).get('value_dec')
        if mask is not None and not(mask&(1<<channel)):raise RuntimeError(f"B{target['board']}/Ch{channel}: channel disabled; enable it before tuning")


@bp.get('/status')
@jwt_required_custom
def status():
    daq = get_daq_manager()
    boards = daq.get_boards() or []
    connection = daq.check_board_connectivity()
    data = dict(available=False, api_url=current_app.config.get('AUTOTUNE_API_URL') or os.environ.get('AUTOTUNE_API_URL', 'http://127.0.0.1:5001'), running=daq.is_running(),
                boards=[{**b, 'connection': connection.get(str(b['id']), {})} for b in boards],
                physical=not daq.test_flag, supported_family='x724 DPP-PHA')
    try:
        m = manager()
        job = m.job()
        board,channel=m.schema.validate_target(request.args.get('board','0'),int(request.args.get('channel','1')))
        for b in data['boards']:
            b['tuner_supported']='724'in b.get('name','') and b.get('dpp')=='DPP-PHA'
            raw=(load_board_config(str(b['id']))or{}).get('registers',{}).get('reg_8120',{}).get('value')
            mask=int(raw,0)if isinstance(raw,str)else raw
            b['enabled_channels']=[i for i in range(int(b.get('chan',0)))if mask is None or(mask&(1<<i))]
        try:
            parameters = m.catalog(initial_registers(board,channel))
            parameter_error = None
        except (ValueError, KeyError, IndexError, OverflowError) as e:
            parameters = []
            parameter_error = str(e)
        last_plan=read_json(m.runtime/((job or{}).get('id','')+'.json'),{})
        last_controls=next((t.get('options')for t in last_plan.get('targets',[])if str(t['board'])==board and t['channel']==channel),None)
        data.update(available=True,last_controls=last_controls, parameters=parameters, parameter_error=parameter_error, job=job,freeze_job=m.freeze_status(),
                    external_busy=m.external_busy() and not (job and job['active']),
                    target=m.schema.saved_target(m.root,board,channel),selected_target=dict(board=board,channel=channel),
                    usb_nodes=[p.name for p in Path('/dev/usb').glob('v1718_*')],
                    connection_check=read_json(m.root.parent / 'connections/runtime/status.json', {}),
                    reconnecting=False)
    except (ValueError, OSError) as e:
        data['reason'] = str(e)
    return jsonify(data)


@bp.get('/sessions')
@jwt_required_custom
def sessions():
    try: return jsonify(manager().list_sessions())
    except ValueError as e: return jsonify(error=str(e)), 503


@bp.get('/sessions/<name>')
@jwt_required_custom
def session(name):
    try: return jsonify(manager().details(name))
    except ValueError as e: return jsonify(error=str(e)), 404


@bp.get('/sessions/<name>/live-plot')
@jwt_required_custom
def live_plot(name):
    try:return jsonify(manager().live_plot(name))
    except ValueError as e:return jsonify(error=str(e)),404


@bp.get('/sessions/<name>/plot/<int:index>')
@jwt_required_custom
def plot(name, index):
    try: return jsonify(manager().plot(name, index))
    except ValueError as e: return jsonify(error=str(e)), 404


@bp.get('/sessions/<name>/files/<path:relative>')
@jwt_required_custom
def artifact(name, relative):
    try: return send_file(manager().file(name, relative), conditional=True)
    except ValueError as e: return jsonify(error=str(e)), 404


@bp.post('/start')
@jwt_required_custom
def start():
    try:
        with _lock:
            m=manager();body=request.get_json(silent=True)
            return jsonify(m.start(body, initial_registers, lambda:preflight(m.targets(body)))), 202
    except (ValueError, KeyError, TypeError) as e: return jsonify(error=str(e)), 400
    except RuntimeError as e: return jsonify(error=str(e)), 409


@bp.post('/stop')
@jwt_required_custom
def stop():
    try: return jsonify(manager().stop()), 202
    except (ValueError, RuntimeError) as e: return jsonify(error=str(e)), 409


@bp.post('/reconnect')
@jwt_required_custom
def reconnect():
    try:
        m = manager()
        with _lock:
            if get_daq_manager().is_running() or m.external_busy() or (m.job() or {}).get('active'):
                raise RuntimeError('Reconnection is disabled during acquisition or tuning')
            daq = get_daq_manager()
            boards = daq.get_boards() or []
            failed = [str(b['id']) for b in boards if not daq.refresh_board_connection(str(b['id']))]
        return jsonify(message='Board connection refresh complete', failed=failed, refreshed=len(boards)-len(failed)), 207 if failed else 200
    except (ValueError, RuntimeError) as e: return jsonify(error=str(e)), 409


@bp.get('/checkpoints')
@jwt_required_custom
def checkpoints():
    return jsonify(manager().list_checkpoints())

@bp.post('/freeze')
@jwt_required_custom
def freeze():
    try:
        return jsonify(manager().freeze()),202
    except (ValueError,RuntimeError) as e:return jsonify(error=str(e)),409

@bp.post('/resume/<name>')
@jwt_required_custom
def resume(name):
    try:
        return jsonify(manager().resume(name,initial_registers,preflight)),202
    except (ValueError,RuntimeError) as e:return jsonify(error=str(e)),409
