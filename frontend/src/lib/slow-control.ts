/**
 * Slow control: how a device's state and readings are shown.
 * The API is in lib/api.ts (SlowDevice, SlowReading, …); the server side is
 * server/app/routes/slow_control.py.
 */

import type { StatusState } from '@/components/ui/status-badge'
import type { SlowCondition, SlowDevice, SlowReading, SlowRule, SlowSchemeItem } from '@/lib/api'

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
  // A state that is off (a pump stopped) shows its word: the one rules use.
  const word = r.kind === 'state' && r.status === 'off' && typeof r.value === 'string' && r.value
  if (r.status && r.status !== 'ok' && !word) return r.text || STATUS_TEXT[r.status] || r.status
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

// ── Interlocks, as the editor shows them ────────────────────────────────────

/** One condition as an editable row; `device` empty: the command's own device. */
export interface ConditionRow {
  kind: 'reading' | 'run'
  device: string
  reading: string
  op: 'is' | 'is_not' | 'below' | 'above'
  value: string
  message: string
}

const OPS = ['is', 'is_not', 'below', 'above'] as const

/** The rows of one command's conditions, from every rule naming it. */
export function conditionRows(requires: SlowRule[], action: string): ConditionRow[] {
  return requires.filter((r) => r.action === action).flatMap((r) => r.when.map((c): ConditionRow => {
    if ('run' in c) return { kind: 'run', device: '', reading: '', op: 'is', value: '', message: r.message ?? '' }
    const op = OPS.find((o) => c[o] !== undefined) ?? 'is'
    return { kind: 'reading', device: c.device ?? '', reading: c.reading, op, value: String(c[op] ?? ''), message: r.message ?? '' }
  }))
}

/** Why a row cannot be saved, or null. */
export function rowProblem(row: ConditionRow): string | null {
  if (row.kind === 'run') return null
  if (!row.reading) return 'Choose a reading.'
  if (!row.value.trim()) return 'Give a value.'
  if ((row.op === 'below' || row.op === 'above') && !Number.isFinite(Number(row.value))) return 'The value is a number (1e-2 works).'
  return null
}

/** The rules with this command's replaced by the rows, one rule per message. */
export function withConditions(requires: SlowRule[], action: string, rows: ConditionRow[]): SlowRule[] {
  const kept = requires.filter((r) => r.action !== action)
  const byMessage = new Map<string, SlowCondition[]>()
  for (const row of rows) {
    const c: SlowCondition = row.kind === 'run' ? { run: 'stopped' } : {
      ...(row.device ? { device: row.device } : {}),
      reading: row.reading,
      [row.op]: row.op === 'below' || row.op === 'above' ? Number(row.value) : row.value.trim(),
    }
    const key = row.message.trim()
    byMessage.set(key, [...(byMessage.get(key) ?? []), c])
  }
  return [...kept, ...Array.from(byMessage.entries()).map(([message, when]) => ({ action, when, ...(message ? { message } : {}) }))]
}

// ── The scheme editor ───────────────────────────────────────────────────────

export const GRID = 10

/** A point on the grid and inside the drawing. */
export function snapPoint([x, y]: [number, number], [w, h]: [number, number]): [number, number] {
  const s = (v: number, max: number) => Math.min(max, Math.max(0, Math.round(v / GRID) * GRID))
  return [s(x, w), s(y, h)]
}

/** How far an item reaches from its point (half width, half height; a box from its corner). */
export function itemReach(item: SlowSchemeItem): { left: number; right: number; up: number; down: number } {
  if (item.type === 'box') {
    const [bw, bh] = Array.isArray(item.size) ? item.size : [100, 60]
    return { left: 0, right: bw, up: 0, down: bh }
  }
  if (item.type === 'text') {
    const size = typeof item.size === 'number' ? item.size : 15
    return { left: 0, right: Math.max(20, (item.text?.length ?? 4) * size * 0.55), up: size, down: size * 0.3 }
  }
  if (item.type === 'gauge' || item.type === 'value') return { left: 70, right: 70, up: 24, down: 24 }
  // A valve, pump or relay with its name and state: beside it when turned, under it else.
  const side = item.rotate === 90 || item.rotate === 270
  return side ? { left: 30, right: 130, up: 30, down: 30 } : { left: 60, right: 60, up: 30, down: 66 }
}

/** The point of an item kept so all of it is inside the drawing (and on the grid). */
function inside(item: SlowSchemeItem, [x, y]: [number, number], [w, h]: [number, number]): [number, number] {
  const r = itemReach(item)
  const fit = (v: number, lo: number, hi: number) => (hi < lo ? lo : Math.min(hi, Math.max(lo, v)))
  const up = (v: number) => Math.ceil(v / GRID) * GRID
  const down = (v: number) => Math.floor(v / GRID) * GRID
  return [fit(Math.round(x / GRID) * GRID, up(r.left), down(w - r.right)),
          fit(Math.round(y / GRID) * GRID, up(r.up), down(h - r.down))]
}

