"""
Which digitizer registers may be written straight to the board.

Online tuning changes a register on a board that is acquiring, so the operator
sees the effect in the waveform and the spectrum immediately instead of
stopping, editing the configuration and starting again.

Not every register can take that. The DPP parameters of a channel — thresholds,
gates, shaping times, offsets — are meant to be adjusted while data flows, and
CAEN's own tools do exactly that. The registers that define the *shape* of the
readout are a different matter: record length, the aggregate organisation, the
channel enable mask, the acquisition control and the board configuration all
describe what the running readout expects to receive. Changing one of those
underneath a live acquisition produces buffers the decoder cannot make sense of,
in the best case, and stops the board in the worst.

So this module keeps an allowlist rather than a denylist: a register is written
to the board only if it is known to be safe, and anything unrecognised is left
to the configuration file, where it takes effect at the next start. That way a
register added to the dump later cannot quietly become writable mid-run.

Addresses are per-channel in the 0x1n?? range, where 'n' is the channel; they
are normalised to their channel-0 form (0x10??) before lookup.
"""

from typing import Dict, Optional, Tuple

from . import caen_families

# Per-channel DPP parameters, keyed by their channel-0 address.
# The name is the one the board's register dump uses, for the message shown
# when a write is refused.

_SAFE_PHA: Dict[int, str] = {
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
    # Input polarity, baseline averaging and the trapezoid rescaling live
    # here. (The trace and probe selection of DPP-PHA is in Board
    # Configuration, 0x8000, which waits for the next run.)
    0x1080: "DPP Algorithm Control",
    0x1084: "Shaped Trigger Width",
    # The firmware wants the SPI bus free before a DC offset write (0x1n88
    # bit 2, UM5678 rev5 p.30); caendaq waits for it.
    0x1098: "DC Offset",
    0x10A0: "DPP Algorithm Control 2",
    0x10C4: "Fine Gain",
    0x10D4: "Veto Width",
    0x10D8: "Advanced Coincidence",
}

# x724/x781/x782 (UM6769 rev4; UM5407 rev3 for the legacy firmware, which has
# only some of these: the register map decides which exist).
_SAFE_PHA_724: Dict[int, str] = {
    0x1044: "Shaped Trigger Delay",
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
    0x10A0: "DPP Algorithm Control 2",
    0x10B4: "Input Dynamic Range/Coarse Gain",
    0x10B8: "Trapezoid Baseline Offset",
    0x10C4: "Fine Gain",
    0x10C8: "Energy skimming LLD",
    0x10CC: "Energy skimming ULD",
    0x10D0: "Derivative Zero Compensation",
    0x10D4: "Veto Width",
    0x10E8: "Fast Triangle Normalization Factor",
    0x10EC: "Slow Triangle Normalization Factor",
}

_SAFE_PSD: Dict[int, str] = {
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
    # Not its EXTRAS field [10:8]: see EXTRAS_FIELD.
    0x1084: "DPP Algorithm Control 2",
    0x1098: "DC Offset",
    0x10D4: "Veto Width",
    0x10D8: "Early Baseline Freeze",
}

# x720 DPP-PSD (UM4855 rev1): the hold-off is board-wide at 0x8074 there.
_SAFE_PSD_720: Dict[int, str] = {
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
    0x8074: "Trigger Hold-Off Width",
}

# The EXTRAS word option of x725/x730 DPP-PSD (0x1n84 bits [10:8]): switching
# it mid-run changes the time stamp width under the decoder (47 to 31 bits).
EXTRAS_FIELD = {0x1084: 0x700}

# Named here only so a refusal can say *why* rather than "not in the list".
_STRUCTURAL: Dict[int, str] = {
    0x1020: "Record Length",
    0x1028: "Input Dynamic Range",     # needs an ADC calibration afterwards
    0x1034: "Number of Events per Aggregate",
    0x1038: "Pre Trigger",             # moves the trace window under the decoder
    0x8000: "Board Configuration",
    0x800C: "Aggregate Configuration",
    0x8020: "Record Length",
    0x8034: "Number of Events per Aggregate",
    0x8038: "Pre Trigger",
    0x8100: "Acquisition Control",
    0x810C: "Global Trigger Mask",
    0x8110: "Front Panel TRG-OUT Enable Mask",
    0x811C: "Front Panel I/O Control",
    0x8120: "Channel Enable Mask",
    0x8170: "Run/Start/Stop Delay",
    0x817C: "Disable External Trigger",
    0x81C4: "Extended Veto Delay",
    0xEF08: "Board ID",
    0xEF1C: "Aggregate Number per BLT",
}


