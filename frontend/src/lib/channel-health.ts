/**
 * Whether each channel of the acquisition looks right, for the Channel rates
 * page: the rules that colour a cell, the one word a row gives as its reason,
 * and the one status line for the whole DAQ. Kept free of React so the rules
 * can be tested.
 */
import { formatHz } from '@/lib/format-rate'
import { byteRateUnit } from '@/lib/chart-format'

// ── Thresholds ───────────────────────────────────────────────────────────────

/** A channel that has counted nothing for this long, while others count, is dead:
 *  shorter gaps happen on a quiet source between two samples. */
export const DEAD_AFTER_S = 10

/** "Falling" compares the mean of this last stretch of the run with the run
 *  average: one sample of a slow channel is too noisy to compare. */
export const RECENT_S = 10

/** A rate below this fraction of its run average is falling (a target burning
 *  through, a detector losing bias, a beam drifting off). */
export const FALL_FRACTION = 0.5

/** Not before the run has gone this long: the run average is the recent rate
 *  until then. */
export const MIN_RUN_FOR_FALL_S = 60

/** A run average below this is too few counts to call a drop. */
export const MIN_RATE_FOR_FALL_HZ = 1

/** Pile-ups above this fraction of the events: the shaping is too long for
 *  the rate, or the rate too high for the detector. */
export const PILEUP_LIMIT = 0.10

/** Saturations above this fraction of the events: the gain or the range is too
 *  high for part of the spectrum. */
export const SATURATION_LIMIT = 0.01

/** Any lost event is reported: the board's buffer filled faster than it was read. */
export const LOST_LIMIT = 0

// ── Types ────────────────────────────────────────────────────────────────────

/** Rates of one channel, Hz. */
export interface Rates { events: number; pileups: number; lost: number; saturations: number }

export type Problem = 'dead' | 'falling' | 'lost' | 'pileup' | 'saturated'
export type Tone = 'ok' | 'warning' | 'error' | 'idle'

/** In the order they are reported: the first one is the row's word. */
const ORDER: Problem[] = ['dead', 'falling', 'lost', 'pileup', 'saturated']

export const PROBLEM_WORD: Record<Problem, string> = {
  dead: 'dead', falling: 'falling', lost: 'lost', pileup: 'pile-up', saturated: 'saturated',
}

export interface ChannelInput {
  /** The live rates (running) or the run averages (stopped). */
  rates: Rates | null
  /** Run average of the event rate, Hz. */
  averageEvents: number | null
  /** Mean event rate over the last RECENT_S, Hz. */
  recentEvents: number | null
  /** Seconds since the channel last counted an event (null: no history). */
  silentS: number | null
  /** Seconds of run covered by the history. */
  runS: number
}

/** A part of a whole, or null when there is no whole. */
export function fraction(part: number, whole: number): number | null {
  return whole > 0 && Number.isFinite(part) ? part / whole : null
}

/**
 * What is wrong with one channel, most serious first. `running` false: the
 * numbers are a finished run's averages, so only the ratios are judged.
 * `othersCount`: another channel counts, so a silent one is not just a
 * source that is off.
 */
export function channelProblems(c: ChannelInput, ctx: { running: boolean; othersCount: boolean }): Problem[] {
  const found = new Set<Problem>()
  const r = c.rates
  if (ctx.running && ctx.othersCount && (r?.events ?? 0) === 0 && c.silentS !== null && c.silentS >= DEAD_AFTER_S) {
    found.add('dead')
  }
  if (ctx.running && !found.has('dead') && c.runS >= MIN_RUN_FOR_FALL_S
      && c.averageEvents !== null && c.averageEvents >= MIN_RATE_FOR_FALL_HZ
      && c.recentEvents !== null && c.recentEvents < FALL_FRACTION * c.averageEvents) {
    found.add('falling')
  }
  if (r) {
    if (r.lost > LOST_LIMIT) found.add('lost')
    if ((fraction(r.pileups, r.events) ?? 0) > PILEUP_LIMIT) found.add('pileup')
    if ((fraction(r.saturations, r.events) ?? 0) > SATURATION_LIMIT) found.add('saturated')
  }
  return ORDER.filter((p) => found.has(p))
}

/** What a person hides when they hide a channel's warning for a while. */
export function channelHideKey(board: string | number, channel: number, problem: Problem): string {
  return `channel:${String(board).replace(/[^A-Za-z0-9_.\-]/g, '_')}:${channel}:${problem}`
}

export function toneOf(problems: Problem[]): Tone {
  if (problems.includes('dead')) return 'error'
  return problems.length ? 'warning' : 'ok'
}

/** "12 %", "0.4 %", "0 %"; "—" without a whole. */
export function formatPercent(f: number | null): string {
  if (f === null || !Number.isFinite(f)) return '—'
  const p = f * 100
  if (p === 0) return '0 %'
  return `${p >= 10 ? p.toFixed(0) : p >= 1 ? p.toFixed(1) : p.toFixed(2)} %`
}

