import { describe, expect, it } from 'vitest'
import {
  badgeOf, bundleFileName, counts, firstSentence, flagged, headerProblem, headline, itemsOf, logTime, parseDiskWarning,
  type DiagnosticItem, type DiagnosticReport, type DiagnosticStatus,
} from '@/lib/diagnostics'

const line = (id: string, status: DiagnosticStatus, group = 'storage'): DiagnosticItem => ({
  id, group, title: id, status, summary: `${id} is ${status}`, advice: '', details: {}, admin: {}, action: null,
})
const report = (...items: DiagnosticItem[]): DiagnosticReport => ({
  generated_at: '2026-11-30T14:05:09Z', live: true, experiment: 'x', overall: 'ok', detail: 'operator',
  groups: [{ id: 'storage', title: 'Disk' }, { id: 'installation', title: 'Installation' }], items,
})

describe('the System page', () => {
  it('gives each status a colour and a word', () => {
    expect(badgeOf('ok')).toEqual({ state: 'ready', label: 'OK' })
    expect(badgeOf('warn').state).toBe('warning')
    expect(badgeOf('bad')).toEqual({ state: 'error', label: 'Problem' })
    expect(badgeOf('unknown')).toEqual({ state: 'unknown', label: 'Unknown' })
  })
  it('shows what needs attention first, the rest in the order sent', () => {
    const r = report(line('a', 'ok'), line('b', 'unknown'), line('c', 'bad'), line('d', 'warn'), line('e', 'ok'),
      line('f', 'bad', 'installation'))
    expect(itemsOf(r, 'storage').map((i) => i.id)).toEqual(['c', 'd', 'b', 'a', 'e'])
    expect(itemsOf(r, 'installation').map((i) => i.id)).toEqual(['f'])
    expect(itemsOf(r, 'nothing')).toEqual([])
  })
  it('says in one sentence how things stand, and never hides what was not checked', () => {
    expect(headline(report(line('a', 'ok')))).toBe('Everything that could be checked is in order.')
    expect(headline(report(line('a', 'ok'), line('b', 'unknown'))))
      .toBe('Everything that could be checked is in order. 1 could not be checked.')
    expect(headline(report(line('a', 'warn')))).toBe('No problem; 1 advisory.')
    expect(headline(report(line('a', 'warn'), line('b', 'warn')))).toBe('No problem; 2 advisories.')
    expect(headline(report(line('a', 'bad'), line('b', 'warn'), line('c', 'warn'))))
      .toBe('1 problem needs attention; 2 advisories.')
    expect(headline(report(line('a', 'bad'), line('b', 'bad')))).toBe('2 problems need attention.')
    expect(counts(report(line('a', 'bad'), line('b', 'ok')))).toEqual({ ok: 1, warn: 0, bad: 1, unknown: 0 })
    expect(flagged(report(line('a', 'warn'), line('b', 'ok'), line('c', 'bad'))).map((i) => i.id)).toEqual(['c', 'a'])
  })
})

describe('the indicator in the header', () => {
  const summary = (bad: number, warn = 0) => ({
    overall: (bad ? 'bad' : warn ? 'warn' : 'ok') as DiagnosticStatus, bad, warn, generated_at: '',
    problems: [
      ...Array.from({ length: bad }, (_, i) => ({ id: `b${i}`, title: `Board ${i}`, status: 'bad' as const, summary: 'Not connected.' })),
      ...Array.from({ length: warn }, (_, i) => ({ id: `w${i}`, title: 'Backups', status: 'warn' as const, summary: 'Old.' })),
    ],
  })
  it('speaks only when something is red', () => {
    expect(headerProblem(null)).toBe(null)
    expect(headerProblem(summary(0))).toBe(null)
    expect(headerProblem(summary(0, 3))).toBe(null)
  })
  it('says how many, and which', () => {
    expect(headerProblem(summary(1))).toEqual({ text: '1 problem', titles: 'Board 0: Not connected.' })
    const two = headerProblem(summary(2, 1))!
    expect(two.text).toBe('2 problems')
    expect(two.titles).not.toContain('Backups')
  })
})

describe('small things the page works out', () => {
  it('shows the time of a log line, with the day when it is not today', () => {
    const now = new Date(2026, 10, 30, 15, 0, 0)
    expect(logTime('2026-11-30 14:05:09', now)).toBe('14:05')
    expect(logTime('2026-11-29 23:59:00', now)).toBe('29 Nov 23:59')
    expect(logTime(null, now)).toBe('')
    expect(logTime('yesterday', now)).toBe('')
  })
  it('takes the disk threshold as typed, or says why not', () => {
    expect(parseDiskWarning('20')).toEqual({ value: 20 })
    expect(parseDiskWarning(' 7,5 ')).toEqual({ value: 7.5 })
    for (const bad of ['', '  ', 'a lot', '0', '-3', '1e9', 'NaN', 'Infinity']) {
      expect('error' in parseDiskWarning(bad), bad).toBe(true)
    }
  })
  it('names the downloaded bundle as the server did, or safely by itself', () => {
    expect(bundleFileName('attachment; filename="webdaq-support-exp-20261130-140509.zip"')).toBe('webdaq-support-exp-20261130-140509.zip')
    expect(bundleFileName('attachment; filename=webdaq-support-1.zip')).toBe('webdaq-support-1.zip')
    const now = new Date(2026, 10, 30)
    expect(bundleFileName(null, now)).toBe('webdaq-support-20261130.zip')
    expect(bundleFileName('attachment; filename="../../evil.exe"', now)).toBe('webdaq-support-20261130.zip')
  })
  it('keeps the first sentence of a summary', () => {
    expect(firstSentence('Port 2003 is used by another program, e.g. Graphite. Choose another port.'))
      .toBe('Port 2003 is used by another program, e.g. Graphite.')
    expect(firstSentence('WebDAQ v6.0.2, Python 3.12.6, Linux.')).toBe('WebDAQ v6.0.2, Python 3.12.6, Linux.')
    expect(firstSentence('Started by hand; running for 4 minutes. Demo mode: simulated.')).toBe('Started by hand; running for 4 minutes.')
  })
})
