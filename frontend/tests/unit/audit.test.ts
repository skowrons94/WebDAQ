import { describe, expect, it } from 'vitest'
import {
  NO_FILTERS, auditQuery, dayBoundary, detailsText, downloadName, outcomeLabel, periodProblem,
  wasRefused, whoLabel,
} from '@/lib/audit'

describe('the audit trail', () => {
  it('no filters ask the server for everything', () => {
    expect(auditQuery(NO_FILTERS)).toEqual({})
    expect(auditQuery(NO_FILTERS, { scope: 'experiment' })).toEqual({})
  })
  it('filters become the query the server understands', () => {
    const query = auditQuery(
      { ...NO_FILTERS, user: ' oleg ', kind: 'boards', q: ' threshold ', refusedOnly: true },
      { run: 412, limit: 50, cursor: '1.000~abc', scope: 'installation' })
    expect(query).toEqual({
      user: 'oleg', kind: 'boards', q: 'threshold', refused: '1', run: '412', limit: '50',
      cursor: '1.000~abc', scope: 'installation',
    })
  })
  it('a period is whole days, sent with the offset of the reader\'s clock', () => {
    const query = auditQuery({ ...NO_FILTERS, from: '2026-03-14', to: '2026-03-15' })
    expect(query.since).toMatch(/^2026-03-14T00:00:00[+-]\d\d:\d\d$/)
    expect(query.until).toMatch(/^2026-03-15T23:59:59[+-]\d\d:\d\d$/)
    // The same instants the reader's clock means.
    expect(new Date(query.since).getTime()).toBe(new Date(2026, 2, 14, 0, 0, 0).getTime())
    expect(new Date(query.until).getTime()).toBe(new Date(2026, 2, 15, 23, 59, 59).getTime())
  })
  it('a day that is not one is not sent', () => {
    for (const day of ['', 'yesterday', '2026-02-31', '2026-13-01', '14/03/2026']) {
      expect(dayBoundary(day, false)).toBeNull()
    }
    expect(periodProblem({ ...NO_FILTERS, from: '2026-02-31' })).toMatch(/from/)
    expect(periodProblem({ ...NO_FILTERS, from: '2026-03-15', to: '2026-03-14' })).toMatch(/ends before/)
    expect(periodProblem({ ...NO_FILTERS, from: '2026-03-14', to: '2026-03-14' })).toBeNull()
    expect(periodProblem(NO_FILTERS)).toBeNull()
  })
  it('only what was refused or failed is marked', () => {
    for (const status of [200, 201, 204, 302, null]) {
      expect(wasRefused({ status })).toBe(false)
      expect(outcomeLabel({ status })).toBeNull()
    }
    expect(outcomeLabel({ status: 401 })).toBe('not logged in')
    expect(outcomeLabel({ status: 403 })).toBe('not allowed')
    expect(outcomeLabel({ status: 409 })).toBe('refused')
    expect(outcomeLabel({ status: 400 })).toBe('not accepted')
    expect(outcomeLabel({ status: 500 })).toBe('failed')
    expect(wasRefused({ status: 404 })).toBe(true)
  })
  it('an entry without an account says what it was', () => {
    expect(whoLabel({ user: 'ana', action: 'experiment.start_run' })).toBe('ana')
    expect(whoLabel({ user: null, action: 'server.start' })).toBe('the server')
    expect(whoLabel({ user: null, action: 'auth.login' })).toBe('nobody logged in')
  })
  it('details are shown only when there are some', () => {
    expect(detailsText({ details: {} })).toBeNull()
    expect(detailsText({ details: { body: { value: 3 } } })).toMatch('"value": 3')
  })
  it('a download keeps the server\'s name only when it is a plain file name', () => {
    expect(downloadName('attachment; filename="audit-lab-2026-03-14.csv"', 'x.csv')).toBe('audit-lab-2026-03-14.csv')
    expect(downloadName('attachment; filename=audit.csv', 'x.csv')).toBe('audit.csv')
    expect(downloadName('attachment; filename="../../etc/passwd"', 'x.csv')).toBe('x.csv')
    expect(downloadName(undefined, 'x.csv')).toBe('x.csv')
  })
})
