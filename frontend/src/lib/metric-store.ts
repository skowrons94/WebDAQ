/**
 * Where rates and trends are kept: WebDAQ's own store, or a Graphite server
 * (server/app/services/metrics.py). The words the pages use for either, and
 * the small rules they share, kept apart from the pages so they can be tested.
 */

export type MetricBackend = 'builtin' | 'graphite'

/** What /stats/connection answers. `backend` and `label` are missing from a
 *  server older than the built-in store, which only knew Graphite. */
export interface MetricConnection {
  reachable: boolean
  error: string
  /** The built-in store opens but receives no rates (its port is taken). */
  receiving_error?: string
  /** False for a warning (a run sending no rates for a minute): not "down". */
  receiving_severe?: boolean
  backend?: MetricBackend
  label?: string
  host?: string | null
  port?: number | null
}

export interface Retention {
  raw_days: number
  minute_days: number
  ten_minute_days: number
}

export type RetentionLimits = Record<keyof Retention, [number, number]>

export const DEFAULT_RETENTION: Retention = { raw_days: 3, minute_days: 90, ten_minute_days: 1825 }
export const DEFAULT_RETENTION_LIMITS: RetentionLimits = {
  raw_days: [1, 366], minute_days: [2, 3660], ten_minute_days: [3, 36600],
}

/** How the page names the place the metrics come from. */
export function sourceName(connection: MetricConnection | null, graphiteHost: string, graphitePort: string | number): string {
  if (connection?.backend === 'builtin') return 'Built-in store'
  return connection?.label || `${graphiteHost}:${graphitePort}`
}

/** The light at the top of the Stats page: its state, the words next to it
 *  and the longer sentence shown on hover. */
export function connectionLight(connection: MetricConnection | null, graphiteHost: string, graphitePort: string | number):
  { state: 'checking' | 'ok' | 'down'; text: string; title: string } {
  const builtin = connection?.backend === 'builtin'
  if (connection === null) {
    return { state: 'checking', text: 'Checking…', title: 'Checking…' }
  }
  if (connection.reachable && builtin && connection.receiving_error && connection.receiving_severe !== false) {
    return { state: 'down', text: 'Not receiving rates', title: connection.receiving_error }
  }
  if (connection.reachable) {
    return builtin
      ? { state: 'ok', text: 'Built-in store', title: 'metrics.db in the experiment directory' }
      : { state: 'ok', text: `${graphiteHost} connected`, title: `Graphite at ${graphiteHost}:${graphitePort}` }
  }
  return builtin
    ? { state: 'down', text: 'Built-in store not readable', title: connection.error || 'Built-in store not readable' }
    : { state: 'down', text: `${graphiteHost} not answering`, title: connection.error || 'Graphite not answering' }
}

/**
 * A failed metric request as one calm sentence, or null when the failure is
 * not about the metrics at all (and the caller's own message fits better).
 *
 * The server answers 503 with reason "unreachable" when the Graphite server
 * (or the store's file) does not answer, 400 "bad_request" for a time window
 * or a name it cannot use, 502 "bad_answer" when something other than
 * Graphite answered at its address.
 */
export function metricFailure(error: unknown): string | null {
  const response = (error as { response?: { status?: number; data?: { reason?: string; message?: string; error?: string; backend?: string } } })?.response
  if (!response) return null
  const { reason, message, error: said, backend } = response.data ?? {}
  if (reason === 'unreachable' || response.status === 503) {
    return message || said || (backend === 'builtin'
      ? 'Built-in store not readable.'
      : 'Metric server not answering.')
  }
  if (reason === 'bad_answer' || response.status === 502) {
    return message || 'The Graphite address answers, but not Graphite.'
  }
  if (reason === 'bad_request') return message || said || 'Request refused.'
  return null
}

/** True when a failed request means "the place the metrics are kept is down". */
export function isUnreachable(error: unknown): boolean {
  const response = (error as { response?: { status?: number; data?: { reason?: string } } })?.response
  return response?.data?.reason === 'unreachable' || response?.status === 503
}

/** What is wrong with a retention the administrator typed, or null. The
 *  server checks the same; this is to say it before Save. */
export function retentionProblem(retention: Record<keyof Retention, number>, limits: RetentionLimits = DEFAULT_RETENTION_LIMITS): string | null {
  const labels: Record<keyof Retention, string> = {
    raw_days: 'Full resolution', minute_days: 'One-minute averages', ten_minute_days: 'Ten-minute averages',
  }
  for (const key of Object.keys(labels) as (keyof Retention)[]) {
    const value = retention[key]
    const [low, high] = limits[key]
    if (!Number.isInteger(value)) return `${labels[key]}: a whole number of days.`
    if (value < low || value > high) return `${labels[key]}: from ${low} to ${high} days.`
  }
  if (!(retention.raw_days < retention.minute_days && retention.minute_days < retention.ten_minute_days)) {
    return 'Each coarser level must be kept longer than the finer one.'
  }
  return null
}

/** "3 days", "90 days", "5 years". */
export function daysText(days: number): string {
  if (days >= 730 && days % 365 === 0) return `${days / 365} years`
  return days === 1 ? '1 day' : `${days} days`
}

/**
 * Roughly how large metrics.db becomes once every level is full, for a number
 * of metrics each written once a second. From the bytes one stored value
 * takes, measured on the server (doc/metrics.md): 27 when it has decimals,
 * fewer for whole numbers. The larger figure, so the estimate is an upper one.
 */
export function estimateStoreBytes(retention: Retention, metrics: number, bytesPerPoint = 27): number {
  const points = metrics * (retention.raw_days * 86400 + retention.minute_days * 1440 + retention.ten_minute_days * 144)
  return Math.round(points * bytesPerPoint)
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`
}

// Names a dashboard card could be given before metrics were chosen by path:
// three readings of one accelerator, each with a server route of its own. A
// card that still carries one (they are kept in the browser) is read through
// the generic route under the path that name stood for, so the pages call
// nothing that belongs to one laboratory.
const OLD_CARD_NAMES: Record<string, string> = {
  terminal_voltage: 'accelerator.terminal_voltage',
  extraction_voltage: 'accelerator.extraction_voltage',
  column_current: 'accelerator.upcharge_current',
}

/**
 * The route a dashboard card reads its series from: the generic
 * /stats/metric/<path>, which works for any experiment and either back-end.
 */
export function seriesRoute(name: string): string {
  const cleaned = name.trim().replace(/^\/+|\/+$/g, '').replace(/^metric\//, '')
  return `/stats/metric/${OLD_CARD_NAMES[cleaned] ?? cleaned}`
}
