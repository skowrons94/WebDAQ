import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import { stopRunTitle } from '@/components/stop-run-body'
import { listenerBadgeState } from '@/components/monitoring-settings'
import { NAV_GROUPS } from '@/components/app-nav'
import type { MetricListenerStatus } from '@/lib/api'

const source = (path: string) => readFileSync(fileURLToPath(new URL(`../../src/${path}`, import.meta.url)), 'utf8')

describe('Reset acquisition (S1)', () => {
  it('says what the server said when it fails', () => {
    const reset = source('components/run-control-buttons.tsx').split('const handleReset = async')[1].split('\n  }\n')[0]
    expect(reset).toContain('serverMessage(')
    expect(reset).not.toContain('result === -1')
  })
})

describe('the beam card (M3)', () => {
  it('shows the charge of the last finished run', () => {
    const panel = source('components/beam-control-panel.tsx')
    expect(panel).toContain('lastFinishedRun(')
    expect(panel).not.toContain('r.run_number > best.run_number')
  })
})

describe('the overwrite question (M4)', () => {
  it('is asked only when the run is saved', () => {
    expect(source('components/run-control-buttons.tsx')).toMatch(/if \(save && directoryExists\)/)
  })
})

describe('the Stop confirm (M10)', () => {
  it('says the run and its length in the question', () => {
    expect(stopRunTitle(4, 204)).toBe('Stop run 4 (3 min 24 s)?')
    expect(stopRunTitle(4, 0)).toBe('Stop run 4?')
    expect(stopRunTitle(null, 0)).toBe('Stop the run?')
  })
})

describe('Search (M11)', () => {
  it('offers the pages of the menu, the Tuner among them', () => {
    expect(NAV_GROUPS.flatMap((g) => g.items).some((i) => i.label === 'Tuner')).toBe(true)
    expect(source('components/dashboard-layout.tsx')).toContain('useVisibleGroups()')
  })
})

describe('the metric port (M12)', () => {
  const listener = (over: Partial<MetricListenerStatus>): MetricListenerStatus => ({
    enabled: true, listening: false, running: true, host: '127.0.0.1', port: 2003, error: 'Port 2003 is already used',
    connections: 0, lines: 0, accepted: 0, rejected: 0, ...over,
  } as MetricListenerStatus)

  it('says when another program holds it', () => {
    expect(listenerBadgeState(listener({ in_use: true })).label).toBe('Port 2003: in use by another program')
    expect(listenerBadgeState(listener({ in_use: false })).label).toBe('Port 2003: not open')
    expect(listenerBadgeState(listener({ listening: true })).label).toBe('Port 2003: open')
  })
})

describe('plug-in files (M8)', () => {
  it('asks for a restart only for a file the server has not looked at', () => {
    expect(source('components/driver-settings.tsx')).toContain('!entry.loaded && entry.errors.length === 0')
  })
})
