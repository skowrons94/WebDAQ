import { describe, expect, it } from 'vitest'
import {
  frozenAge, hasSample, metricSampleLine, metricsState, psdLimitation, settingsSaveState, splitReader,
} from '@/lib/hardware-views'

describe('metricsState', () => {
  const on = { path: 'a', enabled: true }
  it('tells nothing configured from configured and waiting', () => {
    expect(metricsState([], {})).toBe('none')
    expect(metricsState([on], {})).toBe('awaiting')
    expect(metricsState([on], { a: { value: null, timestamp: null } })).toBe('awaiting')
    expect(metricsState([on], { a: { value: 0, timestamp: 't' } })).toBe('reading')
  })
  it('all switched off is its own state', () => {
    expect(metricsState([{ path: 'a', enabled: false }], { a: { value: 3, timestamp: 't' } })).toBe('off')
  })
  it('zero is a sample', () => {
    expect(hasSample({ value: 0, timestamp: null })).toBe(true)
    expect(hasSample(undefined)).toBe(false)
  })
})

describe('metricSampleLine', () => {
  const fmt = (t: string) => `@${t}`
  it('names the sample time, or why there is none', () => {
    expect(metricSampleLine(false, undefined, fmt)).toBe('Switched off')
    expect(metricSampleLine(true, undefined, fmt)).toBe('No sample yet')
    expect(metricSampleLine(true, { value: null, timestamp: null }, fmt)).toBe('No recent sample')
    expect(metricSampleLine(true, { value: 2, timestamp: '10:00' }, fmt)).toBe('Sample at @10:00')
  })
})

describe('frozenAge', () => {
  it('counts seconds, minutes, hours', () => {
    expect(frozenAge(0, 12_000)).toBe('12 s')
    expect(frozenAge(0, 185_000)).toBe('3 min')
    expect(frozenAge(0, 3_900_000)).toBe('1 h 5 min')
    expect(frozenAge(1000, 0)).toBe('0 s')
  })
})

describe('psdLimitation', () => {
  it('blames the firmware of a CAEN board on DPP-PHA', () => {
    expect(psdLimitation({ driver: 'caen', dpp: 'DPP-PHA' }, false)?.kind).toBe('firmware')
  })
  it('blames the board otherwise', () => {
    expect(psdLimitation({ driver: 'caen', dpp: 'Simulated board', simulated: true }, false)?.kind).toBe('board')
    expect(psdLimitation({ vendor: 'sis3316', dpp: 'SIS3316' }, false)?.kind).toBe('board')
    expect(psdLimitation({ driver: 'mylab' }, false)?.kind).toBe('board')
  })
  it('null for a board with pulse shape', () => {
    expect(psdLimitation({ driver: 'caen', dpp: 'DPP-PSD' }, true)).toBeNull()
  })
})

describe('settingsSaveState', () => {
  it('says how many values, where, and when they apply', () => {
    expect(settingsSaveState(null, { running: false, online: false })).toBe('No unsaved changes.')
    expect(settingsSaveState({ board: { a: 1 }, channels: { '0': { t: 1, g: 2 } } }, { running: false, online: false }))
      .toBe('3 unsaved values (board-wide and channel 0); saving applies at the next run.')
    expect(settingsSaveState({ channels: { '0': { t: 1 }, '1': { t: 1 } } }, { running: true, online: true }))
      .toBe('2 unsaved values (channels 0, 1); saving applies at once.')
  })
})

describe('splitReader', () => {
  it('moves module paths out of the plain reading note', () => {
    expect(splitReader('numpy (three lines, in the documentation); app.hardware.daq.listmode.read_list_mode'))
      .toEqual({ plain: 'numpy (three lines, in the documentation)', code: ['app.hardware.daq.listmode.read_list_mode'] })
    expect(splitReader('ROOT')).toEqual({ plain: 'ROOT', code: [] })
  })
})
