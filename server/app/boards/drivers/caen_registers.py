"""
What a CAEN board's register file (conf/<name>_<id>.json, the dump the CAEN
dashboard edits and caendaq applies) says: the start mode of a chain, the
recording bits, the lost-trigger step, the waveform switch.
"""

import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from ...utils.board_files import BOARD_FILE_LOCK
from .base import read_settings_file, settings_path, write_settings_file

logger = logging.getLogger(__name__)

# Acquisition Control (0x8100) bits[1:0] — Start/Stop Mode Selection.
# UM5678 rev5 (DPP-PHA) / UM4380 rev7 (DPP-PSD) / UM6769, UM4855: the same bits.
START_MODE_SW          = 0   # run starts/stops on software command (bit[2])
START_MODE_SIN_GPI     = 1   # armed; runs while S-IN/GPI is asserted
START_MODE_FIRST_TRIG  = 2   # armed; starts on the first TRG-IN rising edge
START_MODE_LVDS        = 3   # armed; driven by the LVDS RUN signal (VME only)

START_MODE_NAMES = {
    START_MODE_SW:         "SW controlled",
    START_MODE_SIN_GPI:    "S-IN/GPI controlled",
    START_MODE_FIRST_TRIG: "First trigger controlled",
    START_MODE_LVDS:       "LVDS controlled",
}


def registers_of(board: Dict[str, Any]) -> Dict[str, Any]:
    """The board's register block ({} when the file has none)."""
    data = read_settings_file(board, None)
    registers = data.get("registers") if isinstance(data, dict) else None
    return registers if isinstance(registers, dict) else {}


def has_registers(board: Dict[str, Any]) -> bool:
    """Whether the board's file exists and carries registers (an empty block,
    as older test-mode runs wrote, counts as missing)."""
    return bool(registers_of(board))


def register_value(board: Dict[str, Any], reg_key: str) -> Optional[int]:
    """One register's value from the board's file, or None."""
    try:
        return int(registers_of(board)[reg_key]["value"], 16)
    except Exception:
        return None


def acquisition_control_of(board: Dict[str, Any]) -> int:
    """The board's whole Acquisition Control register (0x8100), or 0.

    Carries both halves of multi-board synchronisation: the start mode in
    bits[1:0] and the PLL reference clock source in bit[6]."""
    return register_value(board, "reg_8100") or 0


def front_panel_io_of(board: Dict[str, Any]) -> int:
    """Front Panel I/O Control (0x811C), or 0.

    Bits[17:16] decide what TRG-OUT/GPO carries — it must be 'Trigger' (00) for
    a first-trigger chain to propagate at all."""
    return register_value(board, "reg_811C") or 0


def trg_out_mask_of(board: Dict[str, Any]) -> int:
    """Front Panel TRG-OUT (GPO) Enable Mask (0x8110), or 0.

    Bit[31] lets the SOFTWARE trigger reach TRG-OUT (needed on the master, which
    starts the chain with SendSWTrigger) and bit[30] lets the EXTERNAL trigger on
    TRG-IN reach it (needed on every board that must forward the start onwards).
    Both default to 1 on the hardware."""
    return register_value(board, "reg_8110") or 0


def start_mode_of(board: Dict[str, Any]) -> int:
    """The board's configured Start/Stop Mode (0x8100 bits[1:0]).

    This is the single source of truth for synchronisation: it is what the CAEN
    dashboard edits, what caendaq reads to decide arm-vs-start, and what ends up
    in the run metadata. Defaults to SW controlled when unreadable."""
    return acquisition_control_of(board) & 0x3


def is_synchronised(board: Dict[str, Any]) -> bool:
    """Whether the board waits for an external start (i.e. is part of a chain)."""
    return start_mode_of(board) != START_MODE_SW


def clock_domains(boards) -> Dict[str, str]:
    """board id -> clock domain, for checking gates and for sorting hits.

    CAEN boards share a time base when they are in a chain (started together,
    0x8100 bits[1:0]) AND run on one oscillator: the ones taking their clock
    from CLK-IN (0x8100 bit 6) plus the single one on its own clock that feeds
    them. Two chained boards on their own oscillators start together but drift
    apart, so each is a domain of its own.
    """
    chained = [b for b in boards if is_synchronised(b)]
    external = [b for b in chained if acquisition_control_of(b) & (1 << 6)]
    internal = [b for b in chained if not acquisition_control_of(b) & (1 << 6)]
    # Several boards on their own clock: which one feeds the others is not
    # known, so none of them is put with the chain.
    on_chain = external + (internal if len(internal) == 1 else [])
    if len(on_chain) < 2:
        on_chain = []
    shared = {str(b["id"]) for b in on_chain}
    return {str(b["id"]): "caen-chain" if str(b["id"]) in shared else f"board-{b['id']}" for b in boards}


# Board Configuration (0x8000) bits UM5678/UM4380 mark "must be 1" on the x725 /
# x730 DPP-PHA and DPP-PSD firmware: [18] time stamp recording, [19] energy
# (charge) recording. Without them the board sends the waveform alone, every
# "energy" is a stray sample and no hit has a time. The settings page does not
# offer them, so a dump read from a board in that state is the only way in.
_MUST_BE_ONE_8000 = (1 << 18) | (1 << 19)


