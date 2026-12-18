import { describe, expect, it } from 'vitest'
import type { SlowDevice, SlowReading } from '@/lib/api'
import { schemeActions, schemeState } from '@/lib/slow-control'

const reading = (r: Partial<SlowReading>): SlowReading =>
  ({ id: 'x', label: 'X', unit: '', kind: 'state', value: null, status: 'ok', ...r }) as SlowReading

const chassis = (state = 'ok'): SlowDevice => ({
  id: 'c', label: 'cDAQ', driver: 'ni_cdaq', kind: 'io', port: 'x', enabled: true, poll_s: 2, state,
  readings: [
    reading({ id: 'bypass_valve', label: 'Bypass valve', value: 'Open' }),
    reading({ id: 'cryo_valve', label: 'Cryo valve', value: 'Closed' }),
    reading({ id: 'venting_valve', label: 'Venting valve', value: null, status: 'moving' as SlowReading['status'], text: 'Moving' }),
    reading({ id: 'tetramm_power', label: 'TetrAMM power', value: null, status: 'unknown' as SlowReading['status'], text: 'Unknown' }),
    reading({ id: 'inlet_valve', label: 'Inlet valve', value: null, status: 'error', text: 'Both switches on' }),
    reading({ id: 't1', label: 'Temperature 1', kind: 'temperature', unit: '°C', value: -201 }),
  ],
  actions: [
    { id: 'bypass_valve_on', label: 'Open', reading: 'bypass_valve' },
    { id: 'bypass_valve_off', label: 'Close', reading: 'bypass_valve' },
    { id: 'tetramm_power_cycle', label: 'Power cycle', reading: 'tetramm_power' },
  ],
})

const pump: SlowDevice = {
  id: 'p', label: 'Scroll pump', driver: 'edwards_nxds', kind: 'pump', port: 'x', enabled: true, poll_s: 2, state: 'ok',
  readings: [reading({ id: 'state', label: 'State', value: 'Running' })],
  actions: [{ id: 'start', label: 'Start' }, { id: 'stop', label: 'Stop', danger: true }],
}

describe('a scheme item', () => {
  it('takes its tone from its reading', () => {
    const d = [chassis()]
    const tone = (reading: string) => schemeState({ type: 'valve', device: 'cDAQ', reading }, d).tone
    expect(tone('bypass_valve')).toBe('on')
    expect(tone('cryo_valve')).toBe('off')
    expect(tone('venting_valve')).toBe('moving')
    expect(tone('tetramm_power')).toBe('unknown')
    expect(tone('inlet_valve')).toBe('error')
    expect(schemeState({ type: 'value', device: 'cDAQ', reading: 't1' }, d)).toMatchObject({ tone: 'neutral', text: '-201 °C' })
  })

  it('says when its device is missing, silent or in use elsewhere', () => {
    expect(schemeState({ type: 'valve', device: 'Gauge', reading: 'p1' }, [chassis()])).toMatchObject({ tone: 'missing', text: 'Not here' })
    expect(schemeState({ type: 'valve', device: 'cDAQ', reading: 'nothing' }, [chassis()]).tone).toBe('missing')
    expect(schemeState({ type: 'valve', device: 'cdaq ', reading: 'cryo_valve' }, [chassis()]).tone).toBe('off')
    expect(schemeState({ type: 'valve', device: 'cDAQ', reading: 'cryo_valve' }, [chassis('stale')])).toMatchObject({ tone: 'quiet', text: 'No answer' })
    expect(schemeState({ type: 'valve', device: 'cDAQ', reading: 'cryo_valve' }, [chassis('busy')]).text).toBe('In use elsewhere')
  })

  it('offers the commands of its own row, or a pump its device\'s', () => {
    expect(schemeActions({ type: 'valve', device: 'cDAQ', reading: 'bypass_valve' }, chassis()).map((a) => a.id))
      .toEqual(['bypass_valve_on', 'bypass_valve_off'])
    expect(schemeActions({ type: 'value', device: 'cDAQ', reading: 't1' }, chassis())).toEqual([])
    expect(schemeActions({ type: 'pump', device: 'Scroll pump', reading: 'state' }, pump).map((a) => a.id)).toEqual(['start', 'stop'])
    expect(schemeActions({ type: 'gauge', device: 'Scroll pump', reading: 'state' }, pump)).toEqual([])
    // A valve the device moves by itself (a cryopump's forevacuum valve): no buttons.
    expect(schemeActions({ type: 'valve', device: 'Scroll pump', reading: 'state' }, pump)).toEqual([])
    expect(schemeActions({ type: 'pump', device: 'x', reading: 'state' }, undefined)).toEqual([])
  })
})
