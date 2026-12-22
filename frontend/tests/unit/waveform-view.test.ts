import { describe, expect, it } from 'vitest'
import { inputMetrics, windowOnTop } from '@/lib/trace-metrics'
import { gatePolygon, probeSet, traceLanes } from '@/components/tuner/probes'
import { traceNumbers } from '@/components/tuner/trace-numbers'
import { boardTiming, channelTraceSettings, inputRangeMvOf } from '@/components/tuner/units'

/** A preamplifier pulse: baseline, a linear rise over `rise` samples, an exponential tail. */
function pulse(o: { n: number; pre: number; rise: number; tau: number; amp: number; base?: number; noise?: number; negative?: boolean }) {
  const x = new Float64Array(o.n)
  let seed = 7
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 - 0.5 }
  for (let i = 0; i < o.n; i++) {
    const t = i - o.pre
    let s = 0
    if (t >= 0 && t < o.rise) s = (o.amp * t) / o.rise
    else if (t >= o.rise) s = o.amp * Math.exp(-(t - o.rise) / o.tau)
    x[i] = (o.base ?? 1000) + (o.negative ? -s : s) + (o.noise ?? 0) * rnd()
  }
  return x
}

describe('input trace: rise time and decay constant', () => {
  it('reads the 10-90 % rise of a linear edge (0.8 of the edge)', () => {
    const m = inputMetrics(pulse({ n: 2000, pre: 200, rise: 50, tau: 500, amp: 3000 }), { preSamples: 200, adcMax: 16383, negative: false })!
    expect(m.riseSamples).toBeCloseTo(40, 0)
  })
  it('fits the decay constant of the tail, either polarity', () => {
    const up = inputMetrics(pulse({ n: 3000, pre: 200, rise: 20, tau: 600, amp: 3000, noise: 4 }), { preSamples: 200, adcMax: 16383, negative: false })!
    expect(up.decaySamples! / 600).toBeGreaterThan(0.95)
    expect(up.decaySamples! / 600).toBeLessThan(1.05)
    const down = inputMetrics(pulse({ n: 3000, pre: 200, rise: 20, tau: 600, amp: 3000, base: 8000, negative: true }), { preSamples: 200, adcMax: 16383, negative: true })!
    expect(down.decaySamples).toBeCloseTo(600, -1)
  })
  it('gives no decay constant when the record ends before the tail has fallen', () => {
    const m = inputMetrics(pulse({ n: 400, pre: 200, rise: 20, tau: 100000, amp: 3000 }), { preSamples: 200, adcMax: 16383, negative: false })!
    expect(m.decaySamples).toBeNull()
  })
  it('gives no decay constant when a second pulse sits on the tail', () => {
    const x = pulse({ n: 3000, pre: 200, rise: 20, tau: 600, amp: 3000 })
    for (let i = 1200; i < 3000; i++) x[i] += 2000 * Math.exp(-(i - 1200) / 600)
    const m = inputMetrics(x, { preSamples: 200, adcMax: 16383, negative: false })!
    expect(m.decaySamples).toBeNull()
  })
  it('gives neither on noise alone', () => {
    const m = inputMetrics(pulse({ n: 1000, pre: 200, rise: 20, tau: 600, amp: 0, noise: 6 }), { preSamples: 200, adcMax: 16383, negative: false })!
    expect(m.riseSamples).toBeNull()
    expect(m.decaySamples).toBeNull()
  })
})

describe('the peaking window on the trapezoid', () => {
  const trap = new Float64Array(400).fill(0)
  for (let i = 100; i < 150; i++) trap[i] = ((i - 100) / 50) * 1000
  for (let i = 150; i < 200; i++) trap[i] = 1000
  for (let i = 200; i < 250; i++) trap[i] = 1000 - ((i - 200) / 50) * 1000
  const gate = (a: number, b: number) => { const g = new Float64Array(400); for (let i = a; i < b; i++) g[i] = 1; return g }
  it('is on the flat top', () => expect(windowOnTop(trap, gate(170, 186), { preSamples: 80 })).toBe(1))
  it('is partly off it', () => {
    const f = windowOnTop(trap, gate(192, 208), { preSamples: 80 })!
    expect(f).toBeGreaterThan(0.3)
    expect(f).toBeLessThan(0.8)
  })
  it('is unknown without a window or with traces of different lengths', () => {
    expect(windowOnTop(trap, gate(0, 0), { preSamples: 80 })).toBeNull()
    expect(windowOnTop(trap, new Float64Array(10), { preSamples: 80 })).toBeNull()
  })
})

