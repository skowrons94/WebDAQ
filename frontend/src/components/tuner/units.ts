/**
 * Units and controls of the Tuner, per firmware (DPP-PHA, DPP-PSD).
 *
 * The trap this file exists for: on the x730 an ADC sample is 2 ns, but the
 * DPP-PHA time registers (rise times, flat top, decay, hold-offs) count in
 * steps of 4 samples = 8 ns, while the DPP-PSD gates (gate offset, short and
 * long gate) count in single samples = 2 ns. Showing a PSD gate through the PHA
 * step makes it look 4x too long. Every time control below names which of the
 * two it uses.
 *
 *   x730: 500 MS/s, sample 2 ns, PHA step 8 ns, 14 bit
 *   x725: 250 MS/s, sample 4 ns, PHA step 16 ns, 14 bit
 *   x724, x781, x782: 100 MS/s, sample 10 ns, PHA step 10 ns, 14 bit
 *     (peak hold-off in 80 ns steps; legacy firmware also the trigger hold-off)
 *   x720: 250 MS/s, sample 4 ns, DPP clock 8 ns, 12 bit (DPP-PSD only)
 *
 * Sources (doc/caen-manuals/, kept locally): UM5678 rev5 (725/730 DPP-PHA),
 * UM4380 rev7 (725/730 DPP-PSD), UM6769 rev4 (724/781/782 DPP-PHA, AMC 128.64
 * and later), UM5407 rev3 (724/781 legacy DPP-PHA, AMC 128.x with x < 64),
 * UM4855 rev1 (720 DPP-PSD); lib/caen-registers.ts for descriptions.
 * Field widths differ between these: each control below takes its family's.
 */
import {
  getFieldDoc,
  getFieldOptions,
  getRegisterDoc,
  getRegisterOptions,
  type RegisterOption,
} from '@/lib/caen-registers'
import { caenFamilyOf, isLegacyPha, isSlowPha, type CaenFamily } from '@/lib/caen-family'
import { inputRangeMv } from '@/lib/trapezoid-scale'

export interface BoardTiming {
  /** One ADC sample, ns. */
  sampleNs: number
  /** One DPP time step (4 samples on the x725/x730; the 8 ns DPP clock on the x720), ns. */
  phaStepNs: number
  /** Largest ADC code. */
  adcMax: number
  /** The digitizer family, when the model is known. */
  family?: CaenFamily | null
  /** An x724/x781 on the legacy DPP-PHA firmware (UM5407). */
  legacy?: boolean
}

/** `amc`: the board's AMC firmware release ("128.78"); it tells the x724 firmware generations apart. */
export function boardTiming(boardName: string, amc?: string | null): BoardTiming {
  // By family: V1725, VX1725, DT5725 and N6725 are the same digitizer.
  const family = caenFamilyOf(boardName)
  const legacy = isLegacyPha(boardName, amc)
  if (family === 'x730') return { sampleNs: 2, phaStepNs: 8, adcMax: 16383, family, legacy }
  if (family === 'x725') return { sampleNs: 4, phaStepNs: 16, adcMax: 16383, family, legacy }
  if (isSlowPha(family)) return { sampleNs: 10, phaStepNs: 10, adcMax: 16383, family, legacy }
  if (family === 'x720') return { sampleNs: 4, phaStepNs: 8, adcMax: 4095, family, legacy }
  // Unknown model: say "samples" rather than invent nanoseconds.
  return { sampleNs: 1, phaStepNs: 1, adcMax: 16383, family, legacy }
}

/** What the controls depend on beyond the firmware: the board and the channel's input range. */
export interface TunerContext {
  family?: CaenFamily | null
  legacy?: boolean
  /** Input Dynamic Range (0x1n28) at 0.5 Vpp: the PSD charge sensitivity is 4× finer. */
  inputRange05?: boolean
}

/**
 * The longest trapezoid (rise + flat top) the manual allows, in ns: 16 µs on
 * the x725, 8 µs on the x730 (UM5678), 40 µs on the x724/x781/x782 (UM6769),
 * 15 µs on the legacy x724 (UM5407). Null when not known.
 */
