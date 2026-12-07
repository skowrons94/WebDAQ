/**
 * How the pages show a date and a time: one place, so that a laboratory can
 * choose it once for its installation (Settings → Installation).
 *
 *   time zone    'browser'  each person's own (the default)
 *                'UTC'
 *                a zone for everybody, e.g. 'Europe/Rome': a collaborator at
 *                home then reads the same clock as the people in the hall
 *   date format  'browser'  as each page always did: the browser's own
 *                           conventions, and year-month-day in the run lists
 *                'iso'      2026-10-22 09:45
 *                'dmy'      22/10/2026 09:45
 *                'mdy'      10/22/2026 9:45 AM
 *
 * Only how a moment is SHOWN. The server sends every time with its offset
 * from UTC, and what is exported carries that offset too (isoWithOffset).
 *
 * No React here. The store that reads the installation's settings calls
 * setTimeDisplay; everything below formats with what was set last.
 */

export type DateFormat = 'browser' | 'iso' | 'dmy' | 'mdy'
export const DATE_FORMATS: DateFormat[] = ['browser', 'iso', 'dmy', 'mdy']

export interface TimeDisplay {
  /** 'browser', 'UTC' or an IANA zone name. */
  timeZone: string
  dateFormat: DateFormat
}

export const DEFAULT_TIME_DISPLAY: TimeDisplay = { timeZone: 'browser', dateFormat: 'browser' }

let current: TimeDisplay = DEFAULT_TIME_DISPLAY

/** Whether this browser knows the zone (it draws the clock, so it decides). */
export function knownTimeZone(zone: string): boolean {
  if (zone === 'browser' || zone === 'UTC') return true
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: zone })
    return true
  } catch {
    return false
  }
}

export function cleanTimeDisplay(raw: { timeZone?: unknown; dateFormat?: unknown } | null | undefined): TimeDisplay {
  const zone = typeof raw?.timeZone === 'string' && raw.timeZone && knownTimeZone(raw.timeZone)
    ? raw.timeZone : 'browser'
  const format = DATE_FORMATS.includes(raw?.dateFormat as DateFormat) ? (raw?.dateFormat as DateFormat) : 'browser'
  return { timeZone: zone, dateFormat: format }
}

export function setTimeDisplay(next: { timeZone?: unknown; dateFormat?: unknown } | null | undefined): void {
  current = cleanTimeDisplay(next)
}

export function getTimeDisplay(): TimeDisplay {
  return current
}

export type Moment = string | number | Date | null | undefined

/** A Date, or null for nothing and for what is not a date. A number is milliseconds. */
export function toDate(value: Moment): Date | null {
  if (value == null || value === '') return null
  const date = value instanceof Date ? value : new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

const zoneOption = (display: TimeDisplay): string | undefined =>
  display.timeZone === 'browser' ? undefined : display.timeZone

export interface ClockParts { year: number; month: number; day: number; hour: number; minute: number; second: number }

/** The wall-clock reading of a moment in the display's time zone. */
export function clockParts(date: Date, display: TimeDisplay = current): ClockParts {
  const zone = zoneOption(display)
  if (!zone) {
    return { year: date.getFullYear(), month: date.getMonth() + 1, day: date.getDate(),
             hour: date.getHours(), minute: date.getMinutes(), second: date.getSeconds() }
  }
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: zone, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).formatToParts(date)
  const read = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0)
  // Some engines write midnight as 24 under h23.
  return { year: read('year'), month: read('month'), day: read('day'),
           hour: read('hour') % 24, minute: read('minute'), second: read('second') }
}

const two = (n: number) => String(n).padStart(2, '0')

export interface FormatOptions {
  /** With seconds (default: to the minute). */
  seconds?: boolean
  /**
   * What 'browser' means where this is shown: 'locale' (the browser's own
   * conventions) or 'iso' (year-month-day, as the run lists always were).
   */
  browser?: 'locale' | 'iso'
  display?: TimeDisplay
  /** Shown for nothing or for what is not a date. */
  empty?: string
}

function style(options: FormatOptions | undefined, display: TimeDisplay): 'locale' | 'iso' | 'dmy' | 'mdy' {
  if (display.dateFormat !== 'browser') return display.dateFormat
  return options?.browser === 'iso' ? 'iso' : 'locale'
}

function dateText(p: ClockParts, how: 'iso' | 'dmy' | 'mdy'): string {
  if (how === 'iso') return `${p.year}-${two(p.month)}-${two(p.day)}`
  if (how === 'dmy') return `${two(p.day)}/${two(p.month)}/${p.year}`
  return `${two(p.month)}/${two(p.day)}/${p.year}`
}

