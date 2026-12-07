/**
 * The logbook's own entries and its timeline: the types the server sends
 * (server/app/services/logbook.py) and the page's pure logic — grouping by
 * day, turning the filters into a query, reading a run's stamped notes.
 */
import { clockParts, formatDateTime, formatTime, midnightIn, toDate } from '@/lib/datetime'

export interface LogbookType {
  value: string
  label: string
  color: string
  /** Entries of this type can be marked done; open ones are listed first. */
  trackable: boolean
}

export interface LogbookSettings {
  types: LogbookType[]
  max_attachment_mb: number
  colors: string[]
  can_manage: boolean
  max_attachment_mb_limit: number
  max_attachments: number
}

export interface LogAttachment {
  name: string
  size: number | null
  type: string | null
  /** A picture the page may show in place. */
  image: boolean
  added: string | null
  added_by: string | null
}

export interface LogRevision {
  at: string | null
  by: string | null
  subject: string
  text: string
  entry_type: string | null
  type_label: string | null
  run_number: number | null
  tags: string[]
}

export interface LogEntry {
  id: string
  /** UTC, ISO 8601 with Z. */
  created: string
  author: string | null
  /** The name the person signed with (the account is often shared). */
  signed: string | null
  type: string
  type_label: string
  color: string
  type_exists: boolean
  trackable: boolean
  subject: string
  text: string
  run_number: number | null
  reply_to: string | null
  reply_to_subject?: string | null
  replies?: number
  tags: string[]
  edited: string | null
  edited_by: string | null
  revision_count: number
  resolved: string | null
  resolved_by: string | null
  attachments: LogAttachment[]
  elog_id: number | null
  can_edit?: boolean
  can_delete?: boolean
  can_resolve?: boolean
  revisions?: LogRevision[]
  thread?: LogEntry[]
}

export interface TimelineRun {
  run_number: number
  name: string
  run_type: string
  run_type_label: string
  username: string | null
  /** Who stopped it: an account, or "server" for a stop nobody asked for. */
  stopped_by?: string | null
  start: string | null
  end: string | null
  duration_s: number | null
  charge: number | null
  flag: string
  notes: string
}

export type TimelineItem =
  | { kind: 'entry'; at: string; entry: LogEntry }
  | { kind: 'run_start' | 'run_stop'; at: string; run: TimelineRun }

export interface TimelinePage {
  items: TimelineItem[]
  /** What to ask the next (older) page with; null when there is none. */
  next: string | null
}

export interface LogbookFilters {
  show: 'all' | 'entries' | 'runs'
  types: string[]
  author: string
  run: string
  tag: string
  /** Whole days, as the date inputs give them: YYYY-MM-DD in local time. */
  from: string
  to: string
  q: string
}

export const NO_LOGBOOK_FILTERS: LogbookFilters = {
  show: 'all', types: [], author: '', run: '', tag: '', from: '', to: '', q: '',
}

/** How many filters narrow the view (for the "Filters (2)" button). */
export function activeFilterCount(f: LogbookFilters): number {
  return (f.show !== 'all' ? 1 : 0) + (f.types.length ? 1 : 0)
    + [f.author, f.run, f.tag, f.from, f.to, f.q].filter((v) => v.trim()).length
}

function localMidnight(day: string, plusDays = 0): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day.trim())
  if (!m) return null
  // On the installation's clock, as the day headings are (lib/datetime).
  const d = midnightIn(Number(m[1]), Number(m[2]), Number(m[3]) + plusDays)
  return Number.isNaN(d.getTime()) ? null : d.toISOString()
}

/**
 * The query the server understands. The days are the reader's own (this
 * browser's time zone), sent as instants: "to" a day means to its end.
 */
export function filtersToQuery(f: LogbookFilters): Record<string, string> {
  const query: Record<string, string> = {}
  if (f.show !== 'all') query.show = f.show
  if (f.types.length) query.type = f.types.join(',')
  if (f.author.trim()) query.author = f.author.trim()
  if (/^\d+$/.test(f.run.trim())) query.run = f.run.trim()
  if (f.tag.trim()) query.tag = f.tag.trim().toLowerCase()
  const from = localMidnight(f.from)
  const to = localMidnight(f.to, 1)
  if (from) query.from = from
  if (to) query.to = to
  if (f.q.trim()) query.q = f.q.trim()
  return query
}