export function riseFlatLimitNs(t: BoardTiming): number | null {
  if (t.family === 'x725') return 16000
  if (t.family === 'x730') return 8000
  if (isSlowPha(t.family ?? null)) return t.legacy ? 15000 : 40000
  return null
}

/** Record Length (0x1n20, or 0x8020 on the x724/x781/x782 and x720) in samples per register unit. */
export function recordSamplesPerUnit(t: BoardTiming): number {
  return isSlowPha(t.family ?? null) ? 2 : 8
}

/** Pre Trigger (0x1n38, 0x8038 on the x720) in samples per register unit. */
export function preSamplesPerUnit(t: BoardTiming): number {
  if (t.family === 'x720') return 1
  if (isSlowPha(t.family ?? null)) return t.legacy ? 2 : 1
  return 4
}

/** Where Record Length and Pre Trigger are: per channel, or board-wide on the x724/x781/x782 and x720. */
export function recordAddress(t: BoardTiming): number {
  return isSlowPha(t.family ?? null) || t.family === 'x720' ? 0x8020 : 0x1020
}
export function preAddress(t: BoardTiming): number {
  return t.family === 'x720' ? 0x8038 : 0x1038
}

/** Whether the model is known (time controls are then shown in ns). */
export function timingKnown(t: BoardTiming): boolean {
  return t.sampleNs > 1
}

/** How a raw register value is shown. */
export type UnitKind =
  | 'step'    // DPP time step (PHA timing; also the trigger hold-off of both firmwares), ns
  | 'sample'  // one ADC sample (PSD gates), ns
  | 'lsb'     // ADC codes (thresholds)
  | 'dc'      // DC offset DAC, shown in %
  | 'raw'     // plain number
  | 'enum'    // closed set of options
  | 'bool'    // one bit

export interface ControlSpec {
  id: string
  /** Channel-0 address of the register (0x10xx). */
  address: number
  /** Bit field inside the register, inclusive; omitted = the whole value. */
  bits?: [number, number]
  label: string
  unit: UnitKind
  group: 'input' | 'trigger' | 'energy' | 'gates' | 'baseline' | 'pileup'
  /** What it does and how to set it, in the Tuner's words. */
  help: string
  /** For 'enum': where the options come from. */
  options?: RegisterOption[]
  /** For 'bool': which value means "on" (default 1). */
  onValue?: number
  /** Highest raw value, where the field is narrower than its register. */
  max?: number
  /** For 'step': this register's own step in ns, where it is not the board's DPP step (80 ns peak hold-off on the x724). */
  stepNs?: number
  /** For 'step': the energy filter's times, which count 2^decimation times longer (0x1n80 bits 9:8). */
  decimated?: boolean
}

/** The timing a control is shown in: its own step, and the decimation for the energy filter's times. */
export function specTiming(spec: ControlSpec, t: BoardTiming, decimation = 0): BoardTiming {
  if (spec.unit !== 'step' || !timingKnown(t)) return t
  const step = (spec.stepNs ?? t.phaStepNs) * (spec.decimated ? 2 ** decimation : 1)
  return step === t.phaStepNs ? t : { ...t, phaStepNs: step }
}

/** The highest raw value a control takes. */
export function rawMax(spec: ControlSpec): number {
  if (spec.max !== undefined) return spec.max
  if (spec.bits) return 2 ** (spec.bits[1] - spec.bits[0] + 1) - 1
  return spec.unit === 'dc' ? 65535 : 0xFFFFFFFF
}

export const GROUP_TITLES: Record<ControlSpec['group'], string> = {
  input: 'Input',
  trigger: 'Trigger',
  energy: 'Energy filter (trapezoid)',
  gates: 'Charge integration (gates)',
  baseline: 'Baseline',
  pileup: 'Pile-up',
}

const doc = (name: string, extra = '') => {
  const d = getRegisterDoc(name)?.description ?? ''
  return [d, extra].filter(Boolean).join(' ')
}
const fdoc = (name: string, dpp: string, extra = '') => {
  const d = getFieldDoc(name, dpp) ?? ''
  return [d, extra].filter(Boolean).join(' ')
}

