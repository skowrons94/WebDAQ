"""
Online coincidences between channels, configured from the Coincidences page.

The operator describes what to look at as *gates*, each one a sentence:

    "Spectrum of <channels> [in coincidence with | with a veto from]
     <partner channels> within ±<window> ns [at least <n> of them]"

and gets, per gate and live during the run: the gated (or vetoed) energy
spectrum of each channel, the Δt spectrum between each channel and each
partner (to choose the window and align the channels in time), optionally
the energy-energy matrix, the sum spectrum, and the rates.

How it works
------------
Every board involved exports its hits (caendaq/sis3316daq ``take_hits``: time
in ps, energy, channel, flags — 16 bytes each, off unless a gate needs it).
Hits can only be compared on one clock, so boards are grouped into clock
domains: the CAEN boards of a synchronised chain share one, every other board
is its own. A gate must stay inside one domain.

Per domain the builder keeps the recent hits sorted in time (after the
per-channel offsets). The boards do not deliver in time order — a channel's
events wait in the board until its aggregate is full — so a hit is only
evaluated once every live board of the domain has delivered data at least
``latency`` later: then nothing earlier can still arrive. A hit that does
arrive later than that is counted as *late* and left out (it is still in the
singles spectra and the file). Raise the latency if late hits appear; it
costs memory and display delay only.

Memory is bounded: the pending hits (16 bytes each) are capped at
MAX_PENDING_HITS, the oldest evaluated early beyond it, which is counted.
Spectra are fixed-size arrays; nothing grows with the run length.

Sum spectrum
------------
A coincidence gate can also fill the spectrum of the summed calibrated energy
(keV) of each hit that passes and of its partners within the window: every
partner hit ("all"), or the nearest hit of each partner channel ("nearest").
When a channel is both a gate channel and a partner, one event would be summed
once from each of its hits; it is summed only from its earliest hit (the
*anchor*): a hit is skipped when an earlier hit within the window could have
summed it. The calibrations are read when the gate is set up and checked
again every second; a change starts the sum spectrum over, since its bins
would no longer mean the same energies.

Energy conditions and the coincidence file
------------------------------------------
Every pair of a hit and a partner within the window is listed, so a condition
applies to exactly the hits it names (GateState.evaluate): an energy window on
the gated hit, one on each partner, a match of a partner's energy to the hit's,
a window on the sum. A gate with "write" on hands its accepted coincidences to
the domain's EventAssembler, which merges those overlapping in time into
events and writes them to the coincidence file (services/coincidence_file.py)
once nothing still to be evaluated can join them. With the raw data off, the
boards hold their readout rather than drop a hit (HitSource.lossless).
"""

import json
import math
import logging
import os
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from ..utils.files import replace as replace_file
from ..utils import platform_hints

logger = logging.getLogger(__name__)

CONFIG_FILE = os.path.join("conf", "coincidences.json")
SCHEMA_VERSION = 1

TICK_S = 0.25                 # how often hits are collected and evaluated
DT_BINS = 1000                # Δt spectrum bins over [-dt_range, +dt_range]
MATRIX_BINS = 512             # energy-energy matrix, per axis
MAX_PENDING_HITS = 4_000_000  # ~100 MB per domain at most (25 bytes a hit)
MAX_PAIRS_PER_TICK = 5_000_000  # Δt pairs filled per gate and tick (bounds a burst)
IDLE_BOARD_S = 10.0           # a board silent this long no longer holds the domain back
RATE_WINDOW_S = 5.0

MAX_GATES = 16
MAX_CHANNELS_PER_SIDE = 32
MAX_SUM_BINS = 65536          # sum spectrum, uint32: 256 kB per gate at most
CALIB_CHECK_S = 1.0           # how often the sum's calibrations are compared with the files

# Largest time offset of a channel, ns (1 s): finite and bounded, so a typo
# (NaN, 1e300) cannot make every later start fail.
MAX_OFFSET_NS = 1e9

DEFAULT_CONFIG: Dict[str, Any] = {
    "version": SCHEMA_VERSION,
    "latency_ms": 2000,
    "offsets_ns": {},
    # False: a saved run writes no raw data files (.caendat, SIS3316 .h5),
    # only the coincidence file of the gates with "write" on.
    "raw_data": True,
    # Whether a saved run writes the coincidence file (of the gates with
    # "write" on). Chosen with raw_data in the run panel: "Save".
    "coincidence_file": False,
    "gates": [],
}

DEFAULT_GATE: Dict[str, Any] = {
    "name": "",
    "enabled": True,
    "channels": [],
    "partners": [],
    "mode": "coincidence",        # or "anticoincidence" (veto)
    "window_ns": 100.0,
    # Coincidence: partner channels that must fire. 0 keeps every hit of the
    # channels, with whatever partners it has (a sum of detectors).
    "min_partners": 1,
    "dt_range_ns": 1000.0,
    "matrix": False,
    "sum": False,                 # sum spectrum, coincidence gates only
    "sum_partners": "all",        # or "nearest": the nearest hit of each partner channel
    "sum_max_kev": 16384.0,
    "sum_bin_kev": 1.0,
    # Energy conditions, each None (off) or as below.
    "channel_energy": None,       # {"low", "high", "unit": "keV" | "ADC"}: the gated hit
    "partner_energy": None,       # the same, for a partner hit to count
    "sum_energy": None,           # {"low", "high"} keV: hit + partners (as for the sum spectrum)
    "match_kev": None,            # a partner counts only within ± this many keV of the hit
    "write": False,               # the accepted coincidences go to the coincidence file
}

ENERGY_UNITS = ("keV", "ADC")


def channel_key(board: Any, channel: Any) -> str:
    return f"{board}:{int(channel)}"


def _ref(item: Any) -> Tuple[str, int]:
    return str(item["board"]), int(item["channel"])


def _bound(v: Any, what: str) -> Optional[float]:
    if v is None or v == "":
        return None
    x = float(v)
    if not np.isfinite(x):
        raise ValueError(f"{what} must be a number")
    return x


def _energy_window(v: Any, label: str, what: str, units=ENERGY_UNITS) -> Optional[Dict[str, Any]]:
    """None, or {"low", "high", "unit"} with at least one bound."""
    if not v:
        return None
    if not isinstance(v, dict):
        raise ValueError(f"{label}: {what} must be an object with low, high and unit")
    low = _bound(v.get("low"), f"{label}: the lower {what}")
    high = _bound(v.get("high"), f"{label}: the upper {what}")
    unit = str(v.get("unit") or "keV")
    if unit not in units:
        raise ValueError(f"{label}: the unit of the {what} must be " + " or ".join(units))
    if low is None and high is None:
        return None
    if low is not None and high is not None and low > high:
        raise ValueError(f"{label}: the {what} goes from {low:g} to {high:g}, lower above upper")
    return {"low": low, "high": high, "unit": unit}


# ───────────────────────────────────────────────────────────── configuration

def normalise_config(cfg: Any) -> Dict[str, Any]:
    """Fill defaults and coerce types; raise ValueError on anything unusable."""
    if not isinstance(cfg, dict):
        raise ValueError("Expected a configuration object")
    out = dict(DEFAULT_CONFIG)
    out["latency_ms"] = int(min(60000, max(100, float(cfg.get("latency_ms", out["latency_ms"])))))
    out["raw_data"] = bool(cfg.get("raw_data", True))
    # Settings from before this key: a gate set to write meant the file was on.
    out["coincidence_file"] = bool(cfg["coincidence_file"]) if "coincidence_file" in cfg else any(
        isinstance(g, dict) and g.get("write") and g.get("enabled", True) for g in (cfg.get("gates") or []))
    offsets = cfg.get("offsets_ns") or {}
    if not isinstance(offsets, dict):
        raise ValueError("offsets_ns must map 'board:channel' to nanoseconds")
    out["offsets_ns"] = {}
    for k, v in offsets.items():
        board, _, ch = str(k).rpartition(":")
        if not board or not ch.isdigit():
            raise ValueError(f"Bad channel '{k}' in offsets_ns (expected 'board:channel')")
        try:
            value = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"The time offset of '{k}' is not a number")
        # Finite and bounded: an offset of NaN or 1e300 ns would make every
        # later start fail.
        if not math.isfinite(value) or abs(value) > MAX_OFFSET_NS:
            raise ValueError(f"The time offset of '{k}' must be between -{MAX_OFFSET_NS:g} and "
                             f"{MAX_OFFSET_NS:g} ns")
        if value != 0.0:
            out["offsets_ns"][channel_key(board, ch)] = value

    gates = cfg.get("gates") or []
    if not isinstance(gates, list):
        raise ValueError("gates must be a list")
    if len(gates) > MAX_GATES:
        raise ValueError(f"At most {MAX_GATES} coincidence gates")
    out["gates"] = []
    seen_ids = set()
    for i, g in enumerate(gates):
        if not isinstance(g, dict):
            raise ValueError(f"Gate {i + 1} is not an object")
        gate = dict(DEFAULT_GATE)
        gate.update({k: g[k] for k in DEFAULT_GATE if k in g})
        gate["id"] = str(g.get("id") or uuid.uuid4().hex[:8])
        if gate["id"] in seen_ids:
            gate["id"] = uuid.uuid4().hex[:8]
        seen_ids.add(gate["id"])
        label = gate["name"] or f"Gate {i + 1}"
        gate["name"] = str(gate["name"])[:80]
        gate["enabled"] = bool(gate["enabled"])
        for side in ("channels", "partners"):
            refs = []
            for item in gate[side] or []:
                try:
                    ref = _ref(item)
                except (KeyError, TypeError, ValueError):
                    raise ValueError(f"{label}: bad channel {item!r}")
                if not 0 <= ref[1] < 64:
                    raise ValueError(f"{label}: channel {ref[1]} is out of range")
                if ref not in refs:
                    refs.append(ref)
            if len(refs) > MAX_CHANNELS_PER_SIDE:
                raise ValueError(f"{label}: at most {MAX_CHANNELS_PER_SIDE} channels per side")
            gate[side] = [{"board": b, "channel": c} for b, c in refs]
        if gate["mode"] not in ("coincidence", "anticoincidence"):
            raise ValueError(f"{label}: mode must be 'coincidence' or 'anticoincidence'")
        gate["window_ns"] = float(gate["window_ns"])
        if not 0 < gate["window_ns"] <= 1e6:
            raise ValueError(f"{label}: the window must be between 0 and 1 ms")
        gate["dt_range_ns"] = float(gate["dt_range_ns"])
        if not 0 < gate["dt_range_ns"] <= 1e7:
            raise ValueError(f"{label}: the Δt range must be between 0 and 10 ms")
        gate["min_partners"] = max(0, int(gate["min_partners"]))
        if gate["mode"] == "anticoincidence":
            gate["min_partners"] = max(1, gate["min_partners"])
        gate["matrix"] = bool(gate["matrix"])
        gate["sum"] = bool(gate["sum"])
        gate["write"] = bool(gate["write"])
        gate["channel_energy"] = _energy_window(gate["channel_energy"], label, "energy of the channels")
        gate["partner_energy"] = _energy_window(gate["partner_energy"], label, "energy of the partners")
        gate["sum_energy"] = _energy_window(gate["sum_energy"], label, "energy sum", units=("keV",))
        match = _bound(gate["match_kev"], f"{label}: the energy match")
        if match is not None and match <= 0:
            raise ValueError(f"{label}: the energy match must be more than 0 keV")
        gate["match_kev"] = match
        if gate["mode"] == "anticoincidence" and (gate["sum_energy"] or gate["match_kev"]):
            raise ValueError(f"{label}: a veto has no energy sum or match; use the partners' energy window")
        if gate["sum_partners"] not in ("all", "nearest"):
            raise ValueError(f"{label}: the sum's partners must be 'all' or 'nearest'")
        gate["sum_max_kev"] = float(gate["sum_max_kev"])
        gate["sum_bin_kev"] = float(gate["sum_bin_kev"])
        if not (np.isfinite(gate["sum_max_kev"]) and np.isfinite(gate["sum_bin_kev"])
                and gate["sum_max_kev"] > 0 and gate["sum_bin_kev"] > 0):
            raise ValueError(f"{label}: the sum spectrum's range and bin width must be positive")
        # The sum spectrum is one fixed array per gate: its size is bounded
        # here, not by how long the run lasts.
        if round(gate["sum_max_kev"] / gate["sum_bin_kev"]) > MAX_SUM_BINS:
            raise ValueError(f"{label}: the sum spectrum would have more than {MAX_SUM_BINS} bins; "
                             f"widen the bins or shorten the range")
        if round(gate["sum_max_kev"] / gate["sum_bin_kev"]) < 1:
            raise ValueError(f"{label}: the sum spectrum's bin is wider than its range")
        out["gates"].append(gate)
    return out