/** "40 s", "3 min". */
function duration(s: number): string {
  return s < 120 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`
}

/** The problem in a few words, for the status line: "no events for 40 s". */
export function problemText(p: Problem, c: ChannelInput): string {
  const r = c.rates
  switch (p) {
    case 'dead': return `no events for ${duration(c.silentS ?? 0)}`
    case 'falling': return `${formatPercent(fraction(c.recentEvents ?? 0, c.averageEvents ?? 0))} of its average`
    case 'lost': return `${formatHz(r?.lost ?? 0)} lost`
    case 'pileup': return `${formatPercent(fraction(r?.pileups ?? 0, r?.events ?? 0))} pile-up`
    case 'saturated': return `${formatPercent(fraction(r?.saturations ?? 0, r?.events ?? 0))} saturated`
  }
}

// ── From the run's history ───────────────────────────────────────────────────

export interface Sample { t: number; v: number }

/** Seconds from the last sample back to the last one that counted (to the
 *  first sample when none did); null without samples. */
export function silentSeconds(series: Sample[]): number | null {
  if (!series.length) return null
  const end = series[series.length - 1].t
  for (let i = series.length - 1; i >= 0; i--) {
    if (series[i].v > 0) return end - series[i].t
  }
  return end - series[0].t
}

export function mean(series: Sample[]): number | null {
  return series.length ? series.reduce((s, p) => s + p.v, 0) / series.length : null
}

/** Mean of the samples in the last `seconds` of the series. */
export function recentMean(series: Sample[], seconds: number): number | null {
  if (!series.length) return null
  const from = series[series.length - 1].t - seconds
  return mean(series.filter((p) => p.t > from))
}

/** Bytes written, from byte rates sampled at times t (each rate held until the
 *  next sample; the first sample counts from the run start, t = 0). */
export function bytesWritten(series: Sample[]): number {
  let total = 0, prev = 0
  for (const p of series) {
    total += Math.max(0, p.t - prev) * p.v
    prev = p.t
  }
  return total
}

/** A data rate, scaled to whatever it is, including 0 B/s. */
export function formatByteRate(bytesPerSecond: number): string {
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond < 0) return '—'
  const { scale, unit } = byteRateUnit(bytesPerSecond)
  const scaled = bytesPerSecond * scale
  return `${scaled.toFixed(scaled >= 100 || unit === 'B/s' ? 0 : scaled >= 10 ? 1 : 2)} ${unit}`
}

/** An amount of data: "12.3 MB". */
export function formatBytes(bytes: number): string {
  return formatByteRate(bytes).replace('/s', '')
}

// ── The status line ──────────────────────────────────────────────────────────

export interface ChannelVerdict { label: string; problems: Problem[]; input: ChannelInput }

/** At most this many problems are named; the rest are counted. */
export const NAMED_PROBLEMS = 3

/**
 * The line that answers "is it fine?": problems first, the worst first
 * ("ch 1: no events for 40 s · ch 0: 12 % pile-up"), or "All 2 channels OK ·
 * 1.55 kHz · writing 24 kB/s". Failed boards come before any channel.
 */
export function statusLine(a: {
  channels: ChannelVerdict[]
  failedBoards: string[]
  totalHz: number | null
  writeBps: number | null
  running: boolean
  /** Between runs, which run the numbers are of: "Run 1, completed". */
  lastRun?: string
}): { tone: Tone; text: string } {
  const named: { tone: Tone; text: string }[] = a.failedBoards.map((b) => ({ tone: 'error' as Tone, text: `${b}: board failure` }))
  const bad = a.channels.filter((c) => c.problems.length)
  // Worst first: dead before the rest, then in channel order.
  bad.sort((x, y) => (toneOf(y.problems) === 'error' ? 1 : 0) - (toneOf(x.problems) === 'error' ? 1 : 0))
  for (const c of bad) named.push({ tone: toneOf(c.problems), text: `${c.label}: ${problemText(c.problems[0], c.input)}` })
  const rate = a.totalHz === null ? null : a.running ? formatHz(a.totalHz) : `${formatHz(a.totalHz)} average`
  if (named.length) {
    const shown = named.slice(0, NAMED_PROBLEMS).map((n) => n.text)
    if (named.length > NAMED_PROBLEMS) shown.push(`${named.length - NAMED_PROBLEMS} more`)
    if (!a.running && a.lastRun) shown.unshift(a.lastRun)
    return { tone: named.some((n) => n.tone === 'error') ? 'error' : 'warning', text: shown.join(' · ') }
  }
  if (!a.running) return { tone: 'idle', text: [a.lastRun ?? 'No run yet', rate].filter(Boolean).join(' · ') }
  const n = a.channels.length
  const parts = [n === 1 ? 'The channel is OK' : `All ${n} channels OK`]
  if (rate) parts.push(rate)
  if (a.writeBps) parts.push(`writing ${formatByteRate(a.writeBps)}`)
  return { tone: 'ok', text: parts.join(' · ') }
}
