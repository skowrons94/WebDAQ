// Pure helpers for digitizer drivers (no React, no requests): which pages a
// board has, what it can show, and the forms drawn from a driver's schemas.
// The server (server/app/boards/drivers) says what each board's driver offers
// in /daq/boards; these functions are the one place the pages ask.
import type {
  DaqBoard, DaqCapabilities, DaqDriver, DaqField, DaqSettingsChange, DaqValues,
} from '@/lib/api'
import { moduleFieldLabel, moduleFormPayload, moduleFormProblem, moduleFormValues } from '@/lib/current-modules'

/** What the pages need of a board; an entry of the plain board list has none of the driver fields. */
export type DriverBoard = Partial<Pick<DaqBoard,
  'driver' | 'driver_label' | 'driver_version' | 'pages' | 'generic' | 'capabilities' | 'driver_available'>> & {
  id?: string | number | null
  vendor?: string
  dpp?: string
  simulated?: boolean
}

export type FormValues = Record<string, string | boolean>

/** The driver of a board; for a list that does not say, as the server reads old entries. */
export function driverKey(board: DriverBoard | null | undefined): string {
  if (!board) return ''
  if (board.driver) return board.driver
  if (board.simulated) return 'demo'
  return board.vendor === 'sis3316' ? 'sis3316' : 'caen'
}

function pagesOf(board: DriverBoard | null | undefined): string[] {
  if (!board) return []
  if (Array.isArray(board.pages)) return board.pages
  const key = driverKey(board)
  return key === 'caen' ? ['caen-registers', 'tuner'] : key === 'sis3316' ? ['sis3316'] : []
}

/** Whether a board has one of the hand-written pages: 'caen-registers', 'tuner', 'sis3316'. */
export const hasPage = (board: DriverBoard | null | undefined, page: string): boolean =>
  pagesOf(board).includes(page)

/** A board with no page of its own: its settings are drawn from its driver's schema. */
export function isGeneric(board: DriverBoard | null | undefined): boolean {
  if (!board) return false
  return typeof board.generic === 'boolean' ? board.generic : pagesOf(board).length === 0
}

/** A CAEN board: registers, probes, the daisy chain. */
export const isCaen = (board: DriverBoard | null | undefined): boolean => hasPage(board, 'caen-registers')

/** "CAEN digitizer, driver version 1.2.0"; '' when the list did not name the driver. */
export function driverLine(board: Pick<DriverBoard, 'driver' | 'driver_label' | 'driver_version'> | null | undefined): string {
  const label = (board?.driver_label || board?.driver || '').trim()
  if (!label) return ''
  const version = String(board?.driver_version ?? '').trim()
  return version ? `${label}, driver version ${version}` : label
}

/** Waveforms are offered unless the driver says it has none (a missing driver has none). */
export function offersWaveforms(board: DriverBoard | null | undefined): boolean {
  if (!board) return false
  if (board.capabilities) return board.capabilities.waveforms === true
  // No answer about the driver: the boards with pages of their own always had waveforms.
  return board.capabilities === undefined && !isGeneric(board)
}

/** Recording waveforms can be switched on and off for this board. */
export function hasWaveformSwitch(board: DriverBoard | null | undefined): boolean {
  if (!board) return false
  if (board.capabilities) return board.capabilities.waveform_switch === true
  return board.capabilities === undefined && isCaen(board)
}

/** A PSD plot needs the two charges: a CAEN board on DPP-PSD firmware, or a driver that says so. */
export function offersPsd(board: DriverBoard | null | undefined): boolean {
  if (!board) return false
  if (board.capabilities && board.capabilities.psd !== true) return false
  if (board.capabilities === null) return false
  if (isCaen(board)) return String(board.dpp ?? '').toUpperCase() === 'DPP-PSD'
  return board.capabilities?.psd === true
}

/** The spectra a board has, as the histogram routes name them. */
export function spectrumKinds(board: DriverBoard | null | undefined): string[] {
  if (!board) return []
  const caps = board.capabilities
  if (!caps) {
    if (caps === null) return []
    return offersPsd(board) ? ['energy', 'qshort', 'qlong', 'psd'] : ['energy']
  }
  const kinds: string[] = []
  if (caps.energy_spectra) kinds.push('energy')
  if (offersPsd(board)) kinds.push('qshort', 'qlong', 'psd')
  if (caps.time_between_hits) kinds.push('interval')
  return kinds
}

/** Coincidences are built from the hit stream of CAEN and SIS3316 boards; a generic board has none. */
export const hasHitStream = (board: DriverBoard | null | undefined): boolean => !!board && !isGeneric(board)

/** What a driver offers, as short words for a list. */
export function capabilityChips(caps: DaqCapabilities | null | undefined): string[] {
  if (!caps) return []
  const chips: string[] = []
  if (caps.energy_spectra) chips.push('spectra')
  if (caps.psd) chips.push('pulse shape')
  if (caps.waveforms) chips.push('waveforms')
  if (caps.list_mode_files) chips.push('list-mode files')
  if (caps.scan) chips.push('scan')
  if (caps.online_settings) chips.push('online settings')
  if (caps.simulated) chips.push('simulated')
  return chips
}

/** The drivers "add a board" offers now. The SIS3316 only where the laboratory uses it. */
export function offeredDrivers(drivers: DaqDriver[], modules: { sis3316: boolean }): DaqDriver[] {
  return drivers.filter((d) => d.offered && d.available && (d.key !== 'sis3316' || modules.sis3316))
}

