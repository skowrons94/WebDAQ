// Pure helpers for the current monitors (no React, no requests); the server
// checks everything again (server/app/hardware/current/monitors.py).
import type { CurrentModuleField, CurrentModuleInfo, CurrentMonitor } from '@/lib/api'
import { currentUnit } from '@/lib/chart-format'

/** The fields a monitor of a built-in module is set up with; a plug-in's own schema otherwise. */
export function monitorFields(moduleType: string, modules: CurrentModuleInfo[], serialPorts: string[] = []): CurrentModuleField[] {
  switch (moduleType) {
    case 'tetramm':
      return [
        { key: 'tetramm_ip', label: 'IP address', type: 'text', default: '' },
        { key: 'tetramm_port', label: 'Port', type: 'number', default: 10001, minimum: 1, maximum: 65535 },
        { key: 'tetramm_charge_channel', label: 'Main channel', type: 'choice', default: '0', choices: ['0', '1', '2', '3'] },
      ]
    case 'rbd9103':
      // Typed, so a port the scan did not list (an adapter plugged in later)
      // can be given; the ports found are suggested.
      return [
        { key: 'rbd9103_port', label: 'Serial port', type: 'text', default: serialPorts[0] ?? '',
          help: serialPorts.length ? `Found: ${serialPorts.join(', ')}` : 'e.g. /dev/ttyUSB1 or COM4' },
        { key: 'rbd9103_baudrate', label: 'Baud rate', type: 'choice', default: '57600', choices: ['57600', '230400'] },
        { key: 'rbd9103_high_speed', label: 'High speed', type: 'boolean', default: false,
          help: 'Faster sampling, as on the charge source card' },
      ]
    case 'graphite':
      return [
        { key: 'graphite_metric', label: 'Graphite metric', type: 'text', default: '', help: 'e.g. accelerator.beam.current' },
        { key: 'graphite_metric_scale', label: 'Scale to µA', type: 'number', default: 1 },
      ]
    default:
      return modules.find((m) => m.key === moduleType)?.schema ?? []
  }
}

/** The modules a monitor can be: everything available but "none". */
export const monitorModules = (modules: CurrentModuleInfo[]) =>
  modules.filter((m) => m.available && m.key !== 'none')

/** "12.3 µA", "0.0123 µA"; per channel "ch0 1.20 · ch1 0.31"; "—" with no reading. */
export function formatMonitorReading(m: Pick<CurrentMonitor, 'reading' | 'connected'>): string {
  const r = m.reading
  if (!m.connected || r === null || r === undefined) return '—'
  const one = (v: number) => (Math.abs(v) >= 100 ? v.toFixed(1) : Math.abs(v) >= 1 ? v.toFixed(2) : v.toPrecision(3))
  if (typeof r === 'number') return `${one(r)} µA`
  return Object.keys(r).sort((a, b) => Number(a) - Number(b)).map((k) => `ch${k} ${one(r[k])}`).join(' · ') + ' µA'
}

/** A monitor's state as the badge beside it says it: Reading, Error or Not connected. */
export function monitorStatus(m: Pick<CurrentMonitor, 'connected' | 'error'>): { state: 'ready' | 'error' | 'warning'; label: string } {
  if (m.connected) return { state: 'ready', label: 'Reading' }
  return m.error ? { state: 'error', label: 'Error' } : { state: 'warning', label: 'Not connected' }
}

/**
 * Readings in µA, as the modules give them, in one unit chosen by the largest
 * (µA, nA, pA…): 0.0004 µA reads "0.400 nA", not "0.000 µA". One value, or
 * "Ch0 … · Ch1 …" for channels.
 */
export function formatCurrentReadings(values: number | Record<string, number>): string {
  const entries: [string | null, number][] = typeof values === 'number'
    ? [[null, values]]
    : Object.keys(values).sort((a, b) => Number(a) - Number(b)).map((k) => [k, Number(values[k])])
  const finite = entries.filter(([, v]) => Number.isFinite(v))
  if (!finite.length) return '—'
  const { scale, unit } = currentUnit(Math.max(...finite.map(([, v]) => Math.abs(v))))
  const one = (v: number) => {
    if (!Number.isFinite(v)) return '—'
    const x = v * scale
    return Math.abs(x) >= 100 ? x.toFixed(1) : x.toFixed(3)
  }
  return entries.map(([k, v]) => (k === null ? one(v) : `Ch${k} ${one(v)}`)).join(' · ') + ` ${unit}`
}
