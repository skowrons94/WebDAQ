import { describe, expect, it } from 'vitest'
import { runSideEffects } from '@/lib/side-effects'
import { safeNextPath } from '@/lib/safe-redirect'

// ── S1: a failure after the start is a warning, and later steps still run ──
describe('post-start side effects (S1)', () => {
  it('a failing Logbook write becomes a warning; the alerts are still unpaused', async () => {
    const done: string[] = []
    const warnings = await runSideEffects([
      { warning: 'the run start time could not be read', run: async () => { done.push('start time') } },
      { warning: 'the run name and type were not saved to the Logbook', run: async () => { throw new Error('404 Run not found') } },
      false,
      { warning: 'the auto-managed Grafana alerts were not unpaused', run: () => { done.push('alerts') } },
    ])
    expect(warnings).toEqual(['the run name and type were not saved to the Logbook'])
    expect(done).toEqual(['start time', 'alerts'])
  })
  it('no failure, no warning', async () => {
    expect(await runSideEffects([{ warning: 'x', run: () => 1 }])).toEqual([])
  })
})

// ── L3: login redirect stays on this site ──
describe('safe redirect after login (L3)', () => {
  const o = 'http://daq.lab:3000'
  it('keeps same-site paths with their query and hash', () => {
    expect(safeNextPath('/logbook/?flag=bad', o)).toBe('/logbook/?flag=bad')
    expect(safeNextPath('/tuner#x', o)).toBe('/tuner#x')
  })
  it('refuses anything that could leave the site', () => {
    for (const bad of ['//evil.example', '/\\evil.example', '/\t/evil.example', '/\n/evil.example', '/\u0000/x',
      'https://evil.example/', 'javascript:alert(1)', 'evil', '', null, undefined]) {
      expect(safeNextPath(bad as string, o)).toBe('/dashboard')
    }
  })
})
