import { describe, expect, it } from 'vitest'
import {
  boardIdProblem, brokenDrivers, capabilityChips, changedValues, connectionRows, driverKey, driverLine, fileSize,
  groupFields, hasHitStream, hasPage, hasWaveformSwitch, isCaen, isGeneric, nextBoardId, offeredDrivers, offersPsd,
  offersWaveforms, refusal, scanFormValues, settingsChange, settingsForm, settingsProblem, spectrumKinds,
} from '@/lib/daq-drivers'
import type { DaqCapabilities, DaqDriver, DaqField } from '@/lib/api'

const caps = (over: Partial<DaqCapabilities> = {}): DaqCapabilities => ({
  energy_spectra: true, psd: false, time_between_hits: false, waveforms: false, waveform_switch: false,
  list_mode_files: true, rates: true, timestamps: true, online_settings: false, scan: false, free_running: true,
  synchronisation: false, simulated: false, variants: [], ...over,
})

// Boards as /daq/boards lists them.
const caen = { id: 0, driver: 'caen', driver_label: 'CAEN digitizer', driver_version: '1.2.0', dpp: 'DPP-PHA',
  pages: ['caen-registers', 'tuner'], generic: false,
  capabilities: caps({ psd: true, waveforms: true, waveform_switch: true, time_between_hits: true }) }
const caenPsd = { ...caen, id: 1, dpp: 'DPP-PSD' }
const sis = { id: 2, driver: 'sis3316', driver_label: 'Struck SIS3316', driver_version: '1.0', vendor: 'sis3316',
  pages: ['sis3316'], generic: false, capabilities: caps({ waveforms: true }) }
const example = { id: 88, driver: 'example_listmode', driver_label: 'Example list-mode reader', driver_version: '1.0',
  dpp: 'Example list-mode reader', pages: [], generic: true, capabilities: caps() }
const demo = { id: 3, driver: 'demo', driver_label: 'Simulated board', driver_version: '1', simulated: true,
  pages: [], generic: true, capabilities: caps({ waveforms: true, simulated: true }) }
const missing = { id: 9, driver: 'gone', driver_label: 'gone', driver_version: '', pages: [], generic: true,
  capabilities: null, driver_available: false }

const connection: DaqField[] = [
  { key: 'source', label: 'Source', type: 'choice', default: 'file', choices: ['file', 'udp'] },
  { key: 'path', label: 'Events file', type: 'text', default: '' },
  { key: 'port', label: 'Port', type: 'number', default: 5005, minimum: 1, maximum: 65535 },
]
const boardSchema: DaqField[] = [
  { key: 'gain', label: 'Gain', type: 'number', default: 1, minimum: 0, maximum: 10 },
  { key: 'window', label: 'Window', type: 'number', default: 100, unit: 'ns', group: 'Timing' },
  { key: 'label', label: 'Label', type: 'text', default: '' },
  { key: 'delay', label: 'Delay', type: 'number', default: 0, group: 'Timing' },
]
const channelSchema: DaqField[] = [
  { key: 'enabled', label: 'Enabled', type: 'boolean', default: true },
  { key: 'threshold', label: 'Threshold', type: 'number', default: 50, unit: 'ADC channels', minimum: 0, maximum: 4095 },
]

describe('which pages a board has', () => {
  it('follows what the server says of its driver', () => {
    expect(hasPage(caen, 'tuner')).toBe(true)
    expect(hasPage(caen, 'caen-registers')).toBe(true)
    expect(hasPage(sis, 'tuner')).toBe(false)
    expect(hasPage(sis, 'sis3316')).toBe(true)
    expect(hasPage(example, 'tuner')).toBe(false)
    expect(hasPage(null, 'tuner')).toBe(false)
    expect([caen, sis, example, demo, missing].map(isGeneric)).toEqual([false, false, true, true, true])
    expect([caen, sis, example, demo].map(isCaen)).toEqual([true, false, false, false])
  })
  it('reads a board list without drivers as the server reads old entries', () => {
    expect(driverKey({ id: 0, dpp: 'DPP-PHA' })).toBe('caen')
    expect(driverKey({ id: 0, vendor: 'sis3316' })).toBe('sis3316')
    expect(driverKey({ id: 0, simulated: true })).toBe('demo')
    expect(driverKey(example)).toBe('example_listmode')
    expect(hasPage({ id: 0, dpp: 'DPP-PHA' }, 'tuner')).toBe(true)
    expect(hasPage({ id: 0, vendor: 'sis3316' }, 'tuner')).toBe(false)
    expect(isGeneric({ id: 0, simulated: true })).toBe(true)
    expect(isGeneric({ id: 0, dpp: 'DPP-PSD' })).toBe(false)
    expect(offersWaveforms({ id: 0, dpp: 'DPP-PSD' })).toBe(true)
    expect(offersPsd({ id: 0, dpp: 'DPP-PSD' })).toBe(true)
    expect(offersPsd({ id: 0, vendor: 'sis3316', dpp: 'DPP-PSD' })).toBe(false)
  })
  it('names the driver and its version', () => {
    expect(driverLine(caen)).toBe('CAEN digitizer, driver version 1.2.0')
    expect(driverLine(missing)).toBe('gone')
    expect(driverLine({})).toBe('')
    expect(driverLine(null)).toBe('')
  })
})

