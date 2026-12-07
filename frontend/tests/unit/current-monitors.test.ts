import { describe, expect, it } from 'vitest'
import { formatMonitorReading, monitorFields, monitorModules } from '@/lib/current-monitors'
import { BUILTIN_MODULES } from '@/lib/current-modules'

describe('current monitors', () => {
  it('shows one reading, channels, or a dash', () => {
    expect(formatMonitorReading({ reading: 12.345, connected: true })).toBe('12.35 µA')
    expect(formatMonitorReading({ reading: 0.01234, connected: true })).toBe('0.0123 µA')
    expect(formatMonitorReading({ reading: { '1': 0.5, '0': 2 }, connected: true })).toBe('ch0 2.00 · ch1 0.500 µA')
    expect(formatMonitorReading({ reading: 3, connected: false })).toBe('—')
  })
  it('offers the serial ports found, and never "none"', () => {
    const rbd = monitorFields('rbd9103', BUILTIN_MODULES, ['/dev/ttyUSB0', '/dev/ttyUSB1'])
    // Typed (a port not listed can be given), the found ones suggested.
    expect(rbd[0]).toMatchObject({ key: 'rbd9103_port', type: 'text', default: '/dev/ttyUSB0' })
    expect(rbd[0].help).toContain('/dev/ttyUSB1')
    expect(rbd.map((f) => f.key)).toContain('rbd9103_high_speed')
    expect(monitorFields('rbd9103', BUILTIN_MODULES)[0].type).toBe('text')
    expect(monitorModules(BUILTIN_MODULES).map((m) => m.key)).toEqual(['tetramm', 'rbd9103', 'graphite'])
  })
})