def ensure_recording_bits(board: Dict[str, Any]) -> bool:
    """Switch time stamp and energy recording back on in the board's register
    dump if they are off. Returns True when the file was changed."""
    name = str(board.get("name", ""))
    if "725" not in name and "730" not in name:
        return False
    if str(board.get("dpp", "")) not in ("DPP-PHA", "DPP-PSD"):
        return False
    try:
        with BOARD_FILE_LOCK:
            data = read_settings_file(board, None)
            reg = data.get("registers", {}).get("reg_8000")
            if not reg:
                return False
            value = int(reg["value"], 16)
            if value & _MUST_BE_ONE_8000 == _MUST_BE_ONE_8000:
                return False
            fixed = value | _MUST_BE_ONE_8000
            reg["value"] = f"0x{fixed:X}"
            write_settings_file(board, data)
        logger.warning(
            f"Board {board['id']} ({name}): Board Configuration 0x8000 was 0x{value:X}, "
            f"with time stamp and/or energy recording (bits 18/19, which the CAEN "
            f"manual says must be 1) off — the board would send waveforms only. "
            f"Set to 0x{fixed:X} in {settings_path(board)}.")
        return True
    except Exception as e:
        logger.debug(f"ensure_recording_bits({settings_path(board)}): {e}")
        return False


def waveforms_on(board: Dict[str, Any]) -> bool:
    """Whether waveform recording is on (bit 16 of register 0x8000)."""
    return bool((register_value(board, "reg_8000") or 0) & (1 << 16))


def set_waveforms(board: Dict[str, Any], enabled: bool) -> bool:
    """Switch waveform recording (bit 16 of 0x8000) in the board's file."""
    with BOARD_FILE_LOCK:
        data = read_settings_file(board, None)
        reg = (data or {}).get("registers", {}).get("reg_8000") if isinstance(data, dict) else None
        if not reg:
            logger.warning(f"Register reg_8000 not found in {settings_path(board)}")
            return False
        value = int(reg["value"], 16)
        reg["value"] = hex(value | (1 << 16) if enabled else value & ~(1 << 16))
        write_settings_file(board, data)
    logger.info(f"Waveforms {'activated' if enabled else 'deactivated'} for board {board['id']}")
    return True


def dual_trace_on(board: Dict[str, Any]) -> bool:
    """Whether the board records two traces (bit 11 of register 0x8000)."""
    return bool((register_value(board, "reg_8000") or 0) & (1 << 11))


# DPP-PHA lost-trigger flag: raised once every N lost triggers, N chosen by
# 0x1nA0 bits[17:16] (UM5678; see caendaq AggregateDecoder kPhaLostBit).
LOST_STEP = {0: 1024, 1: 128, 2: 8192}

_lost_steps_cache: Dict[str, Tuple[float, Dict[int, int]]] = {}


def lost_trigger_steps(board: Dict[str, Any]) -> Dict[int, int]:
    """Channel -> lost triggers per flag, from the board's register dump (read
    again only when the file changes: the statistics ask every second)."""
    path = settings_path(board)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    cached = _lost_steps_cache.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    out: Dict[int, int] = {}
    _lost_steps_cache[path] = (mtime, out)
    for reg in registers_of(board).values():
        try:
            address = int(str(reg.get("address")), 16)
        except (TypeError, ValueError):
            continue
        if 0x1000 <= address < 0x2000 and address & 0xFF == 0xA0:
            ch = (address - 0x1000) >> 8
            step = LOST_STEP.get((int(str(reg.get("value", "0")), 16) >> 16) & 0x3)
            if step:
                out[ch] = step
    return out


def missing_registers(board: Dict[str, Any]) -> List[Tuple[int, str, int]]:
    """The (address, name, channel) the board's family keeps and its file
    lacks: a file written by an older WebDAQ, whose list was shorter (6.1
    kept 108 of the x724's 205). Write-only ones are left out: they cannot be
    read back, and a made-up value would change the board."""
    from ...utils import caen_families, register_maps
    have = set(register_maps.normalise_keys(registers_of(board)))
    if not have:
        return []
    model = board.get('name')
    wanted = register_maps.register_map(model, board.get('dpp'), board.get('amc_firmware'))
    every = register_maps.addresses(wanted, int(board.get('chan') or 0) or 1, caen_families.family(model))
    return [(address, name, channel) for address, name, channel in every
            if register_maps.key(address) not in have
            and (address & 0xF0FF if address < register_maps.PER_CHANNEL_LIMIT else address)
            not in register_maps.WRITE_ONLY]


def add_registers(board: Dict[str, Any], found: Dict[int, Tuple[str, int, int]]) -> int:
    """Add registers (address -> (name, channel, value)) the file lacks; the
    ones it has are never changed. Returns how many were added."""
    from ...utils import register_maps
    with BOARD_FILE_LOCK:
        data = read_settings_file(board, None)
        if not isinstance(data, dict) or not isinstance(data.get('registers'), dict):
            return 0
        have = set(register_maps.normalise_keys(data['registers']))
        added = 0
        for address, (name, channel, value) in sorted(found.items()):
            key = register_maps.key(address)
            if key in have:
                continue
            data['registers'][key] = {'name': name, 'channel': channel,
                                      'address': f"0x{address:04X}", 'value': f"0x{value:X}"}
            added += 1
        if added:
            write_settings_file(board, data)
        return added
