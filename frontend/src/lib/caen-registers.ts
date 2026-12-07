/**
 * CAEN register semantics — enumerated options, units and descriptions.
 *
 * Every value here is taken from the CAEN register manuals (doc/caen-manuals/,
 * kept locally):
 *   • UM5678 — 725/730 DPP-PHA Registers, rev. 5
 *   • UM4380 — 725/730 DPP-PSD Registers, rev. 7
 *   • UM6769 — 724/781/782 DPP-PHA Registers, rev. 4
 *   • UM5407 — 724/781 DPP-PHA Legacy Registers, rev. 3 (AMC 128.x, x < 64)
 *   • UM4855 — 720 DPP-PSD Registers, rev. 1
 *
 * The functions take the board's RegisterContext (lib/caen-family.ts): the
 * same field means different things on different families and firmwares.
 *
 * The point is that an operator should never have to know that "Baseline
 * Averaging Window = 4" means 1024 samples, or that the RC-CR2 Smoothing Factor
 * only accepts 8 of its 64 possible values. Anything the manual defines as a
 * closed set of options is presented as a dropdown; anything with a physical
 * unit carries that unit.
 */

import { isSlowPha, type RegisterContext } from "@/lib/caen-family"

export interface RegisterOption {
  /** Raw value written to the register / bit field. */
  value: number
  /** What the operator sees. */
  label: string
  /** Optional extra note (e.g. a caveat from the manual). */
  hint?: string
}

// ============================================================
// Whole-register enumerations
// ============================================================

/**
 * RC-CR2 Smoothing Factor (PHA, 0x1n54) — the moving-average window used to
 * form the RC-CR2 timing signal.
 *
 * UM5678 rev.3 p.16: only these eight values are legal. Every other bit pattern
 * in [5:0] is undefined, which is why this must be a selector and never a free
 * numeric input.
 */
export const RC_CR2_SMOOTHING_OPTIONS: RegisterOption[] = [
  { value: 0x00, label: "Disabled" },
  { value: 0x01, label: "2 samples" },
  { value: 0x02, label: "4 samples" },
  { value: 0x04, label: "8 samples" },
  { value: 0x08, label: "16 samples" },
  { value: 0x10, label: "32 samples" },
  { value: 0x20, label: "64 samples" },
  { value: 0x3f, label: "128 samples" },
]

/**
 * Input Dynamic Range (0x1n28) — full-scale of the input stage. Changing it
 * rescales the charge sensitivity table for DPP-PSD.
 */
export const INPUT_DYNAMIC_RANGE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "2 Vpp" },
  { value: 1, label: "0.5 Vpp" },
]

/** Registers whose full value is a closed set, keyed by register name. */
const REGISTER_VALUE_OPTIONS: { [regName: string]: RegisterOption[] } = {
  "RC-CR2 Smoothing Factor": RC_CR2_SMOOTHING_OPTIONS,
  "RC‐CR2 Smoothing Factor": RC_CR2_SMOOTHING_OPTIONS, // manual uses a non-ASCII hyphen
  "Input Dynamic Range": INPUT_DYNAMIC_RANGE_OPTIONS,
}

/** UM6769 p.14 — x724/x781/x782: the code is the number of samples. */
const RC_CR2_SMOOTHING_724_OPTIONS: RegisterOption[] = [
  { value: 0x01, label: "1 sample" },
  { value: 0x02, label: "2 samples" },
  { value: 0x04, label: "4 samples" },
  { value: 0x08, label: "8 samples" },
  { value: 0x10, label: "16 samples" },
  { value: 0x20, label: "32 samples" },
]

/** UM6769 p.32 — input gain of the x781 (0x1nB4). */
const COARSE_GAIN_781_OPTIONS: RegisterOption[] = [
  { value: 0x5, label: "0.3 Vpp" },
  { value: 0x6, label: "1 Vpp" },
  { value: 0x9, label: "3 Vpp" },
  { value: 0xa, label: "10 Vpp" },
]

/** UM6769 p.32 — x782, with the gain jumper at ×1 (in brackets: at ×0.2). */
const COARSE_GAIN_782_OPTIONS: RegisterOption[] = [
  { value: 0x5, label: "0.125 Vpp (0.625)" },
  { value: 0x6, label: "0.25 Vpp (1.25)" },
  { value: 0x9, label: "0.5 Vpp (2.5)" },
  { value: 0xa, label: "1 Vpp (5)" },
]

const norm = (name: string) => name.replace(/[‐–—]/g, "-").toLowerCase()

/**
 * Options for a whole register, or null when it is a plain numeric value.
 * Matching is tolerant of the ASCII/Unicode hyphen difference and of case.
 */
export function getRegisterOptions(registerName: string, ctx?: RegisterContext): RegisterOption[] | null {
  if (ctx) {
    const n = norm(registerName)
    if (n.includes("rc-cr2 smoothing") && isSlowPha(ctx.family)) return RC_CR2_SMOOTHING_724_OPTIONS
    if (n.includes("coarse gain")) {
      if (ctx.family === "x781") return COARSE_GAIN_781_OPTIONS
      if (ctx.family === "x782") return COARSE_GAIN_782_OPTIONS
    }
  }
  const direct = REGISTER_VALUE_OPTIONS[registerName]
  if (direct) return direct
  const normalised = registerName.replace(/[‐–—]/g, "-").toLowerCase()
  for (const [key, opts] of Object.entries(REGISTER_VALUE_OPTIONS)) {
    if (key.replace(/[‐–—]/g, "-").toLowerCase() === normalised) return opts
  }
  return null
}

// ============================================================
// Bit-field enumerations
// ============================================================

// ── Shared between PHA and PSD ──────────────────────────────

const TRIGGER_MODE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Normal (self-trigger)" },
  { value: 1, label: "Coincidence" },
  { value: 2, label: "Reserved" },
  { value: 3, label: "Anti-coincidence" },
]

const INVERT_INPUT_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Positive polarity" },
  { value: 1, label: "Negative polarity" },
]

const DISABLE_SELF_TRIGGER_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Acquire + propagate" },
  { value: 1, label: "Propagate only" },
]

const COUNT_TRIGGER_STEP_OPTIONS: RegisterOption[] = [
  { value: 0, label: "1024 (default)" },
  { value: 1, label: "128" },
  { value: 2, label: "8192" },
  { value: 3, label: "Reserved" },
]

const LOCAL_SHAPED_TRIGGER_OPTIONS: RegisterOption[] = [
  { value: 0, label: "AND of the couple" },
  { value: 1, label: "Even channel only" },
  { value: 2, label: "Odd channel only" },
  { value: 3, label: "OR of the couple" },
]

// ── PHA-specific ────────────────────────────────────────────

/** UM5678 p.26 — averaging window for the trapezoid height. */
const PHA_PEAK_MEAN_OPTIONS: RegisterOption[] = [
  { value: 0, label: "1 sample" },
  { value: 1, label: "4 samples" },
  { value: 2, label: "16 samples" },
  { value: 3, label: "64 samples" },
]

/** UM5678 p.26 — applies to the energy filter only. */
const PHA_DECIMATION_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Disabled" },
  { value: 1, label: "2 samples" },
  { value: 2, label: "4 samples" },
  { value: 3, label: "8 samples" },
]

const PHA_DECIMATION_GAIN_OPTIONS: RegisterOption[] = [
  { value: 0, label: "×1" },
  { value: 1, label: "×2", hint: "needs decimation ≥ 2 samples" },
  { value: 2, label: "×4", hint: "needs decimation ≥ 4 samples" },
  { value: 3, label: "×8", hint: "needs decimation = 8 samples" },
]

/** UM5678 p.27 — 000 disables baseline subtraction entirely. */
const PHA_BASELINE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Not evaluated", hint: "no baseline subtraction" },
  { value: 1, label: "16 samples" },
  { value: 2, label: "64 samples" },
  { value: 3, label: "256 samples" },
  { value: 4, label: "1024 samples" },
  { value: 5, label: "4096 samples" },
  { value: 6, label: "16384 samples" },
  { value: 7, label: "Reserved" },
]

