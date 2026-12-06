import { describe, expect, it } from 'vitest'

import { nodeSummary } from '../../src/lib/analysis-text'
import { dayRangeText, exportScope, NO_LOGBOOK_FILTERS } from '../../src/lib/logbook'
import { formatSupport, registerNote, sampleText, statsAbsence, toSeconds } from '../../src/lib/run-detail'

describe('logbook export scope', () => {
  it('names the whole logbook without dates', () => {
    expect(exportScope(NO_LOGBOOK_FILTERS)).toEqual({ label: 'Export entire logbook', note: null })
  })
  it('names the actual days of a range', () => {
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, from: '2026-12-01', to: '2026-12-07' }).label).toBe('Export 1–7 Dec 2026')
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, from: '2026-11-28', to: '2026-12-03' }).label).toBe('Export 28 Nov – 3 Dec 2026')
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, from: '2025-12-30', to: '2026-01-02' }).label).toBe('Export 30 Dec 2025 – 2 Jan 2026')
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, from: '2026-12-04', to: '2026-12-04' }).label).toBe('Export 4 Dec 2026')
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, from: '2026-12-04' }).label).toBe('Export from 4 Dec 2026 to today')
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, to: '2026-12-04' }).label).toBe('Export up to 4 Dec 2026')
  })
  it('says that a text filter does not narrow the file', () => {
    const withText = exportScope({ ...NO_LOGBOOK_FILTERS, q: 'beam', from: '2026-12-01', to: '2026-12-07' })
    expect(withText.label).toBe('Export 1–7 Dec 2026')
    expect(withText.note).toMatch(/not applied.*of these days/)
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, types: ['problem'] }).note).toMatch(/in the logbook/)
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, from: '2026-12-01' }).note).toBeNull()
  })
  it('ignores a date that is not one', () => {
    expect(dayRangeText('2026-12-01', '')).toBe('')
    expect(exportScope({ ...NO_LOGBOOK_FILTERS, from: 'yesterday' }).label).toBe('Export entire logbook')
  })
})

describe('completed run', () => {
  it('counts samples', () => {
    expect(sampleText(51200, 2000, true)).toBe('showing 2,000 of 51,200 samples')
    expect(sampleText(1, 1, false)).toBe('1 sample')
    expect(sampleText(300, 300, true)).toBe('300 samples')
  })
  it('tells a missing recording from metrics never chosen', () => {
    expect(statsAbsence({ available: false, columns: [], n_samples: 0 }).title).toBe('No statistics recorded')
    expect(statsAbsence({ available: true, columns: ['Time [s]'], n_samples: 0 }).title).toBe('No metrics chosen')
    expect(statsAbsence({ available: true, columns: ['Time [s]', 'HV'], n_samples: 0 }).text).toContain('1 metric,')
  })
  it('says an empty register snapshot is empty', () => {
    expect(registerNote(0, 0, '')).toBe('No register snapshot')
    expect(registerNote(40, 0, ' gain ')).toBe('No register matches "gain"')
    expect(registerNote(40, 40, '')).toBeNull()
  })
  it('says whether RUReader reads the format', () => {
    expect(formatSupport({ format: 'caendat', analysable: true, reason: null }).supported).toBe(true)
    expect(formatSupport({ format: 'hdf5', analysable: false, reason: 'SIS3316 runs are HDF5 files.' }))
      .toEqual({ supported: false, text: 'SIS3316 runs are HDF5 files.' })
    expect(formatSupport({ format: 'hdf5', analysable: false, reason: null }).text).toBe('SIS3316 HDF5 cannot be converted. RUReader reads .caendat only.')
    expect(formatSupport(undefined).supported).toBeNull()
    // A run saved as coincidences only converts like any run.
    expect(formatSupport({ format: 'coincidences', analysable: true, reason: null }))
      .toEqual({ supported: true, text: 'Coincidence file (.wdqc).' })
  })
  it('keeps the recorded start time to the second', () => {
    expect(toSeconds('2026-12-01 20:10:05.123456')).toBe('2026-12-01 20:10:05')
    expect(toSeconds('2026-12-01 20:10:05')).toBe('2026-12-01 20:10:05')
  })
})

describe('analysis library', () => {
  it('keeps the first sentence', () => {
    expect(nodeSummary('Bin-integrated Gaussian plus linear background. Poisson likelihood when few counts.'))
      .toBe('Bin-integrated Gaussian plus linear background.')
    expect(nodeSummary('scale 0.9933 then offset. More.')).toBe('scale 0.9933 then offset.')
    expect(nodeSummary('Join X and Y by run number; plot statistical error bars.')).toBe('Join X and Y by run number')
    expect(nodeSummary('x'.repeat(100)).length).toBe(80)
  })
})

describe('help search with task words', () => {
  it('finds the manual sections a shifter would look for', async () => {
    const fs = await import('node:fs')
    const path = await import('node:path')
    const { search, sections } = await import('../../src/lib/help')
    const dir = path.resolve(__dirname, '../../../doc')
    const files = fs.readdirSync(dir).filter((f: string) => f.endsWith('.md'))
    const docs = files.map((f: string) => ({ id: f.slice(0, -3), group: 'Guides', title: f }))
    const index = files.flatMap((f: string) => sections(f.slice(0, -3), fs.readFileSync(path.join(dir, f), 'utf-8')))
    for (const words of ['gain', 'Save to disk', 'dead time', 'calibration']) {
      expect(search(index, docs, words).length, words).toBeGreaterThan(0)
    }
    // The words as the screen says them first, not a section that merely has all three.
    expect(search(index, docs, 'Save to disk')[0].title).toMatch(/run/i)
  })
})
