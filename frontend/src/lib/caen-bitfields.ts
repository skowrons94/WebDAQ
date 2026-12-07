/**
 * Bit fields of the CAEN registers that pack several settings, per digitizer
 * family and firmware (lib/caen-family.ts). From the register manuals:
 *
 *   x725/x730 DPP-PHA  UM5678 rev5     x725/x730 DPP-PSD  UM4380 rev7
 *   x724/x781/x782 PHA UM6769 rev4     x724/x781 legacy   UM5407 rev3
 *   x720 DPP-PSD       UM4855 rev1
 *
 * A field missing from a table does not exist on that board (or is reserved),
 * so neither the curated view nor Advanced offers it.
 */

import { isSlowPha, type RegisterContext } from '@/lib/caen-family'

export interface BitFieldDef {
  name: string
  startBit: number
  endBit: number
  /** A switch whose "on" is 0 (e.g. "Record digital traces": 0 = enabled). */
  invert?: boolean
}

const f = (name: string, startBit: number, endBit = startBit, invert?: boolean): BitFieldDef =>
  invert ? { name, startBit, endBit, invert } : { name, startBit, endBit }

// ── DPP-PHA, x725/x730 (UM5678 rev5) ─────────────────────────
// Bit 27 ("enable pile-up") is reserved since rev5: no control for it.
const PHA_CTRL1_725: BitFieldDef[] = [
  f('Trapezoid Rescaling', 0, 5),
  f('Decimation', 8, 9),
  f('Decimation Gain', 10, 11),
  f('Peak Mean', 12, 13),
  f('Invert Input', 16),
  f('Trigger Mode', 18, 19),
  f('Baseline Averaging Window', 20, 22),
  f('Disable Self Trigger', 24),
  f('Enable Roll-Over', 26),
]

const PHA_CTRL2_725: BitFieldDef[] = [
  f('Local Shaped Trigger', 0, 1),
  f('Enable Local Shaped Trigger', 2),
  f('Local Trigger Validation', 4, 5),
  f('Enable Local Trigger Valid.', 6),
  f('Extras 2', 8, 10),
  f('Veto Source', 14, 15),
  f('Count Trigger Step', 16, 17),
  f('Ready Baseline', 18),
  f('Tag Correlated Events', 19),
  f('Signal to Motherboard', 20, 23),
  f('Baseline Restorer', 29),
]

const PHA_BOARD_725: BitFieldDef[] = [
  f('Automatic Data Flush', 0),
  f('Decimated Samples', 1),
  f('Trigger Propagation', 2),
  f('Dual Trace', 11),
  f('Analog Probe 1', 12, 13),
  f('Analog Probe 2', 14, 15),
  f('Enable Waveform', 16),
  f('Enable Extras', 17),
  f('Digital Virtual Probe 1', 20, 23),
  f('Digital Virtual Probe 2', 26, 28),
]

// ── DPP-PHA, x724/x781/x782 current firmware (UM6769 rev4) ───
const PHA_CTRL1_724: BitFieldDef[] = [
  f('Trapezoid Rescaling', 0, 5),
  f('Peak Mean', 12, 13),
  f('Spike Rejection', 15),
  f('Invert Input', 16),
  f('Trigger on RC-CR', 17),
  f('Trigger Mode', 18, 19),
  f('Baseline Averaging Window', 20, 22),
  f('Disable Self Trigger', 24),
  f('Enable Roll-Over', 26),
  f('Energy Skim', 28),
  f('Baseline Restore Clipping', 29),
  f('TAC Mode', 30),
]
const PHA_CTRL1_782: BitFieldDef[] = [...PHA_CTRL1_724, f('Fast Triangular Filter', 31)]

const PHA_CTRL2_724: BitFieldDef[] = [
  f('Veto Source Mask', 0, 5),
  f('TRG-OUT Channel Signal', 8, 9),
  f('TRG-IN Count Only', 11),
  f('Count Trigger Step', 16, 17),
]
const PHA_CTRL2_782: BitFieldDef[] = [...PHA_CTRL2_724.slice(0, 2), f('Slow Triangular Filter', 10), ...PHA_CTRL2_724.slice(2)]

const PHA_BOARD_724: BitFieldDef[] = [
  f('Automatic Data Flush', 0),
  f('Trigger Propagation', 2),
  f('Dual Trace', 11),
  f('Analog Probe 1', 12, 13),
  f('Analog Probe 2', 14, 15),
  f('Enable Waveform', 16),
  f('Energy Mode', 17),
  f('Time Stamp Recording', 18),
  f('Digital Virtual Probe 1', 20, 23),
  f('Digital Virtual Probe 2', 26, 28),
]

