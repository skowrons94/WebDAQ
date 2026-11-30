import { describe, expect, it } from 'vitest'
import {
  clampStep, creatorsFromNames, diskVerdict, fieldsInWords, formatBytes, hardwareAdvice, hardwareOutcome,
  isLastStep, matchingFieldSet, moduleWords, namesFromText, nextFreeBoardId, opensByItself, progress,
  secondsLeft, serverSaid, siteNameProblem, spectrumBars, stepState, stepsInOrder, testVerdict, STEP_INFO,
} from '@/lib/setup-guide'
import type { RunField, RunFieldSet } from '@/lib/api'

const ORDER = ['names', 'modules', 'hardware', 'run_fields', 'storage', 'people', 'test']

describe('the steps of the guide', () => {
  it('are shown in the order the server keeps', () => {
    expect(stepsInOrder(ORDER).map((s) => s.key)).toEqual(ORDER)
    expect(stepsInOrder(['test', 'names']).map((s) => s.key)).toEqual(['test', 'names'])
  })
  it('a step this page does not know is left out, and no order at all means all of them', () => {
    expect(stepsInOrder(['names', 'from_the_future', 'test']).map((s) => s.key)).toEqual(['names', 'test'])
    expect(stepsInOrder(undefined)).toHaveLength(Object.keys(STEP_INFO).length)
    expect(stepsInOrder([])).toHaveLength(7)
  })
  it('each says in a sentence what it is for', () => {
    for (const step of stepsInOrder(ORDER)) {
      expect(step.title.length).toBeGreaterThan(8)
      expect(step.about.endsWith('.')).toBe(true)
      expect(step.short.length).toBeLessThanOrEqual(12)
    }
  })
  it('a stored step that does not exist becomes one that does', () => {
    expect(clampStep(3, 7)).toBe(3)
    expect(clampStep(99, 7)).toBe(6)
    expect(clampStep(-2, 7)).toBe(0)
    expect(clampStep('4', 7)).toBe(0)
    expect(clampStep(NaN, 7)).toBe(0)
    expect(clampStep(2.9, 7)).toBe(2)
    expect(clampStep(1, 0)).toBe(0)
  })
  it('the last step is the last one', () => {
    expect(isLastStep(6, 7)).toBe(true)
    expect(isLastStep(5, 7)).toBe(false)
  })
})

describe('who is shown the guide', () => {
  it('an administrator of the installation, while it is unfinished', () => {
    expect(opensByItself('pending', true)).toBe(true)
  })
  it('nobody once it was finished or closed, or where none was ever started', () => {
    expect(opensByItself('done', true)).toBe(false)
    expect(opensByItself('dismissed', true)).toBe(false)
    expect(opensByItself('never', true)).toBe(false)
    expect(opensByItself(undefined, true)).toBe(false)
  })
  it('never anyone else', () => {
    expect(opensByItself('pending', false)).toBe(false)
    expect(opensByItself('pending', undefined)).toBe(false)
  })
})

describe('the progress line', () => {
  const steps = stepsInOrder(ORDER)
  it('counts what was done and what was skipped', () => {
    expect(progress({}, steps)).toMatchObject({ done: 0, skipped: 0, total: 7, percent: 0, text: '0 of 7 steps done' })
    const some = progress({ names: 'done', modules: 'skipped', hardware: 'done' }, steps)
    expect(some).toMatchObject({ done: 2, skipped: 1, percent: 43, text: '2 of 7 steps done, 1 skipped' })
  })
  it('is full when every step was gone through', () => {
    const all = Object.fromEntries(ORDER.map((k) => [k, 'done' as const]))
    expect(progress(all, steps).percent).toBe(100)
  })
  it('ignores what is not a step, and survives no state', () => {
    expect(progress({ nonsense: 'done' }, steps).done).toBe(0)
    expect(progress(undefined, steps).percent).toBe(0)
    expect(progress({}, []).percent).toBe(0)
  })
  it('marks each step', () => {
    expect(stepState(2, 2, 'done')).toBe('current')
    expect(stepState(1, 2, 'done')).toBe('done')
    expect(stepState(1, 2, 'skipped')).toBe('skipped')
    expect(stepState(4, 2, undefined)).toBe('todo')
  })
})