/** UM5678 p.32 — EXTRAS 2 word content. */
const PHA_EXTRAS2_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Ext. time stamp + baseline×4" },
  { value: 1, label: "Reserved" },
  { value: 2, label: "Ext. time stamp + fine time stamp" },
  { value: 3, label: "Reserved" },
  { value: 4, label: "Lost + total trigger counter" },
  { value: 5, label: "Event before / after zero crossing" },
  { value: 6, label: "Reserved" },
  { value: 7, label: "Reserved" },
]

/** UM5678 p.32 — validation mode differs from PSD in option 00. */
const PHA_LOCAL_TRIGGER_VALIDATION_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Crossed (val0=trg1, val1=trg0)" },
  { value: 1, label: "From mother-board mask" },
  { value: 2, label: "AND of the couple" },
  { value: 3, label: "OR of the couple", hint: "requires Trigger Mode = Normal" },
]

const PHA_VETO_SOURCE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Disabled" },
  { value: 1, label: "Common (0x810C)" },
  { value: 2, label: "Per couple (0x8180+4n)" },
  { value: 3, label: "Negative saturation" },
]

/** UM5678 p.33 — note the inverted sense: 0 = enabled. */
const PHA_READY_BASELINE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Enabled (baseline ready at start)" },
  { value: 1, label: "Disabled" },
]

// ── PSD-specific ────────────────────────────────────────────

/** UM4380 p.27 — the fC per channel depends on the input dynamic range. */
const PSD_CHARGE_SENSITIVITY_2VPP: RegisterOption[] = [
  { value: 0, label: "5 fC" },
  { value: 1, label: "20 fC" },
  { value: 2, label: "80 fC" },
  { value: 3, label: "320 fC" },
  { value: 4, label: "1.28 pC" },
  { value: 5, label: "5.12 pC" },
]

const PSD_DISCRIMINATION_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Leading edge (LED)" },
  { value: 1, label: "Constant fraction (CFD)" },
]

/** UM4380 p.28 — 000 uses the fixed baseline from register 0x1n64. */
const PSD_BASELINE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Fixed (from 0x1n64)" },
  { value: 1, label: "16 samples" },
  { value: 2, label: "64 samples" },
  { value: 3, label: "256 samples" },
  { value: 4, label: "1024 samples" },
  { value: 5, label: "Reserved" },
  { value: 6, label: "Reserved" },
  { value: 7, label: "Reserved" },
]

/** UM4380 p.27 — built-in test pulse rate (730 series; 725 is half). */
const PSD_PULSE_RATE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "1 kHz (500 Hz on 725)" },
  { value: 1, label: "10 kHz (5 kHz on 725)" },
  { value: 2, label: "100 kHz (50 kHz on 725)" },
  { value: 3, label: "1 MHz (500 kHz on 725)" },
]

/**
 * UM4380 p.30 — input smoothing factor for the PSD timing filter. This is the
 * PSD counterpart of the PHA RC-CR2 smoothing and is likewise a closed set.
 */
const PSD_SMOOTHING_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Disabled" },
  { value: 1, label: "2 samples" },
  { value: 2, label: "4 samples" },
  { value: 3, label: "8 samples" },
  { value: 4, label: "16 samples" },
]

const PSD_EXTRAS_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Ext. time stamp + baseline×4" },
  { value: 1, label: "Ext. time stamp + flags" },
  { value: 2, label: "Ext. time stamp + flags + fine time stamp" },
  { value: 3, label: "Reserved" },
  { value: 4, label: "Lost + total trigger counter" },
  { value: 5, label: "Positive / negative zero crossing" },
  { value: 6, label: "Reserved" },
  { value: 7, label: "Fixed 0x12345678 (debug)" },
]

const PSD_LOCAL_TRIGGER_VALIDATION_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Reserved" },
  { value: 1, label: "From mother-board mask" },
  { value: 2, label: "AND of the couple" },
  { value: 3, label: "OR of the couple", hint: "requires Trigger Mode = Normal" },
]

const PSD_VETO_SOURCE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Disabled" },
  { value: 1, label: "Common (0x810C)" },
  { value: 2, label: "Per couple (0x8180+4n)" },
  { value: 3, label: "Saturating / opposite-polarity events" },
]

const PSD_ADDITIONAL_VALIDATION_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Use bits [5:4]" },
  { value: 1, label: "Paired channel AND mother board" },
  { value: 2, label: "Paired channel OR mother board" },
  { value: 3, label: "Reserved" },
]

const PSD_VETO_MODE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Discard after integration" },
  { value: 1, label: "Inhibit self-triggers" },
]

/** UM4380 p.28 — inverted sense: 0 = enabled. */
const PSD_TRIGGER_HYSTERESIS_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Enabled (default)" },
  { value: 1, label: "Disabled" },
]

// ── Board Configuration (0x8000) ────────────────────────────

/** UM5678 rev.3 p.38 — Analog Probe 1, bits[13:12]. */
const ANALOG_PROBE_1_PHA_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Input" },
  { value: 1, label: "RC-CR (1st derivative)" },
  { value: 2, label: "RC-CR2 (2nd derivative)" },
  { value: 3, label: "Trapezoid" },
]

/** UM5678 rev.3 p.38 — Analog Probe 2, bits[15:14]. A different set from probe 1. */
const ANALOG_PROBE_2_PHA_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Input" },
  { value: 1, label: "Threshold", hint: "referred to the RC-CR2 signal" },
  { value: 2, label: "Trapezoid − Baseline" },
  { value: 3, label: "Baseline (of the trapezoid)" },
]

/** UM4380 rev.6 p.38 — what the traces show depends on Dual Trace as well. */
const ANALOG_PROBE_PSD_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Input", hint: "with dual trace: Input + Baseline" },
  { value: 1, label: "CFD", hint: "with dual trace: CFD + Baseline. Without CFD discrimination, the smoothed input" },
  { value: 2, label: "Input + CFD", hint: "dual trace only" },
  { value: 3, label: "Reserved" },
]

/** UM5678 rev.3 p.39 — Digital Virtual Probe 1, bits[23:20]. */
const DIGITAL_PROBE_1_PHA_OPTIONS: RegisterOption[] = [
  { value: 0x0, label: "Peaking", hint: "where the energy is calculated" },
  { value: 0x1, label: "Armed", hint: "RC-CR2 crossing the threshold" },
  { value: 0x2, label: "Peak Run", hint: "starts at the trigger, lasts the whole event" },
  { value: 0x3, label: "Pile-up", hint: "where a pile-up event occurred" },
  { value: 0x4, label: "Peaking", hint: "same as 0000" },
  { value: 0x5, label: "TRG Validation Window", hint: "trigger validation acceptance window" },
  { value: 0x6, label: "Baseline Freeze", hint: "where the baseline is frozen" },
  { value: 0x7, label: "TRG Hold-off" },
  { value: 0x8, label: "TRG Validation" },
  { value: 0x9, label: "Acq Busy", hint: "board busy or vetoed" },
  { value: 0xa, label: "Zero Crossing Window", hint: "the RT discrimination width" },
  { value: 0xb, label: "Ext TRG", hint: "external trigger, when available" },
  { value: 0xc, label: "Busy", hint: "memory board full" },
]

/** UM5678 rev.3 p.39 — Digital Virtual Probe 2, bits[28:26]. Only one option. */
const DIGITAL_PROBE_2_PHA_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Trigger" },
]

/** UM4380 rev.6 p.39 — Digital Virtual Probe 1, bits[25:23]. */
const DIGITAL_PROBE_1_PSD_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Long Gate" },
  { value: 1, label: "Over Threshold", hint: "1 while the input is above threshold" },
  { value: 2, label: "Shaped TRG", hint: "self-trigger sent to other channels and boards" },
  { value: 3, label: "TRG Validation Acceptance Window" },
  { value: 4, label: "Pile Up", hint: "high for the long gate on pile-up" },
  { value: 5, label: "Coincidence" },
  { value: 6, label: "Reserved" },
  { value: 7, label: "Trigger" },
]