/** What the filters cannot be sent as, in words, or null. */
export function filterProblem(f: LogbookFilters): string | null {
  if (f.run.trim() && !/^\d+$/.test(f.run.trim())) return 'The run is a number.'
  if (f.from && f.to && f.from > f.to) return 'The range ends before it starts.'
  return null
}

const SHORT_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

function dayParts(day: string): { y: number; m: number; d: number } | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day.trim())
  return m ? { y: Number(m[1]), m: Number(m[2]), d: Number(m[3]) } : null
}

/**
 * "1–7 Dec 2026", "28 Nov – 3 Dec 2026", "30 Dec 2025 – 2 Jan 2026" or one
 * day: the range of whole days From and To (YYYY-MM-DD) name. '' without both.
 */
export function dayRangeText(from: string, to: string): string {
  const a = dayParts(from)
  const b = dayParts(to)
  if (!a || !b) return ''
  const one = (p: { y: number; m: number; d: number }, year = true) =>
    `${p.d} ${SHORT_MONTHS[p.m - 1]}${year ? ` ${p.y}` : ''}`
  if (a.y === b.y && a.m === b.m && a.d === b.d) return one(a)
  if (a.y === b.y && a.m === b.m) return `${a.d}–${b.d} ${SHORT_MONTHS[a.m - 1]} ${a.y}`
  if (a.y === b.y) return `${one(a, false)} – ${one(b)}`
  return `${one(a)} – ${one(b)}`
}

export interface ExportScope {
  /** The menu's heading: what the file holds, with the actual dates. */
  label: string
  /** Set when the timeline is narrowed by more than the dates: the file is not. */
  note: string | null
}

/**
 * What a logbook export holds, said where it is chosen. The export takes only
 * the date range; a search or another filter narrows the timeline on the
 * page but not the file, and a reader of a filtered page must not think so.
 */
export function exportScope(f: LogbookFilters): ExportScope {
  const from = dayParts(f.from) ? f.from.trim() : ''
  const to = dayParts(f.to) ? f.to.trim() : ''
  const one = (day: string) => dayRangeText(day, day)
  const label = from && to ? `Export ${dayRangeText(from, to)}`
    : from ? `Export from ${one(from)} to today`
    : to ? `Export up to ${one(to)}`
    : 'Export entire logbook'
  const narrowed = activeFilterCount({ ...f, from: '', to: '' }) > 0
  const note = narrowed
    ? `Search and filters not applied. Has every entry and run ${from || to ? 'of these days' : 'in the logbook'}.`
    : null
  return { label, note }
}

/** One name for an item, stable across pages (React keys, de-duplication). */
export function itemKey(item: TimelineItem): string {
  return item.kind === 'entry' ? `entry:${item.entry.id}` : `${item.kind}:${item.run.run_number}`
}

/** Older items added below what is shown, each item once. */
export function appendOlder(shown: TimelineItem[], older: TimelineItem[]): TimelineItem[] {
  const seen = new Set(shown.map(itemKey))
  return [...shown, ...older.filter((item) => !seen.has(itemKey(item)))]
}

/**
 * A quiet reload of the newest page, keeping the older pages already loaded:
 * the fresh page, then what was shown after the fresh page's last item. When
 * that item is no longer among those shown, only the fresh page is kept
 * (`kept` false: the older pages must be asked for again).
 */
export function refreshNewest(shown: TimelineItem[], fresh: TimelineItem[]): { items: TimelineItem[]; kept: boolean } {
  if (!fresh.length || shown.length <= fresh.length) return { items: fresh, kept: false }
  const at = shown.findIndex((item) => itemKey(item) === itemKey(fresh[fresh.length - 1]))
  if (at < 0) return { items: fresh, kept: false }
  return { items: appendOlder(fresh, shown.slice(at + 1)), kept: true }
}

const pad = (n: number) => String(n).padStart(2, '0')

/**
 * The day of an instant, YYYY-MM-DD ('' when it is not a time), on the clock
 * the installation shows times in (lib/datetime): the browser's own unless
 * one time zone was chosen for everybody. Always in this order: it is what
 * the entries are grouped and compared by.
 */
export function localDay(iso: string): string {
  const d = toDate(iso)
  if (!d) return ''
  const p = clockParts(d)
  return `${p.year}-${pad(p.month)}-${pad(p.day)}`
}

