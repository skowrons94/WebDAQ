import { describe, expect, it } from 'vitest'
import { connectionLight } from '@/lib/metric-store'
import { tetrammAddressProblem } from '@/components/daq-state'

describe('the Stats light', () => {
  it('is not green when the store opens but receives no rates', () => {
    const light = connectionLight({ reachable: true, error: '', backend: 'builtin',
      receiving_error: 'The built-in store is not receiving rates: port 2003 is already used by another program.' },
    'localhost', 80)
    expect(light.state).toBe('down')
    expect(light.text).toBe('Not receiving rates')
  })
  it('is green when it receives', () => {
    expect(connectionLight({ reachable: true, error: '', backend: 'builtin', receiving_error: '' }, 'x', 1).state).toBe('ok')
  })
})

describe('a typed TetrAMM address', () => {
  it('is checked before it is sent', () => {
    expect(tetrammAddressProblem('', '10001')).toMatch(/address/)
    expect(tetrammAddressProblem('10.0.0.9', 'abc')).toMatch(/port/)
    expect(tetrammAddressProblem('10.0.0.9', '70000')).toMatch(/port/)
    expect(tetrammAddressProblem('10.0.0.9 ; x', '10001')).toMatch(/letters/)
    expect(tetrammAddressProblem('10.0.0.9', '10001')).toBeNull()
  })
})
