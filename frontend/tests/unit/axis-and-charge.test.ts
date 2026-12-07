import { describe, expect, it } from 'vitest'

import { tickNumber } from '@/lib/chart-format'
import { formatCharge } from '@/lib/format-charge'

describe('tickNumber', () => {
  it('writes ticks out, as both axes do', () => {
    expect(tickNumber(380)).toBe('380')
    expect(tickNumber(190)).toBe('190')
    expect(tickNumber(12345)).toBe('12300')
    expect(tickNumber(0.0123)).toBe('0.0123')
    expect(tickNumber(0)).toBe('0')
  })

  it('uses an exponent only far from 1', () => {
    expect(tickNumber(2.5e7)).toBe('2.5e7')
    expect(tickNumber(4e-5)).toBe('4.0e-5')
    expect(tickNumber(NaN)).toBe('')
  })
})

describe('formatCharge', () => {
  it('says nothing for a charge not recorded', () => {
    expect(formatCharge(null)).toBe('—')
    expect(formatCharge(undefined)).toBe('—')
  })

  it('picks µC, mC or C', () => {
    expect(formatCharge(12.5)).toBe('12.50 µC')
    expect(formatCharge(1510)).toBe('1.510 mC')
    expect(formatCharge(2.5e6)).toBe('2.500 C')
  })
})
