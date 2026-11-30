import { describe, expect, it } from 'vitest'
import {
  cannotOpen, experimentLabel, headerExperiment, newNameProblem, runsText, sizeText, visibleExperiments,
  waitForExperiment, type Experiment, type Switching,
} from '@/lib/experiments'

const one: Experiment = {
  id: 'a', name: 'c12', directory: '/data/c12', title: '', created: null, last_opened: null,
  archived: false, current: false, missing: false, runs: 0, first_run: null, last_run: null,
  size_bytes: 0, size_complete: true,
}
const can: Switching = { possible: true, reason: null, message: null }

describe('what an experiment is called', () => {
  it('its title, else its name, else its folder', () => {
    expect(experimentLabel({ ...one, title: ' Carbon burning ' })).toBe('Carbon burning')
    expect(experimentLabel(one)).toBe('c12')
    expect(experimentLabel({ directory: '/data/x' })).toBe('/data/x')
    expect(experimentLabel({})).toBe('this experiment')
  })
  it('the header shows the title, else the folder, and nothing until it knows', () => {
    expect(headerExperiment({ title: 'Carbon burning', directory: 'c12' })).toBe('Carbon burning')
    expect(headerExperiment({ title: '', directory: 'c12' })).toBe('c12')
    expect(headerExperiment(undefined)).toBe('')
  })
})

describe('what the list says about one', () => {
  it('its size, and "more than" where adding up took too long', () => {
    expect(sizeText({ ...one, size_bytes: 512 })).toBe('512 B on disk')
    expect(sizeText({ ...one, size_bytes: 1_500_000 })).toBe('1.5 MB on disk')
    expect(sizeText({ ...one, size_bytes: 250_000_000_000 })).toBe('250 GB on disk')
    expect(sizeText({ ...one, size_bytes: 3_000_000_000, size_complete: false })).toBe('more than 3.0 GB on disk')
    expect(sizeText({ ...one, missing: true })).toBe('')
  })
  it('its runs and when they were', () => {
    expect(runsText(one)).toBe('No runs yet')
    expect(runsText({ ...one, runs: 1, first_run: '2026-03-01 10:00:00', last_run: '2026-03-01 10:00:00' }))
      .toBe(`1 run, ${new Date('2026-03-01T10:00:00').toLocaleDateString()}`)
    expect(runsText({ ...one, runs: 3, first_run: '2026-03-01 10:00:00', last_run: '2026-03-09 22:30:00' }))
      .toContain(' to ')
    expect(runsText({ ...one, runs: 3, first_run: 'nonsense', last_run: null })).toBe('3 runs')
    expect(runsText({ ...one, missing: true })).toBe('Its folder is not there')
  })
  it('hides the archive until asked, but never the open experiment', () => {
    const all = [{ ...one, id: 'a', current: true, archived: true }, { ...one, id: 'b', archived: true }, { ...one, id: 'c' }]
    expect(visibleExperiments(all, false).map((e) => e.id)).toEqual(['a', 'c'])
    expect(visibleExperiments(all, true).map((e) => e.id)).toEqual(['a', 'b', 'c'])
  })
})

describe('whether another experiment can be opened', () => {
  it('says why not, in the order a person would fix it', () => {
    expect(cannotOpen(one, can, false)).toBeNull()
    expect(cannotOpen({ ...one, current: true }, can, false)).toContain('is open')
    expect(cannotOpen({ ...one, missing: true }, can, false)).toContain('not there')
    expect(cannotOpen({ ...one, archived: true }, can, false)).toContain('archive')
    expect(cannotOpen(one, can, true)).toContain('A run is going')
  })
  it('a server that was started for one experiment says so in the server\'s words', () => {
    const pinned = { possible: false, reason: 'pinned', message: 'This server was started for this experiment only (with --dir).' }
    expect(cannotOpen(one, pinned, false)).toBe(pinned.message)
    expect(cannotOpen(one, { possible: false, reason: 'x', message: null }, false)).toContain('cannot open')
  })
})

describe('a name for a new experiment', () => {
  it('needs letters or digits, and must not be taken', () => {
    expect(newNameProblem('', [])).toContain('name')
    expect(newNameProblem('  ///  ', [])).toContain('letters or digits')
    expect(newNameProblem('圧力', [])).toContain('letters or digits')
    expect(newNameProblem('x'.repeat(81), [])).toContain('80')
    expect(newNameProblem('Carbon burning 2027', [])).toBeNull()
    expect(newNameProblem('C12', [one])).toContain('already')
    expect(newNameProblem('C12', [{ ...one, archived: true }])).toBeNull()
  })
})

describe('waiting for the server to come back', () => {
  const clock = () => {
    let t = 0
    return { now: () => t, sleep: async (ms: number) => { t += ms } }
  }
  it('waits through the time nothing answers, and through the old experiment still answering', async () => {
    const answers: (string | Error)[] = ['old', new Error('down'), new Error('down'), 'new']
    let asked = 0
    const ask = async () => {
      const next = answers[Math.min(asked++, answers.length - 1)]
      if (next instanceof Error) throw next
      return { id: next }
    }
    expect(await waitForExperiment(ask, 'new', { ...clock(), timeoutMs: 60_000 })).toBe(true)
    expect(asked).toBe(4)
  })
  it('gives up after the time allowed', async () => {
    let asked = 0
    const ask = async () => { asked++; throw new Error('down') }
    expect(await waitForExperiment(ask, 'new', { ...clock(), timeoutMs: 5000, everyMs: 1000 })).toBe(false)
    expect(asked).toBe(6)
  })
  it('a server that came back in the wrong experiment is not "back"', async () => {
    expect(await waitForExperiment(async () => ({ id: 'old' }), 'new', { ...clock(), timeoutMs: 3000 })).toBe(false)
  })
})