/** UM4380 rev.6 p.39 — Digital Virtual Probe 2, bits[28:26]. */
const DIGITAL_PROBE_2_PSD_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Short Gate" },
  { value: 1, label: "Over Threshold", hint: "1 while the input is above threshold" },
  { value: 2, label: "TRG Validation", hint: "coincidence validation from the mother board" },
  { value: 3, label: "TRG Hold-off" },
  { value: 4, label: "Pile Up Trigger" },
  { value: 5, label: "PSD Cut High", hint: "event above the PSD threshold (0x1n78)" },
  { value: 6, label: "Baseline Freeze", hint: "during gate integration or trigger hold-off" },
  { value: 7, label: "Trigger" },
]

// ── Acquisition Control (0x8100) — synchronisation ──────────

/**
 * UM5678 p.43 / UM4380 p.43 — Start/Stop Mode. This is *the* register that
 * decides whether a multi-board system takes synchronised data, which is why
 * the dashboard surfaces it on its own card.
 */
export const START_STOP_MODE_OPTIONS: RegisterOption[] = [
  {
    value: 0,
    label: "SW controlled",
    hint: "Software start and stop. For the master board",
  },
  {
    value: 1,
    label: "S-IN / GPI controlled",
    hint: "Runs while S-IN (VME) or GPI (desktop/NIM) is high. For slave boards",
  },
  {
    value: 2,
    label: "First trigger controlled",
    hint: "Starts on the first TRG-IN edge. That pulse is not recorded",
  },
  {
    value: 3,
    label: "LVDS controlled (VME only)",
    hint: "Like S-IN, driven by the LVDS RUN signal",
  },
]

const ACQ_START_ARM_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Stopped / disarmed" },
  { value: 1, label: "Running / armed" },
]

const PLL_CLOCK_SOURCE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Internal oscillator (50 MHz)" },
  { value: 1, label: "External CLK-IN" },
]

// ── Front Panel I/O Control (0x811C) — synchronisation ──────

/** UM5678 p.52 — what TRG-OUT/GPO carries. Option 11 forwards S-IN down a chain. */
export const TRG_OUT_MODE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Trigger (per 0x8110)" },
  { value: 1, label: "Motherboard probe", hint: "RUN passes the start on" },
  { value: 2, label: "Channel probe", hint: "each channel's Signal to motherboard (DPP Algorithm Control 2)" },
  { value: 3, label: "S-IN / GPI propagation", hint: "passes the start to the next board" },
]

/** UM5678 p.52 — which motherboard signal goes onto TRG-OUT/GPO. */
export const MOTHERBOARD_PROBE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "RUN / delayed RUN", hint: "on the master" },
  { value: 1, label: "CLKOUT", hint: "to align clock phase" },
  { value: 2, label: "CLK phase" },
  { value: 3, label: "BUSY / UNLOCK" },
]

const LEMO_LEVEL_OPTIONS: RegisterOption[] = [
  { value: 0, label: "NIM" },
  { value: 1, label: "TTL" },
]

const TRG_IN_CONTROL_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Synchronised with the edge" },
  { value: 1, label: "Synchronised with the whole duration" },
]

// ── Per family and firmware ─────────────────────────────────

/** UM6769 p.24 / UM5407 p.25 — the x724 family numbers its modes differently. */
const TRIGGER_MODE_724_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Normal (self-trigger)" },
  { value: 1, label: "Neighbour" },
  { value: 2, label: "Coincidence" },
  { value: 3, label: "Anti-coincidence" },
]

/** UM6769 p.25 — current x724 firmware: 111 is 32768 samples. */
const PHA_BASELINE_724_OPTIONS: RegisterOption[] = [
  ...PHA_BASELINE_OPTIONS.slice(0, 7),
  { value: 7, label: "32768 samples" },
]

/** UM6769 p.25 — current x724 firmware: off means neither used nor propagated. */
const DISABLE_SELF_TRIGGER_724_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Enabled" },
  { value: 1, label: "Disabled" },
]

/** UM6769 p.44 — Digital Virtual Probe 1 on current x724 firmware: adds Peak Ready. */
const DIGITAL_PROBE_1_724_OPTIONS: RegisterOption[] = [
  ...DIGITAL_PROBE_1_PHA_OPTIONS,
  { value: 0xd, label: "Peak Ready", hint: "after the peak mean time" },
]

/** UM5407 p.32 — Digital Virtual Probe 1 on legacy x724 firmware. */
const DIGITAL_PROBE_1_724_LEGACY_OPTIONS: RegisterOption[] = [
  { value: 0x0, label: "RT Discrimination Width" },
  { value: 0x1, label: "Armed", hint: "RC-CR2 crossing the threshold" },
  { value: 0x2, label: "Peak Run", hint: "starts at the trigger, lasts the whole event" },
  { value: 0x3, label: "Peak Abort", hint: "energy not calculated: pile-up" },
  { value: 0x4, label: "Peaking", hint: "where the energy is calculated" },
  { value: 0x5, label: "TRG Validation Window" },
  { value: 0x6, label: "BSL Hold-off" },
  { value: 0x7, label: "TRG Hold-off" },
  { value: 0x8, label: "TRG Validation" },
  { value: 0x9, label: "Acq Veto", hint: "saturated input or full memory" },
]

/** UM6769 p.31 — what the x724 channel sends to TRG-OUT (0x1nA0 [9:8]). */
const TRG_OUT_CHANNEL_SIGNAL_724_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Trigger" },
  { value: 1, label: "Single-channel analyser", hint: "LLD and ULD of the energy skim" },
  { value: 2, label: "Digital probe" },
  { value: 3, label: "Channel self-trigger" },
]

/** UM5678 p.33 — 725S/730S: the channel signal sent to the motherboard / TRG-OUT. */
const SIGNAL_TO_MOTHERBOARD_PHA_OPTIONS: RegisterOption[] = [
  { value: 0x0, label: "Reserved" },
  { value: 0x1, label: "Acquisition armed" },
  { value: 0x2, label: "Self-trigger (default)" },
  { value: 0x3, label: "Pile-up" },
  { value: 0x4, label: "Pile-up or self-trigger" },
  { value: 0x5, label: "Veto" },
  { value: 0x6, label: "Coincidence" },
  { value: 0x7, label: "Trigger validation" },
  { value: 0x8, label: "Trigger validation window" },
  { value: 0x9, label: "Anti-coincidence" },
  { value: 0xa, label: "Discarded: no coincidence" },
  { value: 0xb, label: "Valid event" },
  { value: 0xc, label: "Not valid event" },
]

/** UM4380 p.31 (rev7) — the channel signal sent to the motherboard / TRG-OUT. */
const SIGNAL_TO_MOTHERBOARD_PSD_OPTIONS: RegisterOption[] = [
  { value: 0x0, label: "Reserved" },
  { value: 0x1, label: "Over threshold" },
  { value: 0x2, label: "Self-trigger (default)" },
  { value: 0x3, label: "Pile-up" },
  { value: 0x4, label: "Pile-up or self-trigger" },
  { value: 0x5, label: "Veto" },
  { value: 0x6, label: "Coincidence" },
  { value: 0x7, label: "Trigger validation" },
  { value: 0x8, label: "Trigger validation window" },
  { value: 0x9, label: "Neutron, one clock" },
  { value: 0xa, label: "Gamma, one clock" },
  { value: 0xb, label: "Neutron, to the gate end" },
  { value: 0xc, label: "Neutron, at the gate end" },
]

/** UM5678 p.37 — Veto Width step [17:16]. */
const VETO_STEP_725_OPTIONS: RegisterOption[] = [
  { value: 0, label: "16 ns" }, { value: 1, label: "4 µs" },
  { value: 2, label: "1048 µs" }, { value: 3, label: "264 ms" },
]
const VETO_STEP_730_OPTIONS: RegisterOption[] = [
  { value: 0, label: "8 ns" }, { value: 1, label: "2 µs" },
  { value: 2, label: "524 µs" }, { value: 3, label: "134 ms" },
]