describe('what the traces and probes are, by name', () => {
  const pha = { family: 'x730' as const, dpp: 'DPP-PHA', legacy: false }
  it('PHA single trace: input, peaking and trigger', () => {
    const s = probeSet(0, 'DPP-PHA', pha)
    expect(s.dual).toBe(false)
    expect(s.traces[0]).toEqual({ name: 'Input', kind: 'input' })
    expect(s.traces[1]).toBeNull()
    expect(s.digital).toEqual(['Peaking', 'Trigger'])
  })
  it('PHA dual trace: trace 2 is the trapezoid minus its baseline', () => {
    const cfg = (1 << 11) | (3 << 12) | (2 << 14) | (5 << 20)
    const s = probeSet(cfg, 'DPP-PHA', pha)
    expect(s.traces[0]).toEqual({ name: 'Trapezoid', kind: 'trapezoid' })
    expect(s.traces[1]).toEqual({ name: 'Trapezoid − baseline', kind: 'trapezoid' })
    expect(s.digital[0]).toBe('TRG validation window')
  })
  it('the legacy x724 has Peaking at code 4', () => {
    expect(probeSet(4 << 20, 'DPP-PHA', { family: 'x724', dpp: 'DPP-PHA', legacy: true }).digital[0]).toBe('Peaking')
  })
  it('PSD dual trace: input and baseline, long gate and short gate', () => {
    const s = probeSet(1 << 11, 'DPP-PSD', { family: 'x730', dpp: 'DPP-PSD', legacy: false })
    expect(s.traces.map((t) => t?.name)).toEqual(['Input', 'Baseline'])
    expect(s.digital).toEqual(['Long gate', 'Short gate'])
  })
})

describe('digital probes drawn in lanes under the trace', () => {
  it('puts the lanes below the trace, one above the other', () => {
    const l = traceLanes(1000, 3000, 2)
    expect(l.lanes[0].top).toBeLessThan(1000)
    expect(l.lanes[1].top).toBeLessThan(l.lanes[0].base)
    expect(l.min).toBeLessThan(l.lanes[1].base)
    expect(l.max).toBeGreaterThan(3000)
  })
  it('draws a short window at least minWidth samples wide, so it is seen', () => {
    const v = new Float64Array(6000); for (let i = 3000; i < 3032; i++) v[i] = 1
    const p = gatePolygon(v, 0, 1, 60)!
    expect(Math.max(...p.x.filter((_, i) => p.y[i] === 1)) - Math.min(...p.x.filter((_, i) => p.y[i] === 1))).toBe(60)
    expect(gatePolygon(new Float64Array(10), 0, 1, 1)).toBeNull()
  })
})