// x724/x781/x782 (UM6769 p.14, UM5407): the RC-CR2 smoothing counts plain samples.
const SLOW_SMOOTHING: RegisterOption[] = [
  { value: 0x01, label: '1 sample' }, { value: 0x02, label: '2 samples' }, { value: 0x04, label: '4 samples' },
  { value: 0x08, label: '8 samples' }, { value: 0x10, label: '16 samples' }, { value: 0x20, label: '32 samples' },
]
// x724/x781/x782 baseline window (UM6769 p.25; 111 is reserved on the legacy firmware, UM5407 p.25).
const SLOW_BASELINE: RegisterOption[] = [
  { value: 0, label: 'Off (energy not baseline-subtracted)' }, { value: 1, label: '16 samples' },
  { value: 2, label: '64 samples' }, { value: 3, label: '256 samples' }, { value: 4, label: '1024 samples' },
  { value: 5, label: '4096 samples' }, { value: 6, label: '16384 samples' }, { value: 7, label: '32768 samples' },
]
// x725/x730 DPP-PSD charge sensitivity at 0.5 Vpp: each code 4× finer than at 2 Vpp (UM4380 p.28).
const PSD_CHARGE_05: RegisterOption[] = [
  { value: 0, label: '1.25 fC/LSB' }, { value: 1, label: '5 fC/LSB' }, { value: 2, label: '20 fC/LSB' },
  { value: 3, label: '80 fC/LSB' }, { value: 4, label: '320 fC/LSB' }, { value: 5, label: '1.28 pC/LSB' },
]
// x720 DPP-PSD (UM4855 p.18-19).
const X720_CHARGE: RegisterOption[] = [
  { value: 0, label: '40 fC/LSB' }, { value: 1, label: '160 fC/LSB' }, { value: 2, label: '640 fC/LSB' }, { value: 3, label: '2.56 pC/LSB' },
]
const X720_BASELINE: RegisterOption[] = [
  { value: 0, label: 'Fixed' }, { value: 1, label: '8 samples' }, { value: 2, label: '32 samples' }, { value: 3, label: '128 samples' },
]
// UM4380 p.15: which samples around the zero crossing the time is interpolated from.
const CFD_INTERPOLATION: RegisterOption[] = [
  { value: 0, label: '1st before/after' }, { value: 1, label: '2nd before/after' },
  { value: 2, label: '3rd before/after' }, { value: 3, label: '4th before/after' },
]

/**
 * The controls the Tuner shows for one firmware, in signal-chain order.
 * `ctx` names the board family (and x724 firmware generation): without it
 * the x725/x730 register widths are used.
 */
