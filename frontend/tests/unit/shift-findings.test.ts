import { describe, expect, it } from 'vitest'
import { conditionWords, currentValueText, valueInUnit, type RuleParams } from '@/lib/alarm-rules'
import { tidyChannelName } from '@/lib/board-label'

describe('pressures in rules read as on the gauges', () => {
  it('1e-6 mbar is "1.0e-6", not 0.000001', () => {
    expect(valueInUnit(1e-6, 'mbar')).toBe('1.0e-6')
    expect(valueInUnit(1013, 'mbar')).toBe('1013')
    expect(valueInUnit(0.000001, 'µA')).toBe('0.000001')
  })
  it('in the rule summary', () => {
    const params = { condition: 'above', threshold: 1e-6, unit: 'mbar', source: 'metric' } as unknown as RuleParams
    expect(conditionWords(params)).toBe('is above 1.0e-6 mbar')
  })
})

describe('an alarm\'s value now', () => {
  it('shown while on, in the gauge notation', () => {
    expect(currentValueText({ state: 'active', current_value: 6e-3, current_unit: 'mbar' })).toBe('Now 6.0e-3 mbar')
    expect(currentValueText({ state: 'acknowledged', current_value: 3.02, current_unit: 'µA' })).toBe('Now 3.02 µA')
  })
  it('nothing when not known or cleared', () => {
    expect(currentValueText({ state: 'active' })).toBe('')
    expect(currentValueText({ state: 'cleared', current_value: 1, current_unit: 'µA' })).toBe('')
  })
})

describe('old channel names', () => {
  it('"Board 0 - Channel 3 / Peak" as the site names it', () => {
    expect(tidyChannelName('Board 0 - Channel 3 / Peak', [{ id: '0', model_name: 'V1730' }])).toBe('V1730 0 · ch 3 / Peak')
    expect(tidyChannelName('Board 1 - Channel 2', [])).toBe('Board 1 · ch 2')
    expect(tidyChannelName('Target det / ROI 1', [])).toBe('Target det / ROI 1')
  })
})