describe('the numbers next to a trace', () => {
  const t724 = boardTiming('V1724', '128.78')
  it('the x724 input is 2.25 Vpp; the x730 follows its input range register', () => {
    expect(inputRangeMvOf(t724, null)).toBe(2250)
    expect(inputRangeMvOf(boardTiming('V1730'), 1)).toBe(500)
    expect(inputRangeMvOf(boardTiming('X9999'), null)).toBeNull()
  })
  it('the input: baseline, noise, pulse in LSB and mV, rise, decay against the register', () => {
    const items = traceNumbers({
      input: { baseline: 1638, baselineSd: 2.34, amplitude: 1000, clipped: 0, headroom: 14745, riseSamples: 4, decaySamples: 5000 },
      trap: null, window: null, sampleNs: 10, adcMax: 16383, rangeMv: 2250, decayNs: 40000,
    })
    const text = Object.fromEntries(items.map((i) => [i.label, i.value]))
    expect(text['Baseline']).toBe('1638 LSB (10 %)')
    expect(text['Noise']).toBe('2.3 LSB rms')
    expect(text['Pulse']).toBe('1000 LSB · 137 mV')
    expect(text['Rise 10–90 %']).toBe('40 ns')
    expect(items.find((i) => i.label === 'Decay')).toMatchObject({ value: '50 µs (set 40 µs)', warn: true })
    expect(items.filter((i) => i.warn).length).toBe(1)
  })
  it('the trapezoid: height, flat top, pole-zero and the peaking window', () => {
    const items = traceNumbers({
      input: null,
      trap: { height: 2000, flatSlopePctPerUs: 0.2, pzResidualPct: -2.5, cutOff: false, flatSamples: 40, flatTopOk: true },
      window: 0.5, sampleNs: 8, adcMax: 16383, rangeMv: null, decayNs: null,
    })
    const by = Object.fromEntries(items.map((i) => [i.label, i]))
    expect(by['Height'].value).toBe('2000 LSB')
    expect(by['Flat top'].warn).toBeFalsy()
    expect(by['Pole-zero'].warn).toBe(true)
    expect(by['Peaking on top']).toMatchObject({ value: '50 %', warn: true })
  })
})

describe('the trace settings of a channel, from its registers', () => {
  it('x730 PHA: pre-trigger, record, polarity and the energy filter in ns', () => {
    const regs: Record<number, number> = { 0x1038: 50, 0x1020: 100, 0x1080: 1 << 16, 0x105c: 50, 0x1060: 25, 0x1068: 500, 0x1028: 1 }
    const s = channelTraceSettings((a) => regs[a] ?? null, 'DPP-PHA', boardTiming('V1730'))
    expect(s).toMatchObject({ preSamples: 200, recordSamples: 800, negative: true, riseNs: 400, flatNs: 200, decayNs: 4000, rangeMv: 500 })
  })

  it('x724 PHA: the Input probe shows the signal after the inversion, so its pulses go up', () => {
    // Measured on a V1724G (AMC 128.81, 2026-12-20): with Invert Input on, the
    // Input trace has a low baseline and positive pulses.
    const s = channelTraceSettings((a) => (a === 0x1080 ? 1 << 16 : null), 'DPP-PHA', boardTiming('V1724G', '128.81'))
    expect(s).toMatchObject({ negative: true, pulsesDown: false })
    const x730 = channelTraceSettings((a) => (a === 0x1080 ? 1 << 16 : null), 'DPP-PHA', boardTiming('V1730'))
    expect(x730.pulsesDown).toBe(true)
  })
})

describe('the default view of a spectrum', () => {
  it('ends where the counts end, with a margin; empty or full spectra stay whole', async () => {
    const { occupiedUpper } = await import('@/lib/peak-fit')
    const y = new Array(32768).fill(0)
    for (let i = 600; i < 720; i++) y[i] = 100
    y[30000] = 1 // a stray count past the line does not stretch the view
    y[32767] = 400 // nor do saturated pulses in the last bin
    expect(occupiedUpper(y, 0, 32768)).toBeCloseTo(720 * 1.3, 0)
    expect(occupiedUpper(new Array(10).fill(0), 0, 10)).toBe(10)
    expect(occupiedUpper(new Array(10).fill(1), 0, 10)).toBe(10)
  })

  it('an HPGe line on a hump of scattered gammas is the first peak (Cs-137, 32 k bins)', async () => {
    const { findPeaks, binCenters } = await import('@/lib/peak-fit')
    const y = new Array(32768).fill(0)
    for (let i = 150; i < 700; i++) {
      y[i] += 400 * Math.exp(-0.5 * ((i - 430) / 160) ** 2)       // Compton continuum
      y[i] += 600 * Math.exp(-0.5 * ((i - 640) / 15) ** 2)        // small-angle scatter
      y[i] += 20000 * Math.exp(-0.5 * ((i - 662) / 0.9) ** 2)     // the line, 2 keV FWHM
    }
    const first = findPeaks(binCenters(y.length, 0, y.length), y)[0]
    expect(Math.abs(first.x - 662)).toBeLessThan(2)
  })
})