/** Clock time of an instant, HH:MM. */
export function localTime(iso: string | null | undefined): string {
  return formatTime(iso, { seconds: false, browser: 'iso', empty: '' })
}

/** "2026-03-14 08:05": the format runs use everywhere. */
export function localDateTime(iso: string | null | undefined): string {
  return formatDateTime(iso, { browser: 'iso', empty: '' })
}

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
  'September', 'October', 'November', 'December']

/** "Saturday 14 March 2026", with "Today" / "Yesterday" in front where true. */
export function dayHeading(day: string, today: string = localDay(new Date().toISOString())): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day)
  if (!m) return 'Undated'
  // Calendar arithmetic on the day itself (UTC fields: no zone in between).
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])))
  const text = `${WEEKDAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`
  if (day === today) return `Today · ${text}`
  const t = /^(\d{4})-(\d{2})-(\d{2})$/.exec(today)
  if (t) {
    const before = new Date(Date.UTC(Number(t[1]), Number(t[2]) - 1, Number(t[3]) - 1))
    const name = `${before.getUTCFullYear()}-${pad(before.getUTCMonth() + 1)}-${pad(before.getUTCDate())}`
    if (name === day) return `Yesterday · ${text}`
  }
  return text
}

export interface DayGroup { day: string; items: TimelineItem[] }

/** The items in the order given, cut into days. `dayOf` is for the tests. */
export function groupByDay(items: TimelineItem[], dayOf: (iso: string) => string = localDay): DayGroup[] {
  const groups: DayGroup[] = []
  for (const item of items) {
    const day = dayOf(item.at)
    const last = groups[groups.length - 1]
    if (last && last.day === day) last.items.push(item)
    else groups.push({ day, items: [item] })
  }
  return groups
}

