/**
 * The System page: what the DAQ server's diagnostics say
 * (server/app/services/diagnostics.py), and the small decisions the pages make
 * about them — which badge a status gets, what the header says, how a log
 * line's times read. Pure functions, tested in tests/unit/diagnostics.test.ts.
 */

export type DiagnosticStatus = 'ok' | 'warn' | 'bad' | 'unknown'

export type DiagnosticAction = {
  /** The recovery action's name (POST /recovery/actions/<name>). */
  name: string
  label: string
  description: string
  enabled: boolean
  blocked_reason: string
}

export type LogGroup = {
  level: 'WARNING' | 'ERROR' | 'CRITICAL'
  source: string
  count: number
  first: string | null
  last: string | null
  message: string
}

export type DiagnosticItem = {
  id: string
  group: string
  title: string
  status: DiagnosticStatus
  summary: string
  /** One sentence on what to do; empty when there is nothing to do. */
  advice: string
  details: Record<string, string | number | null>
  /** Paths and addresses: sent to administrators only. */
  admin: Record<string, string | number | null>
  action: DiagnosticAction | null
  entries?: LogGroup[]
  settings?: { disk_warning_gb: number }
  url?: string | null
}

export type DiagnosticReport = {
  generated_at: string
  live: boolean
  experiment: string
  overall: DiagnosticStatus
  groups: { id: string; title: string }[]
  items: DiagnosticItem[]
  detail: 'full' | 'operator' | 'viewer'
}

export type DiagnosticSummary = {
  overall: DiagnosticStatus
  bad: number
  warn: number
  problems: { id: string; title: string; status: DiagnosticStatus; summary: string }[]
  generated_at: string
}

export type DatabaseCheck = { name: string; ok: boolean | null; message: string; seconds: number; checked_at: string }

export type BundlePlan = {
  contents: { name: string; what: string }[]
  never: string[]
  settings_files: string[]
  left_out: { file: string; why: string }[]
  max_log_bytes: number
  audit_entries: number
}

/** The badge of a status (components/ui/status-badge.tsx) and the word on it. */
export function badgeOf(status: DiagnosticStatus): { state: 'ready' | 'warning' | 'error' | 'unknown'; label: string } {
  switch (status) {
    case 'ok': return { state: 'ready', label: 'OK' }
    case 'warn': return { state: 'warning', label: 'Check' }
    case 'bad': return { state: 'error', label: 'Problem' }
    default: return { state: 'unknown', label: 'Unknown' }
  }
}

const ORDER: Record<DiagnosticStatus, number> = { bad: 0, warn: 1, unknown: 2, ok: 3 }

/** The items of one group, what needs attention first; otherwise as sent. */
export function itemsOf(report: DiagnosticReport, group: string): DiagnosticItem[] {
  return report.items
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => item.group === group)
    .sort((a, b) => ORDER[a.item.status] - ORDER[b.item.status] || a.index - b.index)
    .map(({ item }) => item)
}

/** How many lines are in each state, for the line under the page's title. */
export function counts(report: DiagnosticReport): Record<DiagnosticStatus, number> {
  const out: Record<DiagnosticStatus, number> = { ok: 0, warn: 0, bad: 0, unknown: 0 }
  for (const item of report.items) out[item.status] = (out[item.status] ?? 0) + 1
  return out
}

/** One sentence for the top of the page. */
export function headline(report: DiagnosticReport): string {
  const n = counts(report)
  const unknown = n.unknown ? ` ${n.unknown} could not be checked.` : ''
  const advisories = `${n.warn} ${n.warn === 1 ? 'advisory' : 'advisories'}`
  if (n.bad) {
    return `${n.bad} ${n.bad === 1 ? 'problem needs' : 'problems need'} attention`
      + (n.warn ? `; ${advisories}.` : '.') + unknown
  }
  if (n.warn) return `No problem; ${advisories}.` + unknown
  return 'Everything that could be checked is in order.' + unknown
}

/**
 * The first sentence of a check's summary: what was found. The rest of a
 * long summary usually says what to do, which the advice says again.
 */
export function firstSentence(text: string): string {
  const t = (text || '').trim()
  // A full stop, then a space and a capital or a digit; "e.g." and the like
  // do not end a sentence, and "v6.0.2" has no space after its dots.
  const end = /[.!?]\s+(?=[A-Z0-9])/g
  for (let m = end.exec(t); m; m = end.exec(t)) {
    if (/\b(e\.g|i\.e|etc|cf|vs|approx)\.$/i.test(t.slice(0, m.index + 1))) continue
    return t.slice(0, m.index + 1)
  }
  return t
}

/** The lines the headline counts (problems first), for links to their rows. */
export function flagged(report: DiagnosticReport): DiagnosticItem[] {
  const rank: Record<string, number> = { bad: 0, warn: 1 }
  return report.items.filter((i) => i.status === 'bad' || i.status === 'warn')
    .sort((a, b) => rank[a.status] - rank[b.status])
}

/**
 * What the header's indicator adds to the server's own state: nothing while
 * all is well or only amber (the page says that), a count when something is
 * red. `null`: nothing to show.
 */
export function headerProblem(summary: DiagnosticSummary | null | undefined): { text: string; titles: string } | null {
  if (!summary || summary.overall !== 'bad' || summary.bad < 1) return null
  const red = summary.problems.filter((p) => p.status === 'bad')
  return {
    text: summary.bad === 1 ? '1 problem' : `${summary.bad} problems`,
    titles: red.map((p) => `${p.title}: ${p.summary}`).join('\n'),
  }
}

/** "14:05" for today, "30 Nov 14:05" otherwise; '' when the line had no time. */
export function logTime(text: string | null | undefined, now: Date = new Date()): string {
  if (!text) return ''
  const found = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/.exec(text)
  if (!found) return ''
  const [, year, month, day, hour, minute] = found
  const today = now.getFullYear() === Number(year) && now.getMonth() + 1 === Number(month) && now.getDate() === Number(day)
  if (today) return `${hour}:${minute}`
  const names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  return `${Number(day)} ${names[Number(month) - 1] ?? month} ${hour}:${minute}`
}

/** The threshold as typed: a number of GB in range, or why not. */
export function parseDiskWarning(text: string): { value: number } | { error: string } {
  const value = Number(text.trim().replace(',', '.'))
  if (!text.trim() || !Number.isFinite(value)) return { error: 'Give a number of gigabytes.' }
  if (value < 0.1 || value > 100000) return { error: 'Between 0.1 and 100000 GB.' }
  return { value }
}

/** The file name the server gave the bundle, or one made here. */
export function bundleFileName(disposition: string | null | undefined, now: Date = new Date()): string {
  const found = /filename="?([A-Za-z0-9._-]+\.zip)"?/.exec(disposition ?? '')
  if (found) return found[1]
  const pad = (n: number) => String(n).padStart(2, '0')
  return `webdaq-support-${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}.zip`
}
