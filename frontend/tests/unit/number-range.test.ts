import { describe, expect, it } from 'vitest'
import { rangeText } from '@/lib/number-range'

describe('rangeText', () => {
  it('shows the range a number field takes', () => {
    expect(rangeText(0, 16383)).toBe('0–16383')
    expect(rangeText('0', '100')).toBe('0–100')
    expect(rangeText(1)).toBe('≥ 1')
    expect(rangeText(undefined, 5)).toBe('≤ 5')
    expect(rangeText(0.1, '')).toBe('≥ 0.1')
    expect(rangeText()).toBe('')
  })
})
