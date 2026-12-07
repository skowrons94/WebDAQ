import { describe, expect, it } from 'vitest'
import { chargeUnitFor, formatChargeIn } from '@/lib/format-charge'
import { chargeUnit } from '@/lib/chart-format'

describe('one charge unit per column', () => {
  it('picks the unit of the largest charge', () => {
    expect(chargeUnitFor([242.87, 1237, null])).toBe('mC')
    expect(chargeUnitFor([242.87, 12])).toBe('µC')
    expect(formatChargeIn(242.87, 'mC')).toBe('0.243 mC')
    expect(formatChargeIn(null, 'mC')).toBe('—')
  })
  it('a chart axis switches where the header does', () => {
    expect(chargeUnit(167.56).unit).toBe('µC')
    expect(chargeUnit(1500).unit).toBe('mC')
  })
})

import { measuredValues } from '@/components/analysis/results'
describe('the analysis summary as a table', () => {
  it('lists each value with where it sits', () => {
    const rows = measuredValues({ '7': { yield: { value: 206.1, error: 1.09, unit: 'counts/µC' } }, note: 'x' })
    expect(rows).toEqual([{ where: 'run 7 · yield', value: 206.1, error: 1.09, unit: 'counts/µC' }])
  })
})