export function controlsFor(dpp: string, ctx: TunerContext = {}): ControlSpec[] {
  const psd = dpp.toUpperCase().includes('PSD')
  const fam = ctx.family ?? null
  const slow = isSlowPha(fam)
  const legacy = !!ctx.legacy && slow
  const x720 = fam === 'x720'
  // Decimation (0x1n80 bits 9:8) exists on the x725/x730 and the legacy x724; it is reserved on the current x724.
  const decimated = !slow || legacy
  const common: ControlSpec[] = [
    { id: 'invert', address: 0x1080, bits: [16, 16], label: 'Negative input (invert)', unit: 'bool', group: 'input',
      help: 'On for negative pulses. With the wrong polarity the trace and spectrum show noise only.' },
    { id: 'dc', address: 0x1098, label: 'DC offset', unit: 'dc', group: 'input',
      help: doc('DC Offset', 'Sets the baseline in the ADC range, and so the headroom for pulses. Check the measured baseline under the waveform.') },
  ]
  if (!psd) {
    return [
      ...common,
      { id: 'thr', address: 0x106c, label: 'Trigger threshold', unit: 'lsb', group: 'trigger', max: 16383,
        help: 'In LSB of the RC-CR² signal, not the input. Lower it until the rate climbs steeply, then raise it by about a third.' },
      { id: 'tin', address: 0x1058, max: slow && !legacy ? 4095 : 255, label: 'Input rise time', unit: 'step', group: 'trigger',
        help: doc('Input Rise Time') },
      { id: 'smooth', address: 0x1054, label: 'RC-CR² smoothing', unit: 'enum', group: 'trigger',
        options: slow ? SLOW_SMOOTHING : getRegisterOptions('RC-CR2 Smoothing Factor') ?? undefined, help: doc('RC-CR2 Smoothing Factor') },
      { id: 'tho', address: 0x1074, max: slow ? (legacy ? 63 : 65535) : 1023, stepNs: legacy ? 80 : undefined,
        label: 'Trigger hold-off', unit: 'step', group: 'trigger', help: doc('Trigger Hold-Off Width') },
      { id: 'decay', address: 0x1068, max: 65535, label: 'Decay time (pole-zero)', unit: 'step', group: 'energy', decimated,
        help: doc('Decay Time', 'The PZ residual under the trapezoid trace should be near 0.') },
      { id: 'rise', address: 0x105c, max: legacy ? 1023 : 4095, label: 'Trapezoid rise time', unit: 'step', group: 'energy', decimated,
        help: doc('Trapezoid Rise Time', 'Longer means less series noise and more pile-up. Compare the FWHM since the last change.') },
      { id: 'flat', address: 0x1060, max: legacy ? 1023 : 4095, label: 'Trapezoid flat top', unit: 'step', group: 'energy', decimated,
        help: doc('Trapezoid Flat Top', 'Must exceed the charge collection time, or the energy suffers ballistic deficit.') },
      { id: 'peaking', address: 0x1064, max: legacy ? 2047 : 4095, label: 'Energy sampling delay (in flat top)', unit: 'step', group: 'energy',
        help: '"Peaking Time" in the register list. Delay from the start of the flat top to the energy sample. Must be shorter than the flat top.' },
      { id: 'peakmean', address: 0x1080, bits: [12, 13], label: 'Peak mean', unit: 'enum', group: 'energy',
        options: getFieldOptions('Peak Mean', dpp) ?? undefined, help: fdoc('Peak Mean', dpp) || 'Samples averaged at the sampling point.' },
      { id: 'rescale', address: 0x1080, bits: [0, 5], label: 'Trapezoid rescaling', unit: 'raw', group: 'energy',
        help: fdoc('Trapezoid Rescaling', dpp) || 'Power-of-two scaling of the trapezoid to the energy range.' },
      { id: 'finegain', address: 0x10c4, max: 65535, label: 'Fine gain', unit: 'raw', group: 'energy',
        help: doc('Fine Gain', 'Moves the peaks. Check the calibration afterwards.') },
      { id: 'blmean', address: 0x1080, bits: [20, 22], label: 'Baseline mean', unit: 'enum', group: 'baseline',
        options: slow ? SLOW_BASELINE.slice(0, legacy ? 7 : 8) : getFieldOptions('Baseline Averaging Window', dpp) ?? undefined,
        help: fdoc('Baseline Averaging Window', dpp) },
      // 80 ns steps on the x724/x781/x782 (UM6769 p.22, UM5407 p.22).
      { id: 'pho', address: 0x1078, max: legacy ? 255 : 1023, stepNs: slow ? 80 : undefined, label: 'Peak hold-off', unit: 'step', group: 'pileup',
        help: doc('Peak Hold-Off', 'Sets the pile-up window, with the trapezoid length.') },
      // 0x1n80 bit 27 is reserved on the x725/x730 (UM5678 rev5) and the current
      // x724; only the legacy x724 firmware has it (UM5407 p.25).
      ...(legacy ? [{ id: 'pu', address: 0x1080, bits: [27, 27] as [number, number], label: 'Energy of piled-up events',
        unit: 'bool' as const, group: 'pileup' as const,
        help: 'Off: a piled-up event has energy 0. On: its energy is computed, uncorrected. Either way it is flagged.' }] : []),
    ]
  }
  return [
    ...common,
    { id: 'thr', address: 0x1060, label: 'Trigger threshold', unit: 'lsb', group: 'trigger', max: x720 ? 4095 : 16383,
      help: x720 ? 'In LSB above the baseline (0.49 mV). Lower it until the rate climbs steeply, then raise it by about a third.'
                 : 'In LSB of the smoothed input. Lower it until the rate climbs steeply, then raise it by about a third.' },
    // The x720 triggers on a leading edge only, and has no CFD nor DPP Algorithm Control 2 (UM4855).
    ...(x720 ? [] : [
      { id: 'disc', address: 0x1080, bits: [6, 6], label: 'Discrimination', unit: 'enum', group: 'trigger',
        options: getFieldOptions('Discrimination Mode', dpp) ?? undefined, help: fdoc('Discrimination Mode', dpp) },
      { id: 'cfddelay', address: 0x103c, bits: [0, 7], label: 'CFD delay', unit: 'sample', group: 'trigger',
        help: 'In ADC samples. About the pulse rise time.' },
      { id: 'cfdfrac', address: 0x103c, bits: [8, 9], label: 'CFD fraction', unit: 'enum', group: 'trigger',
        options: [
          { value: 0, label: '25 %' }, { value: 1, label: '50 %' }, { value: 2, label: '75 %' }, { value: 3, label: '100 %' },
        ], help: 'Fraction of the pulse height the CFD fires at.' },
      { id: 'cfdinterp', address: 0x103c, bits: [10, 11], label: 'Time interpolation', unit: 'enum', group: 'trigger',
        options: CFD_INTERPOLATION, help: 'Which samples around the zero crossing the fine time is interpolated from. For CFD and leading edge.' },
      { id: 'smooth', address: 0x1084, bits: [12, 15], label: 'Input smoothing', unit: 'enum', group: 'trigger',
        options: getFieldOptions('Smoothed Signal Samples', dpp) ?? undefined, help: fdoc('Smoothed Signal Samples', dpp) },
    ] as ControlSpec[]),
    // Board-wide at 0x8074 in 8 ns steps on the x720 (UM4855 p.30); [15:0] in 16/8 ns steps on the x725/x730 (UM4380 p.25).
    { id: 'tho', address: x720 ? 0x8074 : 0x1074, max: x720 ? 1023 : 65535, label: 'Trigger hold-off', unit: 'step', group: 'trigger',
      help: doc('Trigger Hold-Off Width') },
    { id: 'goff', address: 0x105c, max: 255, label: 'Gate offset', unit: 'sample', group: 'gates',
      help: 'Gate start before the trigger, in ADC samples. The pulse must start inside the gate.' },
    { id: 'sgate', address: 0x1054, max: x720 ? 1023 : 4095, label: 'Short gate', unit: 'sample', group: 'gates',
      help: 'Covers the fast light component. Check the n/γ separation on the PSD plot.' },
    { id: 'lgate', address: 0x1058, max: x720 ? 16383 : 65535, label: 'Long gate', unit: 'sample', group: 'gates',
      help: 'At least 3–5 decay times of the slow component. Longer gates add noise and pile-up.' },
    { id: 'csens', address: 0x1080, bits: x720 ? [0, 1] : [0, 2], label: 'Charge sensitivity', unit: 'enum', group: 'gates',
      options: x720 ? X720_CHARGE : ctx.inputRange05 ? PSD_CHARGE_05 : getFieldOptions('Charge Sensitivity', dpp) ?? undefined,
      help: x720 ? 'Charge per energy channel. Big pulses saturate Q-long.'
                 : fdoc('Charge Sensitivity', dpp, 'Higher sensitivity means fewer fC per channel. Big pulses saturate Q-long.') },
    { id: 'blmean', address: 0x1080, bits: [20, 22], label: 'Baseline mean', unit: 'enum', group: 'baseline',
      options: x720 ? X720_BASELINE : getFieldOptions('Baseline Averaging Window', dpp) ?? undefined, help: fdoc('Baseline Averaging Window', dpp) },
    { id: 'fixedbl', address: 0x1064, max: x720 ? 4095 : 16383, label: 'Fixed baseline', unit: 'lsb', group: 'baseline',
      help: doc('Fixed Baseline', 'Used only with baseline mean "Fixed".') },
    { id: 'purgap', address: 0x107c, max: 4095, label: 'PUR-GAP threshold', unit: 'lsb', group: 'pileup',
      help: doc('PUR-GAP Threshold') },
    { id: 'pur', address: 0x1080, bits: [26, 26], label: 'Reject pile-up', unit: 'bool', group: 'pileup',
      help: fdoc('Pile-Up Rejection', dpp) },
    { id: 'psdthr', address: 0x1078, max: 1023, label: 'PSD cut', unit: 'raw', group: 'pileup',
      help: 'The PSD value × 1024 (0.12 → 122). Cuts only with the gamma or neutron cut switched on (0x1n80 bits 27, 28).' },
  ]
}

