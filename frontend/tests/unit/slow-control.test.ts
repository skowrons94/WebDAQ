import { describe, expect, it } from 'vitest'
import { agoText, channelId, commandsBlocked, conditionRows, schemeProblem, deviceStatus, mainReadings, movedItem, newSchemeItem, plainNumber, pressureText, readingSuits, readingText, rowProblem, shownActions, snapPoint, sparkPoints, withConditions } from '@/lib/slow-control'
import type { SlowDevice, SlowReading } from '@/lib/api'

const reading = (r: Partial<SlowReading>): SlowReading =>
  ({ id: 'p1', label: 'P1', unit: 'mbar', kind: 'pressure', value: null, status: 'ok', ...r })
const device = (d: Partial<SlowDevice>): SlowDevice =>
  ({ id: d.label ?? 'd', label: 'd', driver: 'x', kind: 'io', port: 'p', enabled: true, poll_s: 2, state: 'ok', readings: [], actions: [], ...d })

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
    // A state that is off shows the word its rules use, not "Off".
    expect(readingText(reading({ kind: 'state', unit: '', value: 'stopped', status: 'off' }))).toBe('stopped')
    expect(readingText(reading({ kind: 'state', unit: '', value: 'fault', status: 'error', text: 'Fault: see the pump' })))
      .toBe('Fault: see the pump')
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

describe('interlock rows', () => {
  const requires = [
    { action: 'cryo_valve_on', when: [{ reading: 'bypass_valve', is: 'Closed' }], message: 'As LabVIEW.' },
    { action: 'cryo_valve_on', when: [{ device: 'Maxi Gauge', reading: 'p1', below: 0.01 }, { run: 'stopped' as const }], message: 'Vacuum.' },
    { action: 'venting_valve_on', when: [{ reading: 'ibf_ok', is: 'OK' }] },
  ]

  it('reads every rule of a command, keeping each message', () => {
    const rows = conditionRows(requires, 'cryo_valve_on')
    expect(rows.map((r) => [r.kind, r.device, r.reading, r.op, r.value, r.message])).toEqual([
      ['reading', '', 'bypass_valve', 'is', 'Closed', 'As LabVIEW.'],
      ['reading', 'Maxi Gauge', 'p1', 'below', '0.01', 'Vacuum.'],
      ['run', '', '', 'is', '', 'Vacuum.'],
    ])
  })

  it('writes them back as they were, other commands untouched', () => {
    const back = withConditions(requires, 'cryo_valve_on', conditionRows(requires, 'cryo_valve_on'))
    expect(back.filter((r) => r.action === 'venting_valve_on')).toEqual([requires[2]])
    expect(back.filter((r) => r.action === 'cryo_valve_on')).toEqual(requires.slice(0, 2))
  })

  it('takes numbers as numbers and refuses what cannot be saved', () => {
    const row = { kind: 'reading' as const, device: '', reading: 't2', op: 'below' as const, value: '2e1', message: '' }
    expect(withConditions([], 'x', [row])).toEqual([{ action: 'x', when: [{ reading: 't2', below: 20 }] }])
    expect(rowProblem({ ...row, value: 'cold' })).toMatch(/number/)
    expect(rowProblem({ ...row, reading: '' })).toMatch(/reading/)
    expect(withConditions(requires, 'cryo_valve_on', []).some((r) => r.action === 'cryo_valve_on')).toBe(false)
  })
})

describe('scheme editor', () => {
  it('snaps to the grid inside the drawing', () => {
    expect(snapPoint([103, 96], [1200, 700])).toEqual([100, 100])
    expect(snapPoint([-20, 900], [1200, 700])).toEqual([0, 700])
  })

  it('moves a pipe whole, never out of the drawing', () => {
    const pipe = { type: 'pipe' as const, points: [[10, 100], [200, 100]] as [number, number][] }
    expect(movedItem(pipe, -50, 20, [1200, 700]).points).toEqual([[0, 120], [190, 120]])
    expect(movedItem({ type: 'valve', at: [100, 100] }, 34, -7, [1200, 700]).at).toEqual([130, 90])
  })

  it('puts a new gauge on a pressure', () => {
    const devices = [device({ label: 'cDAQ', readings: [reading({ id: 'v', kind: 'state' })] }),
                     device({ label: 'Maxi Gauge', readings: [reading({ id: 'p1', kind: 'pressure' })] })]
    expect(newSchemeItem('gauge', [100, 100], devices)).toEqual({ type: 'gauge', at: [100, 100], device: 'Maxi Gauge', reading: 'p1' })
    expect(newSchemeItem('valve', [0, 0], devices)).toMatchObject({ device: 'cDAQ', reading: 'v', rotate: 0 })
  })
})

describe('chassis channel ids', () => {
  it('come from the name, never twice, always an id', () => {
    expect(channelId('Bypass valve', new Set())).toBe('bypass_valve')
    expect(channelId('Bypass valve', new Set(['bypass_valve', 'bypass_valve_2']))).toBe('bypass_valve_3')
    expect(channelId('4-20 mA flow', new Set())).toBe('ch_4_20_ma_flow')
    expect(channelId('Température 1', new Set())).toMatch(/^[a-z][a-z0-9_]*$/)
  })
})

describe('the scheme is checked before it is saved', () => {
  const devices = [device({ label: 'Gauge', readings: [reading({ id: 'p1', kind: 'pressure' })] })]
  const ok = { type: 'gauge' as const, at: [100, 100] as [number, number], device: 'Gauge', reading: 'p1' }

  it('names the item that is wrong', () => {
    expect(schemeProblem({ size: [400, 300], items: [ok] }, devices)).toBeNull()
    expect(schemeProblem({ size: [400, 300], items: [] }, devices)?.message).toMatch(/Nothing drawn/)
    expect(schemeProblem({ size: [400, 300], items: [ok, { ...ok, reading: '' }] }, devices)).toMatchObject({ index: 1 })
    expect(schemeProblem({ size: [400, 300], items: [{ type: 'text', at: [10, 10], text: ' ' }] }, devices)?.message).toMatch(/no words/)
    expect(schemeProblem({ size: [50, 300], items: [ok] }, devices)?.message).toMatch(/outside/)
    expect(schemeProblem({ size: [400, 300], items: [{ type: 'box', at: [300, 10], size: [200, 50] }] }, devices)?.message).toMatch(/edge/)
  })

  it('keeps a whole item inside the drawing, not only its point', () => {
    expect(movedItem(ok, -500, -500, [400, 300]).at).toEqual([70, 30])
    expect(movedItem({ type: 'valve', at: [100, 100], rotate: 90 }, 900, 0, [400, 300]).at).toEqual([270, 100])
  })
})

describe('readingSuits', () => {
  it('offers a reading only for the tests the server takes on it', () => {
    expect(readingSuits({ kind: 'state', test: null }, 'is')).toBe(false)          // a relay without end switches
    expect(readingSuits({ kind: 'state', test: 'word' }, 'is_not')).toBe(true)
    expect(readingSuits({ kind: 'state', test: 'word' }, 'below')).toBe(false)
    expect(readingSuits({ kind: 'current', test: 'number' }, 'above')).toBe(true)
    expect(readingSuits({ kind: 'current', test: 'number' }, 'is')).toBe(false)
    expect(readingSuits({ kind: 'pressure' }, 'below')).toBe(true)                 // an older server
  })
})
