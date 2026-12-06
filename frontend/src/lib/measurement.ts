/**
 * What a reading on the overview means: when it was measured, whether it is
 * still fresh, and which run or time span a number belongs to. No React here,
 * so the rules can be tested (tests/unit/measurement.test.ts).
 *
 * The rule the overview follows: a time shown beside a value is the time of
 * that value's sample. When only the moment the page received it is known, it
 * says "Last received". A repaint or a failed poll never moves it.
 */

import { toDate, type Moment } from '@/lib/datetime'

export interface Sample {
  value: number
  /** Milliseconds since the epoch. */
  at: number
}

/** The newest non-null point of a metric series ([[time, value], ...]), or
 *  null when the window holds no value. The series is oldest first. */
export function latestSample(series: unknown): Sample | null {
  if (!Array.isArray(series)) return null
  for (let i = series.length - 1; i >= 0; i -= 1) {
    const point = series[i]
    if (!Array.isArray(point) || point.length < 2) continue
    const value = point[1]
    if (typeof value !== 'number' || !Number.isFinite(value)) continue
    const at = toDate(point[0] as Moment)
    if (!at) continue
    return { value, at: at.getTime() }
  }
  return null
}

/** The usual spacing of the points of a series (median, ms), or null with
 *  fewer than two timed values. Used as the expected cadence of the source. */
export function seriesCadence(series: unknown): number | null {
  if (!Array.isArray(series)) return null
  const times: number[] = []
  for (const point of series) {
    if (!Array.isArray(point) || typeof point[1] !== 'number') continue
    const at = toDate(point[0] as Moment)
    if (at) times.push(at.getTime())
  }
  return medianStep(times)
}

/** Median positive difference between successive times (ms), or null. */
export function medianStep(times: number[]): number | null {
  const steps: number[] = []
  for (let i = 1; i < times.length; i += 1) {
    const d = times[i] - times[i - 1]
    if (d > 0) steps.push(d)
  }
  if (!steps.length) return null
  steps.sort((a, b) => a - b)
  return steps[Math.floor(steps.length / 2)]
}

/** The stale limit can never be shorter than this: a source that updates
 *  every second still gets a moment of grace for a slow poll. */
export const MIN_STALE_MS = 15_000

/** Before a source's cadence is known (fewer than two samples seen), a
 *  reading is not called stale this early: a slow source is not a fault. */
export const UNKNOWN_CADENCE_STALE_MS = 120_000

/**
 * How old a sample may be before it is called stale: three expected
 * intervals of the source and three polls, whichever is longer, never less
 * than MIN_STALE_MS; with the cadence not known, UNKNOWN_CADENCE_STALE_MS.
 */
export function staleLimit(cadenceMs: number | null, pollMs: number | null): number {
  const fromPoll = pollMs && pollMs > 0 ? 3 * pollMs : 0
  if (!cadenceMs || cadenceMs <= 0) return Math.max(UNKNOWN_CADENCE_STALE_MS, fromPoll)
  return Math.max(MIN_STALE_MS, 3 * cadenceMs, fromPoll)
}

export type Freshness =
  | { kind: 'none' }
  | { kind: 'fresh' | 'stale'; at: number; ageMs: number; limitMs: number; received: boolean }

/**
 * Whether a reading is fresh. `at` is the sample time; with `received` true
 * it is only the time the page got it (the source sent no time).
 */
export function freshness(
  at: number | null | undefined,
  now: number,
  opts: { cadenceMs?: number | null; pollMs?: number | null; received?: boolean } = {},
): Freshness {
  if (at === null || at === undefined || !Number.isFinite(at)) return { kind: 'none' }
  const limitMs = staleLimit(opts.cadenceMs ?? null, opts.pollMs ?? null)
  // A server clock slightly ahead of this browser: age 0, not negative.
  const ageMs = Math.max(0, now - at)
  return { kind: ageMs > limitMs ? 'stale' : 'fresh', at, ageMs, limitMs, received: Boolean(opts.received) }
}

/** "12 s", "4 min", "2 h": how long ago, short. */
export function shortAge(ms: number): string {
  const s = Math.round(ms / 1000)
  if (s < 90) return `${s} s`
  const min = Math.round(s / 60)
  if (min < 90) return `${min} min`
  const h = Math.round(min / 60)
  if (h < 48) return `${h} h`
  return `${Math.round(h / 24)} d`
}

