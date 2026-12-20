/**
 * What a CAEN DPP board's traces and digital probes are (Board Configuration,
 * 0x8000, per family and firmware: UM5678, UM4380, UM6769, UM5407), and where
 * the probes are drawn: in lanes of their own under the trace.
 */
import { getFieldOptions, type RegisterOption } from '@/lib/caen-registers'
import type { RegisterContext } from '@/lib/caen-family'
import { getBits } from '@/components/tuner/units'

export const PROBE_BITS = {
  dual: [11, 11] as [number, number],
  pha: { ap1: [12, 13] as [number, number], ap2: [14, 15] as [number, number], dp1: [20, 23] as [number, number] },
  psd: { ap: [12, 13] as [number, number], dp1: [23, 25] as [number, number], dp2: [26, 28] as [number, number] },
}

/** The bits of 0x8000 that choose the traces and probes. */
export function probeBits(cfg: number, dpp: string): number {
  const psd = dpp.toUpperCase().includes('PSD')
  const f = (b: [number, number]) => getBits(cfg, b)
  return psd
    ? f(PROBE_BITS.dual) | (f(PROBE_BITS.psd.ap) << 1) | (f(PROBE_BITS.psd.dp1) << 3) | (f(PROBE_BITS.psd.dp2) << 6)
    : f(PROBE_BITS.dual) | (f(PROBE_BITS.pha.ap1) << 1) | (f(PROBE_BITS.pha.ap2) << 3) | (f(PROBE_BITS.pha.dp1) << 5)
}

/** Sentence case ("Long gate", "Pile up"), acronyms kept ("Shaped TRG"). */
export function sentence(l: string): string {
  return l.split(' ').map((w, i) => (i > 0 && /^[A-Z][a-z]+$/.test(w) ? w.toLowerCase() : w)).join(' ')
}

/** Selectable probe options: no "Reserved" codes and no repeated labels (the
 *  docs list e.g. PHA "Peaking" twice), unless the board is set to one. */
export function probeChoices(opts: RegisterOption[], current: number | null): RegisterOption[] {
  const seen = new Set<string>()
  return opts.map((o) => ({ ...o, label: sentence(o.label) })).filter((o) => {
    if (o.value === current) { seen.add(o.label); return true }
    if (/^reserved$/i.test(o.label) || seen.has(o.label)) return false
    seen.add(o.label)
    return true
  })
}

export interface TraceInfo {
  name: string
  /** Which numbers can be read off it. */
  kind: 'input' | 'trapezoid' | null
}

export interface ProbeSet {
  dual: boolean
  /** Trace 1, and trace 2 with dual trace. */
  traces: [TraceInfo, TraceInfo | null]
  /** Digital probes 1 and 2 (PHA probe 2 is the trigger). */
  digital: [string | null, string | null]
}

const labelOf = (field: string, dpp: string, ctx: RegisterContext, v: number): string | null => {
  const o = (getFieldOptions(field, dpp, ctx) ?? []).find((x) => x.value === v)
  return o ? sentence(o.label.replace(/\s*\(.*\)$/, '')) : null
}

/** The names of the traces and probes a 0x8000 value selects. */
export function probeSet(cfg: number, dpp: string, ctx: RegisterContext): ProbeSet {
  const psd = dpp.toUpperCase().includes('PSD')
  const dual = getBits(cfg, PROBE_BITS.dual) === 1
  if (psd) {
    // UM4380: with dual trace the analog probe picks a pair.
    const ap = getBits(cfg, PROBE_BITS.psd.ap)
    const pairs: [string, string][] = [['Input', 'Baseline'], ['CFD', 'Baseline'], ['Input', 'CFD']]
    const [t1, t2] = pairs[ap] ?? ['Trace 1', 'Trace 2']
    const one = dual ? t1 : labelOf('Analog Probe', dpp, ctx, ap) ?? t1
    return {
      dual,
      traces: [{ name: one, kind: one === 'Input' ? 'input' : null }, dual ? { name: t2, kind: t2 === 'Input' ? 'input' : null } : null],
      digital: [labelOf('Digital Virtual Probe 1', dpp, ctx, getBits(cfg, PROBE_BITS.psd.dp1)) ?? 'Probe 1',
        labelOf('Digital Virtual Probe 2', dpp, ctx, getBits(cfg, PROBE_BITS.psd.dp2)) ?? 'Probe 2'],
    }
  }
  const ap1 = getBits(cfg, PROBE_BITS.pha.ap1), ap2 = getBits(cfg, PROBE_BITS.pha.ap2)
  return {
    dual,
    traces: [
      { name: labelOf('Analog Probe 1', dpp, ctx, ap1) ?? 'Trace 1', kind: ap1 === 0 ? 'input' : ap1 === 3 ? 'trapezoid' : null },
      dual ? { name: labelOf('Analog Probe 2', dpp, ctx, ap2) ?? 'Trace 2', kind: ap2 === 0 ? 'input' : ap2 === 2 ? 'trapezoid' : null } : null,
    ],
    digital: [labelOf('Digital Virtual Probe 1', dpp, ctx, getBits(cfg, PROBE_BITS.pha.dp1)) ?? 'Probe 1', 'Trigger'],
  }
}

export interface Lane { base: number; top: number }

/**
 * Lanes for `count` digital probes under a trace spanning lo..hi (in its own
 * units), and the y range that shows the trace and the lanes.
 */
export function traceLanes(lo: number, hi: number, count: number): { min: number; max: number; lanes: Lane[] } {
  const span = hi > lo ? hi - lo : Math.max(1, Math.abs(hi))
  const h = 0.12 * span, gap = 0.05 * span
  const lanes: Lane[] = []
  let top = lo - gap
  for (let k = 0; k < count; k++) {
    lanes.push({ base: top - h, top })
    top -= h + gap
  }
  return { min: (lanes.length ? lanes[lanes.length - 1].base : lo) - 0.5 * gap, max: hi + 0.05 * span, lanes }
}

/**
 * The outline of a 0/1 probe as a polygon in sample units, filled where the
 * probe is 1. Each window is drawn at least `minWidth` samples wide: on a
 * long record a 32-sample window would be a hairline. Null when it is never 1.
 */
export function gatePolygon(values: ArrayLike<number>, base: number, top: number, minWidth: number): { x: number[]; y: number[] } | null {
  const n = values.length
  const runs: [number, number][] = []
  for (let i = 0; i < n; i++) {
    if (!values[i]) continue
    let j = i
    while (j + 1 < n && values[j + 1]) j++
    const end = Math.min(n, Math.max(j + 1, i + minWidth))
    const last = runs[runs.length - 1]
    if (last && i <= last[1]) last[1] = Math.max(last[1], end)
    else runs.push([i, end])
    i = j
  }
  if (!runs.length) return null
  const x = [0], y = [base]
  for (const [a, b] of runs) { x.push(a, a, b, b); y.push(base, top, top, base) }
  x.push(n); y.push(base)
  return { x, y }
}
