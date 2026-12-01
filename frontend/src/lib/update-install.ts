import type { UpdateInstall, UpdateJob, UpdateStatus, VersionChange } from '@/lib/api'

/**
 * What the Updates card offers and says about installing a version. Kept
 * apart from the component so that every sentence — above all what is and is
 * not checked, and what happened to an update that did not come up — is
 * worded once and tested.
 */

/** What can be done from the page right now. */
export type Offer =
  | { kind: 'install'; version: string; download: boolean }   // download: false when it is unpacked already
  | { kind: 'commands'; text: string; commands: string[] }     // this installation does not update itself
  | { kind: 'blocked'; text: string }                          // it could, but not as it runs now
  | { kind: 'none' }

export function offer(status: UpdateStatus): Offer {
  const install = status.install
  if (!install) return { kind: 'none' }
  const staged = newest(install.staged)
  const target = install.target
  const version = target?.version ?? staged
  if (install.kind !== 'managed') {
    // Only worth showing when there is something newer to get.
    return install.how && status.comparison === 'newer'
      ? { kind: 'commands', text: install.how.text, commands: install.how.commands }
      : { kind: 'none' }
  }
  if (!version) return { kind: 'none' }
  if (!install.can_install) return { kind: 'blocked', text: install.reason ?? 'This installation cannot update itself.' }
  if (staged && (!target || staged === target.version)) return { kind: 'install', version: staged, download: false }
  if (target && target.downloadable) return { kind: 'install', version: target.version, download: true }
  if (staged) return { kind: 'install', version: staged, download: false }
  return {
    kind: 'blocked',
    text: `Release ${target!.version} has no file for ${install.platform}.`,
  }
}

/** The highest of some version names, compared number by number; pre-releases sort before their release. */
export function newest(versions: string[]): string | null {
  const key = (v: string) => {
    const found = /^v?(\d+(?:\.\d+)*)(.*)$/.exec(v)
    const numbers = (found?.[1] ?? '0').split('.').map(Number)
    while (numbers.length < 4) numbers.push(0)
    return { numbers, release: (found?.[2] ?? '') === '' ? 1 : 0, rest: found?.[2] ?? '' }
  }
  let best: string | null = null
  for (const v of versions) {
    if (best === null) { best = v; continue }
    const a = key(v), b = key(best)
    let order = 0
    for (let i = 0; i < 4 && order === 0; i++) order = a.numbers[i] - b.numbers[i]
    if (order === 0) order = a.release - b.release
    if (order === 0) order = a.rest < b.rest ? -1 : a.rest > b.rest ? 1 : 0
    if (order > 0) best = v
  }
  return best
}

/** What is checked before a version is installed — said as it is. */
export function trustText(install: Pick<UpdateInstall, 'trust'>, repository: string): string {
  if (install.trust === 'signed') {
    return 'The download is checked against its release checksums, which must be signed with this ' +
      'installation\'s key. Unsigned releases are refused.'
  }
  return `The download is checked against SHA256SUMS from github.com/${repository} over HTTPS. ` +
    'That proves the file is complete, not who published it. Releases are not signed yet.'
}

/** What pressing Install does, in order. */
export function whatWillHappen(version: string, download: boolean, minutes: number, previous: string | null): string[] {
  return [
    download ? `Version ${version} is downloaded and checked.` : `Version ${version} is already on this computer, checked.`,
    'Backups are made of this experiment, the accounts and the installation settings.',
    'The DAQ server restarts. Pages are down for about a minute.',
    `If it does not come up within ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}, the current version starts again.`,
    'The current version stays for "Go back".' + (previous ? ` ${previous} is removed.` : ''),
  ]
}

const STEPS: Record<NonNullable<UpdateJob['step']>, string> = {
  starting: 'Starting…',
  downloading: 'Downloading',
  checking: 'Checking the download…',
  unpacking: 'Unpacking…',
  backing_up: 'Making backups…',
  restarting: 'Restarting the DAQ server…',
}

