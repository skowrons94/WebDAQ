// Pure helpers for the current monitors (no React, no requests); the server
// checks everything again (server/app/hardware/current/monitors.py).
import type { CurrentModuleField, CurrentModuleInfo, CurrentMonitor } from '@/lib/api'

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
      return [
        serialPorts.length
          ? { key: 'rbd9103_port', label: 'Serial port', type: 'choice', default: serialPorts[0], choices: serialPorts }
          : { key: 'rbd9103_port', label: 'Serial port', type: 'text', default: '', help: 'e.g. /dev/ttyUSB1 or COM4' },
        { key: 'rbd9103_baudrate', label: 'Baud rate', type: 'choice', default: '57600', choices: ['57600', '230400'] },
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
