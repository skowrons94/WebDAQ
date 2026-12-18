"""
The registers WebDAQ keeps for each CAEN board, by family and firmware.

A board's conf/<name>_<id>.json holds the R/W acquisition registers of its
DPP firmware; caendaq writes every one of them back at configure time. So a
map lists only registers that exist, are readable and writable on that
family, and are acquisition settings: no status or firmware registers, no
commands, no VME readout controls (those would disturb the readout itself).
The one exception is the x781/x782 coarse gain (0x1nB4), which is write-only:
it is kept with the value last written (see WRITE_ONLY).

Sources (doc/caen-manuals/, register tables on p.7-8 of each):

* x725/x730 DPP-PHA  UM5678 rev5
* x725/x730 DPP-PSD  UM4380 rev7
* x724/x781/x782 DPP-PHA, AMC 128.64 and later  UM6769 rev4
* x724/x781 DPP-PHA, legacy AMC 128.x < 64      UM5407 rev3
* x720 DPP-PSD       UM4855 rev1

Per-channel registers are at 0x1nXX (n = channel); the map holds their
channel-0 address. Trigger Validation Mask is at 0x8180 + 4n, where n is the
couple on x725/x730 and the channel elsewhere.
"""

from typing import Dict, Iterable, List, Optional, Tuple

from . import caen_families

PER_CHANNEL_LIMIT = 0x2000
TRIGGER_VALIDATION_MASK = 0x8180

# Board-wide registers every DPP firmware here has.
_BOARD: Dict[int, str] = {
    0x8000: "Board Configuration",
    0x800C: "Aggregate Configuration",          # "Aggregate Organization" in the manuals
    0x8100: "Acquisition Control",
    0x810C: "Global Trigger Mask",
    0x8110: "Front Panel TRG-OUT Enable Mask",
    0x811C: "Front Panel I/O Control",
    0x8120: "Channel Enable Mask",
    0x8170: "Run/Start/Stop Delay",
    0x817C: "Disable External Trigger",
    # R/W in every manual here (UM5678, UM4380, UM6769, UM5407, UM4855): the
    # LVDS new features; not kept, it went back to its default at each start.
    0x81A0: "Front Panel LVDS I/O New Features",
    0x81C4: "Extended Veto Delay",
    0xEF08: "Board ID",
    0xEF1C: "Aggregate Number per BLT",
}

# x725/x730 DPP-PHA (UM5678 rev5 p.7-8). Not here on purpose: 0x1n44 Shaped
# Trigger Delay, 0x1n7C Baseline Hold-Off and 0x1nB8 Trapezoid Baseline Offset
# are x724 registers, absent from this firmware.
PHA_725: Dict[int, str] = {
    # Record Length is a couple register: written at 0x8020 it reaches all,
    # but it is read per channel at 0x1n20.
    0x1020: "Record Length",
    0x1028: "Input Dynamic Range",
    0x1034: "Number of Events per Aggregate",
    0x1038: "Pre Trigger",
    0x1054: "RC-CR2 Smoothing Factor",
    0x1058: "Input Rise Time",
    0x105C: "Trapezoid Rise Time",
    0x1060: "Trapezoid Flat Top",
    0x1064: "Peaking Time",
    0x1068: "Decay Time",
    0x106C: "Trigger Threshold",
    0x1070: "Rise Time Validation Window",
    0x1074: "Trigger Hold-Off Width",
    0x1078: "Peak Hold-Off",
    0x1080: "DPP Algorithm Control",
    0x1084: "Shaped Trigger Width",
    0x1098: "DC Offset",
    0x10A0: "DPP Algorithm Control 2",
    0x10C4: "Fine Gain",
    0x10D4: "Veto Width",
    0x10D8: "Advanced Coincidence",             # new in rev5
    **_BOARD,
}

