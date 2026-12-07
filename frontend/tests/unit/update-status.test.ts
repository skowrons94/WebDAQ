import { describe, expect, it } from 'vitest'
import { checkedAtText, releaseNotesLink, updateSummary } from '@/lib/update-status'
import { setTimeDisplay } from '@/lib/datetime'
import type { UpdateStatus } from '@/lib/api'

const base: UpdateStatus = {
  enabled: true, repository: 'skowrons94/WebDAQ', running: 'v6.0-12-gabc1234', checked_at: '2026-11-30T14:05:09Z',
  ok: true, message: null, latest: 'v6.1', url: 'https://github.com/skowrons94/WebDAQ/releases/tag/v6.1',
  comparison: 'newer',
}

describe('what the Settings page says about releases', () => {
  it('a newer release is said, and stands out', () => {
    expect(updateSummary(base)).toEqual({ text: 'Version v6.1 is available.', tone: 'newer' })
  })
  it('an installation that is current is told so', () => {
    expect(updateSummary({ ...base, comparison: 'current' }).text).toBe('Up to date with v6.1.')
  })
  it('a version that cannot be compared is never called up to date', () => {
    const said = updateSummary({ ...base, running: 'unknown', comparison: 'unknown' }).text
    expect(said).toContain('v6.1')
    expect(said).toContain('Cannot compare')
    expect(said).not.toContain('Up to date')
  })
  it('an offline laboratory reads "could not check", quietly', () => {
    const offline = { ...base, ok: false, latest: null, url: null, comparison: null, message: 'Could not check: GitHub did not answer.' }
    expect(updateSummary(offline)).toEqual({ text: 'Could not check: GitHub did not answer.', tone: 'muted' })
    expect(updateSummary({ ...offline, message: null }).text).toBe('Could not check.')
  })
  it('before the first check, and switched off, it says which', () => {
    expect(updateSummary({ ...base, ok: null, checked_at: null, latest: null }).text).toContain('Not checked yet')
    expect(updateSummary({ ...base, enabled: false }).text).toContain('Switched off')
  })
  it('the time of the last check is shown in the installation format and zone, or not at all', () => {
    setTimeDisplay({ timeZone: 'UTC', dateFormat: 'iso' })
    expect(checkedAtText('2026-11-30T14:05:09Z')).toBe('2026-11-30 14:05')
    setTimeDisplay({ timeZone: 'Europe/Rome', dateFormat: 'dmy' })
    expect(checkedAtText('2026-11-30T14:05:09Z')).toBe('30/11/2026 15:05')
    setTimeDisplay(null)
    expect(checkedAtText(null)).toBe('')
    expect(checkedAtText('yesterday')).toBe('')
  })
  it('only a link to GitHub is offered', () => {
    expect(releaseNotesLink(base)).toBe(base.url)
    expect(releaseNotesLink({ ...base, url: 'https://evil.example.org/x' })).toBe(null)
    expect(releaseNotesLink({ ...base, url: 'javascript:alert(1)' })).toBe(null)
    expect(releaseNotesLink({ ...base, latest: null })).toBe(null)
  })
})