/** UM4380 p.15 — CFD settings (0x1n3C). */
const CFD_FRACTION_OPTIONS: RegisterOption[] = [
  { value: 0, label: "25 %" }, { value: 1, label: "50 %" },
  { value: 2, label: "75 %" }, { value: 3, label: "100 %" },
]
const CFD_INTERPOLATION_OPTIONS: RegisterOption[] = [
  { value: 0, label: "1st sample around zero" }, { value: 1, label: "2nd sample around zero" },
  { value: 2, label: "3rd sample around zero" }, { value: 3, label: "4th sample around zero" },
]

/** UM4380 p.29 — 0 = checked (enabled). */
const OPPOSITE_POLARITY_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Enabled" },
  { value: 1, label: "Disabled" },
]

/** UM4380 p.28 — at 0.5 Vpp every code is four times finer. */
const PSD_CHARGE_SENSITIVITY_05VPP: RegisterOption[] = [
  { value: 0, label: "1.25 fC" },
  { value: 1, label: "5 fC" },
  { value: 2, label: "20 fC" },
  { value: 3, label: "80 fC" },
  { value: 4, label: "320 fC" },
  { value: 5, label: "1.28 pC" },
]

/** UM4855 p.19 — x720. */
const PSD_CHARGE_SENSITIVITY_720: RegisterOption[] = [
  { value: 0, label: "40 fC" },
  { value: 1, label: "160 fC" },
  { value: 2, label: "640 fC" },
  { value: 3, label: "2.56 pC" },
]
const PSD_BASELINE_720_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Fixed (from 0x1n64)" },
  { value: 1, label: "8 samples" },
  { value: 2, label: "32 samples" },
  { value: 3, label: "128 samples" },
  { value: 4, label: "Reserved" },
  { value: 5, label: "Reserved" },
  { value: 6, label: "Reserved" },
  { value: 7, label: "Reserved" },
]
/** UM4855 p.25 — x720 digital probes 3 and 4. */
const DIGITAL_PROBE_3_720_OPTIONS: RegisterOption[] = [
  { value: 0, label: "External trigger" },
  { value: 1, label: "Over threshold" },
  { value: 2, label: "Shaped TRG" },
  { value: 3, label: "TRG validation window" },
  { value: 4, label: "Pile-up" },
  { value: 5, label: "Coincidence" },
  { value: 6, label: "Reserved" },
  { value: 7, label: "Reserved" },
]
const DIGITAL_PROBE_4_720_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Short gate" },
  { value: 1, label: "Over threshold" },
  { value: 2, label: "TRG validation" },
  { value: 3, label: "TRG hold-off" },
  { value: 4, label: "Pile-up" },
  { value: 5, label: "Coincidence" },
  { value: 6, label: "Reserved" },
  { value: 7, label: "Reserved" },
]

/** UM5678 p.38 — Advanced Coincidence (0x1nD8). */
const COINCIDENCE_USE_OPTIONS: RegisterOption[] = [
  { value: 0, label: "Coincidence" },
  { value: 1, label: "Anti-coincidence" },
]
/** UM5678 p.66 — Trigger Validation Mask (0x8180+4n). */
const VALIDATION_OPERATION_OPTIONS: RegisterOption[] = [
  { value: 0, label: "OR" },
  { value: 1, label: "AND" },
  { value: 2, label: "Majority" },
  { value: 3, label: "Reserved" },
]

/**
 * Options that depend on the family or firmware, not only on PHA or PSD.
 * undefined = nothing special; null = a plain number here.
 */
function contextFieldOptions(fieldName: string, ctx: RegisterContext,
                             opts: { halfVpp?: boolean }): RegisterOption[] | null | undefined {
  const psd = String(ctx.dpp ?? "").toUpperCase().includes("PSD")
  const slow = isSlowPha(ctx.family)
  switch (fieldName) {
    case "Trigger Mode": return slow ? TRIGGER_MODE_724_OPTIONS : undefined
    case "Baseline Averaging Window":
      if (psd && ctx.family === "x720") return PSD_BASELINE_720_OPTIONS
      if (slow && !ctx.legacy) return PHA_BASELINE_724_OPTIONS
      return undefined
    case "Disable Self Trigger": return slow && !ctx.legacy ? DISABLE_SELF_TRIGGER_724_OPTIONS : undefined
    case "Digital Virtual Probe 1":
      if (slow) return ctx.legacy ? DIGITAL_PROBE_1_724_LEGACY_OPTIONS : DIGITAL_PROBE_1_724_OPTIONS
      return undefined
    case "Digital Virtual Probe 3": return DIGITAL_PROBE_3_720_OPTIONS
    case "Digital Virtual Probe 4": return DIGITAL_PROBE_4_720_OPTIONS
    case "TRG-OUT Channel Signal": return TRG_OUT_CHANNEL_SIGNAL_724_OPTIONS
    case "Signal to Motherboard": return psd ? SIGNAL_TO_MOTHERBOARD_PSD_OPTIONS : SIGNAL_TO_MOTHERBOARD_PHA_OPTIONS
    case "Veto Width Step": return ctx.family === "x730" ? VETO_STEP_730_OPTIONS : VETO_STEP_725_OPTIONS
    case "CFD Fraction": return CFD_FRACTION_OPTIONS
    case "Interpolation Points": return CFD_INTERPOLATION_OPTIONS
    case "Opposite-Polarity Check": return OPPOSITE_POLARITY_OPTIONS
    case "Charge Sensitivity":
      if (ctx.family === "x720") return PSD_CHARGE_SENSITIVITY_720
      return opts.halfVpp ? PSD_CHARGE_SENSITIVITY_05VPP : PSD_CHARGE_SENSITIVITY_2VPP
    case "Global Trigger Use":
    case "Individual Trigger Use": return COINCIDENCE_USE_OPTIONS
    case "Operation": return VALIDATION_OPERATION_OPTIONS
    default: return undefined
  }
}

// ============================================================
// Field lookup
// ============================================================

/** Options common to both firmwares, keyed by the field name used in the UI. */
const COMMON_FIELD_OPTIONS: { [fieldName: string]: RegisterOption[] } = {
  "Trigger Mode": TRIGGER_MODE_OPTIONS,
  "Invert Input": INVERT_INPUT_OPTIONS,
  "Disable Self Trigger": DISABLE_SELF_TRIGGER_OPTIONS,
  "Count Trigger Step": COUNT_TRIGGER_STEP_OPTIONS,
  "Local Shaped Trigger": LOCAL_SHAPED_TRIGGER_OPTIONS,
  // Acquisition Control (0x8100)
  "Start/Stop Mode": START_STOP_MODE_OPTIONS,
  "Acquisition Start/Arm": ACQ_START_ARM_OPTIONS,
  "PLL Reference Clock": PLL_CLOCK_SOURCE_OPTIONS,
  // Front Panel I/O Control (0x811C)
  "TRG-OUT Mode": TRG_OUT_MODE_OPTIONS,
  "Motherboard Probe": MOTHERBOARD_PROBE_OPTIONS,
  "LEMO I/O Level": LEMO_LEVEL_OPTIONS,
  "TRG-IN Control": TRG_IN_CONTROL_OPTIONS,
}

const PHA_FIELD_OPTIONS: { [fieldName: string]: RegisterOption[] } = {
  "Peak Mean": PHA_PEAK_MEAN_OPTIONS,
  Decimation: PHA_DECIMATION_OPTIONS,
  "Decimation Gain": PHA_DECIMATION_GAIN_OPTIONS,
  "Baseline Averaging Window": PHA_BASELINE_OPTIONS,
  "Extras 2": PHA_EXTRAS2_OPTIONS,
  "Local Trigger Validation": PHA_LOCAL_TRIGGER_VALIDATION_OPTIONS,
  "Veto Source": PHA_VETO_SOURCE_OPTIONS,
  "Ready Baseline": PHA_READY_BASELINE_OPTIONS,
  "Analog Probe 1": ANALOG_PROBE_1_PHA_OPTIONS,
  "Analog Probe 2": ANALOG_PROBE_2_PHA_OPTIONS,
  "Digital Virtual Probe 1": DIGITAL_PROBE_1_PHA_OPTIONS,
  "Digital Virtual Probe 2": DIGITAL_PROBE_2_PHA_OPTIONS,
}