# x725/x730 DPP-PSD (UM4380 rev7 p.7-8). No Fine Gain, no Trapezoid Baseline
# Offset: those are DPP-PHA.
PSD_725: Dict[int, str] = {
    0x1020: "Record Length",
    0x1028: "Input Dynamic Range",
    0x1034: "Number of Events per Aggregate",
    0x1038: "Pre Trigger",
    0x103C: "CFD Settings",
    0x1044: "Charge Zero Suppression Threshold",
    0x1054: "Short Gate",
    0x1058: "Long Gate",
    0x105C: "Gate Offset",
    0x1060: "Trigger Threshold",
    0x1064: "Fixed Baseline",
    0x106C: "Trigger Latency",
    0x1070: "Shaped Trigger Width",
    0x1074: "Trigger Hold-Off Width",
    0x1078: "Threshold for the PSD",
    0x107C: "PUR-GAP Threshold",
    0x1080: "DPP Algorithm Control",
    0x1084: "DPP Algorithm Control 2",
    0x1098: "DC Offset",
    0x10D4: "Veto Width",
    0x10D8: "Early Baseline Freeze",
    **_BOARD,
}

# x724/x781/x782 DPP-PHA, AMC 128.64 and later (UM6769 rev4 p.7-8). Record
# Length is board-wide here, in units of 2 samples; there is no Input Dynamic
# Range (0x1n28) and no Rise Time Validation Window (0x1n70).
PHA_724: Dict[int, str] = {
    0x1034: "Number of Events per Aggregate",
    0x1038: "Pre Trigger",
    0x1044: "Shaped Trigger Delay",
    0x1054: "RC-CR2 Smoothing Factor",
    0x1058: "Input Rise Time",
    0x105C: "Trapezoid Rise Time",
    0x1060: "Trapezoid Flat Top",
    0x1064: "Peaking Time",
    0x1068: "Decay Time",
    0x106C: "Trigger Threshold",
    0x1074: "Trigger Hold-Off Width",
    0x1078: "Peak Hold-Off",
    0x107C: "Baseline Hold-Off",
    0x1080: "DPP Algorithm Control",
    0x1084: "Shaped Trigger Width",
    0x1098: "DC Offset",
    0x10A0: "DPP Algorithm Control 2",
    0x10B8: "Trapezoid Baseline Offset",
    0x10C4: "Fine Gain",
    0x10C8: "Energy skimming LLD",
    0x10CC: "Energy skimming ULD",
    0x10D0: "Derivative Zero Compensation",
    0x10D4: "Veto Width",
    0x8020: "Record Length",
    **_BOARD,
}

# x724/x781 legacy DPP-PHA, AMC 128.x with x < 64 (UM5407 rev3 p.7-8): no
# DPP Algorithm Control 2, Fine Gain, Veto Width, skimming, Shaped Trigger
# Delay, Trapezoid Baseline Offset or Extended Veto Delay; it has the Rise
# Time Validation Window.
PHA_724_LEGACY: Dict[int, str] = {
    0x1034: "Number of Events per Aggregate",
    0x1038: "Pre Trigger",
    0x1054: "RC-CR2 Smoothing Factor",
    0x1058: "Input Rise Time",
    0x105C: "Trapezoid Rise Time",
    0x1060: "Trapezoid Flat Top",
    0x1064: "Peaking Time",
    0x1068: "Decay Time",
    0x106C: "Trigger Threshold",
    0x1070: "Rise Time Validation Window",
    0x1074: "Trigger Hold-Off Width",
    0x1078: "Peak Hold-Off",
    0x107C: "Baseline Hold-Off",
    0x1080: "DPP Algorithm Control",
    0x1084: "Shaped Trigger Width",
    0x1098: "DC Offset",
    0x8020: "Record Length",
    **{a: n for a, n in _BOARD.items() if a != 0x81C4},
}