describe('names', () => {
  it('the installation needs a name of at most 40 characters', () => {
    expect(siteNameProblem('  ')).toContain('name')
    expect(siteNameProblem('x'.repeat(41))).toContain('40')
    expect(siteNameProblem('Felsenkeller  underground   lab')).toBeNull()
  })
  it('people are typed one per line', () => {
    expect(namesFromText('Ana Costa\n\n  Ben   Okafor \r\nana costa\n')).toEqual(['Ana Costa', 'Ben Okafor'])
    expect(namesFromText('')).toEqual([])
  })
  it('someone already listed keeps their ORCID and affiliation', () => {
    const existing = [{ name: 'Ana Costa', orcid: '0000-0002-1825-0097', affiliation: 'INFN' }]
    expect(creatorsFromNames(['ana costa', 'Ben Okafor'], existing)).toEqual([existing[0], { name: 'Ben Okafor' }])
    expect(creatorsFromNames([], existing)).toEqual([])
  })
})

describe('modules in plain words', () => {
  it('each known module says what it is for', () => {
    for (const key of ['monitoring', 'elog', 'sis3316', 'coincidences', 'analysis', 'tuner']) {
      const words = moduleWords({ key, label: 'L', description: 'D' })
      expect(words.label).not.toBe('L')
      expect(words.what.length).toBeGreaterThan(30)
    }
  })
  it('a module added later keeps the words of the server', () => {
    expect(moduleWords({ key: 'metrics', label: 'Built-in metrics', description: 'A store of its own' }))
      .toEqual({ label: 'Built-in metrics', what: 'A store of its own' })
  })
})

describe('hardware', () => {
  it('a new board gets the lowest free number', () => {
    expect(nextFreeBoardId([])).toBe(0)
    expect(nextFreeBoardId([{ id: 0 }, { id: '1' }, { id: 3 }])).toBe(2)
  })
  it('demo mode is not mixed into an experiment with real boards', () => {
    expect(hardwareAdvice('demo', false, [{ id: 0 }])).toContain('real boards')
    expect(hardwareAdvice('demo', false, [])).toBeNull()
    expect(hardwareAdvice('demo', true, [{ id: 0, simulated: true }])).toBeNull()
  })
  it('a real board is not added next to a simulated one, or in demo mode', () => {
    expect(hardwareAdvice('caen', true, [{ id: 0, simulated: true }])).toContain('simulated board')
    expect(hardwareAdvice('caen', true, [])).toContain('demo mode')
    expect(hardwareAdvice('caen', false, [{ id: 0 }])).toBeNull()
  })
  it('other hardware has nothing in its way', () => {
    expect(hardwareAdvice('other', true, [{ id: 0, simulated: true }])).toBeNull()
  })
  it('the step counts as done once there is a board', () => {
    expect(hardwareOutcome([])).toBe('skipped')
    expect(hardwareOutcome([{ id: 0, simulated: true }])).toBe('done')
  })
})

describe('run parameters', () => {
  const field = (key: string, label: string, unit?: string): RunField => ({ key, label, type: 'number', unit, carry_over: true })
  const sets: RunFieldSet[] = [
    { key: 'accelerator', label: 'A', description: '', fields: [field('beam_energy', 'Beam energy', 'keV'), field('beam_particle', 'Beam particle')] },
    { key: 'empty', label: 'E', description: '', fields: [] },
  ]
  it('the set the experiment has now is recognised by its parameters', () => {
    expect(matchingFieldSet(sets[0].fields, sets)).toBe('accelerator')
    expect(matchingFieldSet([], sets)).toBe('empty')
    expect(matchingFieldSet([field('terminal_voltage', 'Terminal voltage', 'kV')], sets)).toBeNull()
    expect(matchingFieldSet(undefined, sets)).toBeNull()
  })
  it('a set is said in one line', () => {
    expect(fieldsInWords(sets[0].fields)).toBe('Beam energy (keV), Beam particle')
    expect(fieldsInWords([])).toContain('Nothing more')
  })
})

