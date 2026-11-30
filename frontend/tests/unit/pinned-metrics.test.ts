import { describe, expect, it } from 'vitest'
import {
  formatPinnedValue, formatReadingAuto, isPinned, MAX_PINNED, pinRequests, togglePin, withDecimals,
} from '@/lib/pinned-metrics'

describe('pinned metrics', () => {
  it('a card shows the decimals it was given', () => {
    expect(formatPinnedValue(399.8712, 1)).toBe('399.9')
    expect(formatPinnedValue(399.8712, 0)).toBe('400')
    expect(formatPinnedValue(-0.25, 3)).toBe('-0.250')
    expect(formatPinnedValue(0, 2)).toBe('0.00')
  })
  it('without decimals the size of the value decides', () => {
    expect(formatPinnedValue(399.8712, null)).toBe(formatReadingAuto(399.8712))
    expect(formatReadingAuto(399.8712)).toBe('399.9')
    expect(formatReadingAuto(1.23456)).toBe('1.235')
    expect(formatReadingAuto(0)).toBe('0')
    expect(formatReadingAuto(2.5e-7)).toBe('2.500e-7')
  })
  it('a value the decimals cannot show is given with its exponent, not as 0.00', () => {
    expect(formatPinnedValue(3e-7, 2)).toBe('3.00e-7')
    expect(formatPinnedValue(4.2e9, 0)).toBe('4.2e+9')
    // 0.006 still rounds to something visible at two decimals.
    expect(formatPinnedValue(0.006, 2)).toBe('0.01')
  })
  it('no reading is a dash, never a zero', () => {
    for (const nothing of [null, undefined, NaN, Infinity]) {
      expect(formatPinnedValue(nothing, 2)).toBe('—')
    }
  })
  it('pinning adds at the end and unpinning removes', () => {
    const one = togglePin([], 'lab.vacuum')
    expect(one).toEqual([{ path: 'lab.vacuum', decimals: null }])
    const two = togglePin(one as any, 'lab.temperature')
    expect((two as any[]).map(p => p.path)).toEqual(['lab.vacuum', 'lab.temperature'])
    expect(togglePin(two as any, 'lab.vacuum')).toEqual([{ path: 'lab.temperature', decimals: null }])
    expect(isPinned(two as any, 'lab.vacuum')).toBe(true)
    expect(isPinned(two as any, 'lab.other')).toBe(false)
  })
  it('a full row refuses another pin with a sentence, but still lets one go', () => {
    const full = Array.from({ length: MAX_PINNED }, (_, i) => ({ path: `m.${i}`, decimals: null }))
    expect(togglePin(full, 'one.more')).toMatch(/At most 12 metrics/)
    expect(togglePin(full, 'm.0')).toHaveLength(MAX_PINNED - 1)
  })
  it('decimals change on one card only, and "auto" clears them', () => {
    const pins = [{ path: 'a', decimals: null }, { path: 'b', decimals: 2 }]
    expect(withDecimals(pins, 'a', '3')).toEqual([{ path: 'a', decimals: 3 }, { path: 'b', decimals: 2 }])
    expect(withDecimals(pins, 'b', 'auto')).toEqual([{ path: 'a', decimals: null }, { path: 'b', decimals: null }])
    expect(withDecimals(pins, 'b', '42')[1].decimals).toBe(9)
    expect(withDecimals(pins, 'b', '-1')[1].decimals).toBe(null)
  })
  it('only the path and the decimals are sent back to the server', () => {
    expect(pinRequests([{ path: 'a', label: 'A', unit: 'V', decimals: 1, enabled: true } as any]))
      .toEqual([{ path: 'a', decimals: 1 }])
  })
})