/**
 * The line under a reading. `clock` formats the time (the installation's
 * time zone), passed in so this stays free of the display settings.
 */
export function freshnessText(f: Freshness, clock: (ms: number) => string): string {
  if (f.kind === 'none') return 'No sample yet'
  const when = clock(f.at)
  const label = f.received ? 'Last received' : 'Sample'
  if (f.kind === 'stale') return `Stale: ${label.toLowerCase()} ${when}, ${shortAge(f.ageMs)} ago`
  return `${label} ${when}`
}

// ── Recording: what was asked for and what is seen happening ───────────────

export type RecordingKind =
  | 'checking'      // the run state is not known yet
  | 'will-save'     // stopped, saving on: the next run is written
  | 'will-not-save' // stopped, saving off
  | 'writing'       // running, saving on, bytes are being written
  | 'not-writing'   // running, saving on, but nothing seen written (yet)
  | 'not-saving'    // running, saving off
  | 'tuning'        // the Tuner's acquisition: never saved

export interface Recording {
  kind: RecordingKind
  /** Short, after the words "Save raw data": what happens to raw data. */
  text: string
  /** A fault or a consequence to say in colour. */
  tone: 'ok' | 'muted' | 'warning' | 'danger'
}

/** After a start, the first file write can take a moment: until this many
 *  seconds into the run an idle writer is not reported. */
export const FIRST_WRITE_GRACE_S = 10

/**
 * Requested saving (the server's "Save to disk" flag) against observed
 * writing (the file bandwidth). Saving on with nothing written for longer
 * than FIRST_WRITE_GRACE_S is said, because "saving on" alone does not mean
 * events reach the disk.
 */
export function recordingState(s: {
  known: boolean
  running: boolean
  tuning?: boolean
  saveRequested: boolean | null
  /** Bytes per second being written, if known. */
  writeRate: number | null
  elapsedS: number
  /** Saved runs keep the coincidence file only (Coincidences page): no raw data is written. */
  coincidencesOnly?: boolean
}): Recording {
  if (!s.known || s.saveRequested === null) return { kind: 'checking', text: 'Checking', tone: 'muted' }
  if (s.running && s.tuning) return { kind: 'tuning', text: 'Tuner session, not saved', tone: 'warning' }
  if (!s.running) {
    return s.saveRequested
      ? { kind: 'will-save', text: s.coincidencesOnly ? 'Coincidences only' : 'On', tone: 'ok' }
      : { kind: 'will-not-save', text: 'Off. The next run is not saved.', tone: 'danger' }
  }
  if (!s.saveRequested) return { kind: 'not-saving', text: 'Off. This run is not saved.', tone: 'danger' }
  // The raw write rate stays at 0: the coincidence file is written instead.
  if (s.coincidencesOnly) return { kind: 'writing', text: 'Coincidences only', tone: 'ok' }
  if (s.writeRate !== null && s.writeRate > 0) {
    return { kind: 'writing', text: `Writing ${formatBytesPerSecond(s.writeRate)}`, tone: 'ok' }
  }
  if (s.elapsedS < FIRST_WRITE_GRACE_S || s.writeRate === null) {
    return { kind: 'writing', text: 'On', tone: 'ok' }
  }
  return { kind: 'not-writing', text: 'On, but nothing is written', tone: 'warning' }
}

/** 23.0 kB/s, 1.24 MB/s. */
export function formatBytesPerSecond(bytesPerSecond: number): string {
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond <= 0) return '0 kB/s'
  const kb = bytesPerSecond / 1024
  if (kb < 1000) return `${kb < 10 ? kb.toFixed(1) : kb.toFixed(0)} kB/s`
  const mb = kb / 1024
  return `${mb < 10 ? mb.toFixed(2) : mb.toFixed(1)} MB/s`
}

// ── Time basis of a run-bound number ────────────────────────────────────────

/**
 * What an ROI integral (or any run-bound count) covers. Running: the run
 * being taken, since its start. Stopped: the completed run it came from.
 */
export function runBasis(running: boolean, runNumber: number | null, lastRun: number | null): string {
  if (running) return runNumber !== null ? `Run ${runNumber}, since start` : 'This run, since start'
  return lastRun !== null ? `Run ${lastRun}, completed` : 'Last run'
}
