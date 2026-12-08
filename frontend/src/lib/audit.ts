/**
 * The audit trail (server: app/services/audit.py) — who did what, and when.
 *
 * The types and the small decisions the pages make about an entry, kept apart
 * from the requests (lib/api/audit.ts) so they can be tested on their own.
 */

export type AuditScope = 'experiment' | 'installation'

export type AuditEntry = {
  id: string
  /** Local time of the DAQ computer, with its offset from UTC. */
  at: string
  /** Seconds since 1970. */
  ts: number
  /** The account, or null for a request made without a session. */
  user: string | null
  role: string | null
  address: string
  /** The stable name of the action, e.g. "experiment.start_run". */
  action: string
  kind: string
  /** The same, as a sentence: "Started run 412". */
  summary: string
  method: string
  path: string
  /** The HTTP status the server answered with; null for the server's own events. */
  status: number | null
  run: number | null
  /** What was asked for, with secrets removed. */
  details: Record<string, unknown>
  /** What the server said when it refused. */
  message?: string
  /** Set when the request came with an API token: "token night-shift monitor". */
  via?: string
}

export type AuditPage = {
  entries: AuditEntry[]
  next_cursor: string | null
  scope: AuditScope
  kinds: string[]
}

export type AuditFilters = {
  user: string
  kind: string
  /** Day the period starts and ends on, as the date inputs give them: YYYY-MM-DD. */
  from: string
  to: string
  q: string
  refusedOnly: boolean
}

export const NO_FILTERS: AuditFilters = {
  user: '', kind: '', from: '', to: '', q: '', refusedOnly: false,
}

/** What the "kind of action" filter offers, in the order people look for them. */
export const AUDIT_KINDS: { value: string; label: string }[] = [
  { value: '', label: 'Everything' },
  { value: 'run', label: 'Runs' },
  { value: 'logbook', label: 'Logbook entries' },
  { value: 'boards', label: 'Boards' },
  { value: 'current', label: 'Beam current' },
  { value: 'calibration', label: 'Calibrations' },
  { value: 'histograms', label: 'Histograms' },
  { value: 'settings', label: 'Settings' },
  { value: 'analysis', label: 'Analysis' },
  { value: 'export', label: 'Exports and deposits' },
  { value: 'server', label: 'Server' },
]

/** The kinds only the installation's entries have. */
export const INSTALLATION_KINDS: { value: string; label: string }[] = [
  { value: '', label: 'Everything' },
  { value: 'accounts', label: 'Accounts and logins' },
  { value: 'installation', label: 'Installation settings' },
  { value: 'backup', label: 'Backups' },
  { value: 'server', label: 'Server' },
]

/**
 * The query the server understands. The period is whole days in the time of
 * the computer the page is open on, so "14 March" means that day as the reader
 * sees it — sent with the offset, so the server does not have to guess.
 */
export function auditQuery(filters: AuditFilters, extra: {
  run?: number; limit?: number; cursor?: string | null; scope?: AuditScope
} = {}): Record<string, string> {
  const query: Record<string, string> = {}
  if (filters.user.trim()) query.user = filters.user.trim()
  if (filters.kind) query.kind = filters.kind
  if (filters.q.trim()) query.q = filters.q.trim()
  if (filters.refusedOnly) query.refused = '1'
  const since = dayBoundary(filters.from, false)
  const until = dayBoundary(filters.to, true)
  if (since) query.since = since
  if (until) query.until = until
  if (extra.run !== undefined) query.run = String(extra.run)
  if (extra.limit !== undefined) query.limit = String(extra.limit)
  if (extra.cursor) query.cursor = extra.cursor
  if (extra.scope && extra.scope !== 'experiment') query.scope = extra.scope
  return query
}

/** The first or the last second of a day, as ISO 8601 with the local offset. */
export function dayBoundary(day: string, end: boolean): string | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day.trim())
  if (!match) return null
  const [year, month, date] = [Number(match[1]), Number(match[2]), Number(match[3])]
  const moment = end ? new Date(year, month - 1, date, 23, 59, 59)
                     : new Date(year, month - 1, date, 0, 0, 0)
  // 31 February rolls over into March: not a day anyone meant.
  if (Number.isNaN(moment.getTime()) || moment.getMonth() !== month - 1) return null
  return withOffset(moment)
}

function withOffset(moment: Date): string {
  const two = (n: number) => String(Math.trunc(Math.abs(n))).padStart(2, '0')
  const minutes = -moment.getTimezoneOffset()
  const sign = minutes >= 0 ? '+' : '-'
  return `${moment.getFullYear()}-${two(moment.getMonth() + 1)}-${two(moment.getDate())}`
    + `T${two(moment.getHours())}:${two(moment.getMinutes())}:${two(moment.getSeconds())}`
    + `${sign}${two(minutes / 60)}:${two(minutes % 60)}`
}

/** The period is the wrong way round: say so instead of asking the server. */
export function periodProblem(filters: AuditFilters): string | null {
  for (const [day, name] of [[filters.from, 'from'], [filters.to, 'to']] as const) {
    if (day.trim() && !dayBoundary(day, false)) return `The "${name}" day is not a date.`
  }
  if (filters.from && filters.to && filters.from > filters.to) {
    return 'The period ends before it starts.'
  }
  return null
}

/** Whether the server did not do what was asked. */
export function wasRefused(entry: Pick<AuditEntry, 'status'>): boolean {
  return entry.status !== null && entry.status >= 400
}

/**
 * The word for an outcome that was not "done". Nothing for a success: the
 * list marks the exceptions, so a refusal stands out in a night of entries.
 */
export function outcomeLabel(entry: Pick<AuditEntry, 'status'>): string | null {
  const status = entry.status
  if (status === null || status < 400) return null
  if (status === 401) return 'not logged in'
  if (status === 403) return 'not allowed'
  if (status === 409) return 'refused'
  if (status === 429) return 'too many attempts'
  if (status >= 500) return 'failed'
  return 'not accepted'
}

/** Who to show: the account, or what an entry without one was. */
export function whoLabel(entry: Pick<AuditEntry, 'user' | 'action' | 'via'>): string {
  // A script's request is its account's, and says which token it used.
  if (entry.user) return entry.via ? `${entry.user} via ${entry.via}` : entry.user
  return entry.action.startsWith('server.') ? 'the server' : 'nobody logged in'
}

/** The details as text a person can read, or null when there are none. */
export function detailsText(entry: Pick<AuditEntry, 'details'>): string | null {
  const details = entry.details
  if (!details || Object.keys(details).length === 0) return null
  try {
    return JSON.stringify(details, null, 2)
  } catch {
    return null
  }
}

/** The file name a download was given, from its Content-Disposition. */
export function downloadName(disposition: string | undefined | null, fallback: string): string {
  const match = /filename="?([^";]+)"?/i.exec(disposition ?? '')
  // Only a plain name: never a path the server (or a proxy) might have put there.
  const name = match?.[1]?.trim() ?? ''
  return /^[A-Za-z0-9._-]+$/.test(name) ? name : fallback
}
