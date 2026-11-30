import type { UpdateStatus } from '@/lib/api'

/**
 * What the Settings page says about releases, in one sentence, and whether it
 * is something to act on. Kept apart from the component so that every case —
 * above all "could not check", which is normal on a laboratory network — is
 * worded once and tested.
 */
export function updateSummary(status: UpdateStatus): { text: string; tone: 'plain' | 'newer' | 'muted' } {
  if (!status.enabled) {
    return { text: 'Switched off: this installation asks nobody about new versions.', tone: 'muted' }
  }
  if (status.ok === null) {
    return { text: 'Not checked yet since the server started.', tone: 'muted' }
  }
  if (!status.ok || !status.latest) {
    return { text: status.message || 'Could not check.', tone: 'muted' }
  }
  if (status.comparison === 'newer') {
    return { text: `A newer version is released: ${status.latest}.`, tone: 'newer' }
  }
  if (status.comparison === 'current') {
    return { text: `Up to date: the latest release is ${status.latest}.`, tone: 'plain' }
  }
  // The running version is not one that can be ordered (not a git checkout,
  // or one without tags): say what exists and leave the verdict to the reader.
  return { text: `The latest release is ${status.latest}; the running version cannot be compared with it.`, tone: 'plain' }
}

/** "2026-11-30 14:05 UTC" from the server's timestamp; '' when there is none. */
export function checkedAtText(checkedAt: string | null): string {
  const found = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(checkedAt ?? '')
  return found ? `${found[1]} ${found[2]} UTC` : ''
}

/** Only a link to GitHub's own pages is offered to click. */
export function releaseNotesLink(status: UpdateStatus): string | null {
  return status.latest && status.url && status.url.startsWith('https://github.com/') ? status.url : null
}