export function sizeText(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} kB`
  return `${(bytes / 1024 / 1024).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0)} MB`
}

/** One line about the installation under way, and how far the download is (0–100, or null). */
export function jobText(job: UpdateJob): { text: string; percent: number | null; tone: 'working' | 'failed' } | null {
  if (job.state === 'idle') return null
  if (job.state === 'failed') {
    return { text: job.message || 'The update was not installed. Nothing was changed.', percent: null, tone: 'failed' }
  }
  const step = job.step ?? 'starting'
  if (step === 'downloading') {
    const percent = job.total && job.total > 0 ? Math.min(100, Math.round((job.done / job.total) * 100)) : null
    const of = job.total ? ` ${sizeText(job.done)} of ${sizeText(job.total)}` : job.done ? ` ${sizeText(job.done)}` : '…'
    return { text: `Downloading ${job.version ?? ''}:${of}`.replace(' :', ':'), percent, tone: 'working' }
  }
  return { text: STEPS[step] ?? 'Working…', percent: null, tone: 'working' }
}

/** How the last change of version ended, for the card; null when there was none worth saying. */
export function lastChangeText(last: VersionChange | null | undefined): { text: string; tone: 'plain' | 'warning' } | null {
  if (!last || !last.to) return null
  const reason = last.reason ? ` (${last.reason})` : ''
  if (last.result === 'done') {
    if (!last.from) return null                 // the installer put the first version there: nothing to report
    return {
      text: last.kind === 'go_back' ? `Went back from ${last.from} to ${last.to}.` : `Updated from ${last.from} to ${last.to}.`,
      tone: 'plain',
    }
  }
  if (last.result === 'rolled_back') {
    return {
      text: `Version ${last.to} did not come up${reason}. The DAQ server went back to ${last.from ?? 'the version before'} ` +
        'by itself. See the server log.',
      tone: 'warning',
    }
  }
  if (last.result === 'refused') {
    return { text: `The switch to ${last.to} was not made${reason}.`, tone: 'warning' }
  }
  return {
    text: `Version ${last.to} did not come up and going back failed${reason}. ` +
      'Run the installer of the version you want on the DAQ computer.',
    tone: 'warning',
  }
}

/** "2026-12-02T03:00": the next 03:00 in the DAQ computer's day, the usual answer to "tonight". */
export function tonight(now: Date): string {
  const at = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 3, 0, 0)
  if (at.getTime() <= now.getTime()) at.setDate(at.getDate() + 1)
  const two = (n: number) => String(n).padStart(2, '0')
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}T03:00`
}

/** Why a chosen time cannot be used, or null. */
export function planProblem(at: string, now: Date): string | null {
  const found = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(at)
  if (!found) return 'Choose a day and a time.'
  const [year, month, day, hour, minute] = found.slice(1).map(Number)
  const when = new Date(year, month - 1, day, hour, minute)
  if (Number.isNaN(when.getTime()) || when.getMonth() !== month - 1) return 'No such date.'
  if (when.getTime() <= now.getTime()) return 'That time has passed.'
  return null
}

/** "2 December 2026 at 03:00" style is the browser's; this is the plain, unambiguous one. */
export function planText(at: string): string {
  return at.replace('T', ' at ')
}

/** Whether the file a person picked can be the release for this computer. */
export function uploadProblem(fileName: string, platform: string): string | null {
  const found = /^webdaq-(.+)-((?:windows|linux|macos)-[a-z0-9_]+)\.(zip|tar\.gz)$/.exec(fileName)
  if (!found) {
    return 'Not a WebDAQ release file. Expected webdaq-<version>-' + platform +
      (platform.startsWith('windows') ? '.zip' : '.tar.gz') + '.'
  }
  if (found[2] !== platform) return `This file is for ${found[2]}. This computer needs ${platform}.`
  return null
}
