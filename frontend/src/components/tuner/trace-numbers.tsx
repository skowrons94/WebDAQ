'use client'

import { formatNs } from '@/components/tuner/format'
import type { InputMetrics, TrapezoidMetrics } from '@/lib/trace-metrics'
import { lsbToMv } from '@/lib/trapezoid-scale'

export interface TraceNumber { label: string; value: string; warn?: boolean; title?: string }

/**
 * The numbers shown next to a trace (Waveforms and Tuner), in the units an
 * operator reads: LSB and % of full scale, mV, ns. `warn` only where
 * something is wrong.
 */
export function traceNumbers(o: {
  input: InputMetrics | null
  trap: TrapezoidMetrics | null
  /** Fraction of the Peaking window on the trapezoid's top, when that probe is drawn. */
  window: number | null
  /** Time per point of this trace (doubled in dual trace); 1 when the model is not known. */
  sampleNs: number
  adcMax: number
  rangeMv: number | null
  /** Decay Time register (PHA), ns. */
  decayNs: number | null
}): TraceNumber[] {
  const out: TraceNumber[] = []
  const known = o.sampleNs > 1
  const time = (samples: number) => (known ? formatNs(samples * o.sampleNs) : `${samples.toFixed(1)} samples`)
  const pct = (lsb: number) => Math.round((lsb / o.adcMax) * 100)
  const i = o.input
  if (i) {
    const bits = Math.round(Math.log2(o.adcMax + 1))
    out.push(
      { label: 'Baseline', value: `${Math.round(i.baseline)} LSB (${pct(i.baseline)} %)` },
      { label: 'Noise', value: `${i.baselineSd.toFixed(1)} LSB rms`, title: 'Spread of the baseline before the trigger' },
      {
        label: 'Pulse',
        value: `${Math.round(i.amplitude)} LSB${o.rangeMv ? ` · ${Math.round(lsbToMv(i.amplitude, o.rangeMv, bits))} mV` : ''}`,
      },
      {
        label: 'Headroom', value: `${Math.round(i.headroom)} LSB (${pct(i.headroom)} %)`,
        warn: pct(i.headroom) < 15 || i.amplitude >= 0.95 * i.headroom,
      },
    )
    if (i.clipped > 0) out.push({ label: 'Clipped', value: `${i.clipped} samples`, warn: true })
    if (i.riseSamples !== null) {
      out.push({ label: 'Rise 10–90 %', value: i.riseSamples < 1 ? `< ${time(1)}` : time(i.riseSamples) })
    }
    if (i.decaySamples !== null) {
      const tauNs = i.decaySamples * o.sampleNs
      const off = known && o.decayNs ? Math.abs(tauNs / o.decayNs - 1) > 0.1 : false
      out.push({
        label: 'Decay',
        value: `${time(i.decaySamples)}${known && o.decayNs ? ` (set ${formatNs(o.decayNs)})` : ''}`,
        warn: off,
        title: 'Decay constant of the tail; the Decay Time register should match it',
      })
    }
  }
  const t = o.trap
  if (t) {
    out.push({ label: 'Height', value: `${Math.round(t.height)} LSB` })
    out.push(t.flatTopOk
      ? { label: 'Flat top', value: `${t.flatSlopePctPerUs >= 0 ? '+' : ''}${t.flatSlopePctPerUs.toFixed(2)} %/µs`,
          warn: Math.abs(t.flatSlopePctPerUs) >= 1, title: 'Slope of the flat top. Near 0 with the right decay time' }
      : { label: 'Flat top', value: 'none', warn: true })
    out.push(t.pzResidualPct === null || t.cutOff
      ? { label: 'Pole-zero', value: '–', title: 'The trapezoid does not return to the baseline inside the record' }
      : { label: 'Pole-zero', value: `${t.pzResidualPct >= 0 ? '+' : ''}${t.pzResidualPct.toFixed(1)} %`,
          warn: Math.abs(t.pzResidualPct) >= 1, title: 'Level after the trapezoid, % of its height. Near 0 with the right decay time' })
  }
  if (o.window !== null) {
    out.push({ label: 'Peaking on top', value: o.window >= 0.999 ? 'yes' : `${Math.round(o.window * 100)} %`, warn: o.window < 0.999 })
  }
  return out
}

/** One compact row of labelled numbers. */
export function TraceNumbers({ items }: { items: TraceNumber[] }) {
  if (!items.length) return null
  return (
    <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs" aria-label="Trace numbers">
      {items.map((i) => (
        <div key={i.label} className="flex items-baseline gap-1" title={i.title}>
          <dt className="text-muted-foreground">{i.label}</dt>
          <dd className={`font-mono tabular-nums ${i.warn ? 'font-medium text-warning' : 'text-foreground'}`}>{i.value}</dd>
        </div>
      ))}
    </dl>
  )
}
