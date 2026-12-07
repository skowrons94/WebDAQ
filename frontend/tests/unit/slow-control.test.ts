import { describe, expect, it } from 'vitest'
import { agoText, deviceStatus, mainReadings, plainNumber, pressureText, readingText, sparkPoints } from '@/lib/slow-control'
import type { SlowDevice, SlowReading } from '@/lib/api'

const reading = (r: Partial<SlowReading>): SlowReading =>
  ({ id: 'p1', label: 'P1', unit: 'mbar', kind: 'pressure', value: null, status: 'ok', ...r })

describe('slow control display', () => {
  it('writes pressures in scientific notation with one decimal', () => {
    expect(pressureText(3.21e-6)).toBe('3.2e-6')
    expect(pressureText(1013)).toBe('1.0e3')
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

  it('draws sparklines on a log scale for pressures and says how long ago', () => {
    expect(sparkPoints([1e-6], 80, 20, true)).toBe('')
    const pts = sparkPoints([1e-6, 1e-5, 1e-4], 80, 20, true).split(' ')
    expect(pts).toHaveLength(3)
    expect(Number(pts[1].split(',')[1])).toBeCloseTo(10, 0)   // the middle decade sits in the middle
    expect(agoText(Date.now() - 5000)).toBe('5 s ago')
    expect(agoText(null)).toBe('')
  })
})