# x720 DPP-PSD (UM4855 rev1 p.7-8): Record Length, Events per Aggregate, Pre
# Trigger and Trigger Hold-Off are board-wide; no CFD, no charge zero
# suppression, no DPP Algorithm Control 2, no input range, no veto width, no
# early baseline freeze.
PSD_720: Dict[int, str] = {
    0x1054: "Short Gate",
    0x1058: "Long Gate",
    0x105C: "Gate Offset",
    0x1060: "Trigger Threshold",
    0x1064: "Fixed Baseline",
    0x106C: "Trigger Latency",
    0x1070: "Shaped Trigger Width",
    0x1078: "Threshold for the PSD",
    0x107C: "PUR-GAP Threshold",
    0x1080: "DPP Algorithm Control",
    0x1098: "DC Offset",
    0x8020: "Record Length",
    0x8034: "Number of Events per Aggregate",
    0x8038: "Pre Trigger",
    0x8074: "Trigger Hold-Off Width",
    **_BOARD,
}

# x781/x782 only (UM6769 p.32): the analog gain. Write-only, so it cannot be
# read back: kept with the value last written, 0xA (the widest range) at first.
COARSE_GAIN = 0x10B4
# x782 only (UM6769 p.40-41).
TRIANGLE_FACTORS = {0x10E8: "Fast Triangle Normalization Factor",
                    0x10EC: "Slow Triangle Normalization Factor"}
WRITE_ONLY = {COARSE_GAIN: 0xA}


def per_couple(family: Optional[str]) -> bool:
    """Whether the Trigger Validation Mask is per couple (x725/x730) or per channel."""
    return family in ('x725', 'x730')


def register_map(model_name: Optional[str], dpp: Optional[str],
                 amc_firmware: Optional[str] = None) -> Dict[int, str]:
    """The registers (channel-0 or board address -> name) kept for a board.

    A board of unknown family keeps the x725/x730 map of its DPP, which is what
    every board got before families were told apart."""
    family = caen_families.family(model_name)
    is_pha = 'PHA' in str(dpp or '').upper()
    if is_pha:
        if family in ('x724', 'x781', 'x782'):
            if caen_families.legacy_pha(model_name, amc_firmware):
                base = dict(PHA_724_LEGACY)
            else:
                base = dict(PHA_724)
                if family == 'x782':
                    base.update(TRIANGLE_FACTORS)
            if family in ('x781', 'x782'):
                base[COARSE_GAIN] = "Coarse Gain"
            return base
        return dict(PHA_725)
    if family == 'x720':
        return dict(PSD_720)
    return dict(PSD_725)


def addresses(register_map_: Dict[int, str], channels: int,
              family: Optional[str]) -> List[Tuple[int, str, int]]:
    """Every (address, name, channel) a board with this map has: per-channel
    registers for each channel, the Trigger Validation Mask for each couple
    (x725/x730) or channel."""
    channels = max(1, int(channels))
    out: List[Tuple[int, str, int]] = []
    for address, name in register_map_.items():
        if address < PER_CHANNEL_LIMIT:
            out.extend((address + c * 0x100, name, c) for c in range(channels))
        else:
            out.append((address, name, 0))
    groups = (channels + 1) // 2 if per_couple(family) else channels
    out.extend((TRIGGER_VALIDATION_MASK + 4 * n, "Trigger Validation Mask", n) for n in range(groups))
    return out


def key(address: int) -> str:
    """The key of a register in a board file: reg_ and its address in hex."""
    return f"reg_{int(address):04X}"


def normalise_keys(registers: Dict[str, dict]) -> Dict[str, dict]:
    """A register dict keyed by key(address). Dumps written before keys were
    made consistent named channel 1 and up in decimal (reg_4384 for 0x1120);
    the address field says which register it is."""
    out: Dict[str, dict] = {}
    for name, entry in (registers or {}).items():
        try:
            out[key(int(str(entry.get('address')), 16))] = entry
        except (TypeError, ValueError, AttributeError):
            out[name] = entry
    return out


def missing(register_map_: Dict[int, str], keys: Iterable[str]) -> List[int]:
    """Channel-0/board addresses of the map not in a dump (for messages)."""
    have = set(keys)
    return [a for a in register_map_ if key(a) not in have]