/** Added drivers that could not be loaded: listed with the reason, never offered. */
export const brokenDrivers = (drivers: DaqDriver[]): DaqDriver[] => drivers.filter((d) => !d.available)

/** The first number no board has. Null when the driver's range is full. */
export function nextBoardId(boards: { id?: string | number | null }[], max?: number): number | null {
  const taken = new Set(boards.map((b) => String(b.id)))
  for (let id = 0; max == null || id <= max; id++) {
    if (!taken.has(String(id))) return id
  }
  return null
}

/** Why a board cannot have this number, or null. */
export function boardIdProblem(text: string, boards: { id?: string | number | null }[], max?: number): string | null {
  const trimmed = text.trim()
  if (!/^\d+$/.test(trimmed)) return 'The board ID is a whole number, 0 or more.'
  const id = Number(trimmed)
  if (max != null && id > max) return `The board ID cannot be above ${max}.`
  if (boards.some((b) => String(b.id) === String(id))) return `There is already a board ${id}.`
  return null
}

/** Fields under their headings, in the order the driver gives; those without a heading first. */
export function groupFields(schema: DaqField[]): { group: string; fields: DaqField[] }[] {
  const groups: { group: string; fields: DaqField[] }[] = []
  for (const field of schema) {
    const name = (field.group ?? '').trim()
    let entry = groups.find((g) => g.group === name)
    if (!entry) {
      entry = { group: name, fields: [] }
      if (name === '') groups.unshift(entry)
      else groups.push(entry)
    }
    entry.fields.push(field)
  }
  return groups
}

const shown = (value: unknown): string =>
  value === true ? 'yes' : value === false ? 'no' : value == null || value === '' ? '—' : String(value)

/** How a board is reached, with the names its driver gives the values. */
export function connectionRows(
  connection: DaqValues | null | undefined, schema: DaqField[] | null | undefined,
): { key: string; label: string; value: string }[] {
  if (!connection) return []
  const known = (schema ?? []).filter((f) => f.key in connection)
    .map((f) => ({ key: f.key, label: f.label, value: f.unit ? `${shown(connection[f.key])} ${f.unit}` : shown(connection[f.key]) }))
  // A value the driver no longer declares is still shown, under its key.
  const rest = Object.keys(connection).filter((key) => !(schema ?? []).some((f) => f.key === key))
    .map((key) => ({ key, label: key, value: shown(connection[key]) }))
  return [...known, ...rest]
}

/** What a scan found, as the form's values (anything the scan did not say keeps its default). */
export const scanFormValues = (schema: DaqField[], connection: DaqValues): FormValues =>
  moduleFormValues(schema, connection)

/** The fields whose value differs from what was read, as sent to the server. */
export function changedValues(schema: DaqField[], before: FormValues, now: FormValues): DaqValues {
  const sent = moduleFormPayload(schema, now)
  const was = moduleFormPayload(schema, before)
  const out: DaqValues = {}
  for (const field of schema) {
    const a = was[field.key], b = sent[field.key]
    if (a !== b && !(typeof a === 'number' && typeof b === 'number' && Number.isNaN(a) && Number.isNaN(b))) {
      out[field.key] = b
    }
  }
  return out
}

export type SettingsForm = { board: FormValues; channels: FormValues[] }

/** The form as it starts: one set of values for the board, one per channel. */
export function settingsForm(
  boardSchema: DaqField[], channelSchema: DaqField[],
  settings: { board?: DaqValues; channels?: DaqValues[] } | null | undefined,
): SettingsForm {
  return {
    board: moduleFormValues(boardSchema, settings?.board),
    channels: (settings?.channels ?? []).map((values) => moduleFormValues(channelSchema, values)),
  }
}

/** Only what was changed, as PUT /daq/boards/<id>/settings takes it; null when nothing was. */
export function settingsChange(
  boardSchema: DaqField[], channelSchema: DaqField[], before: SettingsForm, now: SettingsForm,
): DaqSettingsChange | null {
  const change: DaqSettingsChange = {}
  const board = changedValues(boardSchema, before.board, now.board)
  if (Object.keys(board).length) change.board = board
  const channels: Record<string, DaqValues> = {}
  now.channels.forEach((values, n) => {
    const changed = changedValues(channelSchema, before.channels[n] ?? {}, values)
    if (Object.keys(changed).length) channels[String(n)] = changed
  })
  if (Object.keys(channels).length) change.channels = channels
  return change.board || change.channels ? change : null
}

/** Why the settings cannot be saved, or null; a channel's problem names the channel. */
export function settingsProblem(boardSchema: DaqField[], channelSchema: DaqField[], form: SettingsForm): string | null {
  const board = moduleFormProblem(boardSchema, form.board)
  if (board) return board
  for (let n = 0; n < form.channels.length; n++) {
    const problem = moduleFormProblem(channelSchema, form.channels[n])
    if (problem) return `Channel ${n}: ${problem}`
  }
  return null
}

/** "1.2 kB" for the list of plug-in files. */
export function fileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

/** The server's own sentence for a refusal ({message} or {error}), or the fallback. */
export function refusal(error: unknown, fallback: string): string {
  const data = (error as { response?: { data?: { message?: unknown; error?: unknown } } })?.response?.data
  const said = data?.message ?? data?.error
  return typeof said === 'string' && said.trim() ? said : fallback
}

export { moduleFieldLabel as fieldLabel }