const PSD_FIELD_OPTIONS: { [fieldName: string]: RegisterOption[] } = {
  "Charge Sensitivity": PSD_CHARGE_SENSITIVITY_2VPP,
  "Discrimination Mode": PSD_DISCRIMINATION_OPTIONS,
  "Baseline Averaging Window": PSD_BASELINE_OPTIONS,
  "Internal Pulse Rate": PSD_PULSE_RATE_OPTIONS,
  "Smoothed Signal Samples": PSD_SMOOTHING_OPTIONS,
  "Extras 2": PSD_EXTRAS_OPTIONS,
  "Local Trigger Validation": PSD_LOCAL_TRIGGER_VALIDATION_OPTIONS,
  "Veto Source": PSD_VETO_SOURCE_OPTIONS,
  "Additional Local Trigger Val.": PSD_ADDITIONAL_VALIDATION_OPTIONS,
  "Veto Signal Mode": PSD_VETO_MODE_OPTIONS,
  "Trigger Hysteresis": PSD_TRIGGER_HYSTERESIS_OPTIONS,
  "Analog Probe": ANALOG_PROBE_PSD_OPTIONS,
  "Digital Virtual Probe 1": DIGITAL_PROBE_1_PSD_OPTIONS,
  "Digital Virtual Probe 2": DIGITAL_PROBE_2_PSD_OPTIONS,
}

/**
 * Enumerated options for a bit field, or null when it is a plain number.
 * `dppType` picks between the PHA and PSD meanings of same-named fields
 * (e.g. "Baseline Averaging Window" has different windows in each firmware).
 */
export function getFieldOptions(fieldName: string, dppType: string, ctx?: RegisterContext,
                                opts: { halfVpp?: boolean } = {}): RegisterOption[] | null {
  if (ctx) {
    const special = contextFieldOptions(fieldName, ctx, opts)
    if (special !== undefined) return special
  }
  const isPSD = dppType.toUpperCase().includes("PSD")
  const specific = isPSD ? PSD_FIELD_OPTIONS[fieldName] : PHA_FIELD_OPTIONS[fieldName]
  return specific ?? COMMON_FIELD_OPTIONS[fieldName] ?? null
}

// ============================================================
// Register documentation
// ============================================================

export interface RegisterDoc {
  /** One-line explanation of what the register does. */
  description: string
  /** Physical unit of the raw value, when it has one. */
  unit?: string
}

/**
 * Short descriptions for the registers an operator actually tunes. Keyed by the
 * register name as it appears in the board configuration; lookup is by
 * case-insensitive substring so firmware spelling variants still match.
 */
const REGISTER_DOCS: { [regName: string]: RegisterDoc } = {
  // ── Timing / trigger ──
  "Trigger Threshold": {
    description: "On the RC-CR2 timing filter.",
    unit: "LSB",
  },
  "Baseline Hold-Off": {
    description: "Baseline stays frozen this long after the trapezoid.",
  },
  "Shaped Trigger Delay": { description: "Delays the shaped trigger." },
  "Trapezoid Baseline Offset": { description: "Added to the trapezoid baseline." },
  "Energy skimming LLD": { description: "Lower energy limit of the skim and the single-channel analyser." },
  "Energy skimming ULD": { description: "Upper energy limit of the skim and the single-channel analyser." },
  "Derivative Zero Compensation": { description: "Pole-zero of the RC-CR timing filter." },
  "Coarse Gain": { description: "Input range of the x781/x782." },
  "Advanced Coincidence": { description: "Coincidence of the individual and the global trigger." },
  "Trigger Validation Mask": { description: "Which couples' triggers validate this couple, and how they combine." },
  "Aggregate Organization": { description: "Number of aggregates the memory is split into." },
  "Input Rise Time": {
    description:
      "Match the input rise time, or up to 50% longer.",
  },
  "RC-CR2 Smoothing Factor": {
    description:
      "Moving average for the RC-CR2 signal.",
  },
  "Trigger Hold-Off Width": {
    description: "Triggers are ignored this long after a trigger.",
  },
  "Trigger Hold-off Width": {
    description: "Triggers are ignored this long after a trigger.",
  },
  "Shaped Trigger Width": {
    description: "Used for coincidences and TRG-OUT.",
  },
  "Pre Trigger": {
    description: "Part of the waveform before the trigger.",
  },
  // ── Energy filter (PHA) ──
  "Trapezoid Rise Time": {
    description:
      "Rise time + flat top under 16 µs (725) or 8 µs (730).",
  },
  "Trapezoid Flat Top": {
    description: "Must contain the peaking window.",
  },
  "Peaking Time": {
    description: "From the start of the flat top to the height sample.",
  },
  "Decay Time": {
    description:
      "Match the preamplifier decay constant.",
  },
  "Peak Hold-Off": {
    description: "Pile-up window after the peak.",
  },
  "Fine Gain": {
    description: "Digital energy gain. Works with the trapezoid rescaling.",
  },
  // ── Charge integration (PSD) ──
  "Short Gate Width": { description: "Short integration gate." },
  "Long Gate Width": { description: "Long integration gate." },
  "Gate Offset": { description: "Both gates open this long before the trigger." },
  // ── Common ──
  "DC Offset": {
    description:
      "16-bit DAC. Higher moves the baseline down.",
  },
  "Record Length": { description: "Waveform length." },
  "Number of Events per Aggregate": {
    description: "Events per channel aggregate.",
  },
  "Input Dynamic Range": { description: "Input full scale." },
  // ── Board-level ──
  "Acquisition Control": {
    description:
      "Run start and stop. Synchronises several boards.",
  },
  "Acquistion Control": {
    description:
      "Run start and stop. Synchronises several boards.",
  },
  "Board Configuration": {
    description: "Waveforms, extras, probes and trigger propagation.",
  },
  "Front Panel I/O Control": {
    description:
      "Front-panel LEMO signals, including the daisy-chain start.",
  },
  "Global Trigger Mask": {
    description: "Sources of the board trigger.",
  },
  "Front Panel TRG-OUT": {
    description: "Sources sent to TRG-OUT / GPO.",
  },
  "Channel Enable Mask": { description: "Channels read out." },
  "Run/Start/Stop Delay": {
    description:
      "Zero on the last board in the chain, rising towards the first.",
  },
  "Aggregate Number per BLT": {
    description: "Aggregates per block read.",
  },
  "Board ID": { description: "Written into every aggregate header." },
  // ── Remaining registers, so nothing in the curated view is unexplained ──
  "CFD Settings": {
    description:
      "CFD delay and fraction. Used only in CFD mode.",
  },
  "Fixed Baseline": {
    description:
      "In LSB. Used when the baseline mean is Fixed.",
  },
  "Threshold for the PSD": {
    description:
      "PSD cut, times 1024: 122 is 0.12. Used with a PSD cut switch on.",
  },
  "PUR-GAP Threshold": {
    description:
      "Valley depth between two peaks that counts as pile-up. 1 LSB is 0.12 mV at 2 Vpp, 0.03 mV at 0.5 Vpp.",
  },
  "Trigger Latency": {
    description:
      "Added to the shaped trigger width for coincidences. 725/730 need 0x2 within a couple, 0x9 across couples.",
  },
  // Baseline Hold-Off, Shaped Trigger Delay and Trapezoid Baseline Offset
  // exist on the x724 family (UM6769) but not on the x725/x730 (UM5678).
  "Rise Time Validation Window": {
    description:
      "Pulses whose rise time is longer are rejected as pile-up. In ADC samples; 0 is off.",
  },
  "Charge Zero Suppression Threshold": {
    description: "Events with less long-gate charge are discarded, when Charge zero suppression is on.",
  },
  "Early Baseline Freeze": {
    description: "Baseline freezes this long before the gate opens.",
  },
  "Veto Width": { description: "Veto length on this channel. 0 lasts as long as the veto signal." },
  "Disable External Trigger": {
    description: "Ignore TRG-IN.",
  },
  "Extended Veto Delay": {
    description:
      "Extends the veto on TRG-OUT. For multi-board sync.",
  },
  "Aggregate Configuration": {
    description: "Event packing into aggregates (Aggregate Organization in the manual).",
  },
  "Short Gate": {
    description: "Cover the fast component.",
  },
  "Long Gate": {
    description: "Cover the whole pulse and its tail.",
  },
}

