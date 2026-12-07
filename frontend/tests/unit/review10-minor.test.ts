import { describe, expect, it } from 'vitest'
import { routedNote } from '@/lib/alarm-rules'
import { refusedText, shortReason } from '@/lib/run-parameters'

describe('a refused run parameter', () => {
  it('is named once, with a short reason and no double full stop', () => {
    expect(shortReason('Beam energy', 'Beam energy is a number.')).toBe('must be a number')
    expect(refusedText([{ key: 'e', label: 'Beam energy', type: 'number' } as never], { e: 'Beam energy is a number.' }))
      .toBe('Beam energy not saved (must be a number)')
  })
})

describe('rules routed to a new destination', () => {
  it('are told in one line, or not at all', () => {
    expect(routedNote({ routed: ['Board failure'] })).toBe('"Board failure" now goes here too.')
    expect(routedNote({ routed: ['a', 'b'] })).toBe('2 rules that reached nobody now go here too.')
    expect(routedNote({ routed: [] })).toBeNull()
    expect(routedNote(undefined)).toBeNull()
  })
})