def writes_file(cfg: Dict[str, Any]) -> bool:
    """Whether a saved run writes a coincidence file at all: it is chosen,
    and a gate that is on writes to it."""
    return bool(cfg.get("coincidence_file", True)) and has_writing_gate(cfg)


def has_writing_gate(cfg: Dict[str, Any]) -> bool:
    return any(g["enabled"] and g["write"] and g["channels"] for g in cfg["gates"])


def raw_data_off(cfg: Dict[str, Any]) -> bool:
    """Whether a saved run leaves out the raw data. Never without a gate
    that writes: a run would then keep no events at all."""
    return not cfg.get("raw_data", True) and writes_file(cfg)


def usable_writers(cfg: Dict[str, Any], boards: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The gates that would actually write to the file with these boards:
    on, set to write, and without a problem that keeps them from running."""
    problems = check_gates(cfg, boards)
    if not cfg.get("coincidence_file", True):
        return []
    return [g for g in cfg["gates"]
            if g["enabled"] and g["write"] and g["channels"] and not problems.get(g["id"])]


def check_raw_setting(cfg: Dict[str, Any]) -> None:
    if not cfg.get("raw_data", True) and not writes_file(cfg):
        raise ValueError("Coincidences only needs the coincidence file, and a gate that is on with "
                         "\"Write to file\"; otherwise a saved run would keep no events")


def needs_calibration(gate: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """The channels whose keV the gate's conditions need (the gate waits for
    them) and those only its sum spectrum needs (the rest of the gate works)."""
    chans = [channel_key(*_ref(c)) for c in gate["channels"]]
    parts = [channel_key(*_ref(c)) for c in gate["partners"]]
    cond: List[str] = []
    if gate.get("match_kev") or gate.get("sum_energy"):
        cond += chans + parts
    if (gate.get("channel_energy") or {}).get("unit") == "keV":
        cond += chans
    if (gate.get("partner_energy") or {}).get("unit") == "keV":
        cond += parts
    cond = list(dict.fromkeys(cond))
    spectrum = [k for k in dict.fromkeys(chans + parts) if k not in cond] \
        if gate.get("sum") and gate["mode"] == "coincidence" else []
    return cond, spectrum


class StaleConfig(Exception):
    """A change made on gates that have changed since."""


def revision(cfg: Dict[str, Any]) -> str:
    """What the gates are, as a short tag: two saves made on the same tag
    know whether the other came first. What runs save (raw_data,
    coincidence_file) is the run panel's and is left out."""
    import hashlib
    part = {k: v for k, v in cfg.items() if k not in ("raw_data", "coincidence_file", "revision")}
    return hashlib.sha1(json.dumps(part, sort_keys=True).encode()).hexdigest()[:12]


def load_config(path: str = CONFIG_FILE) -> Dict[str, Any]:
    # Cut short by a crash: set aside, the last good copy restored
    # (utils/conf_files.py), and reported on the System page.
    from ..utils import conf_files
    stored = conf_files.load_json(path, {}, what='the coincidence gates',
                                  validate=lambda d: None if isinstance(d, dict) else 'not an object')
    try:
        return normalise_config(stored)
    except Exception as e:
        logger.error(f"Could not use {path} ({e}); starting with no coincidence gates")
        return normalise_config({})


def save_config(cfg: Dict[str, Any], path: str = CONFIG_FILE) -> None:
    # Whole or not at all, and kept as the last good copy (.bak).
    from ..utils import conf_files
    conf_files.save_json(path, cfg, indent=2)


# ──────────────────────────────────────────────────────────── hit sources

class HitSource:
    """One board's hits: how to take them, and which clock they are on.

    `enable(on)` switches the export; `lossless(on)` (None when the installed
    driver cannot) makes it hold the readout back instead of dropping hits
    when they are not taken fast enough, for runs whose only record is the
    coincidence file. `stalled` counts hits given up after that hold lasted
    too long, `untimed` hits without a time stamp (neither can be in a gate)."""

    def __init__(self, board_id: str, domain: str, take, dropped, enable, energy_bins: int,
                 skipped=None, lossless=None, stalled=None, untimed=None):
        self.board_id = board_id
        self.domain = domain
        self.take = take
        self.dropped = dropped            # hits not kept between two takes
        self.skipped = skipped or (lambda: 0)   # raw blocks the decoder skipped
        self.enable = enable
        self.lossless = lossless
        self.stalled = stalled or (lambda: 0)
        self.untimed = untimed or (lambda: 0)
        self.energy_bins = int(energy_bins)


def _caen_lossless(daq):
    """enable_hits(..., lossless=True) where the installed caendaq has it."""
    if not hasattr(daq, "hits_stalled"):
        return None
    return lambda on, i: daq.enable_hits(i, True, 0, bool(on))


def sources_for_run(acq) -> Dict[str, HitSource]:
    """The hit sources of the boards in the current run, by WebDAQ board id."""
    from .sis3316_acquisition import is_sis3316

    out: Dict[str, HitSource] = {}
    domains = clock_domains(acq.get_boards())
    for board in acq.get_boards():
        bid = str(board["id"])
        if is_sis3316(board):
            sis = acq._sis()
            idx = sis.local_index(bid)
            daq = getattr(sis, "_daq", None)
            if idx is None or daq is None or not hasattr(daq, "take_hits"):
                continue
            bins = int(daq.boards[idx].spectra.shape[1])
            out[bid] = HitSource(
                bid, f"board-{bid}",
                take=lambda d=daq, i=idx: d.take_hits(i),
                dropped=lambda d=daq, i=idx: d.hits_dropped(i),
                enable=lambda on, d=daq, i=idx: d.enable_hits(i, on),
                energy_bins=bins,
                lossless=(lambda on, d=daq, i=idx: d.enable_hits(i, True, lossless=bool(on)))
                if hasattr(daq, "hits_stalled") else None,
                stalled=(lambda d=daq, i=idx: d.hits_stalled(i)) if hasattr(daq, "hits_stalled") else None,
                untimed=(lambda d=daq, i=idx: d.hits_untimed(i)) if hasattr(daq, "hits_untimed") else None)
        else:
            daq = acq.daq
            idx = acq.caen_index(bid)
            if idx is None or daq is None or not hasattr(daq, "take_hits"):
                continue
            domain = domains.get(bid, f"board-{bid}")
            bins = 65536 if str(board.get("dpp", "")).upper().endswith("PSD") else 32768
            lossless = _caen_lossless(daq)
            out[bid] = HitSource(
                bid, domain,
                take=lambda d=daq, i=idx: d.take_hits(i),
                dropped=lambda d=daq, i=idx: d.hits_dropped(i),
                enable=lambda on, d=daq, i=idx: d.enable_hits(i, on),
                energy_bins=bins,
                skipped=lambda d=daq, i=idx: d.decode_dropped(i),
                lossless=(lambda on, f=lossless, i=idx: f(on, i)) if lossless else None,
                stalled=(lambda d=daq, i=idx: d.hits_stalled(i)) if hasattr(daq, "hits_stalled") else None,
                untimed=(lambda d=daq, i=idx: d.hits_untimed(i)) if hasattr(daq, "hits_untimed") else None)
    return out


def clock_domains(boards: List[Dict[str, Any]]) -> Dict[str, str]:
    """board id -> clock domain, for checking gates and for sorting hits.

    CAEN boards share a time base when they are in a chain (started together,
    0x8100 bits[1:0]) AND run on one oscillator: the ones taking their clock
    from CLK-IN (0x8100 bit 6) plus the single one on its own clock that feeds
    them. Two chained boards on their own oscillators start together but drift
    apart, so each is a domain of its own, as is every SIS3316.
    """
    from .caen_acquisition import acquisition_control_of, is_synchronised
    from .sis3316_acquisition import is_sis3316
    out: Dict[str, str] = {}
    chained = [b for b in boards if not is_sis3316(b) and is_synchronised(b)]
    external = [b for b in chained if acquisition_control_of(b) & (1 << 6)]
    internal = [b for b in chained if not acquisition_control_of(b) & (1 << 6)]
    # Several boards on their own clock: which one feeds the others is not
    # known, so none of them is put with the chain.
    on_chain = external + (internal if len(internal) == 1 else [])
    if len(on_chain) < 2:
        on_chain = []
    shared = {str(b["id"]) for b in on_chain}
    for b in boards:
        bid = str(b["id"])
        out[bid] = "caen-chain" if bid in shared else f"board-{bid}"
    return out


