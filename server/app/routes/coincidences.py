# app/routes/coincidences.py
"""
Online coincidences: the gates the operator defines, and what they produce.

The configuration is kept in conf/coincidences.json and may be changed during
a run: the builder then starts its gates over with the new definition. The
spectra come back as ROOT JSON, like every other histogram, so the frontend
draws them with the same JSROOT component.
"""

import os

import numpy as np
from flask import Blueprint, jsonify, request

from app.utils.jwt_utils import jwt_required_custom

from ..services import coincidences
from ..services.coincidences import MATRIX_BINS, get_coincidence_builder
from ..boards.spy import get_spy_manager
from ..services.histogram_config import get_histogram_config

TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

bp = Blueprint('coincidences', __name__)


def _builder():
    return get_coincidence_builder()


def _root():
    # PyROOT, or its stand-in where ROOT is not installed (utils/hist.py).
    from ..utils.hist import ROOT
    return ROOT


def _th1(name, title, arr, xmin, xmax, xtitle):
    ROOT = _root()
    hist = ROOT.TH1F(name, title, len(arr), xmin, xmax)
    buf = np.zeros(len(arr) + 2, dtype=np.float64)
    buf[1:-1] = arr
    hist.SetContent(np.ascontiguousarray(buf))
    hist.SetEntries(float(np.sum(arr)))
    hist.GetXaxis().SetTitle(xtitle)
    hist.SetStats(0)
    return hist


def _json(hist):
    data = get_spy_manager(test_flag=TEST_FLAG).convert_histogram_to_json(hist)
    return data if data else ("", 204)


def _empty(reason):
    ROOT = _root()
    hist = ROOT.TH1F("no_data", reason, 100, 0, 100)
    hist.SetStats(0)
    return _json(hist)


@bp.route('/coincidences/config', methods=['GET'])
@jwt_required_custom
def get_config():
    return jsonify(_with_revision(_builder().get_config())), 200


def _with_revision(cfg):
    # `revision`: sent back as `baseRevision` with a change, so a save made on
    # gates someone has changed since is refused rather than undoing theirs.
    return {**cfg, 'revision': coincidences.revision(cfg)}


@bp.route('/coincidences/config', methods=['PUT'])
@jwt_required_custom
def put_config():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({'error': 'The configuration is a JSON object.',
                        'message': 'The configuration is a JSON object.'}), 400
    base = payload.pop('baseRevision', None)
    # A whole configuration, as GET gives it: a body without the gates or the
    # Save choice would otherwise wipe the gates and switch Save as a side
    # effect of filling in the defaults.
    known = set(_builder().get_config()) | {'revision'}
    unknown = sorted(set(payload) - known)
    missing = [k for k in ('gates', 'raw_data', 'coincidence_file') if k not in payload]
    problem = (f'Unknown field: {unknown[0][:60]}.' if unknown
               else f'Send the whole configuration (as GET gives it): {missing[0]} is missing.' if missing
               else 'gates is a list.' if not isinstance(payload.get('gates'), list)
               else 'raw_data and coincidence_file are true or false.'
               if not (isinstance(payload.get('raw_data'), bool) and isinstance(payload.get('coincidence_file'), bool))
               else None)
    if problem:
        return jsonify({'error': problem, 'message': problem}), 400
    payload.pop('revision', None)
    try:
        saved = _builder().set_config(payload, base_revision=base)
    except coincidences.StaleConfig as e:
        return jsonify({'error': str(e), 'message': str(e), 'code': 'stale',
                        'config': _with_revision(_builder().get_config())}), 409
    except ValueError as e:
        return jsonify({'error': str(e), 'message': str(e)}), 400
    # The Histograms page shows the gates' spectra, with their ROIs.
    get_histogram_config().sync_coincidences(saved.get('gates', []))
    return jsonify(_with_revision(saved)), 200


@bp.route('/coincidences/status', methods=['GET'])
@jwt_required_custom
def get_status():
    return jsonify(_builder().status()), 200


@bp.route('/coincidences/reset', methods=['POST'])
@jwt_required_custom
def reset():
    _builder().reset()
    return jsonify({'ok': True}), 200