describe('what a board can show', () => {
  it('waveforms only where the driver records them', () => {
    expect([caen, sis, example, demo, missing].map(offersWaveforms)).toEqual([true, true, false, true, false])
    expect([caen, sis, example, demo, missing].map(hasWaveformSwitch)).toEqual([true, false, false, false, false])
  })
  it('pulse shape only for a CAEN board on DPP-PSD firmware, or a driver that has it', () => {
    expect([caen, caenPsd, sis, example, missing].map(offersPsd)).toEqual([false, true, false, false, false])
    expect(offersPsd({ ...example, capabilities: caps({ psd: true }) })).toBe(true)
  })
  it('the spectra, by the names of the histogram routes', () => {
    expect(spectrumKinds(example)).toEqual(['energy'])
    expect(spectrumKinds(caen)).toEqual(['energy', 'interval'])
    expect(spectrumKinds(caenPsd)).toEqual(['energy', 'qshort', 'qlong', 'psd', 'interval'])
    expect(spectrumKinds(missing)).toEqual([])
    expect(spectrumKinds({ id: 0, dpp: 'DPP-PHA' })).toEqual(['energy'])
  })
  it('coincidences leave generic boards out', () => {
    expect([caen, sis, example, demo].map(hasHitStream)).toEqual([true, true, false, false])
  })
  it('a driver is summed up in a few words', () => {
    expect(capabilityChips(caps())).toEqual(['spectra', 'list-mode files'])
    expect(capabilityChips(caps({ psd: true, waveforms: true, scan: true, online_settings: true, list_mode_files: false })))
      .toEqual(['spectra', 'pulse shape', 'waveforms', 'scan', 'online settings'])
    expect(capabilityChips(null)).toEqual([])
  })
})

describe('adding a board', () => {
  const driver = (key: string, over: Partial<DaqDriver> = {}): DaqDriver => ({
    key, label: key, description: '', version: '1', builtin: true, source: 'built in', available: true,
    error: null, offered: true, ...over,
  })
  const drivers = [
    driver('caen'), driver('sis3316'), driver('demo', { offered: false }),
    driver('example_listmode', { builtin: false }),
    driver('broken', { builtin: false, available: false, offered: false, error: 'No module named serial' }),
  ]
  it('offers the drivers of the present mode that loaded', () => {
    expect(offeredDrivers(drivers, { sis3316: true }).map((d) => d.key)).toEqual(['caen', 'sis3316', 'example_listmode'])
    expect(offeredDrivers(drivers, { sis3316: false }).map((d) => d.key)).toEqual(['caen', 'example_listmode'])
    expect(brokenDrivers(drivers).map((d) => d.key)).toEqual(['broken'])
  })
  it('suggests the next free number, within what the driver allows', () => {
    expect(nextBoardId([])).toBe(0)
    expect(nextBoardId([{ id: 0 }, { id: '1' }, { id: 3 }])).toBe(2)
    expect(nextBoardId([{ id: 0 }, { id: 1 }], 1)).toBeNull()
    expect(nextBoardId([{ id: 0 }], 1)).toBe(1)
  })
  it('says why a number cannot be used', () => {
    expect(boardIdProblem('2', [{ id: 0 }], 255)).toBeNull()
    expect(boardIdProblem(' 7 ', [], 255)).toBeNull()
    expect(boardIdProblem('', [], 255)).toMatch(/whole number/)
    expect(boardIdProblem('-1', [], 255)).toMatch(/whole number/)
    expect(boardIdProblem('1.5', [], 255)).toMatch(/whole number/)
    expect(boardIdProblem('256', [], 255)).toBe('The board ID cannot be above 255.')
    expect(boardIdProblem('0', [{ id: 0 }], 255)).toBe('There is already a board 0.')
    expect(boardIdProblem('300', [])).toBeNull()
  })
  it('shows a connection with the names of the driver', () => {
    expect(connectionRows({ source: 'file', path: '/data/events.txt', port: 5005, extra: true }, connection)).toEqual([
      { key: 'source', label: 'Source', value: 'file' },
      { key: 'path', label: 'Events file', value: '/data/events.txt' },
      { key: 'port', label: 'Port', value: '5005' },
      { key: 'extra', label: 'extra', value: 'yes' },
    ])
    expect(connectionRows({ path: '' }, undefined)).toEqual([{ key: 'path', label: 'path', value: '—' }])
    expect(connectionRows(undefined, connection)).toEqual([])
  })
  it('a scan result fills the form, defaults where it says nothing', () => {
    expect(scanFormValues(connection, { path: '/x', port: 6000 })).toEqual({ source: 'file', path: '/x', port: '6000' })
  })
})

