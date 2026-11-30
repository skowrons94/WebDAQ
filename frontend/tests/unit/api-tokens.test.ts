import { describe, expect, it } from 'vitest'
import {
  emptyNewToken, expiryText, lastUsedText, newTokenBody, newTokenProblem, stateText, tokenMay,
} from '@/lib/api-tokens'
import { whoLabel } from '@/lib/audit'

describe('making an API token', () => {
  it('starts as the least a token can be: a viewer, for a year', () => {
    const form = emptyNewToken()
    expect(form.role).toBe('viewer')
    expect(newTokenBody({ ...form, name: 'monitor' })).toEqual(
      { name: 'monitor', role: 'viewer', read_only: false, expires_in_days: 365 })
  })
  it('needs a name', () => {
    expect(newTokenProblem(emptyNewToken())).toContain('name')
    expect(newTokenProblem({ ...emptyNewToken(), name: '   ' })).toContain('name')
    expect(newTokenProblem({ ...emptyNewToken(), name: 'x'.repeat(65) })).toContain('64')
    expect(newTokenProblem({ ...emptyNewToken(), name: 'night-shift monitor' })).toBeNull()
  })
  it('never is sent only when it was confirmed', () => {
    const form = { ...emptyNewToken(), name: 'display', expiry: 'never' as const }
    expect(newTokenProblem(form)).toContain('never expires')
    const confirmed = { ...form, neverConfirmed: true }
    expect(newTokenProblem(confirmed)).toBeNull()
    expect(newTokenBody(confirmed)).toEqual({ name: 'display', role: 'viewer', read_only: false, never_expires: true })
    expect(newTokenBody(confirmed)).not.toHaveProperty('expires_in_days')
  })
  it('a number of days of one\'s own is a whole number within the limit', () => {
    const form = { ...emptyNewToken(), name: 'job', expiry: 'custom' as const }
    for (const bad of ['', '0', '-3', '1.5', 'ten', '99999', '1e2']) {
      expect(newTokenProblem({ ...form, customDays: bad }), bad).toContain('whole number')
    }
    expect(newTokenProblem({ ...form, customDays: ' 45 ' })).toBeNull()
    expect(newTokenBody({ ...form, customDays: ' 45 ' }).expires_in_days).toBe(45)
    expect(newTokenProblem({ ...form, customDays: '200' }, { max_days: 100 })).toContain('1 to 100')
  })
  it('tidies the name the way the server does', () => {
    expect(newTokenBody({ ...emptyNewToken(), name: '  night   shift ' }).name).toBe('night shift')
  })
})

describe('what the list says about a token', () => {
  const now = new Date('2026-11-30T12:00:00')
  it('says what it may do', () => {
    expect(tokenMay({ role: 'viewer', read_only: false })).toBe('Reads')
    expect(tokenMay({ role: 'operator', read_only: false })).toContain('acts')
    expect(tokenMay({ role: 'operator', read_only: true })).toContain('limited to reading')
  })
  it('warns when the end is near, and says when it has passed', () => {
    expect(expiryText({ expires_at: null }, now)).toEqual({ text: 'Never expires', soon: false })
    expect(expiryText({ expires_at: '2026-12-05T12:00:00' }, now)).toEqual({ text: 'Expires in 5 days', soon: true })
    expect(expiryText({ expires_at: '2026-12-25T12:00:00' }, now)).toEqual({ text: 'Expires in 25 days', soon: false })
    expect(expiryText({ expires_at: '2026-11-30T20:00:00' }, now).text).toBe('Expires within a day')
    expect(expiryText({ expires_at: '2027-11-30T12:00:00' }, now).soon).toBe(false)
    const past = expiryText({ expires_at: '2026-11-01T12:00:00' }, now)
    expect(past.text).toContain('Expired on')
    expect(past.soon).toBe(true)
    expect(expiryText({ expires_at: 'nonsense' }, now).text).toBe('Expiry unknown')
  })
  it('says why a listed token opens nothing', () => {
    expect(stateText({ state: 'active' })).toBeNull()
    expect(stateText({ state: 'expired' })).toContain('Expired')
    expect(stateText({ state: 'owner' })).toContain('account')
    expect(stateText({ state: 'role' })).toContain('lower role')
  })
  it('says when and from where it was last used', () => {
    expect(lastUsedText({ last_used_at: null, last_used_address: null })).toBe('Never used')
    expect(lastUsedText({ last_used_at: '2026-11-30T02:10:00', last_used_address: '10.0.0.7' })).toMatch(/^Last used .* from 10\.0\.0\.7$/)
  })
})

describe('the audit trail names the token', () => {
  it('shows the account and the token it acted through', () => {
    expect(whoLabel({ user: 'ana', action: 'experiment.append_run_note', via: 'token night-shift monitor' }))
      .toBe('ana via token night-shift monitor')
    expect(whoLabel({ user: 'ana', action: 'experiment.append_run_note' })).toBe('ana')
    expect(whoLabel({ user: null, action: 'auth.token_refused' })).toBe('nobody logged in')
  })
})