/** Why the drawing cannot be saved (the item it is about, by its place in the list), or null. */
export function schemeProblem(scheme: { size: [number, number]; items: SlowSchemeItem[] }, devices: SlowDevice[]): { index: number; message: string } | null {
  if (!scheme.items.length) return { index: -1, message: 'Nothing drawn: add an item, or remove the scheme.' }
  const [w, h] = scheme.size
  for (let i = 0; i < scheme.items.length; i++) {
    const it = scheme.items[i]
    const name = it.label || it.text || it.type
    if (it.type === 'text' && !it.text?.trim()) return { index: i, message: 'A text has no words.' }
    if (['valve', 'pump', 'relay', 'gauge', 'value'].includes(it.type)) {
      // A device not loaded here is allowed (the page says "Not here"); one that is must have the reading.
      const device = devices.find((d) => d.label === it.device)
      if (!it.device) return { index: i, message: `${name}: choose its device.` }
      if (!it.reading || (device && !device.readings.some((r) => r.id === it.reading))) return { index: i, message: `${name}: choose its reading.` }
    }
    const pts = it.type === 'pipe' ? it.points ?? [] : [it.at ?? [0, 0]]
    if (pts.some(([x, y]) => x < 0 || y < 0 || x > w || y > h)) return { index: i, message: `${name} is outside the drawing: move it or make the drawing larger.` }
    if (it.type === 'box' && Array.isArray(it.size) && ((it.at?.[0] ?? 0) + it.size[0] > w || (it.at?.[1] ?? 0) + it.size[1] > h))
      return { index: i, message: `${name} runs past the drawing's edge.` }
  }
  return null
}

/** The item moved by (dx, dy), kept on the grid and inside the drawing (a pipe moves whole). */
export function movedItem(item: SlowSchemeItem, dx: number, dy: number, size: [number, number]): SlowSchemeItem {
  if (item.type === 'pipe') {
    const pts = item.points ?? []
    // The whole pipe stays inside: the move is cut to what its points allow.
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1])
    const mx = Math.max(-Math.min(...xs), Math.min(dx, size[0] - Math.max(...xs)))
    const my = Math.max(-Math.min(...ys), Math.min(dy, size[1] - Math.max(...ys)))
    return { ...item, points: pts.map((p) => snapPoint([p[0] + mx, p[1] + my], size)) }
  }
  const [x, y] = item.at ?? [0, 0]
  return { ...item, at: inside(item, [x + dx, y + dy], size) }
}

/** A new item of a type, at a point, on the first device with a reading that suits it. */
export function newSchemeItem(type: SlowSchemeItem['type'], at: [number, number], devices: SlowDevice[]): SlowSchemeItem {
  if (type === 'text') return { type, at, text: 'Text', size: 15 }
  if (type === 'box') return { type, at, size: [200, 120], label: 'Chamber' }
  if (type === 'pipe') return { type, points: [at, [at[0] + 100, at[1]]] }
  const wanted = type === 'gauge' ? ['pressure'] : type === 'value' ? ['temperature', 'flow', 'pressure', 'current'] : ['state']
  // A pump on a pump, a gauge on a gauge controller, a valve or relay on a chassis first.
  const fits = (d: SlowDevice) => (type === 'pump' ? d.kind === 'pump' : type === 'gauge' ? d.kind === 'gauge'
    : type === 'valve' || type === 'relay' ? d.driver === 'ni_cdaq' : false)
  for (const d of [...devices.filter(fits), ...devices.filter((d) => !fits(d))]) {
    const r = d.readings.find((x) => wanted.includes(x.kind)) ?? (type === 'value' ? d.readings[0] : undefined)
    if (r) return { type, at, device: d.label, reading: r.id, ...(type === 'valve' ? { rotate: 0 as const } : {}) }
  }
  return { type, at, device: devices[0]?.label ?? '', reading: devices[0]?.readings[0]?.id ?? '' }
}

// ── The chassis editor ──────────────────────────────────────────────────────

/** An id for a new channel from its name, not one already used: "Bypass valve" -> "bypass_valve". */
export function channelId(label: string, taken: Set<string>): string {
  let base = label.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 36)
  if (!/^[a-z]/.test(base)) base = `ch_${base}`.replace(/_+$/, '')
  let id = base, n = 2
  while (taken.has(id)) id = `${base}_${n++}`
  return id
}

/** Every id the chassis uses (outputs, inputs, currents, RTDs). */
export function chassisIds(c: { outputs: { id: string }[]; inputs: { id: string }[]; currents: { id: string }[]; rtds: { id: string }[] }): Set<string> {
  return new Set([...c.outputs, ...c.inputs, ...c.currents, ...c.rtds].map((x) => x.id))
}


/** A reading suits a test: a number for below / above, a word for is / is not (as the server says;
 *  a relay without end switches suits none). */
export function readingSuits(r: { kind: string; test?: 'word' | 'number' | null }, op: ConditionRow['op']): boolean {
  const numeric = op === 'below' || op === 'above'
  if (r.test !== undefined) return r.test === (numeric ? 'number' : 'word')
  return numeric ? r.kind !== 'state' : r.kind === 'state'
}
