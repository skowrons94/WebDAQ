import { describe, expect, it } from 'vitest'
import type { UpdateInstall, UpdateStatus } from '@/lib/api'
import {
  jobText, lastChangeText, newest, offer, planProblem, planText, sizeText, tonight, trustText, uploadProblem, whatWillHappen,
} from '@/lib/update-install'

const idle = { state: 'idle' as const, step: null, version: null, done: 0, total: null, message: null }
const install: UpdateInstall = {
  kind: 'managed', can_install: true, reason: null, how: null, platform: 'linux-x86_64', trust: 'checksum',
  settings: { channel: 'stable', pinned: null, health_minutes: 5, schedule: null, schedule_result: null },
  job: idle,
  target: { version: 'v6.1.0', file: 'webdaq-v6.1.0-linux-x86_64.tar.gz', size: 120_000_000, downloadable: true, signed: false },
  current: 'v6.0.0', previous: null, staged: [], last: null, trial: null,
}
const status: UpdateStatus = {
  enabled: true, repository: 'skowrons94/WebDAQ', running: 'v6.0.0', checked_at: '2026-12-01T10:00:00Z', ok: true,
  message: null, latest: 'v6.1.0', url: 'https://github.com/skowrons94/WebDAQ/releases/tag/v6.1.0',
  comparison: 'newer', install,
}

describe('what the Updates card offers', () => {
  it('a newer release with a file for this computer can be installed', () => {
    expect(offer(status)).toEqual({ kind: 'install', version: 'v6.1.0', download: true })
  })
  it('nothing newer, nothing to offer', () => {
    expect(offer({ ...status, comparison: 'current', install: { ...install, target: null } })).toEqual({ kind: 'none' })
    expect(offer({ ...status, install: undefined })).toEqual({ kind: 'none' })
  })
  it('a version brought as a file is installed without a download, also offline', () => {
    const offline = { ...status, ok: false, latest: null, comparison: null, install: { ...install, target: null, staged: ['v6.1.0'] } }
    expect(offer(offline)).toEqual({ kind: 'install', version: 'v6.1.0', download: false })
    expect(offer({ ...status, install: { ...install, staged: ['v6.1.0'] } })).toEqual({ kind: 'install', version: 'v6.1.0', download: false })
  })
  it('a release without a file for this computer says so instead of failing later', () => {
    const none = offer({ ...status, install: { ...install, target: { ...install.target!, downloadable: false } } })
    expect(none.kind).toBe('blocked')
    expect((none as { text: string }).text).toContain('linux-x86_64')
  })
  it('a checkout or a container is shown commands, and only when there is something newer', () => {
    const checkout = { ...install, kind: 'checkout' as const, can_install: false, reason: 'git',
      how: { text: 'This installation is a git checkout.', commands: ['git fetch --tags', 'git checkout v6.1.0'] } }
    expect(offer({ ...status, install: checkout })).toEqual({ kind: 'commands', text: 'This installation is a git checkout.', commands: ['git fetch --tags', 'git checkout v6.1.0'] })
    expect(offer({ ...status, comparison: 'current', install: checkout })).toEqual({ kind: 'none' })
  })
  it('an installation that could, but not as it runs now, says why', () => {
    const byHand = { ...install, can_install: false, reason: 'This server was started by hand.' }
    expect(offer({ ...status, install: byHand })).toEqual({ kind: 'blocked', text: 'This server was started by hand.' })
  })
  it('versions are ordered as people read them', () => {
    expect(newest(['v6.9.0', 'v6.10.0', 'v6.2.0'])).toBe('v6.10.0')
    expect(newest(['v6.1.0-rc1', 'v6.1.0'])).toBe('v6.1.0')
    expect(newest(['v6.1.0', 'v6.1.0-rc2', 'v6.1.0-rc1'])).toBe('v6.1.0')
    expect(newest([])).toBeNull()
  })
})