// ============================================================
// Bit-field documentation
// ============================================================

/**
 * Explanations for the individual bit fields surfaced as standalone controls.
 * Keyed by field name; PSD entries win for a board running DPP-PSD, since a few
 * names mean different things in the two firmwares.
 */
const COMMON_FIELD_DOCS: { [fieldName: string]: string } = {
  "Invert Input":
    "Invert negative pulses.",
  "Trigger Mode":
    "Coincidence and anti-coincidence need a validation signal in the window.",
  "Disable Self Trigger":
    "The self-trigger still reaches the trigger logic and TRG-OUT.",
  "Count Trigger Step":
    "Events per trigger-rate flag in EXTRAS.",
  "Local Shaped Trigger":
    "Combines the two self-triggers of a couple.",
  "Local Trigger Validation":
    "Validation signal for the couple.",
  "Enable Waveform":
    "Multiplies the data volume.",
  "Enable Extras":
    "Extended time stamp, plus fine time stamp or trigger counters.",
  "Dual Trace":
    "Two analogue probes in one trace.",
  "Trigger Propagation":
    "Board trigger on TRG-OUT.",
  "Automatic Data Flush":
    "Flush part-filled aggregates at low rates.",
    "Extras 2": "32-bit word in each event.",
  // Probe naming differs between firmwares (PHA exposes two analogue probes,
  // PSD one), so keep both spellings here rather than in the per-firmware maps.
  "Analog Probe": "Depends on Dual Trace.",
    "Analog Probe 2": "Choices differ from probe 1.",
  "Digital Virtual Probe 1":
    "Shows when the board triggered, integrated or froze the baseline.",
  "Digital Virtual Probe 2":
    "Second logic trace.",
  "Enable Digital Probe":
    "Off, the digital probe choices do nothing.",
  "Decimated Samples":
    "Smaller traces.",
}

const PHA_FIELD_DOCS: { [fieldName: string]: string } = {
  "Peak Mean":
    "Must fit inside the flat top.",
  "Trapezoid Rescaling":
    "Right shift before the 15-bit pulse height. Sets the energy scale with the fine gain.",
  Decimation:
    "Energy filter only. Timing, baseline, hold-off and record length unchanged.",
  "Decimation Gain":
    "Recovers resolution lost to decimation.",
  "Baseline Averaging Window":
    "Longer is smoother but follows drifts slower.",
  "Baseline Restorer":
    "Avoids tails on energy peaks.",
  "Ready Baseline":
    "Baseline ready for the first events of a run.",
  "Enable Pile-Up":
    "Off, pile-up events have energy 0. On, they keep an unreliable energy and a flag. Legacy x724 firmware only.",
  "Tag Correlated Events":
    "With coincidences, keeps every event and flags whether it matched.",
  "Signal to Motherboard":
    "The channel signal for the trigger logic and TRG-OUT (Channel probe). 725S/730S only.",
  "Veto Width Step": "Unit of the veto width.",
  "Spike Rejection": "No trigger until the input rise time has passed. Allows lower thresholds.",
  "Trigger on RC-CR": "For fast signals: trigger on the RC-CR zero crossing instead of RC-CR2.",
  "Energy Skim": "Keeps only events between the energy skim LLD and ULD.",
  "Baseline Restore Clipping": "No baseline update for events the timing filter did not trigger.",
  "TAC Mode": "Replaces the trapezoid with the delayed input, for flat-top pulses (TAC).",
  "Fast Triangular Filter": "Trigger on a fast triangular filter instead of RC-CR2. x782 only.",
  "Slow Triangular Filter": "Adds a slow triangular filter for slow-rising pulses. x782 only.",
  "Veto Source Mask":
    "Sum of: 1 global trigger, 2 individual trigger, 4 over-saturation, 8 under-saturation, 16 channel trigger, 32 global busy.",
  "TRG-OUT Channel Signal": "What this channel sends to TRG-OUT.",
  "TRG-IN Count Only": "TRG-IN is counted, not used as a trigger.",
  "Energy Mode": "Off, the energy is left out of the data.",
  "Time Stamp Recording": "Off, the time stamp is left out of the data.",
  "Fake Event on Time Reset": "A fake event at each time reset from GPI / S-IN.",
  "Enable Roll-Over":
    "Zero-energy event at each time-stamp roll-over.",
}

const PSD_FIELD_DOCS: { [fieldName: string]: string } = {
  "Charge Sensitivity":
    "Charge per spectrum channel.",
  "Charge Zero Suppression":
    "Discards events below the charge zero suppression threshold.",
  "Opposite-Polarity Check":
    "Pulses of the opposite polarity do not make a CFD zero crossing.",
  "CFD Delay": "In ADC samples.",
  "CFD Fraction": "Fraction of the pulse height the CFD times at.",
  "Interpolation Points": "Samples used to interpolate the zero crossing. Also with LED.",
  "Extended Time Stamp": "15 more time-stamp bits in EXTRAS. Needs Enable Extras.",
  "Charge Recording": "Off, the charge is left out of the data.",
  "Charge Pedestal":
    "Adds 1024 to the charge.",
  "Discrimination Mode":
    "CFD timing does not depend on amplitude.",
  "Baseline Averaging Window":
    "Fixed uses the Fixed Baseline value.",
  "Baseline Recalculation":
    "Restarts at the end of the long gate.",
  "Smoothed Signal": "Integrate the smoothed input.",
  "Smoothed Signal Samples":
    "Moving average before the discriminator.",
    "PSD Cut Below Threshold":
    "Cuts gammas.",
  "PSD Cut Above Threshold":
    "Cuts neutrons.",
  "Over Range Rejection":
    "Discards events saturated in the long gate.",
  "Trigger Hysteresis":
    "Blocks re-triggers on the trailing edge.",
  "Trigger Counting":
    "Accepted events only, or every self-trigger.",
  "Internal Pulse": "Replaces the ADC data.",
    "Mark Saturated Pulses": "Flags events clipped in the gate.",
  "Veto Signal Mode":
    "Discard after integration, or block the self-trigger with no dead time.",
  "Reset Time Stamp":
    "Reset during an external veto. Splits data into spills.",
}

/** Field descriptions that depend on the family or firmware. */
function contextFieldDoc(fieldName: string, ctx: RegisterContext): string | null {
  const slow = isSlowPha(ctx.family)
  if (fieldName === "Disable Self Trigger" && slow && !ctx.legacy) {
    return "Off, the self-trigger is neither used nor propagated."
  }
  if (fieldName === "Enable Extras" && ctx.family === "x720") {
    return "The EXTRAS word: the baseline, or the extended time stamp when Extended Time Stamp is on."
  }
  if (fieldName === "Charge Sensitivity" && ctx.family !== "x720") {
    return "Charge per spectrum channel. Four times finer at 0.5 Vpp."
  }
  if (fieldName === "Trigger Mode" && slow) {
    return "Neighbour: also saved when a neighbour channel triggers. Coincidence modes need a validation signal."
  }
  if (fieldName === "Digital Virtual Probe 3" || fieldName === "Digital Virtual Probe 4") return "Logic trace with the waveform."
  return null
}

