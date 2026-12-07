/**
 * Units, ranges and visibility of the CAEN registers shown whole, per family
 * and firmware (lib/caen-family.ts). The bit-packed registers are in
 * lib/caen-bitfields.ts. From the register manuals:
 *
 *   x725/x730 DPP-PHA  UM5678 rev5     x725/x730 DPP-PSD  UM4380 rev7
 *   x724/x781/x782 PHA UM6769 rev4     x724/x781 legacy   UM5407 rev3
 *   x720 DPP-PSD       UM4855 rev1
 */

import { isSlowPha, type RegisterContext } from '@/lib/caen-family'

export interface RegisterSpec {
  /** Largest raw value the field takes (its bit width). */
  max: number
  /** Nanoseconds per raw unit, for a time register; shown and typed in ns. */
  nsPerUnit?: number
  /** Unit beside the field, when it is not ns. '' for none. */
  unit?: string
  /** A short note on the raw value ("× 8 samples"). */
  note?: string
}

const isPsd = (ctx: RegisterContext) => String(ctx.dpp ?? '').toUpperCase().includes('PSD')

/** The DPP clock period (most time registers) and the sample period, in ns. */
export function clocksOf(ctx: RegisterContext): { clock: number; sample: number } | null {
  switch (ctx.family) {
    case 'x725': return { clock: 16, sample: 4 }
    case 'x730': return { clock: 8, sample: 2 }
    case 'x724': case 'x781': case 'x782': return { clock: 10, sample: 10 }
    case 'x720': return { clock: 8, sample: 4 }
    default: return null
  }
}

const norm = (name: string) => name.replace(/[‐–—]/g, '-').toLowerCase().trim()

/** Registers whose rise/flat/decay unit grows with the energy-filter decimation (UM5678 pp.17-18). */
const DECIMATED = ['trapezoid rise time', 'trapezoid flat top', 'decay time']

/**
 * What a whole register is on this board. `decimation` is the channel's
 * decimation code (0x1n80 bits [9:8], 0 = none).
 */
