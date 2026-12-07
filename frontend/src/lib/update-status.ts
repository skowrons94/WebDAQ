import { formatDateTime } from '@/lib/datetime'
import type { UpdateStatus } from '@/lib/api'

/**
 * What the Settings page says about releases, in one sentence, and whether it
 * is something to act on. Kept apart from the component so that every case —
 * above all "could not check", which is normal on a laboratory network — is
 * worded once and tested.
 */
export function updateSummary(status: UpdateStatus): { text: string; tone: 'plain' | 'newer' | 'muted' } {
  if (!status.enabled) {
    return { text: 'Switched off.', tone: 'muted' }
  }
  if (status.ok === null) {
    return { text: 'Not checked yet.', tone: 'muted' }
  }
  if (!status.ok || !status.latest) {
    return { text: status.message || 'Could not check.', tone: 'muted' }
  }
  if (status.comparison === 'newer') {
    return { text: `Version ${status.latest} is available.`, tone: 'newer' }
  }
  if (status.comparison === 'current') {
    return { text: `Up to date with ${status.latest}.`, tone: 'plain' }
  }
  // The running version is not one that can be ordered (not a git checkout,
  // or one without tags): say what exists and leave the verdict to the reader.
  return { text: `Latest release ${status.latest}. Cannot compare it with the running version.`, tone: 'plain' }
}

/** "2026-11-30 14:05 UTC" from the server's timestamp; '' when there is none. */
export function checkedAtText(checkedAt: string | null): string {
  // In the installation's date format and time zone, like every other time.
  if (!checkedAt) return ''
  // The server writes UTC; an offset-less stamp is read as UTC too.
  const iso = /[zZ]|[+-]\d{2}:?\d{2}$/.test(checkedAt) ? checkedAt : `${checkedAt}Z`
  const text = formatDateTime(iso, { empty: '' })
  return text
}

/** Only a link to GitHub's own pages is offered to click. */
export function releaseNotesLink(status: UpdateStatus): string | null {
  return status.latest && status.url && status.url.startsWith('https://github.com/') ? status.url : null
}