/** Channel-0 form of a register address ("0x1268" → 0x1068). Board registers (0x8xxx) stay as they are. */
export function baseAddress(address: string): number {
  const a = parseInt(address, 16)
  return a >= 0x1000 && a <= 0x1fff ? a & 0xf0ff : a
}

/** Bits [lo, hi] of a 32-bit value. */
export function getBits(value: number, [lo, hi]: [number, number]): number {
  const width = hi - lo + 1
  return Number((BigInt(value >>> 0) >> BigInt(lo)) & ((BigInt(1) << BigInt(width)) - BigInt(1)))
}

/** `value` with bits [lo, hi] replaced by `field`. */
export function setBits(value: number, [lo, hi]: [number, number], field: number): number {
  const width = hi - lo + 1
  const mask = ((BigInt(1) << BigInt(width)) - BigInt(1)) << BigInt(lo)
  const out = (BigInt(value >>> 0) & ~mask) | ((BigInt(field) << BigInt(lo)) & mask)
  return Number(out & BigInt(0xffffffff))
}

/** Raw → number shown, for the numeric units. */
export function toDisplay(raw: number, unit: UnitKind, t: BoardTiming): number {
  switch (unit) {
    case 'step': return raw * t.phaStepNs
    case 'sample': return raw * t.sampleNs
    case 'dc': return Math.round((raw / 65535) * 1000) / 10
    default: return raw
  }
}

