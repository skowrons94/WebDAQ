import { formatDateTime } from '@/lib/datetime'

/**
 * What a row of the run list is, read from the server's data rather than from
 * what this browser happened to see: Recent runs, the Logbook, the run bar and
 * the overwrite question at Start all use it, so they agree.
 *
 * A row with no end time is either the run being taken, or a run that never
 * ended: it saved nothing (no data/run<N>/, so its number is used again), or
 * the server went down before it was stopped.
 */

export interface RunRowLike {
  run_number: number
  start_time?: string | null
  end_time?: string | null
  /** data/run<N>/ exists (sent by the server since round 3; undefined before). */
  has_data?: boolean
}

export type RunRowState = 'finished' | 'live' | 'not-saved' | 'unfinished'

export interface RunNow {
  isRunning: boolean
  /** The server's run number: the running run's, or the next run's when stopped. */
  runNumber: number | null
  saving?: boolean | null
}

export function runRowState(row: RunRowLike, now: RunNow): RunRowState {
  if (row.end_time) return 'finished'
  if (now.isRunning && now.saving !== false && row.run_number === now.runNumber) return 'live'
  if (row.has_data === false) return 'not-saved'
  return 'unfinished'
}

/** The words for a row that did not end normally, or null for a finished or live run. */
export function runRowNote(row: RunRowLike, now: RunNow): string | null {
  const state = runRowState(row, now)
  if (state === 'not-saved') {
    return row.run_number === now.runNumber ? 'Not saved – number reused' : 'Not saved'
  }
  if (state === 'unfinished') return 'Never stopped properly'
  return null
}

/**
 * One date format for runs everywhere: "2026-10-22 09:45". The Logbook used
 * the browser's date ("10/22/2026") and Recent runs its short form
 * ("10/22/26, 9:45 AM"); a lab with people from several countries reads the
 * ISO order without guessing which number is the month. The installation can
 * choose another order and one time zone for everybody (lib/datetime).
 */
export function formatRunDate(iso: string | null | undefined): string {
  return formatDateTime(iso, { browser: 'iso' })
}

/** A signed number with a real minus sign ("−0.31", not "-0.31"). */
export function signed(value: number, decimals: number, plus = true): string {
  const text = Math.abs(value).toFixed(decimals)
  if (Number(text) === 0) return text
  return value < 0 ? `−${text}` : plus ? `+${text}` : text
}

/** The address of one run's page. */
export const runHref = (runNumber: number | string): string =>
  `/logbook/run?n=${encodeURIComponent(String(runNumber))}`

const started = (row: RunRowLike): number => {
  const t = row.start_time ? Date.parse(row.start_time) : NaN
  return Number.isFinite(t) ? t : -Infinity
}

/** The most recently started first: a run number set back (run 4 after run
 *  50) is still the latest run. Same start, or none: the higher number first. */
export function latestFirst<T extends RunRowLike>(rows: T[]): T[] {
  return [...rows].sort((a, b) => (started(b) - started(a)) || (b.run_number - a.run_number))
}

/** The latest finished run (a run in progress has no end time yet), or null. */
export function lastFinishedRun<T extends RunRowLike>(rows: T[]): T | null {
  return latestFirst(rows.filter((run) => run.start_time && run.end_time))[0] ?? null
}