// ── DPP-PHA, x724/x781 legacy firmware (UM5407 rev3) ─────────
const PHA_CTRL1_724_LEGACY: BitFieldDef[] = [
  f('Trapezoid Rescaling', 0, 5),
  f('Decimation', 8, 9),
  f('Decimation Gain', 10, 11),
  f('Peak Mean', 12, 13),
  f('Spike Rejection', 15),
  f('Invert Input', 16),
  f('Trigger on RC-CR', 17),
  f('Trigger Mode', 18, 19),
  f('Baseline Averaging Window', 20, 22),
  f('Disable Self Trigger', 24),
  f('Fake Event on Time Reset', 25),
  f('Enable Roll-Over', 26),
  f('Enable Pile-Up', 27),
]

const PHA_BOARD_724_LEGACY: BitFieldDef[] = PHA_BOARD_724.filter((x) => x.name !== 'Automatic Data Flush')

// ── DPP-PSD, x725/x730 (UM4380 rev7) ─────────────────────────
const PSD_CTRL1_725: BitFieldDef[] = [
  f('Charge Sensitivity', 0, 2),
  f('Charge Pedestal', 4),
  f('Trigger Counting', 5),
  f('Discrimination Mode', 6),
  f('Pile-Up Counting', 7),
  f('Internal Pulse', 8),
  f('Internal Pulse Rate', 9, 10),
  f('Baseline Recalculation', 15),
  f('Invert Input', 16),
  f('Trigger Mode', 18, 19),
  f('Baseline Averaging Window', 20, 22),
  f('Disable Self Trigger', 24),
  f('Charge Zero Suppression', 25),
  f('Pile-Up Rejection', 26),
  // Two independent enables, not one 2-bit code.
  f('PSD Cut Below Threshold', 27),
  f('PSD Cut Above Threshold', 28),
  f('Over Range Rejection', 29),
  f('Trigger Hysteresis', 30),
  f('Opposite-Polarity Check', 31),
]

const PSD_CTRL2_725: BitFieldDef[] = [
  f('Local Shaped Trigger', 0, 1),
  f('Enable Local Shaped Trigger', 2),
  f('Local Trigger Validation', 4, 5),
  f('Enable Local Trigger Valid.', 6),
  f('Extras 2', 8, 10),
  f('Smoothed Signal', 11),
  f('Smoothed Signal Samples', 12, 15),
  f('Count Trigger Step', 16, 17),
  f('Veto Source', 18, 19),
  f('Signal to Motherboard', 20, 23),
  f('Mark Saturated Pulses', 24),
  f('Additional Local Trigger Val.', 25, 26),
  f('Veto Signal Mode', 27),
  f('Reset Time Stamp', 28),
]

const PSD_BOARD_725: BitFieldDef[] = [
  f('Automatic Data Flush', 0),
  f('Trigger Propagation', 2),
  f('Dual Trace', 11),
  f('Analog Probe', 12, 13),
  f('Enable Waveform', 16),
  f('Enable Extras', 17),
  f('Digital Virtual Probe 1', 23, 25),
  f('Digital Virtual Probe 2', 26, 28),
  // 0 = digital traces recorded, 1 = not (UM4380 p.41).
  f('Enable Digital Probe', 31, 31, true),
]

const PSD_CFD_725: BitFieldDef[] = [
  f('CFD Delay', 0, 7),
  f('CFD Fraction', 8, 9),
  f('Interpolation Points', 10, 11),
]

// ── DPP-PSD, x720 (UM4855 rev1) ──────────────────────────────
// Bits [31:29] of 0x1n80 are reserved here: no over-range rejection, no hysteresis.
const PSD_CTRL1_720: BitFieldDef[] = [
  f('Charge Sensitivity', 0, 1),
  f('Charge Pedestal', 4),
  f('Trigger Counting', 5),
  f('Extended Time Stamp', 7),
  f('Internal Pulse', 8),
  f('Internal Pulse Rate', 9, 10),
  f('Invert Input', 16),
  f('Trigger Mode', 18, 19),
  f('Baseline Averaging Window', 20, 22),
  f('Disable Self Trigger', 24),
  f('Pile-Up Rejection', 26),
  f('PSD Cut Below Threshold', 27),
  f('PSD Cut Above Threshold', 28),
]

