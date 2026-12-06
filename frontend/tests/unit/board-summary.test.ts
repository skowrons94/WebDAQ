import { describe, expect, it } from 'vitest'
import { boardKey, formatPercent, formatWriteRate, summarizeBoard } from '../../src/lib/board-summary'

describe('a board card\'s numbers', () => {
  it('adds the channels and finds the busiest', () => {
    const s = summarizeBoard({
      webdaq_id: '0', write_rate: 2 * 1024 ** 2,
      channels: [
        { channel: 0, event_rate: 2000, pileup_rate: 100, lost_rate: 0, satu_rate: 0 },
        { channel: 1, event_rate: 0 },
        { channel: 3, event_rate: 3000, pileup_rate: 150, lost_rate: 50, satu_rate: 5 },
      ],
    })
    expect(s.rate).toBe(5000)
    expect(s.counting).toBe(2)
    expect(s.busiest).toEqual({ channel: 3, rate: 3000 })
    expect(s.pileup).toBeCloseTo(0.05)
    expect(s.lost).toBeCloseTo(50 / 5050)
    expect(s.saturated).toBeCloseTo(0.001)
    expect(formatWriteRate(s.writeBps)).toBe('2.0 MB/s')
  })
  it('has no fractions without events', () => {
    const s = summarizeBoard({ board_id: 2, channels: [{ channel: 0, event_rate: 0 }] })
    expect(s.busiest).toBeNull()
    expect(s.pileup).toBeNull()
    expect(formatPercent(s.pileup)).toBe('—')
    expect(boardKey({ board_id: 2 })).toBe('2')
  })
  it('formats percentages and disk rates', () => {
    expect(formatPercent(0)).toBe('0 %')
    expect(formatPercent(0.0003)).toBe('0.03 %')
    expect(formatPercent(0.048)).toBe('4.8 %')
    expect(formatPercent(0.25)).toBe('25 %')
    expect(formatWriteRate(0)).toBe('0 B/s')
    expect(formatWriteRate(820 * 1024)).toBe('820 kB/s')
    expect(formatWriteRate(12.4 * 1024 ** 2)).toBe('12 MB/s')
  })
})