def check_gates(cfg: Dict[str, Any], boards: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Problems that keep each gate from producing anything, by gate id."""
    domains = clock_domains(boards)
    names = {str(b["id"]): f"{b.get('name', 'board')} {b['id']}" for b in boards}
    out: Dict[str, List[str]] = {}
    for g in cfg["gates"]:
        problems = []
        if not g["channels"]:
            problems.append("Pick at least one channel whose spectrum is gated.")
        if not g["partners"] and not (g["mode"] == "coincidence" and g["min_partners"] == 0):
            problems.append("Pick at least one partner channel.")
        refs = g["channels"] + g["partners"]
        missing = sorted({r["board"] for r in refs if r["board"] not in domains})
        for bid in missing:
            problems.append(f"Board {bid} is not configured.")
        used = {domains[r["board"]] for r in refs if r["board"] in domains}
        if len(used) > 1:
            involved = sorted({names[r["board"]] for r in refs if r["board"] in domains})
            problems.append(
                "These boards do not share a clock, so their times cannot be compared: "
                + ", ".join(involved) + ". Coincidences need one board, or CAEN boards "
                "in a synchronised chain.")
        if g["mode"] == "coincidence" and g["partners"] and g["min_partners"] > len(g["partners"]):
            n = len(g["partners"])
            problems.append(f"'At least {g['min_partners']}' partners, but only "
                            f"{n} {'is' if n == 1 else 'are'} listed.")
        chans = {str(b["id"]): b.get("chan") for b in boards}
        for r in refs:
            limit = chans.get(r["board"])
            if isinstance(limit, int) and limit > 0 and not 0 <= int(r["channel"]) < limit:
                problems.append(f"{names.get(r['board'], 'Board ' + r['board'])} has no channel {r['channel']} "
                                f"(channels 0 to {limit - 1}).")
        out[g["id"]] = problems
    return out


# ──────────────────────────────────────────────────────────── calibrations

_calib_cache: Dict[str, Tuple[Tuple[int, int, int], List[Tuple[float, float]]]] = {}


def read_calibrations(boards: List[Dict[str, Any]], keys: List[str]) -> Dict[str, Tuple[float, float]]:
    """(offset, slope) of each 'board:channel', from calib/<name>_<id>.cal,
    (0, 1) where uncalibrated. A file is parsed again only when it has been
    rewritten, so checking every second costs a stat() per board."""
    from . import calibration
    names = {str(b["id"]): str(b.get("name", "")) for b in boards}
    out: Dict[str, Tuple[float, float]] = {}
    for k in keys:
        bid, _, ch = k.rpartition(":")
        name = names.get(bid)
        if name is None:
            out[k] = (0.0, 1.0)
            continue
        path = os.path.join(calibration.CALIB_DIR, f"{name}_{bid}.cal")
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            _calib_cache.pop(path, None)
            out[k] = (0.0, 1.0)
            continue
        cached = _calib_cache.get(path)
        if cached is None or cached[0] != stamp:
            cached = (stamp, calibration.read_table(name, bid, 64))
            _calib_cache[path] = cached
        out[k] = cached[1][int(ch)] if 0 <= int(ch) < len(cached[1]) else (0.0, 1.0)
    return out


# ──────────────────────────────────────────────────────────── evaluation

class GateState:
    """What one gate has accumulated since the run (or its last reset) started."""

    def __init__(self, gate: Dict[str, Any], energy_bins: Dict[str, int],
                 offsets_ns: Optional[Dict[str, float]] = None, bit: int = 0):
        self.gate = gate
        self.bit = int(bit)                # its bit in the coincidence file
        self.channels = [channel_key(*_ref(c)) for c in gate["channels"]]
        self.partners = [channel_key(*_ref(c)) for c in gate["partners"]]
        self.window_ps = int(round(gate["window_ns"] * 1000))
        self.range_ps = int(round(gate["dt_range_ns"] * 1000))
        self.bins = {k: energy_bins.get(k.split(":")[0], 32768) for k in self.channels + self.partners}
        self.spectra = {k: np.zeros(self.bins[k], np.uint32) for k in self.channels}
        self.dt = {(a, p): np.zeros(DT_BINS, np.uint32)
                   for a in self.channels for p in self.partners if a != p}
        self.matrix = np.zeros((MATRIX_BINS, MATRIX_BINS), np.uint32) if gate["matrix"] else None
        # One channel scale per axis, the widest of its channels: boards with
        # fewer bins fill the lower part instead of being stretched over it.
        self.matrix_bins = (max((self.bins[k] for k in self.channels), default=32768),
                            max((self.bins[k] for k in self.partners), default=32768))
        # The offsets this gate's times were shifted by: what Align corrects.
        self.offsets_ns = dict(offsets_ns or {})
        self.singles = {k: 0 for k in self.channels}
        self.passed = {k: 0 for k in self.channels}
        self.pairs_skipped = 0
        # Calibrations: the conditions in keV wait for theirs (cond_missing);
        # the sum spectrum is filled once every summed channel has one.
        self.cond_keys, _ = needs_calibration(gate)
        self.cal: Optional[Dict[str, Tuple[float, float]]] = None
        self.cond_missing: List[str] = []
        self.restarted_at: Optional[float] = None   # a calibration under a condition changed
        self.sum_on = bool(gate.get("sum")) and gate["mode"] == "coincidence"
        self.sum_bin_kev = float(gate.get("sum_bin_kev", 1.0))
        n_sum = int(round(float(gate.get("sum_max_kev", 16384.0)) / self.sum_bin_kev))
        self.sum = np.zeros(n_sum, np.uint32) if self.sum_on else None
        self.sum_missing: List[str] = []
        self.sum_overflow = 0             # sums above the range
        self.sum_underflow = 0            # sums below 0 keV (a negative calibration offset)
        self.sum_since = time.time()
        self.sum_restarted = False        # started over because a calibration changed
        self.history: List[Tuple[float, int, int]] = []   # (wall time, singles, passed)
        self.since = time.time()                            # collecting since

    # ── calibrations ───────────────────────────────────────────────────────
    @property
    def sum_keys(self) -> List[str]:
        """Every channel whose energy can go into the sum."""
        return list(dict.fromkeys(self.channels + self.partners))

    @property
    def calib_keys(self) -> List[str]:
        """The channels whose calibration this gate reads: all of them when it
        uses keV anywhere, or writes to the file (which records keV)."""
        g = self.gate
        if self.sum_on or self.cond_keys or g.get("write"):
            return self.sum_keys
        return []

    @property
    def sum_filling(self) -> bool:
        return self.sum is not None and self.cal is not None and not self.sum_missing and not self.cond_missing

    @property
    def needs_sum(self) -> bool:
        """The hit-plus-partners energy is needed: a sum spectrum or a sum condition."""
        return self.gate["mode"] == "coincidence" and (self.sum_on or bool(self.gate.get("sum_energy")))

    def set_calibration(self, table: Dict[str, Tuple[float, float]]) -> bool:
        """Take the current calibrations of the gate's channels. A change of
        one that a condition uses starts the whole gate over (what it holds
        was selected with the old one); a change under the sum spectrum only
        starts the sum over. Returns True when something started over."""
        keys = self.calib_keys
        mine = {k: tuple(map(float, table.get(k, (0.0, 1.0)))) for k in keys}
        if mine == self.cal:
            return False
        old = self.cal
        self.cal = mine
        uncal = {k for k, v in mine.items() if v == (0.0, 1.0)}
        self.cond_missing = [k for k in self.cond_keys if k in uncal]
        self.sum_missing = [k for k in self.sum_keys if k in uncal] if self.sum is not None else []
        restarted = False
        if old is not None and any(old.get(k) != mine.get(k) for k in self.cond_keys):
            had = any(self.passed.values()) or any(self.singles.values())
            self._clear_counts()
            self.restarted_at = time.time()
            restarted = had
        if self.sum is not None:
            was_filling = (old is not None and (self.sum.any() or self.sum_overflow or self.sum_underflow))
            if old is None or any(old.get(k) != mine.get(k) for k in self.sum_keys) or restarted:
                self.sum[:] = 0
                self.sum_overflow = self.sum_underflow = 0
                self.sum_since = time.time()
                self.sum_restarted = bool(was_filling)
                restarted = restarted or bool(was_filling)
        return restarted

    # Kept for the callers of the first version.
    set_sum_calibration = set_calibration

    def _clear_counts(self) -> None:
        for a in self.spectra.values():
            a[:] = 0
        for a in self.dt.values():
            a[:] = 0
        if self.matrix is not None:
            self.matrix[:] = 0
        self.singles = {k: 0 for k in self.channels}
        self.passed = {k: 0 for k in self.channels}
        self.history = []
        self.since = time.time()

    @property
    def reach_ps(self) -> int:
        """How far either side of a hit this gate looks: the Δt range, and two
        windows (a hit's partner, and the partner's own earlier anchor)."""
        return max(2 * self.window_ps, self.range_ps)

    # ── evaluation ─────────────────────────────────────────────────────────
    @staticmethod
    def _in_window(win: Optional[Dict[str, Any]], raw: np.ndarray, kev: Optional[np.ndarray]) -> np.ndarray:
        if not win:
            return np.ones(raw.size, bool)
        v = kev if win["unit"] == "keV" else raw
        ok = np.ones(raw.size, bool)
        if win["low"] is not None:
            ok &= v >= win["low"]
        if win["high"] is not None:
            ok &= v <= win["high"]
        return ok

    def evaluate(self, t: np.ndarray, det: np.ndarray, e: np.ndarray,
                 keys: Dict[str, int], lo: int, hi: int, seen: Optional[np.ndarray] = None):
        """Evaluate this gate's channel hits with lo <= t < hi against the
        sorted context (t, det, e).

        Returns, for a gate that writes to the file, the rows of the context
        that took part in an accepted coincidence (the hit and its counted
        partners) and, per accepted hit, the time span of its coincidence:
        (rows, span_low, span_high). None otherwise.

        Every pair of a hit and a partner within the window is listed, so each
        condition is applied to exactly the hits it names: the channel's
        energy window to the hit, the partners' window and the energy match
        to each partner, the sum condition to the hit plus the partners that
        count."""
        g = self.gate
        codes = [keys[k] for k in self.channels if k in keys]
        if not codes or self.cond_missing or (self.cond_keys and self.cal is None):
            return None
        W = self.window_ps
        R = self.reach_ps
        s0 = int(np.searchsorted(t, lo - R, "left"))
        s1 = int(np.searchsorted(t, hi + R, "right"))
        t, det, e = t[s0:s1], det[s0:s1], e[s0:s1]
        seen = seen[s0:s1] if seen is not None else None
        coincidence = g["mode"] == "coincidence"
        partner_codes = [keys[k] for k in self.partners if k in keys]
        both = sorted(set(codes) & set(partner_codes))
        # The sum's anchor rule looks one window back for an earlier hit that
        # would have summed this one: those earlier hits are evaluated too,
        # but only for that.
        anchor_rule = coincidence and self.sum_filling and bool(both)
        a0, a1 = (int(x) for x in np.searchsorted(t, [lo, hi], "left"))
        c0 = int(np.searchsorted(t, lo - W, "left")) if anchor_rule else a0
        cand = c0 + np.flatnonzero(np.isin(det[c0:a1], codes))
        main = cand >= a0
        if seen is not None:
            # A hit already evaluated (a time offset changed during the run
            # moved it forward) is not counted twice.
            main &= ~seen[cand]
        if not main.any():
            return None
        n = cand.size
        tA, dA, eA = t[cand], det[cand], e[cand]

        kev = None
        if self.cal is not None and (self.cond_keys or self.needs_sum or g.get("write")):
            off = np.zeros(max(keys.values()) + 1)
            slope = np.ones_like(off)
            for k, (o, s) in self.cal.items():
                if k in keys:
                    off[keys[k]], slope[keys[k]] = o, s
            kev = off[det] + slope[det] * e
        kA = kev[cand] if kev is not None else None
        a_ok = self._in_window(g.get("channel_energy"), eA, kA)

        # Pairs (hit, partner) within the window that count. All partner
        # channels are searched at once: one sorted list of their hits.
        fold = np.zeros(n, np.int64)
        match = g.get("match_kev")
        partner_codes_all = [keys[k] for k in self.partners if k in keys]
        P = np.flatnonzero(np.isin(det, partner_codes_all)) if partner_codes_all else np.zeros(0, np.int64)
        p_ok = self._in_window(g.get("partner_energy"), e[P], kev[P] if kev is not None else None)
        dt_rows = P[p_ok]                       # the partners the Δt spectra see
        pa = np.zeros(0, np.int64)
        pj = np.zeros(0, np.int64)
        if P.size:
            tp = t[P]
            left = np.searchsorted(tp, tA - W, "left")
            right = np.searchsorted(tp, tA + W, "right")
            cnt = right - left
            total = int(cnt.sum())
            if total:
                ai = np.repeat(np.arange(n), cnt)
                pos = np.repeat(left, cnt) + (np.arange(total) - np.repeat(np.cumsum(cnt) - cnt, cnt))
                pj = P[pos]
                ok = (pj != cand[ai]) & p_ok[pos]               # a hit is not its own partner
                if match is not None and coincidence:
                    ok &= np.abs(kev[pj] - kA[ai]) <= match
                pa, pj = ai[ok], pj[ok]
                if pa.size:
                    # The fold: how many different partner channels count.
                    span = int(det.max()) + 1
                    distinct = np.unique(pa * span + det[pj])
                    fold = np.bincount(distinct // span, minlength=n)

        if coincidence:
            passed = a_ok & (fold >= g["min_partners"])
        else:
            passed = a_ok & (fold == 0)

        total_kev = None
        if self.needs_sum and kev is not None and not self.cond_missing:
            total_kev = kA.astype(np.float64).copy()
            if pa.size:
                if g.get("sum_partners") == "nearest":
                    # The nearest counted hit of each partner channel.
                    gap = np.abs(t[pj] - tA[pa])
                    order = np.lexsort((pj, gap, det[pj], pa))
                    first = np.ones(order.size, bool)
                    key2 = pa[order] * (int(det.max()) + 1) + det[pj[order]]
                    first[1:] = key2[1:] != key2[:-1]
                    sel = order[first]
                    total_kev += np.bincount(pa[sel], weights=kev[pj[sel]], minlength=n)
                else:
                    total_kev += np.bincount(pa, weights=kev[pj], minlength=n)
            se = g.get("sum_energy")
            if se:
                if se["low"] is not None:
                    passed &= total_kev >= se["low"]
                if se["high"] is not None:
                    passed &= total_kev <= se["high"]

        # Only the hits of [lo, hi) are counted; the ones before were for the
        # anchor rule.
        m_passed = passed & main
        for key in self.channels:
            code = keys.get(key)
            if code is None:
                continue
            mine = (dA == code) & main
            self.singles[key] += int(mine.sum())
            sel = mine & passed
            self.passed[key] += int(sel.sum())
            spec = self.spectra[key]
            energies = eA[sel].astype(np.int64)
            energies = energies[energies < spec.size]
            if energies.size:
                spec += np.bincount(energies, minlength=spec.size).astype(np.uint32)

        # Δt: the hits and partners inside their energy windows, every pair in
        # the plot range (the match and the sum do not apply: Δt is for
        # choosing the window).
        dsel = main & a_ok
        self._fill_dt(tA[dsel], dA[dsel], t[dt_rows], det[dt_rows], keys)

        if self.matrix is not None and coincidence and pa.size:
            gap = np.abs(t[pj] - tA[pa])
            order = np.lexsort((gap, pa))
            first = np.ones(order.size, bool)
            first[1:] = pa[order][1:] != pa[order][:-1]
            near = order[first]                          # nearest counted partner per hit
            ok = m_passed[pa[near]]
            if ok.any():
                x = (eA[pa[near][ok]].astype(np.int64) * MATRIX_BINS) // self.matrix_bins[0]
                y = (e[pj[near][ok]].astype(np.int64) * MATRIX_BINS) // self.matrix_bins[1]
                keep = (x < MATRIX_BINS) & (y < MATRIX_BINS)
                np.add.at(self.matrix, (x[keep], y[keep]), 1)

        if total_kev is not None and self.sum_filling:
            anchor = np.ones(n, bool)
            if anchor_rule and pa.size:
                # An earlier hit that passed, on a channel that is both gated
                # and a partner, has already summed this one: the event is
                # summed from its earliest passing hit only.
                x_row = cand[pa]
                y_cand = np.isin(det[pj], codes)
                sel = passed[pa] & np.isin(det[x_row], both) & y_cand & (x_row < pj)
                if sel.any():
                    y = pj[sel]
                    at = np.minimum(np.searchsorted(cand, y), n - 1)
                    anchor[at[cand[at] == y]] = False
            sums = total_kev[m_passed & anchor]
            idx = np.floor(sums / self.sum_bin_kev)
            low, high = idx < 0, idx >= self.sum.size
            self.sum_underflow += int(low.sum())
            self.sum_overflow += int(high.sum())
            idx = idx[~low & ~high].astype(np.int64)
            if idx.size:
                self.sum += np.bincount(idx, minlength=self.sum.size).astype(np.uint32)

        if not g.get("write") or not m_passed.any():
            return None
        acc = np.flatnonzero(m_passed)
        span_lo = tA[acc].copy()
        span_hi = tA[acc].copy()
        rows = [cand[acc]]
        if pa.size:
            take = m_passed[pa]
            pa2, pj2 = pa[take], pj[take]
            rank = np.searchsorted(acc, pa2)
            np.minimum.at(span_lo, rank, t[pj2])
            np.maximum.at(span_hi, rank, t[pj2])
            rows.append(pj2)
        return np.concatenate(rows) + s0, span_lo, span_hi

    # Δt pairs are expanded in chunks of A rows, each at most this many pairs,
    # so a burst never allocates more than a few tens of MB.
    _PAIR_CHUNK = 1_000_000

    def _fill_dt(self, tA, dA, tp, dp, keys) -> None:
        """Δt of every (hit, partner) pair in the plot range, all partner
        channels at once (tp, dp: the partners' times and codes, sorted),
        into the spectrum of each (channel, partner) pair of the gate."""
        if not self.dt or tA.size == 0 or tp.size == 0:
            return
        left = np.searchsorted(tp, tA - self.range_ps, "left")
        right = np.searchsorted(tp, tA + self.range_ps, "right")
        count = right - left
        total = int(count.sum())
        if total == 0:
            return
        if total > MAX_PAIRS_PER_TICK:
            self.pairs_skipped += total
            return
        span = max(keys.values()) + 1
        a_index = np.full(span, -1, np.int64)
        p_index = np.full(span, -1, np.int64)
        chans = [k for k in self.channels if k in keys]
        parts = [k for k in self.partners if k in keys]
        for i, k in enumerate(chans):
            a_index[keys[k]] = i
        for i, k in enumerate(parts):
            p_index[keys[k]] = i
        cells = len(chans) * len(parts) * DT_BINS
        filled = np.zeros(cells, np.int64)
        bin_ps = (2 * self.range_ps) / DT_BINS
        bounds = np.searchsorted(np.cumsum(count), np.arange(self._PAIR_CHUNK, total, self._PAIR_CHUNK))
        for r0, r1 in zip(np.concatenate(([0], bounds + 1)), np.concatenate((bounds + 1, [count.size]))):
            c = count[r0:r1]
            n = int(c.sum())
            if n == 0:
                continue
            at = np.repeat(left[r0:r1], c) + (np.arange(n) - np.repeat(np.cumsum(c) - c, c))
            dts = tp[at] - np.repeat(tA[r0:r1], c)
            owner = np.repeat(dA[r0:r1], c)
            partner = dp[at]
            bins = np.floor((dts + self.range_ps) / bin_ps).astype(np.int64)
            good = ~((owner == partner) & (dts == 0)) & (bins >= 0) & (bins < DT_BINS) \
                & (owner != partner)
            ai, pi = a_index[owner[good]], p_index[partner[good]]
            filled += np.bincount((ai * len(parts) + pi) * DT_BINS + bins[good], minlength=cells)
        filled = filled.reshape(len(chans), len(parts), DT_BINS)
        for i, a in enumerate(chans):
            for j, p in enumerate(parts):
                if (a, p) in self.dt and filled[i, j].any():
                    self.dt[(a, p)] += filled[i, j].astype(np.uint32)

    def status(self, now: float) -> Dict[str, Any]:
        singles = sum(self.singles.values())
        passed = sum(self.passed.values())
        self.history.append((now, singles, passed))
        while len(self.history) > 2 and now - self.history[0][0] > RATE_WINDOW_S:
            self.history.pop(0)
        t0, s0, p0 = self.history[0]
        span = now - t0
        return {
            "id": self.gate["id"],
            "since": self.since,
            "singles": singles,
            "passed": passed,
            "fraction": (passed / singles) if singles else None,
            "rate": ((passed - p0) / span) if span > 0 else 0.0,
            "singles_rate": ((singles - s0) / span) if span > 0 else 0.0,
            "per_channel": {k: {"singles": self.singles[k], "passed": self.passed[k]}
                            for k in self.channels},
            "pairs_skipped": self.pairs_skipped,
            "restarted": self.restarted_at,
            "sum": None if self.sum is None else {
                "filling": self.sum_filling,
                "entries": int(self.sum.sum()),
                "overflow": self.sum_overflow,
                "underflow": self.sum_underflow,
                "missing": list(self.sum_missing),
                "since": self.sum_since,
                "restarted": self.sum_restarted,
                "bins": int(self.sum.size),
                "bin_kev": self.sum_bin_kev,
                "max_kev": self.sum.size * self.sum_bin_kev,
            },
        }


HIT_COLUMNS = ("t", "det", "e", "q", "flags", "sid", "seen", "written")


class Domain:
    """The time-sorted hits of the boards sharing one clock."""

    def __init__(self, name: str, board_ids: List[str]):
        self.name = name
        self.boards = board_ids
        self.t = np.zeros(0, np.int64)
        self.det = np.zeros(0, np.int32)
        self.e = np.zeros(0, np.uint16)
        self.q = np.zeros(0, np.uint16)          # PSD short charge, for the file
        self.flags = np.zeros(0, np.uint8)
        self.sid = np.zeros(0, np.int64)         # serial number: which hit is which
        self.seen = np.zeros(0, bool)            # evaluated as a gated hit already
        # Written by a flush at a change of settings while it could still be
        # the partner of a hit evaluated later: not written a second time.
        self.written = np.zeros(0, bool)
        self.next_sid = 0
        self.done = None                 # every hit before this has been evaluated
        self.promised = None             # the cutoff: no hit before it should still come
        self.max_t: Dict[str, int] = {}
        self.last_seen: Dict[str, float] = {}
        self.late = 0
        self.overflow = 0
        self.events = EventAssembler()

    @property
    def pending(self) -> int:
        return int(self.t.size)

    def progress(self, board: str, latest: int, now: float) -> None:
        """The board has delivered data up to `latest` (any of its channels)."""
        self.max_t[board] = max(self.max_t.get(board, latest), latest)
        self.last_seen[board] = now

    def add(self, t: np.ndarray, det: np.ndarray, e: np.ndarray, reach: int,
            q: Optional[np.ndarray] = None, flags: Optional[np.ndarray] = None) -> None:
        if t.size == 0:
            return
        q = np.zeros(t.size, np.uint16) if q is None else q
        flags = np.zeros(t.size, np.uint8) if flags is None else flags
        if self.promised is not None:
            # Later than the cutoff said: before `done` these hits were not
            # evaluated themselves; up to the cutoff they came too late to be
            # the partners of hits already evaluated. Either way some
            # coincidences were missed. The recent ones still serve as
            # partners of hits yet to come.
            late = t < self.promised
            if late.any():
                self.late += int(late.sum())
            if self.done is not None:
                keep = ~(t < self.done - reach)
                t, det, e, q, flags = t[keep], det[keep], e[keep], q[keep], flags[keep]
        sid = self.next_sid + np.arange(t.size, dtype=np.int64)
        self.next_sid += int(t.size)
        # The buffer is sorted: sort only the new hits and merge them in.
        order = np.argsort(t, kind="stable")
        t, det, e, q, flags, sid = t[order], det[order], e[order], q[order], flags[order], sid[order]
        at = np.searchsorted(self.t, t, "right")
        self.t = np.insert(self.t, at, t)
        self.det = np.insert(self.det, at, det)
        self.e = np.insert(self.e, at, e)
        self.q = np.insert(self.q, at, q)
        self.flags = np.insert(self.flags, at, flags)
        self.sid = np.insert(self.sid, at, sid)
        self.seen = np.insert(self.seen, at, np.zeros(t.size, bool))
        self.written = np.insert(self.written, at, np.zeros(t.size, bool))

    def drop_before(self, index: int) -> None:
        if index:
            for c in HIT_COLUMNS:
                setattr(self, c, getattr(self, c)[index:])

    def cutoff(self, latency_ps: int, now: float, final: bool) -> Optional[int]:
        if self.t.size == 0:
            return None
        if final:
            return int(self.t[-1]) + 1
        live = [self.max_t[b] for b in self.max_t if now - self.last_seen.get(b, 0) < IDLE_BOARD_S]
        if not live:
            live = list(self.max_t.values())
        cut = min(live) - latency_ps
        if self.t.size > MAX_PENDING_HITS:
            self.overflow += 1
            cut = max(cut, int(self.t[self.t.size - MAX_PENDING_HITS // 2]))
        return cut


EVENT_HIT = np.dtype([("sid", "<i8"), ("t", "<i8"), ("det", "<i4"), ("e", "<u2"),
                      ("q", "<u2"), ("flags", "u1"), ("mask", "<u2"), ("written", "?")])


class EventAssembler:
    """Turns the accepted coincidences of one clock domain into file events.

    Each accepted hit brings its coincidence: the hit, its counted partners,
    and the time span they cover. Coincidences whose spans overlap are one
    event, and a hit that took part in several is written once, with the bits
    of every gate it passed. An event is held back until nothing still to be
    evaluated can overlap it: a coincidence of a later hit reaches back at
    most one window, so an event ending before (evaluated up to) − (the widest
    written window) is complete."""

    def __init__(self):
        self.hits = np.zeros(0, EVENT_HIT)
        self.span_lo = np.zeros(0, np.int64)
        self.span_hi = np.zeros(0, np.int64)

    @property
    def pending(self) -> int:
        return int(self.span_lo.size)

    def add(self, hits: np.ndarray, span_lo: np.ndarray, span_hi: np.ndarray) -> None:
        if span_lo.size == 0:
            return
        self.hits = np.concatenate((self.hits, hits))
        self.span_lo = np.concatenate((self.span_lo, span_lo))
        self.span_hi = np.concatenate((self.span_hi, span_hi))

    def take(self, before: int) -> Tuple[np.ndarray, np.ndarray]:
        """The complete events, as (hits in event and time order, event index
        of each hit counted from 0); the rest stays."""
        if self.span_lo.size == 0:
            return np.zeros(0, EVENT_HIT), np.zeros(0, np.int64)
        # One record per hit, the gate bits of all its records together.
        h = self.hits[np.argsort(self.hits["sid"], kind="stable")]
        first = np.ones(h.size, bool)
        first[1:] = h["sid"][1:] != h["sid"][:-1]
        starts = np.flatnonzero(first)
        masks = np.bitwise_or.reduceat(h["mask"], starts)
        written = np.logical_or.reduceat(h["written"], starts)
        h = h[starts]
        h["mask"] = masks
        h["written"] = written
        # Merge overlapping spans into events.
        o = np.argsort(self.span_lo, kind="stable")
        lo, hi = self.span_lo[o], self.span_hi[o]
        reach = np.maximum.accumulate(hi)
        new = np.ones(lo.size, bool)
        new[1:] = lo[1:] > reach[:-1]
        ev_lo = lo[new]
        last = np.r_[np.flatnonzero(new)[1:] - 1, lo.size - 1]
        ev_hi = reach[last]
        # Events are disjoint and in order, so their ends rise: the complete
        # ones are the first k.
        k = int(np.searchsorted(ev_hi, before, "left"))
        ev_of_hit = np.searchsorted(ev_lo, h["t"], "right") - 1
        done = ev_of_hit < k
        out, ev = h[done], ev_of_hit[done]
        order = np.lexsort((out["sid"], out["t"], ev))
        self.hits = h[~done]
        group_ev = np.searchsorted(ev_lo, lo, "right") - 1
        keep = group_ev >= k
        self.span_lo, self.span_hi = lo[keep], hi[keep]
        return out[order], ev[order]


class CoincidenceBuilder:
    """Owns the configuration and, during a run, the evaluation thread."""

    def __init__(self, config_path: str = CONFIG_FILE):
        self.config_path = config_path
        self._lock = threading.RLock()
        self._config = load_config(config_path)
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._acq = None
        self._sources: Dict[str, HitSource] = {}
        self._domains: Dict[str, Domain] = {}
        self._gates: Dict[str, GateState] = {}
        self._keys: Dict[str, int] = {}          # 'board:ch' -> code
        self._offsets: Dict[int, int] = {}       # code -> ps
        self._dropped_base: Dict[str, int] = {}
        self._skipped_base: Dict[str, int] = {}
        self._source_problems: Dict[str, List[str]] = {}
        self._started_at = 0.0
        self._last_error = ""
        self._calib_checked = 0.0
        self._calib: Dict[str, Tuple[float, float]] = {}
        # The coincidence file of the run, when one is written.
        self._writer = None
        self._file_run: Optional[Dict[str, Any]] = None
        self._lossless = False
        self._next_event = 0
        self._file_error = ""
        self._stalled_base: Dict[str, int] = {}
        self._untimed_base: Dict[str, int] = {}
        self._events_cut = 0

    # ── configuration ──────────────────────────────────────────────────────
    def get_config(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._config))

    def set_config(self, cfg: Dict[str, Any], base_revision: Optional[str] = None) -> Dict[str, Any]:
        """`base_revision`: the revision() of the gates the change was made on.
        When the stored gates changed since, nothing is saved (StaleConfig):
        saving would undo someone else's change."""
        clean = normalise_config(cfg)
        check_raw_setting(clean)
        boards = self._acq.get_boards() if self._acq is not None else None
        if boards is None:
            try:
                from .daq_manager import get_daq_manager
                boards = get_daq_manager().get_boards()
            except Exception:
                boards = []
        chans = {str(b["id"]): b.get("chan") for b in boards}
        for g in clean["gates"]:
            for r in g["channels"] + g["partners"]:
                limit = chans.get(r["board"])
                if isinstance(limit, int) and limit > 0 and not 0 <= int(r["channel"]) < limit:
                    raise ValueError(f"Board {r['board']} has channels 0 to {limit - 1}, not {r['channel']}.")
        with self._lock:
            if base_revision is not None and str(base_revision) != revision(self._config):
                raise StaleConfig("Changed by someone else. Reloaded.")
            if clean == self._config:
                # Saved again unchanged: nothing restarts, and no new part of
                # the coincidence file is begun.
                return self.get_config()
            run = self._file_run or {}
            if self._acq is not None and run.get("save") and not run.get("raw", True) \
                    and not usable_writers(clean, self._acq.get_boards()):
                # This run's only record is the coincidence file. (The raw
                # data setting itself applies from the next run.)
                problems = check_gates(clean, self._acq.get_boards())
                why = next((p for g in clean["gates"] if g.get("write") and g.get("enabled")
                            for p in problems.get(g["id"], [])), None)
                raise ValueError("This run keeps only the coincidence file: at least one gate that "
                                 "works must keep writing to it" + (f". {why}" if why else "."))
            old = self._config
            save_config(clean, self.config_path)
            self._config = clean
            if self._acq is not None:
                # A running build restarts with the new gates; the ones not
                # changed (gate and time offsets alike) keep what they collected.
                try:
                    self._setup(keep_unchanged=True)
                except Exception:
                    # Not kept: a configuration the build refuses must not
                    # stay on disk, or every later start would fail on it.
                    save_config(old, self.config_path)
                    self._config = old
                    try:
                        self._setup(keep_unchanged=True)
                    except Exception as e:
                        logger.error(f"Coincidences: the previous gates could not be restored: {e}")
                    raise
                if self._writer is None:
                    self._open_file()            # a gate set to write during the run
                self._log_change(clean)
        return self.get_config()

    HISTORY_FILE = "coincidences_history.jsonl"
    SUMMARY_FILE = "coincidences_summary.json"

    def _log_change(self, cfg: Dict[str, Any]) -> None:
        """Gates and time offsets changed during a saved run go into its
        directory with their time, as register and calibration changes do:
        the copy taken at the start no longer describes the whole run."""
        try:
            from .daq_manager import get_daq_manager
            state = get_daq_manager().daq_state
            run_dir = f"data/run{state.get('run')}"
            if not state.get('save') or not os.path.isdir(run_dir):
                return
            entry = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), "config": cfg}
            with open(os.path.join(run_dir, self.HISTORY_FILE), "a") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception as e:
            logger.warning(f"Coincidences: the change was not logged in the run directory: {e}")

    def needed(self) -> bool:
        return any(g["enabled"] and g["channels"] and (g["partners"] or g["min_partners"] == 0)
                   for g in self._config["gates"])

    def raw_data_off(self) -> bool:
        """Whether the next saved run leaves out the raw data files."""
        with self._lock:
            return raw_data_off(self._config)

    def cannot_replace_raw(self, boards: List[Dict[str, Any]]) -> Optional[str]:
        """Why the coincidence file could not be the run's only record with
        these boards (None when it can): no gate that writes would run, or
        its energy conditions in keV lack a calibration and would let
        nothing through."""
        with self._lock:
            gates = usable_writers(self._config, boards)
        if not gates:
            return "no gate that writes to the file can run with these boards"
        keys = sorted({k for g in gates for k in needs_calibration(g)[0]})
        if keys:
            table = read_calibrations(boards, keys)
            missing = [k for k in keys if tuple(table.get(k, (0.0, 1.0))) == (0.0, 1.0)]
            if missing:
                return ("energy conditions in keV need an energy calibration of "
                        + ", ".join(f"board {k.split(':')[0]} ch {k.split(':')[1]}" for k in missing))
        return None

    def writing(self) -> bool:
        with self._lock:
            return self._writer is not None

    # ── run lifecycle ──────────────────────────────────────────────────────
    def start(self, acq) -> None:
        # A loop still finishing the previous run's tick needs the lock to
        # end: wait for it outside the lock. If it is still alive after that,
        # it simply carries on as this run's loop.
        old = self._thread
        if old is not None and old.is_alive() and self._stop.is_set():
            old.join(timeout=5)
        with self._lock:
            self._acq = acq
            self._file_run = getattr(acq, "run_files", None)
            self._calib = {}
            self._next_event = 0
            self._file_error = ""
            self._setup()
            self._open_file()
            self._stop.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="coincidences", daemon=True)
                self._thread.start()

    def finish(self) -> None:
        """At run stop: evaluate everything still pending, then stand down.
        The results stay readable until the next run starts."""
        with self._lock:
            if self._acq is None:
                return
            self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        with self._lock:
            try:
                self._tick(final=True)
            except Exception as e:
                logger.error(f"Coincidences: final evaluation failed: {e}")
            self._close_file()
            for src in self._sources.values():
                try:
                    if src.lossless is not None and self._lossless:
                        src.lossless(False)
                    src.enable(False)
                except Exception:
                    pass
            self._acq = None
            if self._thread is not None and not self._thread.is_alive():
                self._thread = None

    def reset(self) -> None:
        """Empty the spectra; the hits waiting and the file are not touched."""
        with self._lock:
            bins = self._energy_bins()
            fresh = {}
            for gid, g in self._gates.items():
                fresh[gid] = GateState(g.gate, bins, g.offsets_ns, g.bit)
                if g.cal is not None:
                    fresh[gid].set_calibration(dict(g.cal))
            self._gates = fresh

    def _energy_bins(self) -> Dict[str, int]:
        return {bid: s.energy_bins for bid, s in self._sources.items()}

    def _setup(self, keep_unchanged: bool = False) -> None:
        """(Re)build the evaluation state from the configuration (lock held).

        At the start of a run everything starts empty. A change during the run
        (keep_unchanged) keeps the hits still waiting to be evaluated, mapped
        to the new channel codes and time offsets, so that a saved run whose
        only record is the coincidence file loses nothing to the change."""
        cfg = self._config
        acq = self._acq
        old_keys, old_offsets = dict(self._keys), dict(self._offsets)
        old_domains = self._domains if keep_unchanged else {}
        if keep_unchanged:
            # Events not yet complete are written under the settings they
            # were found with, before the new ones take over.
            self._write_events(final=True, remember=True)
        else:
            self._sources = sources_for_run(acq) if acq is not None else {}
        problems = check_gates(cfg, acq.get_boards()) if acq is not None else {}
        gates = [g for g in cfg["gates"] if g["enabled"] and not problems.get(g["id"])]
        bit_of = {g["id"]: i for i, g in enumerate(cfg["gates"])}

        used = {}
        for g in gates:
            for ref in g["channels"] + g["partners"]:
                used.setdefault(ref["board"], set()).add(int(ref["channel"]))
        self._keys = {}
        for bid in sorted(used):
            for ch in sorted(used[bid]):
                self._keys[channel_key(bid, ch)] = len(self._keys)
        self._offsets = {code: int(round(float(cfg["offsets_ns"].get(k, 0.0)) * 1000))
                         for k, code in self._keys.items()}

        self._lossless = bool(self._file_run and self._file_run.get("save") and not self._file_run.get("raw", True))
        for bid, src in self._sources.items():
            try:
                if bid in used and self._lossless and src.lossless is not None:
                    # One call: enabling first would turn the lossless mode
                    # off for a moment, and a decoder waiting for room drop.
                    src.lossless(True)
                else:
                    src.enable(bid in used)
                if bid in used and not keep_unchanged:
                    src.take()                       # start from now
            except Exception as e:
                logger.warning(f"Coincidences: could not switch hits on board {bid}: {e}")
        if not keep_unchanged:
            self._dropped_base = {bid: self._safe(src.dropped) for bid, src in self._sources.items()}
            self._skipped_base = {bid: self._safe(src.skipped) for bid, src in self._sources.items()}
            self._stalled_base = {bid: self._safe(src.stalled) for bid, src in self._sources.items()}
            self._untimed_base = {bid: self._safe(src.untimed) for bid, src in self._sources.items()}
            self._events_cut = 0
        # A gate on a board that exports no hits would just stay at zero.
        self._source_problems = {}
        for g in gates:
            silent = sorted({r["board"] for r in g["channels"] + g["partners"]} - set(self._sources))
            if silent:
                self._source_problems[g["id"]] = [
                    f"Board {b} does not export hits: its online decoding is off, or the "
                    f"installed driver is too old (reinstall with {platform_hints.reinstall_hint()})." for b in silent]

        self._domains = {}
        for bid in used:
            src = self._sources.get(bid)
            if src is None:
                continue
            self._domains.setdefault(src.domain, Domain(src.domain, [])).boards.append(bid)
        for name, dom in self._domains.items():
            old = old_domains.get(name)
            if old is not None:
                self._carry(old, dom, old_keys, old_offsets)
        bins = self._energy_bins()
        previous = self._gates if keep_unchanged else {}
        self._gates = {}
        for g in gates:
            fresh = GateState(g, bins, cfg["offsets_ns"], bit_of[g["id"]])
            old = previous.get(g["id"])
            if old is not None and old.gate == g and old.bins == fresh.bins and all(
                    old.offsets_ns.get(k, 0.0) == fresh.offsets_ns.get(k, 0.0)
                    for k in fresh.channels + fresh.partners):
                old.offsets_ns = fresh.offsets_ns
                old.bit = fresh.bit
                fresh = old
            self._gates[g["id"]] = fresh
        self._check_calibrations(time.time())
        if not keep_unchanged:
            self._started_at = time.time()
        elif self._writer is not None:
            self._writer.new_settings(self._file_header())
        if gates:
            logger.info(f"Coincidences: {len(gates)} gate(s) over {len(self._keys)} channel(s)")

    def _carry(self, old: "Domain", new: "Domain", old_keys: Dict[str, int],
               old_offsets: Dict[int, int]) -> None:
        """Move the waiting hits of a domain over to the new settings: new
        channel codes (hits of channels no gate uses any more go), new time
        offsets, sorted again."""
        if old.t.size:
            remap = np.full(max(old_keys.values(), default=-1) + 2, -1, np.int64)
            shift = np.zeros_like(remap)
            for k, code in old_keys.items():
                if k in self._keys:
                    remap[code] = self._keys[k]
                    shift[code] = self._offsets.get(self._keys[k], 0) - old_offsets.get(code, 0)
            keep = remap[old.det] >= 0
            t = old.t[keep] + shift[old.det[keep]]
            order = np.argsort(t, kind="stable")
            new.t = t[order]
            new.det = remap[old.det[keep]][order].astype(np.int32)
            for c in ("e", "q", "flags", "sid", "seen", "written"):
                setattr(new, c, getattr(old, c)[keep][order])
        new.next_sid = old.next_sid
        new.done, new.promised = old.done, old.promised
        # A new offset can move a hit not yet evaluated below `done`: start
        # the next evaluation from it (the hits evaluated already are marked).
        waiting = new.t[~new.seen]
        if new.done is not None and waiting.size:
            new.done = min(new.done, int(waiting.min()))
        new.max_t, new.last_seen = dict(old.max_t), dict(old.last_seen)
        new.late, new.overflow = old.late, old.overflow

    def _check_calibrations(self, now: float) -> None:
        """Give the gates the current calibrations. Called at setup and then
        every CALIB_CHECK_S from the tick, so a calibration saved during the
        run (from the Histograms page or any other way the file changes)
        starts the affected spectra over instead of mixing two scales, and
        starts a new part of the coincidence file, whose header carries it."""
        self._calib_checked = now
        users = [g for g in self._gates.values() if g.calib_keys]
        if not users or self._acq is None:
            return
        try:
            boards = self._acq.get_boards()
            table = read_calibrations(boards, sorted({k for g in users for k in g.calib_keys}))
        except Exception as e:
            logger.warning(f"Coincidences: could not read the calibrations: {e}")
            return
        changed = table != self._calib
        if changed and self._calib and self._writer is not None:
            # What is pending was found with the old calibrations: written
            # with them, into the part whose header has them.
            self._write_events(final=True, remember=True)
        for g in users:
            if g.set_calibration(table):
                logger.info(f"Coincidences: gate '{g.gate['name']}': a calibration changed, "
                            f"what it depends on starts over")
        if changed:
            had = bool(self._calib)
            self._calib = table
            if had and self._writer is not None:
                self._writer.new_settings(self._file_header())

    @staticmethod
    def _safe(counter) -> int:
        try:
            return int(counter())
        except Exception:
            return 0

    def _loop(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                with self._lock:
                    self._tick(final=False)
                self._last_error = ""
            except Exception as e:
                if str(e) != self._last_error:
                    logger.error(f"Coincidences: evaluation failed: {e}")
                self._last_error = str(e)

    def _tick(self, final: bool) -> None:
        if not self._gates:
            return
        now = time.time()
        if now - self._calib_checked >= CALIB_CHECK_S:
            self._check_calibrations(now)
        latency_ps = int(self._config["latency_ms"]) * 1_000_000_000
        reach = max(g.reach_ps for g in self._gates.values())
        for bid, src in self._sources.items():
            dom = self._domains.get(src.domain)
            if dom is None or bid not in dom.boards:
                continue
            hits = src.take()
            if hits.size == 0:
                continue
            codes = np.full(64, -1, np.int32)
            shift = np.zeros(64, np.int64)
            for ch in range(64):
                code = self._keys.get(channel_key(bid, ch))
                if code is not None:
                    codes[ch] = code
                    shift[ch] = self._offsets.get(code, 0)
            # How far the board has come, on the corrected clock: a later hit
            # has a raw time past this one, so its corrected time is at least
            # this plus the most negative offset of the board's channels.
            dom.progress(bid, int(hits["time_ps"].max()) + min(0, int(shift.min())), now)
            ch = hits["channel"].astype(np.int64)
            det = np.where(ch < 64, codes[np.minimum(ch, 63)], -1)
            keep = det >= 0
            if not keep.any():
                continue
            t = hits["time_ps"][keep] + shift[ch[keep]]
            det = det.astype(np.int32)
            names = hits.dtype.names or ()
            q = hits["qshort"][keep] if "qshort" in names else None
            flags = hits["flags"][keep] if "flags" in names else None
            dom.add(t, det[keep], hits["energy"][keep], reach, q=q, flags=flags)

        for dom in self._domains.values():
            cut = dom.cutoff(latency_ps, now, final)
            if cut is None:
                continue
            hi = cut - (0 if final else reach)
            lo = dom.done if dom.done is not None else int(dom.t[0])
            if hi <= lo:
                continue
            gates = [g for g in self._gates.values() if self._in_domain(g, dom)]
            for g in gates:
                found = g.evaluate(dom.t, dom.det, dom.e, self._keys, lo, hi, dom.seen)
                if found is not None and self._writer is not None:
                    rows, span_lo, span_hi = found
                    h = np.zeros(rows.size, EVENT_HIT)
                    h["sid"], h["t"], h["det"] = dom.sid[rows], dom.t[rows], dom.det[rows]
                    h["e"], h["q"], h["flags"] = dom.e[rows], dom.q[rows], dom.flags[rows]
                    h["mask"] = 1 << g.bit
                    h["written"] = dom.written[rows]
                    dom.events.add(h, span_lo, span_hi)
            a0, a1 = np.searchsorted(dom.t, [lo, hi], "left")
            dom.seen[a0:a1] = True
            dom.done = hi
            dom.promised = cut
            dom.drop_before(int(np.searchsorted(dom.t, hi - reach, "left")))
        self._write_events(final=final)

    def _in_domain(self, g: GateState, dom: Domain) -> bool:
        return all(k.split(":")[0] in dom.boards for k in g.channels + g.partners)

    # ── the coincidence file ───────────────────────────────────────────────
    def _file_header(self) -> Dict[str, Any]:
        boards = self._acq.get_boards() if self._acq is not None else []
        cfg = self._config
        keys = sorted({k for g in self._gates.values() if g.gate.get("write") for k in g.sum_keys})
        run = self._file_run or {}
        return {
            "software": run.get("software", "unknown"),
            "simulated": bool(run.get("simulated", False)),
            "raw_data": bool(run.get("raw", True)),
            "boards": [{"index": i, "id": str(b["id"]), "name": str(b.get("name", "")),
                        "dpp": str(b.get("dpp", "")), "vendor": str(b.get("vendor", ""))}
                       for i, b in enumerate(boards)],
            "gates": [dict(g, bit=i) for i, g in enumerate(cfg["gates"]) if g["enabled"] and g["write"]],
            "offsets_ns": {k: v for k, v in cfg["offsets_ns"].items() if k in keys},
            "calibrations": {k: list(self._calib.get(k, (0.0, 1.0))) for k in keys
                             if self._calib.get(k, (0.0, 1.0)) != (0.0, 1.0)},
            "event": ("The hits of every accepted coincidence of the gates listed; coincidences "
                      "overlapping in time are one event, each hit written once."),
        }

    def _open_file(self) -> None:
        run = self._file_run
        if not run or not run.get("save") or not writes_file(self._config):
            return
        from . import coincidence_file as cf
        try:
            self._writer = cf.CoincidenceFileWriter(run["out_dir"], int(run["run"]), self._file_header(),
                                                    int(run.get("max_file_bytes") or 0))
            logger.info(f"Coincidences: writing {self._writer.paths[-1]}"
                        + ("" if run.get("raw", True) else " (no raw data files this run)"))
        except Exception as e:
            self._writer = None
            self._file_error = str(e)
            logger.error(f"Coincidences: the coincidence file could not be opened: {e}")

    # An event still open with this many hits is written as it is: coincidences
    # chaining without end (a window too wide for the rate) must not grow
    # memory without bound. Counted as events_cut.
    MAX_OPEN_EVENT_HITS = 1_000_000

    def _write_events(self, final: bool, remember: bool = False) -> None:
        """Write the complete events; all of them with final. remember: a
        flush at a change of settings, whose hits may still be partners of
        hits evaluated after it and must then not be written again."""
        if self._writer is None:
            return
        from . import coincidence_file as cf
        code_board = np.zeros(len(self._keys) + 1, np.uint8)
        code_channel = np.zeros_like(code_board)
        code_off = np.zeros(len(self._keys) + 1, np.int64)
        code_kev = np.full((len(self._keys) + 1, 2), np.nan)
        index = {str(b["id"]): i for i, b in enumerate(self._acq.get_boards())} if self._acq is not None else {}
        for k, code in self._keys.items():
            bid, _, ch = k.rpartition(":")
            code_board[code] = index.get(bid, 255)
            code_channel[code] = int(ch)
            code_off[code] = self._offsets.get(code, 0)
            cal = self._calib.get(k)
            if cal is not None and tuple(cal) != (0.0, 1.0):
                code_kev[code] = cal
        written = [g.window_ps for g in self._gates.values() if g.gate.get("write")]
        widest = max(written, default=0)
        for dom in self._domains.values():
            before = np.iinfo(np.int64).max if final or dom.done is None else dom.done - widest
            hits, ev = dom.events.take(before)
            if dom.events.hits.size > self.MAX_OPEN_EVENT_HITS:
                # What is still open after the complete events: too much.
                more, ev2 = dom.events.take(np.iinfo(np.int64).max)
                self._events_cut += 1
                # Still partners of hits to come: marked, not written again.
                dom.written[np.isin(dom.sid, more["sid"])] = True
                hits = np.concatenate((hits, more))
                ev = np.concatenate((ev, ev2 + (int(ev.max()) + 1 if ev.size else 0)))
            again = hits["written"]
            if again.any():
                hits, ev = hits[~again], ev[~again]
            if hits.size == 0:
                continue
            ev = np.unique(ev, return_inverse=True)[1]
            if remember:
                dom.written[np.isin(dom.sid, hits["sid"])] = True
            rec = np.zeros(hits.size, cf.RECORD_DTYPE)
            rec["event"] = self._next_event + ev
            rec["time_ps"] = hits["t"] - code_off[hits["det"]]
            off, slope = code_kev[hits["det"], 0], code_kev[hits["det"], 1]
            rec["energy_kev"] = (off + slope * hits["e"]).astype(np.float32)
            rec["energy"] = hits["e"]
            rec["energy_short"] = hits["q"]
            rec["gates"] = hits["mask"]
            rec["board"] = code_board[hits["det"]]
            rec["channel"] = code_channel[hits["det"]]
            rec["flags"] = hits["flags"]
            self._next_event += int(ev.max()) + 1
            try:
                self._writer.write(rec)
            except Exception as e:
                if str(e) != self._file_error:
                    logger.error(f"Coincidences: writing the coincidence file failed: {e}")
                self._file_error = str(e)
        try:
            self._writer.flush()
        except Exception:
            pass

    def _losses(self) -> Dict[str, int]:
        """What did not reach the gates, by cause (counts of hits, or of raw
        blocks for skipped_blocks)."""
        srcs = self._sources.items()
        return {
            "late": sum(d.late for d in self._domains.values()),
            "dropped": sum(max(0, self._safe(s.dropped) - self._dropped_base.get(b, 0)) for b, s in srcs),
            "skipped_blocks": sum(max(0, self._safe(s.skipped) - self._skipped_base.get(b, 0)) for b, s in srcs),
            "stalled": sum(max(0, self._safe(s.stalled) - self._stalled_base.get(b, 0)) for b, s in srcs),
            "untimed": sum(max(0, self._safe(s.untimed) - self._untimed_base.get(b, 0)) for b, s in srcs),
        }

    def _close_file(self) -> None:
        w = self._writer
        if w is None:
            return
        self._writer = None
        try:
            w.close()
        except Exception as e:
            logger.error(f"Coincidences: closing the coincidence file failed: {e}")
        run = self._file_run or {}
        summary = {
            "files": [os.path.basename(p) for p in w.paths],
            "events": w.events_written,
            "hits": w.hits_written,
            "bytes": w.bytes_written,
            "raw_data": bool(run.get("raw", True)),
            "held_readout": self._lossless,
            "losses": self._losses(),
            # Events written while still open: coincidences chained without end.
            "events_cut": self._events_cut,
            "error": self._file_error or None,
        }
        try:
            with open(os.path.join(run["out_dir"], self.SUMMARY_FILE), "w") as f:
                json.dump(summary, f, indent=2)
        except Exception as e:
            logger.warning(f"Coincidences: the file summary was not written: {e}")
            from . import run_records
            run_records.failed(run.get("run"), self.SUMMARY_FILE, e)
        self._last_file = summary

    def file_status(self) -> Optional[Dict[str, Any]]:
        w = self._writer
        if w is not None:
            return {"writing": True, "file": os.path.basename(w.paths[-1]), "parts": len(w.paths),
                    "events": w.events_written, "hits": w.hits_written, "bytes": w.bytes_written,
                    "raw_data": bool((self._file_run or {}).get("raw", True)),
                    "held_readout": self._lossless, "error": self._file_error or None}
        last = getattr(self, "_last_file", None)
        return dict(last, writing=False) if last else None

    # ── results ────────────────────────────────────────────────────────────
    def status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            boards = self._acq.get_boards() if self._acq is not None else None
            if boards is None:
                from .daq_manager import get_daq_manager
                try:
                    boards = get_daq_manager().get_boards()
                except Exception:
                    boards = []
            losses = self._losses()
            problems = check_gates(self._config, boards)
            if self._acq is not None:
                for gid, extra in self._source_problems.items():
                    problems.setdefault(gid, []).extend(extra)
            names = {str(b["id"]): f"{b.get('name', 'board')} {b['id']}" for b in boards}

            def where(keys: List[str]) -> str:
                return ", ".join(f"{names.get(k.split(':')[0], 'board ' + k.split(':')[0])} · ch {k.split(':')[1]}"
                                 for k in keys)
            # Problems of one output only: the rest of the gate works, so they
            # are kept apart from the problems that stop the gate.
            warnings: Dict[str, List[str]] = {}
            for gid, g in self._gates.items():
                if g.cond_missing:
                    problems.setdefault(gid, []).append(
                        f"The energy conditions are in keV: calibrate {where(g.cond_missing)} on the "
                        f"Histograms page. Until then this gate lets nothing through.")
                elif g.sum is not None and g.sum_missing:
                    warnings[gid] = [f"Sum spectrum needs an energy calibration on: {where(g.sum_missing)}. "
                                     f"Calibrate {'it' if len(g.sum_missing) == 1 else 'them'} on the Histograms "
                                     f"page; the other outputs of this gate work."]
            # A veto is only as good as its partners' data: hits that came
            # after the build stopped waiting for a board were not checked.
            for g in self._config.get("gates", []):
                if g.get("mode") != "anticoincidence" or not g.get("enabled", True):
                    continue
                gate_boards = {r["board"] for r in g.get("channels", []) + g.get("partners", [])}
                late = sum(d.late for d in self._domains.values() if gate_boards & set(d.boards))
                if late:
                    warnings.setdefault(g["id"], []).append(
                        f"{late} hit{'' if late == 1 else 's'} came after the build stopped waiting for a "
                        f"board: some hits this veto should have rejected may have passed.")
            return {
                "running": self._acq is not None,
                "gates": [g.status(now) for g in self._gates.values()],
                "problems": problems,
                "warnings": warnings,
                "domains": [{"name": d.name, "boards": d.boards, "pending": d.pending,
                             "late": d.late, "overflow": d.overflow,
                             "memory_mb": round(d.pending * 25 / 1e6, 1)}
                            for d in self._domains.values()],
                "dropped": losses["dropped"],
                "skipped_blocks": losses["skipped_blocks"],
                "losses": losses,
                "file": self.file_status(),
                "raw_data_off": raw_data_off(self._config),
                # Coincidences only asked for and not possible: why the next
                # run will not start (the run panel says it before Start).
                "start_refused": (self.cannot_replace_raw(boards) if self._acq is None and raw_data_off(self._config)
                                  else None),
                "clock_domains": clock_domains(boards),
                "since": self._started_at or None,
            }

    def gate(self, gate_id: str) -> Optional[GateState]:
        with self._lock:
            return self._gates.get(gate_id)

    def spectrum(self, gate_id: str, key: str) -> Optional[np.ndarray]:
        with self._lock:
            g = self._gates.get(gate_id)
            return None if g is None or key not in g.spectra else g.spectra[key].copy()

    def dt(self, gate_id: str, key: str, partner: str) -> Optional[Tuple[np.ndarray, float]]:
        with self._lock:
            g = self._gates.get(gate_id)
            if g is None:
                return None
            if partner == "*":
                arrays = [v for (a, p), v in g.dt.items() if a == key or key == "*"]
                if not arrays:
                    return None
                return np.sum(arrays, axis=0).astype(np.uint32), g.gate["dt_range_ns"]
            h = g.dt.get((key, partner))
            return None if h is None else (h.copy(), g.gate["dt_range_ns"])

    def sum_spectrum(self, gate_id: str) -> Optional[Tuple[np.ndarray, float]]:
        """The gate's sum spectrum and its bin width in keV."""
        with self._lock:
            g = self._gates.get(gate_id)
            return None if g is None or g.sum is None else (g.sum.copy(), g.sum_bin_kev)

    def matrix(self, gate_id: str) -> Optional[Tuple[np.ndarray, Tuple[int, int]]]:
        with self._lock:
            g = self._gates.get(gate_id)
            return None if g is None or g.matrix is None else (g.matrix.copy(), g.matrix_bins)

    def align(self, gate_id: str) -> Dict[str, float]:
        """Shift each partner's time offset so its Δt peak against the gate's
        first channel sits at zero. Returns the offsets changed (ns)."""
        with self._lock:
            g = self._gates.get(gate_id)
            if g is None or not g.channels:
                raise ValueError("No such gate in the current run")
            ref = g.channels[0]
            cfg = json.loads(json.dumps(self._config))
            # The gates the new offsets were worked out on: a change made by
            # someone else in between is not undone (StaleConfig).
            base = revision(self._config)
            self.last_align_base = base
            changed = {}
            for p in g.partners:
                h = g.dt.get((ref, p))
                if h is None or h.sum() < 10:
                    continue
                centre = peak_centre(h, g.gate["window_ns"], g.gate["dt_range_ns"])
                if centre is None:
                    continue
                # Relative to the offsets the gate's times were built with, not
                # to the current ones: aligning twice on the same data is the
                # same as aligning once.
                new = round(g.offsets_ns.get(p, 0.0) - centre, 3)
                cfg["offsets_ns"][p] = new
                changed[p] = new
            if not changed:
                raise ValueError("Not enough coincidences yet to find the Δt peaks")
        self.set_config(cfg, base_revision=base)
        return changed


def peak_centre(h: np.ndarray, window_ns: float, range_ns: float) -> Optional[float]:
    """Where the coincidence peak of a Δt histogram sits, in ns.

    Real peaks are often broad — a channel's time stamp jitters by several ns —
    so the single highest bin says little. The histogram is smoothed to find
    the peak, the flat floor of chance coincidences (the median bin) is taken
    off, and the centroid is taken over the coincidence window around it.
    """
    bin_ns = 2 * range_ns / h.size
    k = max(3, int(round(min(window_ns, range_ns) / bin_ns / 4)) | 1)
    smooth = np.convolve(h.astype(np.float64), np.ones(k), mode="same")
    peak = int(np.argmax(smooth))
    half = max(2, int(round(window_ns / bin_ns)))
    lo, hi = max(0, peak - half), min(h.size, peak + half + 1)
    w = np.clip(h[lo:hi].astype(np.float64) - float(np.median(h)), 0, None)
    if w.sum() <= 0:
        return None
    centre_bin = (np.arange(lo, hi) + 0.5) @ w / w.sum()
    return float(-range_ns + centre_bin * bin_ns)


_builder: Optional[CoincidenceBuilder] = None
_builder_lock = threading.Lock()


def get_coincidence_builder() -> CoincidenceBuilder:
    global _builder
    with _builder_lock:
        if _builder is None:
            _builder = CoincidenceBuilder()
        return _builder