/** Number typed → raw register value. NaN when it is not a number. */
export function fromDisplay(shown: number, unit: UnitKind, t: BoardTiming): number {
  if (!Number.isFinite(shown)) return NaN
  switch (unit) {
    case 'step': return Math.max(0, Math.round(shown / t.phaStepNs))
    case 'sample': return Math.max(0, Math.round(shown / t.sampleNs))
    case 'dc': return Math.min(65535, Math.max(0, Math.round((shown / 100) * 65535)))
    default: return Math.max(0, Math.round(shown))
  }
}

/** The unit label and the input step for a numeric control. */
export function unitLabel(unit: UnitKind, t: BoardTiming): { label: string; step: number } {
  switch (unit) {
    case 'step': return timingKnown(t) ? { label: 'ns', step: t.phaStepNs } : { label: 'steps', step: 1 }
    case 'sample': return timingKnown(t) ? { label: 'ns', step: t.sampleNs } : { label: 'samples', step: 1 }
    case 'lsb': return { label: 'LSB', step: 1 }
    case 'dc': return { label: '%', step: 0.1 }
    default: return { label: '', step: 1 }
  }
}

/** A secondary reading next to a time control: "(24 samples)", "(3 steps of 8 ns)". */
export function rawHint(raw: number, unit: UnitKind, t: BoardTiming): string {
  if (!timingKnown(t)) return ''
  if (unit === 'sample') return `${raw} sample${raw === 1 ? '' : 's'}`
  if (unit === 'step') return `${raw} × ${t.phaStepNs} ns`
  return ''
}