const PSD_BOARD_720: BitFieldDef[] = [
  f('Trigger Propagation', 2),
  f('Dual Trace', 11),
  f('Enable Waveform', 16),
  f('Enable Extras', 17),
  f('Time Stamp Recording', 18),
  f('Charge Recording', 19),
  f('Digital Virtual Probe 3', 23, 25),
  f('Digital Virtual Probe 4', 26, 28),
]

// ── Common to the families ────────────────────────────────────
const VETO_WIDTH_725: BitFieldDef[] = [f('Veto Width', 0, 15), f('Veto Width Step', 16, 17)]

const ADVANCED_COINCIDENCE: BitFieldDef[] = [
  f('Advanced Coincidence', 0),
  f('Global Trigger Use', 1),
  f('Individual Trigger Use', 2),
]

const TRIGGER_VALIDATION_MASK: BitFieldDef[] = [
  f('Couple Mask', 0, 7),
  f('Operation', 8, 9),
  f('Majority Level', 10, 12),
  f('LVDS Global Trigger', 28),
  f('LVDS Individual Trigger', 29),
  f('External Trigger', 30),
  f('Software Trigger', 31),
]

const ACQUISITION_CONTROL: BitFieldDef[] = [
  f('Start/Stop Mode', 0, 1),
  f('Acquisition Start/Arm', 2),
  f('PLL Reference Clock', 6),
  f('LVDS Busy Enable', 8),
  f('LVDS Veto Enable', 9),
  f('LVDS RunIn Mode', 11),
  f('VetoIn Inhibits TRG-OUT', 12),
]

const FRONT_PANEL_IO_CONTROL: BitFieldDef[] = [
  f('LEMO I/O Level', 0),
  f('TRG-OUT Enable', 1),
  f('TRG-IN Control', 10),
  f('TRG-IN to Mezzanines', 11),
  f('Force TRG-OUT Level', 14),
  f('TRG-OUT Test Mode', 15),
  f('TRG-OUT Mode', 16, 17),
  f('Motherboard Probe', 18, 19),
]

const isPsd = (ctx: RegisterContext) => String(ctx.dpp ?? '').toUpperCase().includes('PSD')

/** Matches the acquisition-control register across firmware spelling variants. */
export function isAcquisitionControl(registerName: string): boolean {
  const n = registerName.toLowerCase()
  return n.includes('acquisition control') || n.includes('acquistion control')
}

/** The bit fields of a register on this board, or null when it is one number. */
export function decompositionFor(registerName: string, ctx: RegisterContext): BitFieldDef[] | null {
  const psd = isPsd(ctx)
  const slow = isSlowPha(ctx.family)
  if (registerName.includes('DPP Algorithm Control 2')) {
    if (psd) return ctx.family === 'x720' ? null : PSD_CTRL2_725
    if (slow) return ctx.legacy ? null : ctx.family === 'x782' ? PHA_CTRL2_782 : PHA_CTRL2_724
    return PHA_CTRL2_725
  }
  if (registerName.includes('DPP Algorithm Control')) {
    if (psd) return ctx.family === 'x720' ? PSD_CTRL1_720 : PSD_CTRL1_725
    if (slow) return ctx.legacy ? PHA_CTRL1_724_LEGACY : ctx.family === 'x782' ? PHA_CTRL1_782 : PHA_CTRL1_724
    return PHA_CTRL1_725
  }
  if (registerName === 'Board Configuration') {
    if (psd) return ctx.family === 'x720' ? PSD_BOARD_720 : PSD_BOARD_725
    if (slow) return ctx.legacy ? PHA_BOARD_724_LEGACY : PHA_BOARD_724
    return PHA_BOARD_725
  }
  if (/^CFD Settings$/i.test(registerName) && psd && ctx.family !== 'x720') return PSD_CFD_725
  // On the x724 family the veto width is one 24-bit number of 10 ns steps.
  if (/^Veto Width$/i.test(registerName) && !slow) return VETO_WIDTH_725
  if (/Advanced Coincidence/i.test(registerName)) return ADVANCED_COINCIDENCE
  if (/Trigger Validation Mask/i.test(registerName)) return TRIGGER_VALIDATION_MASK
  if (isAcquisitionControl(registerName)) return ACQUISITION_CONTROL
  if (registerName.includes('Front Panel I/O Control')) return FRONT_PANEL_IO_CONTROL
  return null
}