@bp.route('/coincidences/<gate_id>/align', methods=['POST'])
@jwt_required_custom
def align(gate_id):
    try:
        # The revisions before and after: a page whose gates were the "before"
        # ones takes the "after" as its own; any other is out of date anyway.
        builder = _builder()
        offsets = builder.align(gate_id)
        return jsonify({'offsets_ns': offsets, 'revision_before': getattr(builder, 'last_align_base', None),
                        'revision': coincidences.revision(builder.get_config())}), 200
    except coincidences.StaleConfig as e:
        return jsonify({'error': str(e), 'message': str(e), 'code': 'stale',
                        'config': _with_revision(_builder().get_config())}), 409
    except ValueError as e:
        return jsonify({'error': str(e)}), 400


@bp.route('/coincidences/<gate_id>/spectrum/<board_id>/<int:channel>', methods=['GET'])
@jwt_required_custom
def spectrum(gate_id, board_id, channel):
    """The gated (or vetoed) energy spectrum of one channel of the gate, with
    the channel's calibration and the dashboard's rebinning, like its singles."""
    if _root() is None:
        return jsonify({'error': 'ROOT is not available'}), 503
    arr = _builder().spectrum(gate_id, f"{board_id}:{channel}")
    if arr is None:
        return _empty("Not part of the gates of this run")
    hist = _th1(f"coinc_{gate_id}_{board_id}_{channel}", "Gated spectrum", arr, 0, len(arr), "")
    spy = get_spy_manager(test_flag=TEST_FLAG)
    from .. import boards as board_domain
    from ..boards.spy import calibrate_x_axis
    boards = board_domain.get_manager().get_boards()
    name = next((str(b['name']) for b in boards if str(b['id']) == str(board_id)), None)
    if name:
        offset, slope = spy._read_calibration(name, str(board_id), int(channel))
        if (offset, slope) != (0.0, 1.0):
            calibrate_x_axis(hist, offset, slope)
    if spy.rebin_factor > 1:
        hist.Rebin(spy.rebin_factor)
    return _json(hist)


@bp.route('/coincidences/<gate_id>/dt/<board_id>/<channel>/<partner>', methods=['GET'])
@jwt_required_custom
def dt(gate_id, board_id, channel, partner):
    """Δt = t(partner) - t(channel). `partner` is 'board:channel', or '*' for
    all partners together; channel '*' sums the gate's channels too."""
    if _root() is None:
        return jsonify({'error': 'ROOT is not available'}), 503
    key = "*" if channel == "*" else f"{board_id}:{channel}"
    got = _builder().dt(gate_id, key, partner)
    if got is None:
        return _empty("No Δt spectrum for this pair")
    arr, rng = got
    return _json(_th1(f"dt_{gate_id}", "Δt to partner", arr, -rng, rng, "t(partner) - t(channel) [ns]"))


@bp.route('/coincidences/<gate_id>/sum', methods=['GET'])
@jwt_required_custom
def sum_spectrum(gate_id):
    """The gate's sum spectrum, already in keV: the energies were calibrated
    hit by hit before being added, so no axis mapping and no rebinning here —
    the operator chose its bin width."""
    if _root() is None:
        return jsonify({'error': 'ROOT is not available'}), 503
    got = _builder().sum_spectrum(gate_id)
    if got is None:
        return _empty("The sum spectrum is off for this gate")
    arr, bin_kev = got
    hist = _th1(f"sum_{gate_id}", "Sum spectrum", arr, 0.0, len(arr) * bin_kev, "Sum energy (keV)")
    hist.GetYaxis().SetTitle("Counts / bin")
    return _json(hist)


@bp.route('/coincidences/<gate_id>/matrix', methods=['GET'])
@jwt_required_custom
def matrix(gate_id):
    ROOT = _root()
    if ROOT is None:
        return jsonify({'error': 'ROOT is not available'}), 503
    got = _builder().matrix(gate_id)
    if got is None:
        return _empty("The matrix is off for this gate")
    m, (bx, by) = got
    hist = ROOT.TH2F(f"mat_{gate_id}", "Energy vs partner energy",
                     MATRIX_BINS, 0, bx, MATRIX_BINS, 0, by)
    content = np.zeros((MATRIX_BINS + 2, MATRIX_BINS + 2), dtype=np.float64)
    content[1:-1, 1:-1] = m.T
    hist.SetContent(np.ascontiguousarray(content).ravel())
    hist.SetEntries(float(m.sum()))
    hist.SetStats(0)
    return _json(hist)
