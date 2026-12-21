/**
 * Slow control: how a device's state and readings are shown.
 * The API is in lib/api.ts (SlowDevice, SlowReading, …); the server side is
 * server/app/routes/slow_control.py.
 */

import type { StatusState } from '@/components/ui/status-badge'
import type { SlowDevice, SlowReading, SlowSchemeItem } from '@/lib/api'

/** A device's state as the one status badge shows states. */
export function deviceStatus(state: SlowDevice['state'] | undefined): { state: StatusState; label: string } {
  switch (state) {
    case 'ok': return { state: 'ready', label: 'Reading' }
    case 'stale': return { state: 'warning', label: 'No answer' }
    case 'busy': return { state: 'warning', label: 'In use elsewhere' }
    case 'released': return { state: 'off', label: 'Released' }
    case 'error': return { state: 'error', label: 'Error' }
    case 'off': return { state: 'off', label: 'Off' }
    default: return { state: 'unknown', label: 'Waiting' }
  }
}

const STATUS_TEXT: Record<string, string> = {
  off: 'Off',
  underrange: 'Under range',
  overrange: 'Over range',
  no_sensor: 'No sensor',
  error: 'Error',
}

/** "3.2e-6" below 0.1 (pressures span decades); "5.6", "1000" above. */
export function pressureText(value: number): string {
  if (!Number.isFinite(value)) return '—'
  if (value === 0) return '0'
  if (Math.abs(value) >= 0.1) return String(Number(value.toPrecision(value >= 100 ? 4 : 2)))
  return scientific(value)
}

function scientific(value: number): string {
  const [mantissa, exponent] = value.toExponential(1).split('e')
  return `${mantissa}e${Number(exponent)}`
}

/** A plain number with up to 4 significant digits, no exponent for everyday values. */
export function plainNumber(value: number): string {
  if (!Number.isFinite(value)) return '—'
  const abs = Math.abs(value)
  if (abs !== 0 && (abs < 1e-3 || abs >= 1e7)) return scientific(value)
  return String(Number(value.toPrecision(4)))
}

/** What a reading shows: "3.2e-6 mbar", "1500 Hz", "Running", "Under range". */
export function readingText(r: Pick<SlowReading, 'value' | 'status' | 'text' | 'unit' | 'kind'>): string {
  if (r.status && r.status !== 'ok') return r.text || STATUS_TEXT[r.status] || r.status
  if (r.value === null || r.value === undefined) return r.text || '—'
  if (typeof r.value === 'string') return r.value
  const number = r.kind === 'pressure' ? pressureText(r.value) : plainNumber(r.value)
  return r.unit ? `${number} ${r.unit}` : number
}

/** Whether a reading is a problem worth colouring (not just "off"). */
export function readingIsBad(r: Pick<SlowReading, 'status'>): boolean {
  return r.status === 'error' || r.status === 'overrange'
}

/** "12 s ago", "3 min ago"; '' when never. */
export function agoText(at: number | string | null | undefined, now = Date.now()): string {
  if (at === null || at === undefined || at === '') return ''
  const t = typeof at === 'number' ? (at < 1e12 ? at * 1000 : at) : Date.parse(at)
  if (!Number.isFinite(t)) return ''
  const s = Math.max(0, Math.round((now - t) / 1000))
  if (s < 60) return `${s} s ago`
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  return `${Math.round(s / 3600)} h ago`
}

/** A gauge channel with nothing on it ("no gauge"): not shown, nor its buttons. */
export const isEmptyChannel = (r: Pick<SlowReading, 'status'>) => r.status === 'no_sensor'

/** The readings a card shows: all but the empty gauge channels. */
export function shownReadings(d: SlowDevice): SlowReading[] {
  return d.readings.filter((r) => !isEmptyChannel(r))
}

/** The readings the Overview shows for a device: every sensor of a gauge; a
 *  pump's state and speed, or its temperatures where it has no speed (a cryopump). */
export function mainReadings(d: SlowDevice): SlowReading[] {
  const shown = shownReadings(d)
  // A chassis: not the outputs whose state is not known (never set since it was reserved).
  if (d.kind === 'io') return shown.filter((r) => r.status !== 'unknown')
  if (d.kind !== 'pump') return shown
  const speed = shown.filter((r) => r.kind === 'speed')
  const state = shown.filter((r) => r.kind === 'state').slice(0, 1)   // the device's own state
  if (speed.length) return [...state, ...speed]
  const temps = shown.filter((r) => r.kind === 'temperature')
  // Second stage first: the one a cryopump is judged by.
  temps.sort((a, b) => Number(/2|second/i.test(b.default_label ?? b.label)) - Number(/2|second/i.test(a.default_label ?? a.label)))
  const picked = [...state, ...temps]
  return picked.length ? picked : shown.slice(0, 2)
}

/** The actions a card offers: not those of an empty gauge channel, and named
 *  after the channel as it is called here ("Target PKR on", not "Gauge 1 on"). */
export function shownActions(d: SlowDevice): (SlowDevice['actions'][number])[] {
  return d.actions.flatMap((a) => {
    const m = /^gauge(\d+)_(on|off)$/.exec(a.id)
    if (!m) return [a]
    const r = d.readings.find((x) => x.id === `p${m[1]}`)
    if (r && isEmptyChannel(r)) return []
    return [r && r.label ? { ...a, label: `${r.label} ${m[2]}` } : a]
  })
}

