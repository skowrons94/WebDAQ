import { describe, expect, it } from 'vitest'
import {
  bytesWritten, channelProblems, DEAD_AFTER_S, formatBytes, formatPercent, MIN_RUN_FOR_FALL_S,
  recentMean, silentSeconds, statusLine, toneOf, type ChannelInput, type Problem,
} from '@/lib/channel-health'

const ok = { events: 1000, pileups: 10, lost: 0, saturations: 1 }
const input = (over: Partial<ChannelInput> = {}): ChannelInput => ({
  rates: ok, averageEvents: 1000, recentEvents: 1000, silentS: 0, runS: 300, ...over,
})
const running = { running: true, othersCount: true }

describe('channelProblems', () => {
  it('a normal channel has none', () => {
    expect(channelProblems(input(), running)).toEqual([])
    expect(toneOf([])).toBe('ok')
  })
  it('dead: silent long enough while another channel counts', () => {
    const silent = input({ rates: { events: 0, pileups: 0, lost: 0, saturations: 0 }, silentS: DEAD_AFTER_S })
    expect(channelProblems(silent, running)).toEqual(['dead'])
    expect(toneOf(['dead'])).toBe('error')
    expect(channelProblems({ ...silent, silentS: DEAD_AFTER_S - 1 }, running)).toEqual([])
    expect(channelProblems(silent, { running: true, othersCount: false })).toEqual([])
    expect(channelProblems(silent, { running: false, othersCount: true })).toEqual([])
  })
  it('falling: well below the run average, once the run is long enough', () => {
    expect(channelProblems(input({ recentEvents: 400 }), running)).toEqual(['falling'])
    expect(channelProblems(input({ recentEvents: 600 }), running)).toEqual([])
    expect(channelProblems(input({ recentEvents: 400, runS: MIN_RUN_FOR_FALL_S - 1 }), running)).toEqual([])
    expect(channelProblems(input({ recentEvents: 0.1, averageEvents: 0.5 }), running)).toEqual([])
    expect(channelProblems(input({ recentEvents: 400 }), { running: false, othersCount: true })).toEqual([])
  })
  it('pile-up, lost and saturation by their limits, most serious first', () => {
    const r = { events: 1000, pileups: 120, lost: 3, saturations: 20 }
    expect(channelProblems(input({ rates: r }), running)).toEqual(['lost', 'pileup', 'saturated'])
    expect(channelProblems(input({ rates: { ...ok, pileups: 100 } }), running)).toEqual([])
    expect(channelProblems(input({ rates: { ...ok, saturations: 10 } }), running)).toEqual([])
    // Between runs the ratios of the averages still count.
    expect(channelProblems(input({ rates: r }), { running: false, othersCount: true })).toEqual(['lost', 'pileup', 'saturated'])
    expect(toneOf(['pileup'])).toBe('warning')
  })
})

describe('history helpers', () => {
  it('silent seconds since the last count', () => {
    expect(silentSeconds([])).toBeNull()
    expect(silentSeconds([{ t: 1, v: 5 }, { t: 2, v: 0 }, { t: 40, v: 0 }])).toBe(39)
    expect(silentSeconds([{ t: 1, v: 0 }, { t: 30, v: 0 }])).toBe(29)
    expect(silentSeconds([{ t: 1, v: 0 }, { t: 30, v: 2 }])).toBe(0)
  })
  it('recent mean over the last seconds', () => {
    const s = [{ t: 1, v: 10 }, { t: 50, v: 10 }, { t: 55, v: 2 }, { t: 60, v: 4 }]
    expect(recentMean(s, 10)).toBe(3)
    expect(recentMean([], 10)).toBeNull()
  })
  it('bytes written from byte rates', () => {
    expect(bytesWritten([{ t: 1, v: 100 }, { t: 3, v: 100 }, { t: 5, v: 0 }])).toBe(300)
    expect(formatBytes(12.3 * 1024 * 1024)).toBe('12.3 MB')
  })
  it('percentages', () => {
    expect(formatPercent(0.123)).toBe('12 %')
    expect(formatPercent(0.0123)).toBe('1.2 %')
    expect(formatPercent(0)).toBe('0 %')
    expect(formatPercent(null)).toBe('—')
  })
})

describe('statusLine', () => {
  const verdict = (label: string, problems: Problem[], over: Partial<ChannelInput> = {}) =>
    ({ label, problems, input: input(over) })
  it('all fine: channels, rate, writing', () => {
    const line = statusLine({ channels: [verdict('ch 0', []), verdict('ch 1', [])], failedBoards: [], totalHz: 1550, writeBps: 24 * 1024, running: true })
    expect(line).toEqual({ tone: 'ok', text: 'All 2 channels OK · 1.55 kHz · writing 24.0 kB/s' })
  })
  it('problems first, the dead one first', () => {
    const line = statusLine({
      channels: [
        verdict('ch 0', ['pileup'], { rates: { ...ok, pileups: 120 } }),
        verdict('ch 1', ['dead'], { silentS: 40 }),
      ],
      failedBoards: [], totalHz: 1000, writeBps: 0, running: true,
    })
    expect(line).toEqual({ tone: 'error', text: 'ch 1: no events for 40 s · ch 0: 12 % pile-up' })
  })
  it('a failed board, and a count beyond the named ones', () => {
    const many = ['a', 'b', 'c'].map((l) => verdict(l, ['lost'], { rates: { ...ok, lost: 2 } }))
    const line = statusLine({ channels: many, failedBoards: ['Board 0'], totalHz: 1, writeBps: 0, running: true })
    expect(line.text).toBe('Board 0: board failure · a: 2.0 Hz lost · b: 2.0 Hz lost · 1 more')
  })
  it('between runs: which run, its average', () => {
    const line = statusLine({ channels: [verdict('ch 0', [])], failedBoards: [], totalHz: 1550, writeBps: 0, running: false, lastRun: 'Run 1, completed' })
    expect(line).toEqual({ tone: 'idle', text: 'Run 1, completed · 1.55 kHz average' })
  })
})