export function registerSpec(name: string, ctx: RegisterContext, decimation = 0): RegisterSpec {
  const n = norm(name)
  const c = clocksOf(ctx)
  const psd = isPsd(ctx)
  const slow = isSlowPha(ctx.family)
  const x720 = ctx.family === 'x720'
  const clock = c?.clock
  const sample = c?.sample
  const ns = (nsPerUnit: number | undefined, max: number): RegisterSpec =>
    nsPerUnit ? { max, nsPerUnit } : { max }

  if (n.includes('dc offset')) return { max: 65535, unit: '%' }
  if (n === 'trigger threshold') {
    return { max: x720 ? 4095 : 16383, unit: 'LSB' }
  }
  if (n.startsWith('threshold for the psd')) return { max: 1023, unit: '', note: 'PSD × 1024' }
  if (n.includes('pur-gap')) return { max: x720 ? 4095 : 4095, unit: 'LSB' }
  if (n.includes('charge zero suppression')) return { max: 65535, unit: 'LSB' }
  if (n === 'fixed baseline') return { max: x720 ? 4095 : 16383, unit: 'LSB' }

  // Record length and pre-trigger count in blocks of samples.
  if (n === 'record length') {
    if (slow) return { max: 65535, unit: '', note: '× 2 samples' }
    return { max: x720 ? 4095 : 16383, unit: '', note: '× 8 samples' }
  }
  if (n === 'pre trigger') {
    if (slow) return ctx.legacy ? { max: 1023, unit: '', note: '× 2 samples' } : { max: 2047, unit: '', note: 'samples, + 4' }
    if (x720) return { max: 511, unit: '', note: 'samples' }
    return { max: 511, unit: '', note: '× 4 samples' }
  }
  if (n === 'number of events per aggregate') return { max: 1023, unit: '' }

  // Charge integration (PSD): one unit is one sample.
  if (n === 'gate offset') return ns(sample, 255)
  if (n === 'short gate' || n === 'short gate width') return ns(sample, x720 ? 1023 : 4095)
  if (n === 'long gate' || n === 'long gate width') return ns(sample, x720 ? 16383 : 65535)

  // Time registers in DPP clock steps.
  if (n.startsWith('trigger hold-off')) {
    if (slow) return ctx.legacy ? ns(80, 63) : ns(10, 65535)
    if (psd) return ns(clock, x720 ? 1023 : 65535)
    return ns(clock, 1023)
  }
  if (n === 'peak hold-off') return slow ? ns(80, ctx.legacy ? 255 : 1023) : ns(clock, 1023)
  if (n === 'baseline hold-off') return ns(clock, slow && ctx.legacy ? 255 : 1023)
  if (n === 'shaped trigger width') return ns(clock, slow && ctx.legacy ? 255 : 1023)
  if (n === 'shaped trigger delay') return ns(clock, 65535)
  if (n === 'trigger latency') return ns(clock, 1023)
  if (n === 'early baseline freeze') return ns(clock, 1023)
  if (n === 'input rise time') return ns(clock, slow ? (ctx.legacy ? 255 : 4095) : 255)
  if (n === 'rise time validation window') {
    // In ADC samples on the x725/x730 (0 = off); 10 ns on the x724.
    return ns(sample, 1023)
  }
  if (DECIMATED.includes(n) || n === 'peaking time') {
    const scale = DECIMATED.includes(n) && !(slow && !ctx.legacy) ? 2 ** Math.max(0, Math.min(3, decimation)) : 1
    const max = n === 'decay time' ? 65535
      : slow && ctx.legacy ? (n === 'peaking time' ? 2047 : 1023)
      : 4095
    return ns(clock ? clock * scale : undefined, max)
  }
  if (n === 'veto width') return slow ? ns(10, 0xffffff) : { max: 65535, unit: '' }
  if (n === 'fine gain') return { max: 65535, unit: '' }
  if (n === 'aggregate number per blt') return { max: 1023, unit: '' }
  return { max: 4294967295 }
}

/**
 * Registers a dump may hold that do not exist on this board (an older dump,
 * or one read with another family's map): not offered at all.
 */
export function isRegisterHidden(name: string, ctx: RegisterContext): boolean {
  const n = norm(name)
  if (n === 'input dynamic range') {
    // A fixed-range input on the x724 and x720; the x781/x782 use the coarse gain.
    return ctx.family !== null && ctx.family !== 'x725' && ctx.family !== 'x730'
  }
  if (n === 'dpp algorithm control 2') {
    return ctx.family === 'x720' || (isSlowPha(ctx.family) && ctx.legacy)
  }
  return false
}

/** Registers shared by the two channels of a couple (attribute G in the manual). */
export function isCoupleWide(name: string, ctx: RegisterContext): boolean {
  if (ctx.family !== 'x725' && ctx.family !== 'x730') return false
  const n = norm(name)
  return n === 'record length' || n === 'number of events per aggregate' || n === 'dpp algorithm control 2'
}

/** Raw → shown value of a register with a time unit. */
export function toNs(raw: number, spec: RegisterSpec): number {
  return spec.nsPerUnit ? raw * spec.nsPerUnit : raw
}

/** Shown ns → raw value of a register with a time unit (nearest step). */
export function fromNs(ns: number, spec: RegisterSpec): number {
  return spec.nsPerUnit ? Math.round(ns / spec.nsPerUnit) : Math.round(ns)
}

/**
 * Whether a register in a dump is the one a curated row asks for: by name, or
 * by the last part of an older combined name ("Input Dynamic Range/Coarse
 * Gain", which dumps made before the name was settled still carry).
 */
export function sameRegister(name: string, wanted: string): boolean {
  if (name === wanted) return true
  const parts = name.split('/')
  return parts.length > 1 && norm(parts[parts.length - 1]) === norm(wanted)
}
