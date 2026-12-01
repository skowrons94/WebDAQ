// The Settings index (src/lib/settings-sections.ts): which sections a person
// sees, the old ?view= links, and the scope and edit notes on a section.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import {
  RENAMED_SECTIONS, SETTINGS_SECTIONS, editNote, scopeText, sectionFromView, sectionGroups, visibleSections,
} from '@/lib/settings-sections'

const everything = { isInstallationAdmin: true, hasModule: () => true }

describe('the settings sections', () => {
  it('keep the ids that links, the command palette and the help map use', () => {
    const ids = SETTINGS_SECTIONS.map((s) => s.id)
    expect(new Set(ids).size).toBe(ids.length)
    for (const id of ['run-parameters', 'logbook-entries', 'experiment-description', 'access', 'demo', 'current',
      'drivers', 'monitoring', 'elog', 'repository', 'notifications', 'appearance', 'account', 'users',
      'installation', 'experiments', 'backups']) {
      expect(ids).toContain(id)
    }
  })
  it('each have a component on the page', () => {
    const page = readFileSync(fileURLToPath(new URL('../../src/app/settings/page.tsx', import.meta.url)), 'utf8')
    for (const s of SETTINGS_SECTIONS) expect(page, s.id).toMatch(new RegExp(`['\\s]${s.id}'?:`))
  })
  it('use the agreed names and keep their summaries short', () => {
    const label = (id: string) => SETTINGS_SECTIONS.find((s) => s.id === id)!.label
    expect(label('logbook-entries')).toBe('Entry types')
    expect(label('elog')).toBe('External logbook (ELOG)')
    expect(label('installation')).toBe('Installation')
    expect(SETTINGS_SECTIONS.find((s) => s.id === 'account')!.summary).toBe('Password and API tokens')
    for (const s of SETTINGS_SECTIONS) expect(s.summary.split(' ').length, s.id).toBeLessThanOrEqual(6)
  })
  it('are filtered by role and by module', () => {
    const operator = visibleSections(SETTINGS_SECTIONS, { isInstallationAdmin: false, hasModule: () => true })
    expect(operator.map((s) => s.id)).not.toContain('users')
    expect(operator.map((s) => s.id)).not.toContain('backups')
    expect(operator.map((s) => s.id)).toContain('account')
    const noElog = visibleSections(SETTINGS_SECTIONS, { isInstallationAdmin: true, hasModule: (m) => m !== 'elog' })
    expect(noElog.map((s) => s.id)).not.toContain('elog')
    expect(visibleSections(SETTINGS_SECTIONS, everything)).toHaveLength(SETTINGS_SECTIONS.length)
  })
  it('come in groups, in the order of the list', () => {
    const groups = sectionGroups(SETTINGS_SECTIONS)
    expect(groups[0].group).toBe('Experiment')
    expect(groups.flatMap((g) => g.sections)).toHaveLength(SETTINGS_SECTIONS.length)
    expect(groups.at(-1)!.sections.map((s) => s.id)).toEqual(['installation', 'experiments', 'backups'])
  })
  it('open from ?view=, old names included, and not when hidden', () => {
    const all = visibleSections(SETTINGS_SECTIONS, everything)
    expect(sectionFromView('elog', all)).toBe('elog')
    expect(sectionFromView('graphite', all)).toBe(RENAMED_SECTIONS.graphite)
    expect(sectionFromView('grafana', all)).toBe('monitoring')
    expect(sectionFromView(null, all)).toBeNull()
    expect(sectionFromView('nothing', all)).toBeNull()
    const viewer = visibleSections(SETTINGS_SECTIONS, { isInstallationAdmin: false, hasModule: () => true })
    expect(sectionFromView('users', viewer)).toBeNull()
  })
  it('say what a change reaches', () => {
    expect(scopeText('experiment', { experiment: 'Neon 2026' })).toBe('This experiment only: Neon 2026')
    expect(scopeText('experiment', {})).toBe('This experiment only')
    expect(scopeText('browser', {})).toBe('This browser only')
    expect(scopeText('account', { username: 'maria' })).toBe('Your account: maria')
    expect(scopeText('installation', {})).toMatch(/every experiment/)
  })
  it('tell who may change a section only to those who may not', () => {
    const viewer = { role: 'viewer', isInstallationAdmin: false }
    const operator = { role: 'operator', isInstallationAdmin: false }
    const admin = { role: 'admin', isInstallationAdmin: false }
    expect(editNote('anyone', viewer)).toBeNull()
    expect(editNote('operator', viewer)).toMatch(/operator/)
    expect(editNote('operator', operator)).toBeNull()
    expect(editNote('experiment-admin', operator)).toMatch(/administrator of this experiment/)
    expect(editNote('experiment-admin', admin)).toBeNull()
    expect(editNote('installation-admin', admin)).toMatch(/installation/)
    expect(editNote('installation-admin', { role: 'admin', isInstallationAdmin: true })).toBeNull()
    expect(editNote('operator', { role: undefined, isInstallationAdmin: false })).toBeNull()
  })
})