/**
 * Where the baseline sits for a DC offset, and the headroom left for pulses of
 * the given polarity. This follows the convention that the offset in % is the
 * baseline position on the ADC scale (as in CoMPASS); the measured baseline
 * under the waveform is the reference: if the two disagree, trust the trace.
 *
 * TODO(hardware check): the % shown is the raw DAC fraction (raw / 65535),
 * while UM5678 rev5 p.31 says "increasing values of DC Offset make the
 * baseline decrease". If the manual holds on the board, the baseline here is
 * (1 − raw / 65535) × full scale. Left as it is until checked on a board.
 */
export function dcOffsetReading(raw: number, negative: boolean, t: BoardTiming) {
  const baseline = Math.round((raw / 65535) * t.adcMax)
  const headroom = negative ? baseline : t.adcMax - baseline
  return { baseline, headroom, headroomPct: Math.round((headroom / t.adcMax) * 100) }
}

/** A control's field value as text with its unit ("400 ns", "50 %", "On", "1024 samples"). */
export function formatControl(spec: ControlSpec, v: number, t: BoardTiming, decimation = 0): string {
  if (spec.unit === 'bool') return v === (spec.onValue ?? 1) ? 'On' : 'Off'
  if (spec.unit === 'enum') return spec.options?.find((o) => o.value === v)?.label ?? String(v)
  const st = specTiming(spec, t, decimation)
  const u = unitLabel(spec.unit, st).label
  return `${toDisplay(v, spec.unit, st)}${u ? ` ${u}` : ''}`
}

/**
 * The input range in mV peak-to-peak: 2.25 Vpp on the x724 (UM6769), 2 Vpp
 * on the x720, 2 or 0.5 Vpp on the x725/x730 by Input Dynamic Range
 * (0x1n28). Null when not known for the model.
 */
export function inputRangeMvOf(t: BoardTiming, dynamicRangeReg: number | null): number | null {
  if (t.family === 'x724') return 2250
  if (t.family === 'x720') return 2000
  if (t.family === 'x725' || t.family === 'x730') return inputRangeMv(dynamicRangeReg !== null ? dynamicRangeReg % 2 : undefined)
  return null
}

/** A DPP-PHA time register in ns: its own step, 2^decimation longer for the energy filter (0x1n80 bits 9:8). */
export function phaTimeNs(id: string, raw: number | null, algo: number | null, dpp: string, t: BoardTiming): number | null {
  const spec = controlsFor(dpp, { family: t.family, legacy: t.legacy }).find((c) => c.id === id)
  if (raw === null || !spec) return null
  return toDisplay(raw, 'step', specTiming(spec, t, algo !== null ? getBits(algo, [8, 9]) : 0))
}

export interface ChannelTraceSettings {
  preSamples: number | null
  recordSamples: number | null
  negative: boolean
  /** The pulses go down on the Input trace: on the x724 family the probe
   *  shows the signal after Invert Input (V1724G, measured), so never. */
  pulsesDown: boolean
  /** Trapezoid rise, flat top and decay time (PHA), ns. */
  riseNs: number | null
  flatNs: number | null
  decayNs: number | null
  /** Input range, mV peak-to-peak (null: not known). */
  rangeMv: number | null
}

/** What reading a channel's trace needs from its registers; `reg` gives a register by channel-0 address. */
export function channelTraceSettings(reg: (address: number) => number | null, dpp: string, t: BoardTiming): ChannelTraceSettings {
  const psd = dpp.toUpperCase().includes('PSD')
  const pre = reg(preAddress(t)), rec = reg(recordAddress(t)), algo = reg(0x1080)
  const negative = algo !== null && getBits(algo, [16, 16]) === 1
  return {
    preSamples: pre !== null ? pre * preSamplesPerUnit(t) : null,
    recordSamples: rec !== null ? rec * recordSamplesPerUnit(t) : null,
    negative,
    pulsesDown: negative && t.family !== 'x724',
    riseNs: psd ? null : phaTimeNs('rise', reg(0x105c), algo, dpp, t),
    flatNs: psd ? null : phaTimeNs('flat', reg(0x1060), algo, dpp, t),
    decayNs: psd ? null : phaTimeNs('decay', reg(0x1068), algo, dpp, t),
    rangeMv: inputRangeMvOf(t, reg(0x1028)),
  }
}