function timeText(p: ClockParts, how: 'iso' | 'dmy' | 'mdy', seconds: boolean): string {
  const tail = `:${two(p.minute)}${seconds ? `:${two(p.second)}` : ''}`
  if (how !== 'mdy') return `${two(p.hour)}${tail}`
  return `${p.hour % 12 === 0 ? 12 : p.hour % 12}${tail} ${p.hour < 12 ? 'AM' : 'PM'}`
}

/** A date and a time: "2026-10-22 09:45". */
export function formatDateTime(value: Moment, options?: FormatOptions): string {
  const date = toDate(value)
  if (!date) return options?.empty ?? '—'
  const display = options?.display ?? current
  const how = style(options, display)
  if (how === 'locale') {
    return date.toLocaleString(undefined, {
      timeZone: zoneOption(display), year: 'numeric', month: 'numeric', day: 'numeric',
      hour: 'numeric', minute: '2-digit', ...(options?.seconds ? { second: '2-digit' } : {}),
    })
  }
  const parts = clockParts(date, display)
  return `${dateText(parts, how)} ${timeText(parts, how, !!options?.seconds)}`
}

/** The date alone. */
export function formatDate(value: Moment, options?: FormatOptions): string {
  const date = toDate(value)
  if (!date) return options?.empty ?? '—'
  const display = options?.display ?? current
  const how = style(options, display)
  if (how === 'locale') return date.toLocaleDateString(undefined, { timeZone: zoneOption(display) })
  return dateText(clockParts(date, display), how)
}

/** The time of day alone; with seconds unless told otherwise. */
export function formatTime(value: Moment, options?: FormatOptions): string {
  const date = toDate(value)
  if (!date) return options?.empty ?? '—'
  const display = options?.display ?? current
  const seconds = options?.seconds ?? true
  const how = style(options, display)
  if (how === 'locale') {
    return date.toLocaleTimeString(undefined, {
      timeZone: zoneOption(display), hour: 'numeric', minute: '2-digit', ...(seconds ? { second: '2-digit' } : {}),
    })
  }
  return timeText(clockParts(date, display), how, seconds)
}

/** Minutes east of UTC of the display's zone at that moment. */
export function offsetMinutes(date: Date, display: TimeDisplay = current): number {
  if (display.timeZone === 'browser') return -date.getTimezoneOffset()
  if (display.timeZone === 'UTC') return 0
  const p = clockParts(date, display)
  const asUtc = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second)
  return Math.round((asUtc - Math.floor(date.getTime() / 1000) * 1000) / 60000)
}

/**
 * For a file that leaves the page (a CSV): "2026-10-22T09:45:00+02:00" — the
 * clock of the display's zone and its offset from UTC, whatever the date
 * format, so that the file means the same wherever it is opened.
 */
export function isoWithOffset(value: Moment, display: TimeDisplay = current): string {
  const date = toDate(value)
  if (!date) return ''
  const p = clockParts(date, display)
  const minutes = offsetMinutes(date, display)
  const sign = minutes < 0 ? '-' : '+'
  const offset = `${sign}${two(Math.floor(Math.abs(minutes) / 60))}:${two(Math.abs(minutes) % 60)}`
  return `${dateText(p, 'iso')}T${two(p.hour)}:${two(p.minute)}:${two(p.second)}${offset}`
}

/** "UTC" or "Europe/Rome", to say next to a time which clock it is; '' for the browser's own. */
export function zoneNote(display: TimeDisplay = current): string {
  return display.timeZone === 'browser' ? '' : display.timeZone
}

/**
 * The instant a calendar day starts on the display's clock: midnight of
 * year-month-day (month 1-12; a day past the month's end rolls over) in the
 * installation's time zone, or the browser's when none was chosen.
 */
export function midnightIn(year: number, month: number, day: number, display: TimeDisplay = current): Date {
  if (display.timeZone === 'browser') return new Date(year, month - 1, day)
  const wall = Date.UTC(year, month - 1, day)
  // The zone's offset at that moment, found by two guesses (it can change on
  // that very day).
  let at = wall - offsetMinutes(new Date(wall), display) * 60000
  at = wall - offsetMinutes(new Date(at), display) * 60000
  return new Date(at)
}

/** Midnight that starts today on the display's clock, plus `days` days. */
export function todayMidnight(days = 0, now: Date = new Date(), display: TimeDisplay = current): Date {
  const p = clockParts(now, display)
  return midnightIn(p.year, p.month, p.day + days, display)
}
