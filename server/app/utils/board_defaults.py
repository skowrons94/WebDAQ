# app/utils/board_defaults.py
"""
Default register dumps for boards added in test mode.

With real hardware a board's ``conf/<name>_<id>.json`` is produced by reading the
digitizer (``Digitizer.read_pha`` / ``read_psd``). In test mode there is no board
to read, so this module fabricates an equivalent dump: the same register set, the
same JSON shape, and plausible starting values.

That matters because the register file is the single source of truth for the
whole system — the CAEN dashboard edits it, ``caendaq`` applies it to the (mock)
board, and Acquisition Control (0x8100) in it decides how a run starts. An empty
dump leaves the dashboard blank and the synchronisation controls with nothing to
act on.

Register addresses come from utils/register_maps.py, per family and firmware;
the values below are plausible starting points from the CAEN register manuals
(doc/caen-manuals/).
"""

from typing import Any, Dict, Optional

from . import caen_families, register_maps

# Board Configuration (0x8000) bits the manuals mark "must be 1": [4]
# reserved-must-be-1, [8] individual trigger, [18] time stamp recording, and
# [19] energy/charge recording on x725/x730/x720 (UM5678 rev5 p.38, UM4380 rev7
# p.41). On x724/x781/x782 bit 19 must be 0 and the energy is bit 17 (Energy
# Mode, UM6769 p.43).
_MANDATORY_BOARD_CONFIG = (1 << 4) | (1 << 8) | (1 << 18) | (1 << 19)
_MANDATORY_BOARD_CONFIG_724 = (1 << 4) | (1 << 8) | (1 << 17) | (1 << 18)

# Values by name; a register of a map without a value here starts at 0.
_PHA_VALUES: Dict[str, int] = {
    "Record Length": 500,
    "Input Dynamic Range": 0,                # 0 = 2 Vpp
    "Number of Events per Aggregate": 10,
    "Pre Trigger": 100,
    "RC-CR2 Smoothing Factor": 0x4,          # one of the 8 legal values (UM5678 p.16)
    "Input Rise Time": 6,
    "Trapezoid Rise Time": 50,
    "Trapezoid Flat Top": 25,
    "Peaking Time": 12,
    "Decay Time": 500,
    "Trigger Threshold": 100,
    "Trigger Hold-Off Width": 100,
    "Peak Hold-Off": 100,
    # Trapezoid rescaling = 4 (bits[5:0]) + baseline averaging = 1024 samples
    # (bits[22:20] = 100b).
    "DPP Algorithm Control": 0x400004,
    "Shaped Trigger Width": 10,
    "DC Offset": 0x8000,                     # DAC mid-scale
    "Fine Gain": 0x1000,
    "Baseline Hold-Off": 10,
    "Input Dynamic Range/Coarse Gain": 0xA,
}
_PSD_VALUES: Dict[str, int] = {
    "Record Length": 500,
    "Input Dynamic Range": 0,
    "Number of Events per Aggregate": 10,
    "Pre Trigger": 100,
    "Short Gate": 20,
    "Long Gate": 100,
    "Gate Offset": 10,
    "Trigger Threshold": 100,
    "Shaped Trigger Width": 10,
    "Trigger Hold-Off Width": 100,
    "Threshold for the PSD": 100,
    "PUR-GAP Threshold": 100,
    # Baseline mean = 1024 samples (bits[22:20] = 100b), charge sensitivity 0.
    "DPP Algorithm Control": 0x400000,
    "DC Offset": 0x8000,
    "Early Baseline Freeze": 2,              # the manual's default (UM4380 rev7 p.39)
}
_BOARD_VALUES: Dict[str, int] = {
    "Aggregate Configuration": 0x4,          # 16 aggregates; 0 and 1 are "not used"
    "Acquisition Control": 0x0,              # SW controlled
    # External and software trigger enabled: the manuals' defaults (bits 30, 31).
    "Global Trigger Mask": 0xC0000000,
    "Front Panel TRG-OUT Enable Mask": 0xC0000000,
    "Aggregate Number per BLT": 1000,
}


def _entry(address: int, name: str, value: int, channel: int) -> Dict[str, Any]:
    """One register in the on-disk format used by Digitizer._read_configuration."""
    return {
        "name": name,
        "channel": channel,
        "address": f"0x{address:04X}",
        "value": f"0x{value:X}",
    }


def _value(name: str, address: int, is_pha: bool, family: Optional[str]) -> int:
    if name == "Board Configuration":
        return _MANDATORY_BOARD_CONFIG_724 if family in ('x724', 'x781', 'x782') else _MANDATORY_BOARD_CONFIG
    if name == "DPP Algorithm Control" and family == 'x720':
        return 0x300000                      # baseline mean 128 samples (UM4855 p.19)
    values = _PHA_VALUES if is_pha else _PSD_VALUES
    return values.get(name, _BOARD_VALUES.get(name, 0))


def default_registers(dpp: str, channels: int, board_id: int, name: str = "V1730",
                      amc_firmware: Optional[str] = None) -> Dict[str, Any]:
    """A full default register dump for a mock board of this model and firmware.

    Per-channel registers are replicated for every channel at base + c*0x100, so
    the dashboard shows the same per-channel layout it would for real hardware.

    Acquisition Control defaults to 0x0 (SW controlled), i.e. the board starts on
    its own software command. Set it to first-trigger mode in the dashboard to
    put the board into a synchronised chain.
    """
    is_pha = "PHA" in str(dpp).upper()
    family = caen_families.family(name)
    channels = max(1, int(channels))
    registers = register_maps.register_map(name, dpp, amc_firmware)

    out: Dict[str, Any] = {}
    for address, reg_name, channel in register_maps.addresses(registers, channels, family):
        if reg_name == "Channel Enable Mask":
            value = (1 << channels) - 1      # every channel on by default
        elif reg_name == "Board ID":
            value = int(board_id)
        else:
            value = _value(reg_name, address, is_pha, family)
        out[register_maps.key(address)] = _entry(address, reg_name, value, channel)
    return out


def default_board_config(name: str, board_id: int, dpp: str, channels: int,
                         amc_firmware: Optional[str] = None) -> Dict[str, Any]:
    """A complete conf/<name>_<id>.json body for a mock board."""
    return {
        # Mirrors the "dgtzs" block the hardware path writes, so downstream
        # consumers see the same shape whether or not a board was present.
        "dgtzs": {
            "BoardName": str(name),
            "NbChannels": str(channels),
            "BoardNb": str(board_id),
            "Firmware": "mock",
            "AMCFirmware": str(amc_firmware or ""),
        },
        "registers": default_registers(dpp, channels, board_id, name, amc_firmware),
    }
