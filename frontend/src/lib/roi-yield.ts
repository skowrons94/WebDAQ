/**
 * The yield of a ROI (counts per µC of beam charge) and whether it is moving.
 *
 * Counts in a peak against the charge on target are a straight line through
 * the origin while target and beam are stable; its slope is the yield. A
 * degrading target, a beam that moved or a change in dead time bends the
 * line. The server samples the cumulative counts and charge every 10 s
 * (server/app/services/roi_history.py); this works on those samples.
 */

import api from './api'

export interface RoiHistoryColumn {
  label: string
  histogramId: string | null
  roiId: string | null
  low: number | null
  high: number | null
  includePileup: boolean
  includeSaturated: boolean
  active: boolean
  recorded: [number, number | null][]
  color: string | null
}

export interface RoiHistory {
  run_number: number | null
  start_time: string | null
  running: boolean
  interval_s: number
  charge_known: boolean
  columns: RoiHistoryColumn[]
  /** [time since the run started in s, charge in µC or null, counts per column or null] */
  points: (number | null)[][]
}

export const getRoiHistory = (run?: number) =>
  api.get('/histograms/roi_history', { params: run === undefined ? {} : { run } })
    .then((res) => res.data as RoiHistory)

/** How many of the latest samples the trend looks at: one minute at the 10 s sampling. */
export const TREND_SAMPLES = 6
/**
 * A trend is shown only when the latest samples' yield departs from the yield
 * before them by more than TREND_SIGMA standard deviations (Poisson on the
 * counts of both parts) AND by at least TREND_MIN_FRACTION. The first keeps
 * counting noise from raising a mark, the second keeps a long, high-statistics
 * run from marking a change too small to matter on shift.
 */
export const TREND_SIGMA = 3
export const TREND_MIN_FRACTION = 0.05

export interface XY { x: number; y: number }

/** The (x, y) pairs of one column: x is the charge (µC) or the time (s). */
export function columnSeries(history: RoiHistory, column: number, by: 'charge' | 'time'): XY[] {
  const out: XY[] = []
  // Against charge, counts taken while the charge did not move (the current
  // monitor was down) are left out: they have no charge to divide by.
  let dropped = 0
  let prev: { x: number; y: number } | null = null
  for (const p of history.points) {
    const y = p[2 + column]
    const x = by === 'charge' ? p[1] : p[0]
    if (x === null || x === undefined || y === null || y === undefined) continue
    if (by === 'charge' && prev && !(x > prev.x) && y > prev.y) dropped += y - prev.y
    prev = { x, y }
    out.push({ x, y: y - dropped })
  }
  return out
}

export interface Slope { slope: number; sigma: number }

/**
 * The straight line through the origin for cumulative counts y against a
 * cumulative x (charge or time).
 *
 * The samples are not independent points: each holds all the counts before
 * it. The increments are (Poisson counts in each interval), and the maximum
 * likelihood slope of counts ∝ x over independent Poisson increments is the
 * total counts over the total x, with the standard deviation √N / x. A least
 * squares fit through the cumulative points would weight the early points
 * many times over and quote an uncertainty far too small.
 */
export function slopeThroughOrigin(series: XY[]): Slope | null {
  const last = series[series.length - 1]
  if (!last || !(last.x > 0) || !(last.y >= 0)) return null
  return { slope: last.y / last.x, sigma: Math.sqrt(last.y) / last.x }
}

export interface Trend {
  /** Recent yield over the earlier yield, minus one: -0.12 is 12 % lower. */
  change: number
  /** The departure in standard deviations. */
  z: number
}

/**
 * The yield of the latest TREND_SAMPLES samples against the yield before
 * them; null when it does not depart by more than the tolerance, or when
 * there is too little to tell (no beam in the window, too few samples).
 */
export function yieldTrend(series: XY[], samples = TREND_SAMPLES): Trend | null {
  if (series.length < samples + 2) return null
  const last = series[series.length - 1]
  const cut = series[series.length - 1 - samples]
  const earlierCounts = cut.y
  const earlierCharge = cut.x
  const dq = last.x - cut.x
  const dn = last.y - cut.y
  if (!(earlierCharge > 0) || !(earlierCounts > 0) || !(dq > 0) || dn < 0) return null
  const earlier = earlierCounts / earlierCharge
  // Expected in the window if nothing changed, and its variance: Poisson on
  // the window's counts and the uncertainty of the earlier yield.
  const expected = earlier * dq
  const variance = expected + dq * dq * earlierCounts / (earlierCharge * earlierCharge)
  if (!(expected > 0) || !(variance > 0)) return null
  const z = (dn - expected) / Math.sqrt(variance)
  const change = dn / expected - 1
  if (Math.abs(z) < TREND_SIGMA || Math.abs(change) < TREND_MIN_FRACTION) return null
  return { change, z }
}

/** The column of the history that is a table row's ROI now (a ROI changed mid-run has several). */
export function columnFor(history: RoiHistory | null, histogramId: string, roiId: string): number {
  if (!history) return -1
  let found = -1
  history.columns.forEach((c, i) => {
    if (c.histogramId === histogramId && c.roiId === roiId) {
      if (found < 0 || c.active || !history.columns[found].active) found = i
    }
  })
  return found
}

/** A yield with three significant figures: "12.3", "0.0456", "1230". */
export function formatYield(value: number): string {
  if (!Number.isFinite(value)) return '—'
  if (value === 0) return '0'
  const digits = Math.max(0, 2 - Math.floor(Math.log10(Math.abs(value))))
  return value.toFixed(Math.min(digits, 6))
}

/** The time axis unit for a run of this length. */
export function timeUnit(maxSeconds: number): { scale: number; unit: string } {
  if (maxSeconds >= 3 * 3600) return { scale: 1 / 3600, unit: 'h' }
  if (maxSeconds >= 300) return { scale: 1 / 60, unit: 'min' }
  return { scale: 1, unit: 's' }
}

export interface YieldBin { x: number; y: number; err: number }

/**
 * The yield in charge bins: counts over charge between successive bin edges
 * of the cumulative series, with its Poisson error √Δn/Δq, at the bin's
 * middle charge. Equal-charge bins (about `bins` of them, on sample
 * boundaries), so every point has the same exposure; a flat row of points is
 * a stable yield, a slope is a target or beam that changes.
 */
export function yieldBins(series: XY[], bins = 20): YieldBin[] {
  const last = series[series.length - 1]
  if (series.length < 2 || !last || !(last.x > 0)) return []
  const step = last.x / bins
  const out: YieldBin[] = []
  let from = { x: 0, y: 0 }
  for (const p of series) {
    const dq = p.x - from.x
    if (dq < step && p !== last) continue
    if (dq > 0) {
      const dn = Math.max(0, p.y - from.y)
      out.push({ x: from.x + dq / 2, y: dn / dq, err: Math.sqrt(dn) / dq })
    }
    from = p
  }
  return out
}
