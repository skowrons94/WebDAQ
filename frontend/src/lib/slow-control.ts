/**
 * Slow control: how a device's state and readings are shown.
 * The API is in lib/api.ts (SlowDevice, SlowReading, …); the server side is
 * server/app/routes/slow_control.py.
 */

import type { StatusState } from '@/components/ui/status-badge'
import type { SlowDevice, SlowReading } from '@/lib/api'

/** A device's state as the one status badge shows states. */
export function deviceStatus(state: SlowDevice['state'] | undefined): { state: StatusState; label: string } {
  switch (state) {
    case 'ok': return { state: 'ready', label: 'OK' }
    case 'stale': return { state: 'warning', label: 'No answer' }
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

/** "3.2e-6" — pressures span decades, so always one decimal in scientific notation. */
export function pressureText(value: number): string {
  if (!Number.isFinite(value)) return '—'
  if (value === 0) return '0'
  const [mantissa, exponent] = value.toExponential(1).split('e')
  return `${mantissa}e${Number(exponent)}`
}

/** A plain number with up to 4 significant digits, no exponent for everyday values. */
export function plainNumber(value: number): string {
  if (!Number.isFinite(value)) return '—'
  const abs = Math.abs(value)
  if (abs !== 0 && (abs < 1e-3 || abs >= 1e7)) return pressureText(value)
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

/** The readings the Overview shows for a device: every sensor of a gauge; a pump's state and speed. */
export function mainReadings(d: SlowDevice): SlowReading[] {
  if (d.kind !== 'pump') return d.readings
  const picked = d.readings.filter((r) => r.kind === 'state' || r.kind === 'speed')
  return picked.length ? picked : d.readings.slice(0, 2)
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