describe('the disk', () => {
  it('sizes are written as a person reads them', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(999)).toBe('999 B')
    expect(formatBytes(1500)).toBe('1.5 kB')
    expect(formatBytes(250e9)).toBe('250 GB')
    expect(formatBytes(1.24e12)).toBe('1.2 TB')
    expect(formatBytes(null)).toBe('unknown')
    expect(formatBytes(-5)).toBe('unknown')
  })
  it('plenty of room is said plainly', () => {
    expect(diskVerdict(400e9, 1000e9)).toEqual({ state: 'ok', usedPercent: 60, text: '400 GB free of 1.0 TB.' })
  })
  it('little room is a warning', () => {
    const low = diskVerdict(5e9, 500e9)
    expect(low.state).toBe('low')
    expect(low.usedPercent).toBe(99)
    expect(low.text).toContain('5.0 GB free')
  })
  it('a disk that could not be read is not called full or empty', () => {
    expect(diskVerdict(null, null).state).toBe('unknown')
    expect(diskVerdict(10, 0).usedPercent).toBeNull()
  })
})

describe('the test run', () => {
  it('counts down from ten and stops at zero', () => {
    expect(secondsLeft(1000, 1000)).toBe(10)
    expect(secondsLeft(1000, 4500)).toBe(7)
    expect(secondsLeft(1000, 11000)).toBe(0)
    expect(secondsLeft(1000, 99000)).toBe(0)
  })
  it('a spectrum is reduced to bars, without the under- and overflow bins', () => {
    const fArray = [999, ...new Array(1000).fill(0), 999]
    fArray[1 + 100] = 5
    fArray[1 + 101] = 7
    fArray[1 + 400] = 3
    const { bars, total, max } = spectrumBars({ fArray }, 50)
    expect(bars).toHaveLength(50)
    expect(total).toBe(15)
    expect(bars.reduce((a, b) => a + b, 0)).toBe(15)
    expect(max).toBe(12)
  })
  it('the empty top of the scale is cut off', () => {
    const fArray = [0, ...new Array(32768).fill(0), 0]
    fArray[1 + 500] = 4
    const { bars } = spectrumBars({ fArray }, 100)
    // 500 of 32768 channels would be bar 1 of 100; cut to the used part it is near the end.
    expect(bars.findIndex((v) => v > 0)).toBeGreaterThan(80)
  })
  it('nothing, or not a histogram, is no picture rather than an error', () => {
    for (const nothing of [null, undefined, '', {}, { fArray: 'x' }, { fArray: [0, 0] }, { fArray: [0, 0, 0, 0] }]) {
      expect(spectrumBars(nothing)).toEqual({ bars: [], total: 0, max: 0 })
    }
    expect(spectrumBars({ fArray: [0, 1, 'a', -3, null, 2, 0] }, 2).total).toBe(3)
  })
  it('says that everything works when counts arrived', () => {
    expect(testVerdict(6312, false)).toEqual({ ok: true, title: 'Everything works', text: '6,312 counts in 10 seconds.' })
    expect(testVerdict(40, true).text).toContain('simulated board')
  })
  it('says what to check when none did', () => {
    const verdict = testVerdict(0, false)
    expect(verdict.ok).toBe(false)
    expect(verdict.text).toContain('threshold')
  })
})

describe('what the server said', () => {
  it('is passed on in its own words', () => {
    expect(serverSaid({ response: { data: { message: 'Stop the run first.' } } }, 'x')).toBe('Stop the run first.')
    expect(serverSaid({ response: { data: { error: 'Invalid module type.' } } }, 'x')).toBe('Invalid module type.')
  })
  it('falls back when it said nothing', () => {
    expect(serverSaid(new Error('Network Error'), 'The server did not answer.')).toBe('The server did not answer.')
    expect(serverSaid({ response: { data: { message: '  ' } } }, 'fallback')).toBe('fallback')
    expect(serverSaid(undefined, 'fallback')).toBe('fallback')
  })
})