/** "1 h 05 min", "12 min 30 s", "45 s". */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return ''
  const s = Math.floor(seconds)   // as the run clock: 31.9 s ran 31 whole seconds
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  if (h) return `${h} h ${pad(m)} min`
  return m ? `${m} min ${pad(s % 60)} s` : `${s} s`
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} kB`
  return `${(bytes / 1024 / 1024).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0)} MB`
}

/** Who wrote an entry: the name they signed with, and the account behind it. */
export function entryAuthor(entry: Pick<LogEntry, 'author' | 'signed'>): string {
  const signed = (entry.signed ?? '').trim()
  const account = (entry.author ?? '').trim()
  if (signed && account && signed.toLowerCase() !== account.toLowerCase()) return `${signed} (${account})`
  return signed || account || 'unknown'
}

/** What to call an entry in one line: its subject, else the start of its text. */
export function entryTitle(entry: Pick<LogEntry, 'subject' | 'text'>, limit = 80): string {
  const subject = entry.subject.trim()
  if (subject) return subject
  const first = entry.text.trim().split('\n')[0] ?? ''
  return first.length > limit ? `${first.slice(0, limit - 1)}…` : first
}

export interface NotePiece {
  /** "14 Mar 08:10" where the note was stamped by the server, else null. */
  stamp: string | null
  author: string | null
  text: string
}

const STAMP = /^\[(\d{1,2} [A-Za-zÀ-ÿ.]{3,5} \d{2}:\d{2})(?: ([^\]]{1,40}))?\]\s*/

/**
 * A run's notes as the pieces they were written in. Quick notes are added as
 * "[14 Mar 08:10 Anna] text", one paragraph each; whatever was typed freely
 * around them stays a piece of its own, in its place.
 */
export function splitRunNotes(notes: string | null | undefined): NotePiece[] {
  const pieces: NotePiece[] = []
  let current: NotePiece | null = null
  const close = () => {
    if (current && current.text.trim()) pieces.push({ ...current, text: current.text.trim() })
    current = null
  }
  for (const line of (notes ?? '').replace(/\r\n/g, '\n').split('\n')) {
    const m = STAMP.exec(line)
    if (m) {
      close()
      current = { stamp: m[1], author: m[2]?.trim() || null, text: line.slice(m[0].length) }
    } else if (!line.trim()) {
      close()
    } else if (current) {
      // A note that runs over several lines keeps them.
      current.text += `\n${line}`
    } else {
      current = { stamp: null, author: null, text: line }
    }
  }
  close()
  return pieces
}

/** Tags as typed ("beam, Vacuum pump") into the list the server keeps. */
export function parseTags(text: string): string[] {
  const tags: string[] = []
  for (const part of text.split(',')) {
    const tag = part.trim().replace(/\s+/g, ' ').toLowerCase()
    if (tag && !tags.includes(tag)) tags.push(tag)
  }
  return tags
}

/** A name for a pasted screenshot: the clipboard gives every one "image.png". */
export function pastedName(type: string, at: Date = new Date()): string {
  const ext = ({ 'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp' } as
    Record<string, string>)[type] ?? 'png'
  return `screenshot-${at.getFullYear()}${pad(at.getMonth() + 1)}${pad(at.getDate())}-`
    + `${pad(at.getHours())}${pad(at.getMinutes())}${pad(at.getSeconds())}.${ext}`
}

/** Why a file cannot be attached, or null. The server checks again. */
export function attachmentProblem(file: { name: string; size: number }, maxMb: number): string | null {
  if (file.size === 0) return `${file.name} is empty.`
  if (file.size > maxMb * 1024 * 1024) return `${file.name} is larger than ${maxMb} MB.`
  return null
}

// The whole class names, so the stylesheet keeps them: one badge per colour
// name of server/app/services/logbook_types.py, readable in both themes.
const BADGE: Record<string, string> = {
  slate: 'border-slate-300 bg-slate-100 text-slate-800 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100',
  blue: 'border-blue-300 bg-blue-100 text-blue-900 dark:border-blue-700 dark:bg-blue-950 dark:text-blue-100',
  teal: 'border-teal-300 bg-teal-100 text-teal-900 dark:border-teal-700 dark:bg-teal-950 dark:text-teal-100',
  green: 'border-green-300 bg-green-100 text-green-900 dark:border-green-700 dark:bg-green-950 dark:text-green-100',
  amber: 'border-amber-300 bg-amber-100 text-amber-900 dark:border-amber-600 dark:bg-amber-950 dark:text-amber-100',
  orange: 'border-orange-300 bg-orange-100 text-orange-900 dark:border-orange-700 dark:bg-orange-950 dark:text-orange-100',
  red: 'border-red-300 bg-red-100 text-red-900 dark:border-red-700 dark:bg-red-950 dark:text-red-100',
  purple: 'border-purple-300 bg-purple-100 text-purple-900 dark:border-purple-700 dark:bg-purple-950 dark:text-purple-100',
  pink: 'border-pink-300 bg-pink-100 text-pink-900 dark:border-pink-700 dark:bg-pink-950 dark:text-pink-100',
}
// The stripe down the side of an entry, in the same colour.
const STRIPE: Record<string, string> = {
  slate: 'border-l-slate-400', blue: 'border-l-blue-500', teal: 'border-l-teal-500',
  green: 'border-l-green-500', amber: 'border-l-amber-500', orange: 'border-l-orange-500',
  red: 'border-l-red-500', purple: 'border-l-purple-500', pink: 'border-l-pink-500',
}
const DOT: Record<string, string> = {
  slate: 'bg-slate-400', blue: 'bg-blue-500', teal: 'bg-teal-500', green: 'bg-green-500',
  amber: 'bg-amber-500', orange: 'bg-orange-500', red: 'bg-red-500', purple: 'bg-purple-500',
  pink: 'bg-pink-500',
}

export const badgeClass = (color: string): string => BADGE[color] ?? BADGE.slate
export const stripeClass = (color: string): string => STRIPE[color] ?? STRIPE.slate
export const dotClass = (color: string): string => DOT[color] ?? DOT.slate

/** A value for a type that was only given a name, as the server makes it. */
export function typeValueFromName(label: string): string {
  return label.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 32)
}

/** Whoever writes or changes an entry says so; the lists that show entries read again. */
export const LOGBOOK_CHANGED = 'webdaq:logbook-changed'

export function notifyLogbookChanged() {
  if (typeof window !== 'undefined') window.dispatchEvent(new Event(LOGBOOK_CHANGED))
}

/** What the server said about a refused request, or the fallback. */
export function serverMessage(error: unknown, fallback: string): string {
  const said = (error as { response?: { data?: { message?: unknown } } })?.response?.data?.message
  return typeof said === 'string' && said ? said : fallback
}