def _safe_for(dpp: str, model_name: Optional[str] = None) -> Dict[int, str]:
    family = caen_families.family(model_name)
    if str(dpp).upper().endswith("PHA"):
        return _SAFE_PHA_724 if family in ('x724', 'x781', 'x782') else _SAFE_PHA
    return _SAFE_PSD_720 if family == 'x720' else _SAFE_PSD


def channel_base(address: int) -> int:
    """
    The channel-0 form of a per-channel address (0x1A6C -> 0x106C).

    Addresses outside the per-channel range come back unchanged.
    """
    if 0x1000 <= address <= 0x1FFF:
        return address & 0xF0FF
    return address


def channel_of(address: int) -> Optional[int]:
    """The channel a per-channel address belongs to, or None if it is global."""
    if 0x1000 <= address <= 0x1FFF:
        return (address >> 8) & 0xF
    return None


def is_online_safe(address: int, dpp: str, model_name: Optional[str] = None,
                   amc_firmware: Optional[str] = None, value: Optional[int] = None,
                   previous: Optional[int] = None) -> Tuple[bool, str]:
    """
    May this register be written straight to the board?

    Args:
        address: register address, e.g. 0x1A6C
        dpp: the board's firmware, "DPP-PHA" or "DPP-PSD"
        model_name, amc_firmware: the board, which decide its register set
            (utils/caen_families.py); without them the x725/x730 set applies
        value, previous: the value to write and the one the board holds, for
            registers where only some fields may change live

    Returns:
        (allowed, reason). `reason` is empty when allowed, and otherwise says
        what to do instead, in terms an operator can act on.
    """
    from . import register_maps
    base = channel_base(int(address))
    safe = _safe_for(dpp, model_name)
    exists = register_maps.register_map(model_name, dpp, amc_firmware) if model_name else None

    if base in safe and (exists is None or base in exists or base & 0xF0FF in exists):
        mask = EXTRAS_FIELD.get(base) if not str(dpp).upper().endswith("PHA") else None
        if mask and value is not None and (previous is None or (value & mask) != (previous & mask)):
            return False, (
                "The EXTRAS word option sets how the time stamp is decoded, so it cannot change "
                "while the board is acquiring. It has been saved and applies at the next run.")
        return True, ""

    if base in _STRUCTURAL:
        return False, (
            f"{_STRUCTURAL[base]} defines how the readout is organised, so it cannot be "
            "changed while the board is acquiring. It has been saved to the configuration "
            "and will take effect at the next run.")

    pha = str(dpp).upper().endswith("PHA")
    other = _SAFE_PSD if pha else _SAFE_PHA
    if base in other and base not in safe:
        wanted = "DPP-PHA" if pha else "DPP-PSD"
        return False, (
            f"Register 0x{base:04X} is not a {wanted} parameter, so it is not written to "
            "the board. The configuration has been saved.")

    if exists is not None and base in safe:
        return False, (
            f"Register 0x{base:04X} does not exist on this board's firmware, so it is not "
            "written. The configuration has been saved.")

    return False, (
        f"Register 0x{base:04X} is not on the list of parameters that are safe to change "
        "on a live board. The configuration has been saved and applies at the next run.")


def safe_register_names(dpp: str, model_name: Optional[str] = None,
                        amc_firmware: Optional[str] = None) -> Dict[str, str]:
    """The allowlist for a board, as {"0x106C": "Trigger Threshold"} — the UI
    uses it to mark which fields can be tuned online before anything is sent."""
    safe = _safe_for(dpp, model_name)
    if model_name:
        from . import register_maps
        exists = register_maps.register_map(model_name, dpp, amc_firmware)
        safe = {a: n for a, n in safe.items() if a in exists}
    return {f"0x{address:04X}": name for address, name in safe.items()}
