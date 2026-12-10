import { describe, expect, it } from 'vitest'

import {
  TREND_SAMPLES, columnFor, columnSeries, formatYield, slopeThroughOrigin, timeUnit, yieldBins, yieldTrend,
  type RoiHistory, type XY,
} from '@/lib/roi-yield'

/** Cumulative counts at a yield per µC, sampled every 10 s at 2 µC per sample, exact (no noise). */
function run(yields: number[], start: XY = { x: 0, y: 0 }): XY[] {
  const out: XY[] = []
  let { x, y } = start
  for (const k of yields) {
    x += 2
    y += k * 2
    out.push({ x, y })
  }
  return out
}

/** A deterministic stand-in for Poisson noise of about √n. */
function noisy(series: XY[]): XY[] {
  let y = 0
  let prev = 0
  return series.map((p, i) => {
    const step = p.y - prev
    prev = p.y
    y += step + (i % 2 ? 1 : -1) * Math.sqrt(step)
    return { x: p.x, y: Math.round(y) }
  })
}

const history: RoiHistory = {
  run_number: 3, start_time: null, running: true, interval_s: 10, charge_known: true,
  columns: [
    { label: 'Ge / A', histogramId: 'h', roiId: 'a', low: 1, high: 2, includePileup: true, includeSaturated: true,
      active: false, recorded: [[10, 20]], color: null },
    { label: 'Ge / A (2)', histogramId: 'h', roiId: 'a', low: 1, high: 3, includePileup: true, includeSaturated: true,
      active: true, recorded: [[20, null]], color: '#f00' },
    { label: 'Ge / B', histogramId: 'h', roiId: 'b', low: 5, high: 6, includePileup: true, includeSaturated: true,
      active: true, recorded: [[10, null]], color: null },
  ],
  points: [[10, 2, 5, null, 1], [20, null, null, 9, 2], [30, 6, null, 15, 3]],
}

describe('the line through the origin', () => {
  it('has the total counts over the total charge as slope, √N/Q as uncertainty', () => {
    const s = slopeThroughOrigin([{ x: 1, y: 90 }, { x: 4, y: 400 }])!
    expect(s.slope).toBe(100)
    expect(s.sigma).toBe(5)
  })
  it('is none before any charge', () => {
    expect(slopeThroughOrigin([])).toBeNull()
    expect(slopeThroughOrigin([{ x: 0, y: 3 }])).toBeNull()
  })
})

describe('the trend mark', () => {
  it('stays away while the yield is steady, noise included', () => {
    expect(yieldTrend(run(Array(40).fill(50)))).toBeNull()
    expect(yieldTrend(noisy(run(Array(40).fill(50))))).toBeNull()
  })

  it('shows a target degrading: the counts slope drops', () => {
    // 30 samples at 50 counts/µC, then the target loses a fifth.
    const series = noisy(run([...Array(30).fill(50), ...Array(TREND_SAMPLES).fill(40)]))
    const trend = yieldTrend(series)!
    expect(trend).not.toBeNull()
    expect(trend.change).toBeLessThan(-0.15)
    expect(trend.change).toBeGreaterThan(-0.25)
    expect(trend.z).toBeLessThan(-3)
  })

  it('shows a rise too', () => {
    expect(yieldTrend(run([...Array(30).fill(50), ...Array(TREND_SAMPLES).fill(60)]))!.change).toBeCloseTo(0.2, 2)
  })

  it('is not raised by a significant but small change', () => {
    // 3 % lower on very high statistics: many sigma, under the 5 % floor.
    expect(yieldTrend(run([...Array(30).fill(1e5), ...Array(TREND_SAMPLES).fill(0.97e5)]))).toBeNull()
  })

  it('is not raised by a large but insignificant change on few counts', () => {
    expect(yieldTrend(run([...Array(30).fill(0.5), ...Array(TREND_SAMPLES).fill(0.3)]))).toBeNull()
  })

  it('says nothing without beam in the window or with too few samples', () => {
    const steady = run(Array(30).fill(50))
    const last = steady[steady.length - 1]
    const beamOff = [...steady, ...Array(TREND_SAMPLES).fill({ x: last.x, y: last.y + 3 })]
    expect(yieldTrend(beamOff)).toBeNull()
    expect(yieldTrend(run(Array(TREND_SAMPLES).fill(50)))).toBeNull()
  })
})

describe('reading the history', () => {
  it('picks the column a ROI has now', () => {
    expect(columnFor(history, 'h', 'a')).toBe(1)
    expect(columnFor(history, 'h', 'b')).toBe(2)
    expect(columnFor(history, 'h', 'x')).toBe(-1)
    expect(columnFor(null, 'h', 'a')).toBe(-1)
  })
  it('pairs counts with charge or time, skipping the gaps', () => {
    expect(columnSeries(history, 1, 'charge')).toEqual([{ x: 6, y: 15 }])
    expect(columnSeries(history, 1, 'time')).toEqual([{ x: 20, y: 9 }, { x: 30, y: 15 }])
  })
  it('leaves out counts taken while the charge stood still (monitor down)', () => {
    const h: RoiHistory = { ...history, points: [[0, 10, 100], [10, 20, 200], [20, 20, 400], [30, 30, 500]] }
    const s = columnSeries(h, 0, 'charge')
    expect(s).toEqual([{ x: 10, y: 100 }, { x: 20, y: 200 }, { x: 20, y: 200 }, { x: 30, y: 300 }])
    expect(slopeThroughOrigin(s)!.slope).toBeCloseTo(10)
  })
})

describe('formatting', () => {
  it('writes three significant figures', () => {
    expect(formatYield(12.345)).toBe('12.3')
    expect(formatYield(0.045678)).toBe('0.0457')
    expect(formatYield(1234.5)).toBe('1235')
    expect(formatYield(0)).toBe('0')
  })
  it('chooses the time unit from the run length', () => {
    expect(timeUnit(120).unit).toBe('s')
    expect(timeUnit(1800).unit).toBe('min')
    expect(timeUnit(4 * 3600).unit).toBe('h')
  })
})

describe('yieldBins', () => {
  it('gives the yield per equal-charge bin with its Poisson error', () => {
    // 10 counts per µC for the first 10 µC, then 5 per µC: a target that degrades.
    const series = Array.from({ length: 21 }, (_, i) => ({ x: i, y: i <= 10 ? 10 * i : 100 + 5 * (i - 10) }))
    const bins = yieldBins(series, 4)
    expect(bins.map((b) => b.y)).toEqual([10, 10, 5, 5])
    expect(bins[0].x).toBe(2.5)
    expect(bins[0].err).toBeCloseTo(Math.sqrt(50) / 5)
  })
  it('is empty without charge', () => {
    expect(yieldBins([{ x: 0, y: 0 }, { x: 0, y: 4 }])).toEqual([])
    expect(yieldBins([])).toEqual([])
  })
})
