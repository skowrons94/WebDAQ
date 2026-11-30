import { describe, expect, it } from 'vitest'
import {
  fieldLabel, keyFromLabel, parameterInputs, parameterPayload, parameterProblem, parameterText,
} from '@/lib/run-parameters'
import type { RunField } from '@/lib/api'

const pressure: RunField = { key: 'gas_pressure', label: 'Gas pressure', type: 'number', unit: 'mbar', carry_over: true }
const beam: RunField = { key: 'beam', label: 'Beam', type: 'choice', choices: ['p', 'alpha'], carry_over: false }
const crew: RunField = { key: 'crew', label: 'Shift crew', type: 'text', carry_over: true }

describe('run parameters', () => {
  it('a label carries its unit', () => {
    expect(fieldLabel(pressure)).toBe('Gas pressure (mbar)')
    expect(fieldLabel(beam)).toBe('Beam')
  })
  it('a recorded value is read with the unit it was recorded in, not today\'s', () => {
    expect(parameterText({ value: 0.35, label: 'Gas pressure', type: 'number', unit: 'mbar' })).toBe('0.35 mbar')
    expect(parameterText({ value: 'p', label: 'Beam', type: 'choice' })).toBe('p')
    expect(parameterText({ value: 0, label: 'Offset', type: 'number', unit: 'V' })).toBe('0 V')
    expect(parameterText(undefined)).toBe(undefined)
  })
  it('a key is made from a label the way the server accepts it', () => {
    expect(keyFromLabel('Gas pressure')).toBe('gas_pressure')
    expect(keyFromLabel('  Énergie du faisceau (keV) ')).toBe('energie_du_faisceau_kev')
    expect(keyFromLabel('2nd target')).toBe('p_2nd_target')
    expect(keyFromLabel('x'.repeat(60))).toHaveLength(40)
    for (const label of ['Gas pressure', 'Énergie (keV)', '2nd target', 'a--b']) {
      expect(keyFromLabel(label)).toMatch(/^[a-z][a-z0-9_]{0,39}$/)
    }
  })
  it('inputs start from what the run recorded, empty where it recorded nothing', () => {
    const recorded = { gas_pressure: { value: 0.35, label: 'Gas pressure', type: 'number' as const, unit: 'mbar' } }
    expect(parameterInputs([pressure, beam], recorded)).toEqual({ gas_pressure: '0.35', beam: '' })
    expect(parameterInputs([pressure], undefined)).toEqual({ gas_pressure: '' })
  })
  it('only a number field can hold something that is not a number', () => {
    expect(parameterProblem([pressure, crew], { gas_pressure: 'high', crew: 'A, B' })).toBe('Gas pressure is a number.')
    expect(parameterProblem([pressure, crew], { gas_pressure: '0,35', crew: '12 people' })).toBe(null)
    expect(parameterProblem([pressure], { gas_pressure: '' })).toBe(null)
    expect(parameterProblem([pressure], {})).toBe(null)
  })
  it('what is sent: every parameter of the list, a decimal comma as a point', () => {
    expect(parameterPayload([pressure, beam, crew], { gas_pressure: ' 0,35 ', crew: 'A, B' }))
      .toEqual({ gas_pressure: '0.35', beam: '', crew: 'A, B' })
  })
})

import { runTypeChoices, runTypeLabel, typeValueFromLabel } from '@/lib/run-parameters'
import type { RunType } from '@/lib/api'

describe('run types', () => {
  const types: RunType[] = [
    { value: 'source', label: 'Source run', beam: false },
    { value: 'in-beam', label: 'In beam', beam: true },
  ]
  it('a type is shown by the experiment\'s label; one from an earlier list by its value, tidied', () => {
    expect(runTypeLabel(types, 'source')).toBe('Source run')
    expect(runTypeLabel(types, 'long_run')).toBe('Long run')
    expect(runTypeLabel(types, null)).toBe('')
  })
  it('a run keeps its own type among the choices even after the list dropped it', () => {
    expect(runTypeChoices(types, 'in-beam')).toHaveLength(2)
    expect(runTypeChoices(types, '')).toHaveLength(2)
    expect(runTypeChoices(types, 'longrun').map((t) => t.value)).toEqual(['source', 'in-beam', 'longrun'])
  })
  it('a value is made from a label the way the server accepts it', () => {
    expect(typeValueFromLabel('Long run')).toBe('long-run')
    expect(typeValueFromLabel(' Étalonnage (60Co) ')).toBe('etalonnage-60co')
    for (const label of ['Long run', 'Étalonnage (60Co)', '2 sources']) {
      expect(typeValueFromLabel(label)).toMatch(/^[a-z0-9][a-z0-9_-]{0,31}$/)
    }
  })
})