describe('what is said about it', () => {
  it('says plainly that a checksum does not prove who published', () => {
    const said = trustText({ trust: 'checksum' }, 'skowrons94/WebDAQ')
    expect(said).toContain('SHA256SUMS')
    expect(said).toContain('github.com/skowrons94/WebDAQ')
    expect(said).toContain('does not prove who published')
    expect(trustText({ trust: 'signed' }, 'x/y')).toContain('must be signed')
  })
  it('says what will happen, including the restart and the way back', () => {
    const steps = whatWillHappen('v6.1.0', true, 5, 'v5.9.0')
    expect(steps[0]).toContain('downloaded and checked')
    expect(steps.join(' ')).toContain('Backups are made')
    expect(steps.join(' ')).toContain('restarts')
    expect(steps.join(' ')).toContain('within 5 minutes')
    expect(steps.join(' ')).toContain('v5.9.0')
    expect(whatWillHappen('v6.1.0', false, 1, null)[0]).toContain('already on this computer')
    expect(whatWillHappen('v6.1.0', false, 1, null).join(' ')).toContain('within 1 minute,')
  })
  it('follows the installation step by step', () => {
    expect(jobText(idle)).toBeNull()
    expect(jobText({ ...idle, state: 'working', step: 'downloading', version: 'v6.1.0', done: 60 * 1024 * 1024, total: 120 * 1024 * 1024 }))
      .toEqual({ text: 'Downloading v6.1.0: 60 MB of 120 MB', percent: 50, tone: 'working' })
    expect(jobText({ ...idle, state: 'working', step: 'downloading', version: 'v6.1.0' })!.percent).toBeNull()
    expect(jobText({ ...idle, state: 'working', step: 'backing_up' })!.text).toBe('Making backups…')
    expect(jobText({ ...idle, state: 'working', step: 'restarting' })!.text).toContain('Restarting')
    expect(jobText({ ...idle, state: 'failed', message: 'The checksum does not match.' }))
      .toEqual({ text: 'The checksum does not match.', percent: null, tone: 'failed' })
    expect(jobText({ ...idle, state: 'failed' })!.text).toContain('Nothing was changed')
  })
  it('says how the last change ended, and loudest when the server went back by itself', () => {
    const change = { result: 'done' as const, kind: 'update' as const, from: 'v6.0.0', to: 'v6.1.0', at: null, reason: null, requested_by: 'ana' }
    expect(lastChangeText(change)).toEqual({ text: 'Updated from v6.0.0 to v6.1.0.', tone: 'plain' })
    expect(lastChangeText({ ...change, kind: 'go_back', from: 'v6.1.0', to: 'v6.0.0' })!.text).toBe('Went back from v6.1.0 to v6.0.0.')
    const back = lastChangeText({ ...change, result: 'rolled_back', reason: 'it did not answer as version v6.1.0 within 300 s' })!
    expect(back.tone).toBe('warning')
    expect(back.text).toContain('did not come up')
    expect(back.text).toContain('went back to v6.0.0 by itself')
    expect(lastChangeText({ ...change, result: 'stuck' })!.text).toContain('Run the installer')
    expect(lastChangeText({ ...change, result: 'refused', reason: 'that version is not installed here completely' })!.text).toContain('was not made')
    expect(lastChangeText({ ...change, from: null })).toBeNull()      // the first installation is not news
    expect(lastChangeText(null)).toBeNull()
  })
  it('sizes are short', () => {
    expect(sizeText(120 * 1024 * 1024)).toBe('120 MB')
    expect(sizeText(5.5 * 1024 * 1024)).toBe('5.5 MB')
    expect(sizeText(2048)).toBe('2 kB')
    expect(sizeText(null)).toBe('')
  })
})

describe('a planned time', () => {
  it('"tonight" is the next 03:00', () => {
    expect(tonight(new Date(2026, 11, 1, 16, 30))).toBe('2026-12-02T03:00')
    expect(tonight(new Date(2026, 11, 2, 1, 15))).toBe('2026-12-02T03:00')
    expect(tonight(new Date(2026, 11, 31, 3, 0))).toBe('2027-01-01T03:00')
  })
  it('a time that passed, or is not one, is refused before it is sent', () => {
    const now = new Date(2026, 11, 1, 16, 30)
    expect(planProblem('2026-12-02T03:00', now)).toBeNull()
    expect(planProblem('2026-12-01T16:00', now)).toBe('That time has passed.')
    expect(planProblem('', now)).toBe('Choose a day and a time.')
    expect(planProblem('2026-02-31T03:00', now)).toBe('That is not a day of the calendar.')
    expect(planText('2026-12-02T03:00')).toBe('2026-12-02 at 03:00')
  })
})

describe('a release brought as a file', () => {
  it('must be the file for this kind of computer, under its own name', () => {
    expect(uploadProblem('webdaq-v6.1.0-linux-x86_64.tar.gz', 'linux-x86_64')).toBeNull()
    expect(uploadProblem('webdaq-v6.1.0-rc1-windows-x64.zip', 'windows-x64')).toBeNull()
    expect(uploadProblem('webdaq-v6.1.0-windows-x64.zip', 'linux-x86_64')).toContain('another kind of computer')
    expect(uploadProblem('webdaq-pages-v6.1.0.zip', 'linux-x86_64')).toContain('webdaq-<version>-linux-x86_64.tar.gz')
    expect(uploadProblem('download (1).zip', 'windows-x64')).toContain('webdaq-<version>-windows-x64.zip')
  })
})
