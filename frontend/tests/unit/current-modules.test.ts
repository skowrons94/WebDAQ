import { describe, expect, it } from 'vitest'
import {
  BUILTIN_MODULES, moduleFieldLabel, moduleFormPayload, moduleFormProblem, moduleFormValues, moduleLabel,
} from '@/lib/current-modules'
import type { CurrentModuleField } from '@/lib/api'

const schema: CurrentModuleField[] = [
  { key: 'bias', label: 'Bias', type: 'number', default: 10, unit: 'V', minimum: 0, maximum: 100 },
  { key: 'range', label: 'Range', type: 'choice', default: 'auto', choices: ['auto', '2uA'] },
  { key: 'address', label: 'Address', type: 'text', default: '' },
  { key: 'filter', label: 'Filter', type: 'boolean', default: false },
]

describe('current modules drawn from their schema', () => {
  it('the four built-in modules are known without the server', () => {
    expect(BUILTIN_MODULES.map((m) => m.key)).toEqual(['none', 'tetramm', 'rbd9103', 'graphite'])
    expect(BUILTIN_MODULES.every((m) => m.builtin && !m.generic_settings && m.available)).toBe(true)
    expect(moduleLabel(BUILTIN_MODULES, 'tetramm')).toBe('TetrAMM')
    expect(moduleLabel(BUILTIN_MODULES, 'keithley')).toBe('keithley')
  })
  it('a label carries its unit', () => {
    expect(moduleFieldLabel(schema[0])).toBe('Bias (V)')
    expect(moduleFieldLabel(schema[1])).toBe('Range')
  })
  it('the form starts from the stored settings, and from the defaults where there are none', () => {
    expect(moduleFormValues(schema, { bias: 42.5, filter: true })).toEqual(
      { bias: '42.5', range: 'auto', address: '', filter: true })
    expect(moduleFormValues(schema, undefined)).toEqual(
      { bias: '10', range: 'auto', address: '', filter: false })
  })
  it('a number that is not one, or outside its limits, is said before it is sent', () => {
    const values = moduleFormValues(schema, undefined)
    expect(moduleFormProblem(schema, values)).toBe(null)
    expect(moduleFormProblem(schema, { ...values, bias: 'high' })).toBe('Bias must be a number.')
    expect(moduleFormProblem(schema, { ...values, bias: '' })).toBe('Bias must be a number.')
    expect(moduleFormProblem(schema, { ...values, bias: '-1' })).toBe('Bias cannot be below 0 V.')
    expect(moduleFormProblem(schema, { ...values, bias: '101' })).toBe('Bias cannot be above 100 V.')
    expect(moduleFormProblem(schema, { ...values, bias: '2,5' })).toBe(null)
  })
  it('what is sent has the types the server checks', () => {
    expect(moduleFormPayload(schema, { bias: ' 2,5 ', range: '2uA', address: ' COM3 ', filter: true })).toEqual(
      { bias: 2.5, range: '2uA', address: 'COM3', filter: true })
  })
})