/** Explanation for a bit field, or null when we have nothing to add. */
export function getFieldDoc(fieldName: string, dppType: string, ctx?: RegisterContext): string | null {
  if (ctx) {
    const special = contextFieldDoc(fieldName, ctx)
    if (special) return special
  }
  const isPSD = dppType.toUpperCase().includes("PSD")
  const specific = isPSD ? PSD_FIELD_DOCS[fieldName] : PHA_FIELD_DOCS[fieldName]
  return specific ?? COMMON_FIELD_DOCS[fieldName] ?? null
}

/** Register descriptions that depend on the family or firmware. */
function contextRegisterDoc(registerName: string, ctx: RegisterContext): RegisterDoc | null {
  const n = norm(registerName)
  const psd = String(ctx.dpp ?? "").toUpperCase().includes("PSD")
  const slow = isSlowPha(ctx.family)
  if (n === "trigger threshold") {
    if (ctx.family === "x720") return { description: "Above the baseline. 1 LSB is 0.49 mV.", unit: "LSB" }
    if (psd) return { description: "Above the baseline: the LED level, or the CFD arm level. 1 LSB is 0.12 mV at 2 Vpp, 0.03 mV at 0.5 Vpp.", unit: "LSB" }
    return null
  }
  if (n === "pur-gap threshold" && ctx.family === "x720") {
    return { description: "Valley depth between two peaks that counts as pile-up. 1 LSB is 0.49 mV." }
  }
  if (n === "trigger latency" && ctx.family === "x720") {
    return { description: "Added to the shaped trigger width for coincidences. Must be 9 on the x720." }
  }
  if (n === "trapezoid rise time") {
    const limit = slow ? (ctx.legacy ? "15 µs" : "40 µs") : ctx.family === "x730" ? "8 µs" : ctx.family === "x725" ? "16 µs" : null
    if (limit) return { description: `Rise time + flat top under ${limit}.` }
  }
  if (n === "trigger hold-off width" && ctx.family === "x720") {
    return { description: "Triggers are ignored this long after a trigger. Board-wide on the x720." }
  }
  return null
}

/** Documentation for a register, or null when we have nothing useful to say. */
export function getRegisterDoc(registerName: string, ctx?: RegisterContext): RegisterDoc | null {
  if (ctx) {
    const special = contextRegisterDoc(registerName, ctx)
    if (special) return special
  }
  const direct = REGISTER_DOCS[registerName]
  if (direct) return direct
  const normalised = registerName.replace(/[‐–—]/g, "-").toLowerCase()
  for (const [key, doc] of Object.entries(REGISTER_DOCS)) {
    const k = key.replace(/[‐–—]/g, "-").toLowerCase()
    if (normalised === k || normalised.includes(k)) return doc
  }
  return null
}

// ============================================================
// Curated settings — the signal chain, in order
// ============================================================

/**
 * A single control in the curated view.
 *
 * Most of what an operator actually tunes is not a whole register but a *field*
 * inside one — "enable pile-up" is bit 27 of DPP Algorithm Control, the baseline
 * window is bits [22:20] of the same word. Referencing fields directly lets the
 * dashboard present them as ordinary switches and dropdowns, grouped by what
 * they do, instead of making the user find the right bit of the right hex value.
 */
export interface CuratedSetting {
  /** Register name as it appears in the board configuration. */
  register: string
  /** Bit-field name within that register; omitted = the whole register value. */
  field?: string
  /** Display name override (defaults to the field or register name). */
  label?: string
  /** Only where the register is board-wide (0x8xxx), e.g. the x720 trigger hold-off. */
  boardOnly?: boolean
}

export interface SettingSection {
  id: string
  title: string
  description: string
  settings: CuratedSetting[]
}

// ── Per-channel: DPP-PHA ────────────────────────────────────
// Ordered the way the signal flows through the firmware: the input stage, the
// timing filter that triggers, the trapezoid that measures energy, the baseline
// it is measured against, and finally what gets rejected. A setting this board
// does not have is simply not shown (lib/caen-bitfields.ts).
const PHA_CHANNEL_SECTIONS: SettingSection[] = [
  {
    id: "input",
    title: "Input",
    description: "",
    settings: [
      { register: "DPP Algorithm Control", field: "Invert Input", label: "Signal polarity" },
      { register: "DC Offset" },
      { register: "Input Dynamic Range" },
      { register: "Coarse Gain", label: "Input range" },
    ],
  },
  {
    id: "trigger",
    title: "Trigger & Timing",
    description:
      "RC-CR2 timing filter and self-trigger.",
    settings: [
      { register: "Trigger Threshold" },
      { register: "Input Rise Time" },
      { register: "RC-CR2 Smoothing Factor" },
      { register: "Trigger Hold-Off Width" },
      { register: "Shaped Trigger Width" },
      { register: "DPP Algorithm Control", field: "Trigger Mode" },
      { register: "DPP Algorithm Control", field: "Disable Self Trigger" },
      { register: "DPP Algorithm Control", field: "Spike Rejection" },
      { register: "DPP Algorithm Control", field: "Trigger on RC-CR" },
      { register: "DPP Algorithm Control", field: "Fast Triangular Filter" },
      { register: "DPP Algorithm Control 2", field: "Slow Triangular Filter" },
    ],
  },
  {
    id: "energy",
    title: "Energy Filter (Trapezoid)",
    description:
      "Decay time matches the preamplifier. Peaking sits inside the flat top.",
    settings: [
      { register: "Decay Time" },
      { register: "Trapezoid Rise Time" },
      { register: "Trapezoid Flat Top" },
      { register: "Peaking Time" },
      { register: "DPP Algorithm Control", field: "Peak Mean" },
      { register: "DPP Algorithm Control", field: "Trapezoid Rescaling" },
      { register: "Fine Gain" },
      { register: "DPP Algorithm Control", field: "Decimation" },
      { register: "DPP Algorithm Control", field: "Decimation Gain" },
      { register: "DPP Algorithm Control", field: "TAC Mode" },
    ],
  },
  {
    id: "baseline",
    title: "Baseline",
    description: "",
    settings: [
      { register: "DPP Algorithm Control", field: "Baseline Averaging Window", label: "Averaging window" },
      { register: "Baseline Hold-Off" },
      { register: "DPP Algorithm Control 2", field: "Baseline Restorer" },
      { register: "DPP Algorithm Control 2", field: "Ready Baseline" },
      { register: "DPP Algorithm Control", field: "Baseline Restore Clipping" },
    ],
  },
  {
    id: "rejection",
    title: "Pile-up & Rejection",
    description: "",
    settings: [
      { register: "Peak Hold-Off" },
      { register: "Rise Time Validation Window" },
      { register: "DPP Algorithm Control", field: "Enable Pile-Up", label: "Keep pile-up energy" },
      { register: "DPP Algorithm Control", field: "Enable Roll-Over" },
      { register: "DPP Algorithm Control", field: "Energy Skim" },
      { register: "Energy skimming LLD" },
      { register: "Energy skimming ULD" },
      { register: "DPP Algorithm Control 2", field: "Veto Source" },
      { register: "DPP Algorithm Control 2", field: "Veto Source Mask", label: "Veto sources" },
      { register: "Veto Width", field: "Veto Width" },
      { register: "Veto Width", field: "Veto Width Step" },
    ],
  },
  {
    id: "coincidence",
    title: "Coincidence",
    description: "",
    settings: [
      { register: "Advanced Coincidence", field: "Advanced Coincidence", label: "Advanced coincidence" },
      { register: "Advanced Coincidence", field: "Global Trigger Use" },
      { register: "Advanced Coincidence", field: "Individual Trigger Use" },
      { register: "DPP Algorithm Control 2", field: "Tag Correlated Events" },
      { register: "DPP Algorithm Control 2", field: "Signal to Motherboard" },
      { register: "DPP Algorithm Control 2", field: "TRG-OUT Channel Signal" },
    ],
  },
]