describe('settings drawn from the schemas', () => {
  it('puts fields under their headings, those without one first', () => {
    expect(groupFields(boardSchema).map((g) => [g.group, g.fields.map((f) => f.key)])).toEqual([
      ['', ['gain', 'label']], ['Timing', ['window', 'delay']],
    ])
    expect(groupFields([boardSchema[1], boardSchema[0]]).map((g) => g.group)).toEqual(['', 'Timing'])
    expect(groupFields([])).toEqual([])
  })
  const read = settingsForm(boardSchema, channelSchema, {
    board: { gain: 2, window: 100, label: 'a', delay: 0 },
    channels: [{ enabled: true, threshold: 50 }, { enabled: false, threshold: 60 }],
  })
  it('starts from what the server holds', () => {
    expect(read.board).toEqual({ gain: '2', window: '100', label: 'a', delay: '0' })
    expect(read.channels).toEqual([{ enabled: true, threshold: '50' }, { enabled: false, threshold: '60' }])
    expect(settingsForm(boardSchema, channelSchema, null)).toEqual(
      { board: { gain: '1', window: '100', label: '', delay: '0' }, channels: [] })
  })
  it('sends only what changed, typed as the server checks it', () => {
    expect(settingsChange(boardSchema, channelSchema, read, read)).toBeNull()
    // The same number written another way is no change.
    expect(settingsChange(boardSchema, channelSchema, read, { ...read, board: { ...read.board, gain: ' 2,0 ' } })).toBeNull()
    const now = {
      board: { ...read.board, gain: '2,5', label: ' b ' },
      channels: [read.channels[0], { enabled: true, threshold: '70' }],
    }
    expect(settingsChange(boardSchema, channelSchema, read, now)).toEqual({
      board: { gain: 2.5, label: 'b' }, channels: { '1': { enabled: true, threshold: 70 } },
    })
    expect(settingsChange(boardSchema, channelSchema, read, { ...read, channels: [{ enabled: false, threshold: '50' }, read.channels[1]] }))
      .toEqual({ channels: { '0': { enabled: false } } })
    expect(changedValues(channelSchema, read.channels[0], { enabled: true, threshold: '51' })).toEqual({ threshold: 51 })
  })
  it('names the channel of a value that cannot be sent', () => {
    expect(settingsProblem(boardSchema, channelSchema, read)).toBeNull()
    expect(settingsProblem(boardSchema, channelSchema, { ...read, board: { ...read.board, gain: '11' } }))
      .toBe('Gain cannot be above 10.')
    expect(settingsProblem(boardSchema, channelSchema, { ...read, channels: [read.channels[0], { enabled: true, threshold: '5000' }] }))
      .toBe('Channel 1: Threshold cannot be above 4095 ADC channels.')
  })
})

describe('small things of the driver pages', () => {
  it('a file size a person reads', () => {
    expect(fileSize(512)).toBe('512 B')
    expect(fileSize(2048)).toBe('2.0 kB')
    expect(fileSize(3 * 1024 * 1024)).toBe('3.0 MB')
    expect(fileSize(-1)).toBe('')
  })
  it('the server\'s own sentence for a refusal', () => {
    expect(refusal({ response: { data: { message: 'Nothing answered: no such file' } } }, 'x')).toBe('Nothing answered: no such file')
    expect(refusal({ response: { data: { error: 'No' } } }, 'x')).toBe('No')
    expect(refusal(new Error('network'), 'The board could not be added.')).toBe('The board could not be added.')
  })
})
