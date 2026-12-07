import { describe, expect, it } from 'vitest'

import {
  cleanTimeDisplay, clockParts, formatDate, formatDateTime, formatTime, isoWithOffset, knownTimeZone,
  offsetMinutes, setTimeDisplay, toDate, zoneNote, type TimeDisplay,
} from '@/lib/datetime'
import { formatRunDate } from '@/lib/run-rows'
import { localDateTime, localDay, localTime } from '@/lib/logbook'

// One moment, written with its offset as the server now sends it: 09:45 in
// Rome in summer is 07:45 UTC and 16:45 in Tokyo.
const MOMENT = '2026-07-22T09:45:30+02:00'
const utc = (dateFormat: TimeDisplay['dateFormat'] = 'iso'): TimeDisplay => ({ timeZone: 'UTC', dateFormat })
const tokyo: TimeDisplay = { timeZone: 'Asia/Tokyo', dateFormat: 'iso' }

describe('the time zone the pages show', () => {
  it('reads the same moment on the clock that was chosen', () => {
    expect(formatDateTime(MOMENT, { display: utc() })).toBe('2026-07-22 07:45')
    expect(formatDateTime(MOMENT, { display: tokyo })).toBe('2026-07-22 16:45')
    expect(formatDateTime(MOMENT, { display: { timeZone: 'Europe/Rome', dateFormat: 'iso' } })).toBe('2026-07-22 09:45')
  })

  it('moves the date with the zone', () => {
    expect(formatDate('2026-07-22T23:30:00+02:00', { display: tokyo })).toBe('2026-07-23')
    expect(clockParts(new Date('2026-07-22T00:10:00Z'), tokyo)).toMatchObject({ day: 22, hour: 9, minute: 10 })
  })

  it('follows summer and winter time of a named zone', () => {
    const rome: TimeDisplay = { timeZone: 'Europe/Rome', dateFormat: 'iso' }
    expect(offsetMinutes(new Date('2026-07-22T12:00:00Z'), rome)).toBe(120)
    expect(offsetMinutes(new Date('2026-01-22T12:00:00Z'), rome)).toBe(60)
    expect(offsetMinutes(new Date('2026-01-22T12:00:00Z'), utc())).toBe(0)
  })

  it('refuses a zone the browser does not know and falls back to its own', () => {
    expect(knownTimeZone('Europe/Rome')).toBe(true)
    expect(knownTimeZone('Mars/Olympus')).toBe(false)
    expect(cleanTimeDisplay({ timeZone: 'Mars/Olympus', dateFormat: 'nonsense' }))
      .toEqual({ timeZone: 'browser', dateFormat: 'browser' })
    expect(cleanTimeDisplay(null)).toEqual({ timeZone: 'browser', dateFormat: 'browser' })
    expect(zoneNote(utc())).toBe('UTC')
    expect(zoneNote({ timeZone: 'browser', dateFormat: 'iso' })).toBe('')
  })
})

describe('the date format', () => {
  it('writes the three fixed orders', () => {
    expect(formatDateTime(MOMENT, { display: utc('iso') })).toBe('2026-07-22 07:45')
    expect(formatDateTime(MOMENT, { display: utc('dmy') })).toBe('22/07/2026 07:45')
    expect(formatDateTime(MOMENT, { display: utc('mdy') })).toBe('07/22/2026 7:45 AM')
    expect(formatDateTime(MOMENT, { display: utc('iso'), seconds: true })).toBe('2026-07-22 07:45:30')
  })

  it('writes noon and midnight as a 12-hour clock does', () => {
    expect(formatTime('2026-07-22T12:05:00Z', { display: utc('mdy'), seconds: false })).toBe('12:05 PM')
    expect(formatTime('2026-07-22T00:05:00Z', { display: utc('mdy'), seconds: false })).toBe('12:05 AM')
    expect(formatTime('2026-07-22T00:05:09Z', { display: utc('iso') })).toBe('00:05:09')
  })

  it("leaves 'browser' to the browser, on every page alike", () => {
    const browser: TimeDisplay = { timeZone: 'UTC', dateFormat: 'browser' }
    const date = new Date(MOMENT)
    expect(formatDate(MOMENT, { display: browser })).toBe(date.toLocaleDateString(undefined, { timeZone: 'UTC' }))
    // A run list asks the same as a chart: one way of writing a moment.
    expect(formatDateTime(MOMENT, { display: browser, browser: 'iso' }))
      .toBe(formatDateTime(MOMENT, { display: browser }))
  })

  it('shows nothing for nothing', () => {
    expect(formatDateTime(null)).toBe('—')
    expect(formatDateTime('garbage')).toBe('—')
    expect(formatDate(undefined, { empty: '' })).toBe('')
    expect(toDate('')).toBeNull()
    expect(toDate(0)?.getTime()).toBe(0)
  })
})

describe('a time that leaves the page', () => {
  it('carries its offset whatever the date format', () => {
    expect(isoWithOffset(MOMENT, utc('mdy'))).toBe('2026-07-22T07:45:30+00:00')
    expect(isoWithOffset(MOMENT, tokyo)).toBe('2026-07-22T16:45:30+09:00')
    expect(isoWithOffset(MOMENT, { timeZone: 'America/St_Johns', dateFormat: 'iso' })).toBe('2026-07-22T05:15:30-02:30')
    expect(isoWithOffset(null)).toBe('')
  })

  it('is the same moment when read back', () => {
    for (const display of [utc(), tokyo, { timeZone: 'browser', dateFormat: 'dmy' } as TimeDisplay]) {
      expect(new Date(isoWithOffset(MOMENT, display)).getTime()).toBe(new Date(MOMENT).getTime())
    }
  })
})

describe('what the pages format with once the installation has chosen', () => {
  it('uses the setting everywhere, and the default again when it is taken back', () => {
    setTimeDisplay({ timeZone: 'Asia/Tokyo', dateFormat: 'dmy' })
    try {
      expect(formatRunDate(MOMENT)).toBe('22/07/2026 16:45')
      expect(localDateTime(MOMENT)).toBe('22/07/2026 16:45')
      expect(localTime(MOMENT)).toBe('16:45')
      // What entries are grouped by stays year-month-day, on the chosen clock.
      expect(localDay('2026-07-22T23:30:00+02:00')).toBe('2026-07-23')
    } finally {
      setTimeDisplay(null)
    }
    // The default: the browser's own clock and conventions, as everywhere.
    expect(formatRunDate('2026-10-22T09:05:57.489797')).toBe(new Date('2026-10-22T09:05:57.489797').toLocaleString(
      undefined, { year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit' }))
  })
})