// ── Per-channel: DPP-PSD ────────────────────────────────────
const PSD_CHANNEL_SECTIONS: SettingSection[] = [
  {
    id: "input",
    title: "Input",
    description: "",
    settings: [
      { register: "DPP Algorithm Control", field: "Invert Input", label: "Signal polarity" },
      { register: "DC Offset" },
      { register: "Input Dynamic Range" },
    ],
  },
  {
    id: "trigger",
    title: "Trigger & Timing",
    description:
      "",
    settings: [
      { register: "Trigger Threshold" },
      { register: "DPP Algorithm Control", field: "Discrimination Mode" },
      { register: "CFD Settings", field: "CFD Delay" },
      { register: "CFD Settings", field: "CFD Fraction" },
      { register: "CFD Settings", field: "Interpolation Points" },
      { register: "DPP Algorithm Control 2", field: "Smoothed Signal Samples", label: "Input smoothing factor" },
      { register: "Trigger Hold-Off Width" },
      { register: "Shaped Trigger Width" },
      { register: "Trigger Latency" },
      { register: "DPP Algorithm Control", field: "Trigger Mode" },
      { register: "DPP Algorithm Control", field: "Disable Self Trigger" },
      { register: "DPP Algorithm Control", field: "Trigger Hysteresis" },
      { register: "DPP Algorithm Control", field: "Opposite-Polarity Check" },
    ],
  },
  {
    id: "charge",
    title: "Charge Integration",
    description:
      "The gate ratio gives the PSD.",
    settings: [
      { register: "Gate Offset" },
      { register: "Short Gate" },
      { register: "Long Gate" },
      { register: "Short Gate Width" },
      { register: "Long Gate Width" },
      { register: "DPP Algorithm Control", field: "Charge Sensitivity" },
      { register: "DPP Algorithm Control", field: "Charge Pedestal" },
      // No Fine Gain here: DPP-PSD has no 0x1nC4 register.
      { register: "DPP Algorithm Control", field: "Charge Zero Suppression" },
      { register: "Charge Zero Suppression Threshold" },
    ],
  },
  {
    id: "baseline",
    title: "Baseline",
    description: "",
    settings: [
      { register: "DPP Algorithm Control", field: "Baseline Averaging Window", label: "Baseline mean" },
      { register: "Fixed Baseline" },
      { register: "Early Baseline Freeze" },
      { register: "DPP Algorithm Control", field: "Baseline Recalculation" },
    ],
  },
  {
    id: "rejection",
    title: "Pile-up & Rejection",
    description: "",
    settings: [
      { register: "DPP Algorithm Control", field: "Pile-Up Rejection" },
      { register: "PUR-GAP Threshold" },
      { register: "Threshold for the PSD" },
      { register: "DPP Algorithm Control", field: "PSD Cut Below Threshold" },
      { register: "DPP Algorithm Control", field: "PSD Cut Above Threshold" },
      { register: "DPP Algorithm Control", field: "Over Range Rejection" },
      { register: "DPP Algorithm Control 2", field: "Mark Saturated Pulses" },
      { register: "DPP Algorithm Control 2", field: "Veto Source" },
      { register: "Veto Width", field: "Veto Width" },
      { register: "Veto Width", field: "Veto Width Step" },
    ],
  },
  {
    id: "coincidence",
    title: "Coincidence",
    description: "",
    settings: [
      { register: "DPP Algorithm Control 2", field: "Signal to Motherboard" },
    ],
  },
]

// ── Board-wide sections (both firmwares) ────────────────────
const BOARD_SECTIONS: SettingSection[] = [
  {
    id: "waveform",
    title: "Waveform Recording",
    description:
      "Waveforms multiply the data volume.",
    settings: [
      { register: "Board Configuration", field: "Enable Waveform", label: "Record waveforms" },
      // The registers count in blocks of samples: the field says how many.
      { register: "Record Length" },
      { register: "Pre Trigger" },
      { register: "Board Configuration", field: "Dual Trace" },
      { register: "Board Configuration", field: "Analog Probe" },
      { register: "Board Configuration", field: "Analog Probe 1" },
      { register: "Board Configuration", field: "Analog Probe 2" },
      { register: "Board Configuration", field: "Decimated Samples" },
    ],
  },
  {
    id: "digitalprobes",
    title: "Digital Probes",
    description:
      "When the board triggered, integrated, froze the baseline or saw pile-up.",
    settings: [
      { register: "Board Configuration", field: "Enable Digital Probe", label: "Record digital traces" },
      { register: "Board Configuration", field: "Digital Virtual Probe 1" },
      { register: "Board Configuration", field: "Digital Virtual Probe 2" },
      { register: "Board Configuration", field: "Digital Virtual Probe 3" },
      { register: "Board Configuration", field: "Digital Virtual Probe 4" },
    ],
  },
  {
    id: "trigger",
    title: "Trigger",
    description: "",
    settings: [
      // Board-wide on the x720 (0x8074); per channel elsewhere, so absent here.
      { register: "Trigger Hold-Off Width", boardOnly: true },
      { register: "Trigger Validation Mask", field: "Operation", label: "Validation logic" },
      { register: "Trigger Validation Mask", field: "Couple Mask", label: "Validating couples" },
      { register: "Trigger Validation Mask", field: "Majority Level" },
    ],
  },
  {
    id: "dataformat",
    title: "Data Format",
    description: "",
    settings: [
      { register: "Board Configuration", field: "Enable Extras" },
      { register: "Board Configuration", field: "Energy Mode", label: "Record energy" },
      { register: "Board Configuration", field: "Time Stamp Recording", label: "Record time stamp" },
      { register: "Board Configuration", field: "Charge Recording", label: "Record charge" },
      { register: "DPP Algorithm Control", field: "Extended Time Stamp" },
      { register: "DPP Algorithm Control 2", field: "Extras 2", label: "EXTRAS word content" },
      { register: "Number of Events per Aggregate" },
      { register: "Aggregate Number per BLT" },
    ],
  },
]

/** Curated per-channel sections for a firmware, in signal-chain order. */
export function getChannelSections(dppType: string): SettingSection[] {
  return dppType.toUpperCase().includes("PSD") ? PSD_CHANNEL_SECTIONS : PHA_CHANNEL_SECTIONS
}

/** Curated board-wide sections. */
export function getBoardSections(): SettingSection[] {
  return BOARD_SECTIONS
}

// ============================================================
// Register grouping
// ============================================================

export type RegisterCategory = "trigger" | "energy" | "gates" | "rejection" | "input" | "readout" | "other"

const CATEGORY_KEYWORDS: [RegisterCategory, string[]][] = [
  ["trigger", [
    "trigger threshold", "input rise time", "rc-cr2", "trigger hold", "shaped trigger",
    "trigger latency", "self trigger", "trigger mode",
  ]],
  ["energy", [
    "trapezoid", "peaking time", "decay time", "peak hold", "fine gain", "rescaling",
  ]],
  ["rejection", ["rise time validation", "veto", "pile", "pur-gap", "skim", "coincidence", "validation mask"]],
  ["gates", ["gate", "charge", "psd", "cfd"]],
  ["input", ["dc offset", "dynamic range", "polarity", "invert"]],
  ["readout", [
    "record length", "aggregate", "pre trigger", "extras", "probe", "waveform",
  ]],
]

/** Bucket a register into a display group so related settings sit together. */
export function categorizeRegister(registerName: string): RegisterCategory {
  const n = registerName.replace(/[‐–—]/g, "-").toLowerCase()
  for (const [category, keywords] of CATEGORY_KEYWORDS) {
    if (keywords.some(k => n.includes(k))) return category
  }
  return "other"
}

export const CATEGORY_LABELS: Record<RegisterCategory, string> = {
  trigger: "Trigger & Timing",
  energy: "Energy Filter",
  gates: "Charge Integration",
  rejection: "Pile-up & Rejection",
  input: "Input Stage",
  readout: "Readout & Data Format",
  other: "Other Settings",
}

/** Order the categories are rendered in. */
export const CATEGORY_ORDER: RegisterCategory[] = [
  "trigger", "energy", "gates", "rejection", "input", "readout", "other",
]