/** Why the commands are not offered now, or null when they are. */
export function commandsBlocked(d: Pick<SlowDevice, 'state' | 'connected' | 'label'>): string | null {
  if (d.state === 'off') return `Reading is off for ${d.label}. Switch it on first.`
  if (d.state === 'busy') return `${d.label} is in use by another computer.`
  if (d.state === 'released') return `${d.label} is released.`
  if (d.state !== 'ok' || d.connected === false) return `${d.label} has not answered recently.`
  return null
}

/** Points of a sparkline in a w×h box; pressures on a log scale. */
export function sparkPoints(values: number[], w: number, h: number, log: boolean): string {
  const ys = values.map((v) => (log ? (v > 0 ? Math.log10(v) : NaN) : v)).filter(Number.isFinite)
  if (ys.length < 2) return ''
  const lo = Math.min(...ys)
  const hi = Math.max(...ys)
  const span = hi - lo || 1
  return ys.map((y, i) => `${((i / (ys.length - 1)) * w).toFixed(1)},${(h - ((y - lo) / span) * (h - 2) - 1).toFixed(1)}`).join(' ')
}

/** The last command, quietly: "Start by olek 3 min ago", "Stop by olek 12 s ago: failed (not possible now)". */
export function lastActionText(a: SlowDevice['last_action'], now = Date.now()): string {
  if (!a || !a.label) return ''
  const ago = agoText(a.at, now)
  const who = a.by ? ` by ${a.by}` : ''
  const why = a.ok ? '' : failureReason(a.message)
  return `${a.label}${who}${ago ? ` ${ago}` : ''}${a.ok ? '' : `: failed${why ? ` (${why})` : ''}`}`
}

/** Why a command failed, short: the server's message without the device's
 *  name in front ("Turbo refused: …"), cut at about 60 characters. */
export function failureReason(message: string | null | undefined): string {
  let text = String(message ?? '').trim()
  const colon = text.indexOf(': ')
  if (colon > 0 && colon < 60) text = text.slice(colon + 2)
  text = text.replace(/[.\s]+$/, '')
  return text.length > 60 ? `${text.slice(0, 57).trimEnd()}…` : text
}

/** What the card names the device by: its model as it answered, else the driver. */
export function modelText(d: Pick<SlowDevice, 'info' | 'model' | 'driver_label' | 'driver'>): string {
  const model = (typeof d.info?.model === 'string' && d.info.model) || d.model || d.driver_label || d.driver
  const firmware = typeof d.info?.firmware === 'string' && d.info.firmware ? ` (fw ${d.info.firmware})` : ''
  return `${model}${firmware}`
}

/** "Used by the alert rule "Beam low"." — for removing what a rule watches. */
export function watchedText(rules: string[]): string {
  const names = rules.slice(0, 3).map((n) => `"${n}"`).join(', ') + (rules.length > 3 ? ' and others' : '')
  return `Used by the alert rule${rules.length === 1 ? '' : 's'} ${names}.`
}

/** How a scheme item shows: its device and reading, a tone, and the text under it.
 *  on: open, running, on; off: closed, stopped, off; moving; error;
 *  unknown: not known (never set, no switch); quiet: the device does not answer;
 *  missing: no such device or reading here. */
export type SchemeTone = 'on' | 'off' | 'neutral' | 'moving' | 'error' | 'unknown' | 'quiet' | 'missing'

export function schemeState(item: SlowSchemeItem, devices: SlowDevice[]): {
  device?: SlowDevice; reading?: SlowReading; tone: SchemeTone; text: string
} {
  const device = devices.find((d) => d.label.trim().toLowerCase() === (item.device ?? '').trim().toLowerCase())
  const reading = device?.readings.find((r) => r.id === item.reading)
  if (!device || !reading) return { device, reading, tone: 'missing', text: device ? 'No such reading' : 'Not here' }
  if (device.state !== 'ok') return { device, reading, tone: 'quiet', text: deviceStatus(device.state).label }
  const text = readingText(reading)
  if (reading.status === 'moving') return { device, reading, tone: 'moving', text }
  if (reading.status === 'error' || reading.status === 'overrange') return { device, reading, tone: 'error', text }
  if (reading.status === 'unknown') return { device, reading, tone: 'unknown', text }
  const word = typeof reading.value === 'string' ? reading.value : ''
  if (/^(open|on|running|normal|ready|ok|yes|start|cooling)/i.test(word)) return { device, reading, tone: 'on', text }
  if (/^(closed?|off|stop|stopped|no|not)\b/i.test(word)) return { device, reading, tone: 'off', text }
  return { device, reading, tone: 'neutral', text }
}

/** The commands a scheme item offers: those of its reading's row; a pump,
 *  its device's own. A valve or relay without commands of its own offers none
 *  (e.g. a cryopump's forevacuum valve, which the cryopump itself moves). */
export function schemeActions(item: SlowSchemeItem, device: SlowDevice | undefined): SlowDevice['actions'] {
  if (!device) return []
  const own = shownActions(device).filter((a) => a.reading === item.reading)
  if (own.length) return own
  return item.type === 'pump' ? shownActions(device).filter((a) => !a.reading) : []
}
