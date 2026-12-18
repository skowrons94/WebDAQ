import { describe, expect, it } from 'vitest'
import { agoText, commandsBlocked, deviceStatus, mainReadings, plainNumber, pressureText, readingText, shownActions, sparkPoints } from '@/lib/slow-control'
import type { SlowDevice, SlowReading } from '@/lib/api'

const reading = (r: Partial<SlowReading>): SlowReading =>
  ({ id: 'p1', label: 'P1', unit: 'mbar', kind: 'pressure', value: null, status: 'ok', ...r })

describe('slow control display', () => {
  it('writes pressures in scientific notation with one decimal', () => {
    expect(pressureText(3.21e-6)).toBe('3.2e-6')
    expect(pressureText(1013)).toBe('1013')
    expect(pressureText(5.63)).toBe('5.6')
    expect(pressureText(0.1)).toBe('0.1')
    expect(pressureText(0.0456)).toBe('4.6e-2')
    expect(pressureText(0)).toBe('0')
    expect(readingText(reading({ value: 2.5e-8 }))).toBe('2.5e-8 mbar')
  })

  it('writes other numbers plainly', () => {
    expect(plainNumber(1500)).toBe('1500')
    expect(plainNumber(21.456)).toBe('21.46')
    expect(readingText(reading({ kind: 'speed', unit: 'Hz', value: 1500 }))).toBe('1500 Hz')
    expect(readingText(reading({ kind: 'state', unit: '', value: 'Running' }))).toBe('Running')
  })

  it('says why a reading has no value', () => {
    expect(readingText(reading({ status: 'underrange', value: 1e-12 }))).toBe('Under range')
    expect(readingText(reading({ status: 'no_sensor' }))).toBe('No sensor')
    expect(readingText(reading({ status: 'off' }))).toBe('Off')
    expect(readingText(reading({ status: 'error', text: 'Sensor error' }))).toBe('Sensor error')
    expect(readingText(reading({ value: null }))).toBe('—')
  })

  it('maps device states onto the status badge', () => {
    expect(deviceStatus('ok').state).toBe('ready')
    expect(deviceStatus('stale')).toEqual({ state: 'warning', label: 'No answer' })
    expect(deviceStatus('error').state).toBe('error')
    expect(deviceStatus('off').state).toBe('off')
    expect(deviceStatus('busy')).toEqual({ state: 'warning', label: 'In use elsewhere' })
    expect(deviceStatus(undefined).state).toBe('unknown')
  })

  it('shows a pump by its state and speed on the Overview', () => {
    const pump = {
      id: 'd', label: 'Turbo', driver: 'edwards_next', kind: 'pump', port: 'x', enabled: true, poll_s: 2, state: 'ok', actions: [],
      readings: [reading({ id: 's', kind: 'state', value: 'Running' }), reading({ id: 'f', kind: 'speed', value: 1500 }),
                 reading({ id: 't', kind: 'temperature', value: 30 })],
    } as SlowDevice
    expect(mainReadings(pump).map((r) => r.id)).toEqual(['s', 'f'])
    expect(mainReadings({ ...pump, kind: 'gauge' }).length).toBe(3)
  })

  it('leaves a chassis output never set off the Overview', () => {
    const chassis = {
      id: 'c', label: 'cDAQ', driver: 'ni_cdaq', kind: 'io', port: 'x', enabled: true, poll_s: 1, state: 'ok', actions: [],
      readings: [reading({ id: 'valve', kind: 'state', value: 'Closed' }), reading({ id: 'relay', kind: 'state', value: null, status: 'unknown', text: 'Unknown' }),
                 reading({ id: 'moving', kind: 'state', value: null, status: 'moving', text: 'Moving' }),
                 reading({ id: 't1', kind: 'temperature', value: -201 })],
    } as SlowDevice
    expect(mainReadings(chassis).map((r) => r.id)).toEqual(['valve', 'moving', 't1'])
  })

  it('draws sparklines on a log scale for pressures and says how long ago', () => {
    expect(sparkPoints([1e-6], 80, 20, true)).toBe('')
    const pts = sparkPoints([1e-6, 1e-5, 1e-4], 80, 20, true).split(' ')
    expect(pts).toHaveLength(3)
    expect(Number(pts[1].split(',')[1])).toBeCloseTo(10, 0)   // the middle decade sits in the middle
    expect(agoText(Date.now() - 5000)).toBe('5 s ago')
    expect(agoText(null)).toBe('')
  })
})

describe('what a card offers', () => {
  const r = (id: string, label: string, kind: string, status = 'ok', default_label = label) =>
    ({ id, label, default_label, unit: '', kind, value: 1, status, at: 0 }) as any
  const gauge = {
    id: 'g', label: 'Gauges', kind: 'gauge', state: 'ok', connected: true,
    readings: [r('p1', 'Target PKR', 'pressure'), r('p5', 'Gauge 5', 'pressure', 'no_sensor')],
    actions: [{ id: 'gauge1_on', label: 'Gauge 1 on' }, { id: 'gauge5_on', label: 'Gauge 5 on' }],
  } as any

  it('hides empty gauge channels and names buttons after the channel', () => {
    expect(shownActions(gauge).map((a) => a.label)).toEqual(['Target PKR on'])
    expect(mainReadings(gauge).map((x) => x.id)).toEqual(['p1'])
  })

  it('shows a cryopump by its stage temperatures', () => {
    const cryo = { ...gauge, kind: 'pump', readings: [r('state', 'State', 'state'), r('t1', 'First stage', 'temperature'),
      r('t2', 'Second stage', 'temperature'), r('p', 'Pressure', 'pressure')] }
    expect(mainReadings(cryo).map((x) => x.id)).toEqual(['state', 't2', 't1'])
  })

  it('blocks commands while the device is silent or off', () => {
    expect(commandsBlocked(gauge)).toBeNull()
    expect(commandsBlocked({ ...gauge, state: 'stale' })).toMatch('has not answered')
    expect(commandsBlocked({ ...gauge, state: 'off' })).toBe('Reading is off for Gauges. Switch it on first.')
  })
})
