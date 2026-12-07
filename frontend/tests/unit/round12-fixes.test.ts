import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { afterEach, describe, expect, it } from 'vitest'

import { rememberOpener, returnFocus, setLastActed } from '@/components/ui/dialog'
import { grafanaBadgeState, storeBadgeState } from '@/components/monitoring-settings'
import { stopRunText } from '@/components/stop-run-body'
import { forceResetText } from '@/lib/run-actions'
import { latestFirst, lastFinishedRun } from '@/lib/run-rows'
import { parameterLine } from '@/lib/run-parameters'
import type { MonitoringStatus, RunField } from '@/lib/api'

const source = (path: string) => readFileSync(fileURLToPath(new URL(`../../src/${path}`, import.meta.url)), 'utf8')

// Stand-in elements and document: the tests run without a DOM.
class FakeElement {
  focused = false
  isConnected = true
  id = ''
  attributes = new Map<string, string>()
  constructor(public name: string, public parentMenu: FakeElement | null = null) {}
  hasAttribute(a: string) { return this.attributes.has(a) }
  getAttribute(a: string) { return this.attributes.get(a) ?? null }
  setAttribute(a: string, v: string) { this.attributes.set(a, v) }
  closest(selector: string) {
    if (selector === '[role="menu"]') return this.getAttribute('role') === 'menu' ? this : this.parentMenu
    return null
  }
  focus() { this.focused = true }
}
const el = (name: string, menu: FakeElement | null = null) => new FakeElement(name, menu) as unknown as HTMLElement & FakeElement

function closing(target: unknown = null) {
  let prevented = false
  return { event: { target, preventDefault: () => { prevented = true }, get defaultPrevented() { return prevented } } as unknown as Event,
           prevented: () => prevented }
}

const g = globalThis as { document?: unknown; HTMLElement?: unknown; MutationObserver?: unknown }
afterEach(() => { delete g.document; delete g.HTMLElement; delete g.MutationObserver; setLastActed(null) })

function page(found: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  const body = el('body')
  g.HTMLElement = FakeElement
  g.document = {
    body, activeElement: body,
    querySelector: (s: string) => found[s] ?? null,
    getElementById: (id: string) => found[`#${id}`] ?? null,
    addEventListener: () => {}, removeEventListener: () => {},
    ...extra,
  }
  return g.document as { body: FakeElement; activeElement: unknown }
}

describe('focus after a dialog (issues 1 and 2)', () => {
  it('goes back to Start, which dropped the focus while it was busy', () => {
    const start = el('Start run')
    page({})   // the focus is on the body: the busy button was disabled
    setLastActed(start)
    const opener = { current: null as HTMLElement | null }
    rememberOpener(opener)
    expect(opener.current).toBe(start)
    const { event } = closing()
    returnFocus(event, opener)
    expect(start.focused).toBe(true)
  })

  it('goes to the button that opened the menu, not to the menu item', () => {
    const trigger = el('row menu')
    const menu = el('menu'); menu.setAttribute('role', 'menu'); menu.setAttribute('aria-labelledby', 'trig')
    const item = el('Edit entry', menu)
    const doc = page({ '#trig': trigger })
    doc.activeElement = item
    const opener = { current: null as HTMLElement | null }
    rememberOpener(opener)
    expect(opener.current).toBe(trigger)
  })

  it('goes to the heading when nothing was remembered and there is no trigger', () => {
    const heading = el('h1')
    page({ 'main h1': heading })
    const { event, prevented } = closing(el('content'))
    returnFocus(event, { current: null })
    expect(prevented()).toBe(true)
    expect(heading.focused).toBe(true)
  })

  it('goes to the Radix trigger when nothing was remembered', () => {
    const heading = el('h1'), trigger = el('trigger')
    const content = el('content'); content.id = 'radix-1'
    page({ 'main h1': heading, '[aria-controls="radix-1"]': trigger })
    const { event } = closing(content)
    returnFocus(event, { current: null })
    expect(trigger.focused).toBe(true)
    expect(heading.focused).toBe(false)
  })

  it('moves on to the heading when the opener goes after the dialog closed (Force reset)', () => {
    const heading = el('h1'), trigger = el('Force reset')
    const watchers: (() => void)[] = []
    g.MutationObserver = class { constructor(cb: () => void) { watchers.push(cb) } observe() {} disconnect() {} }
    const doc = page({ 'main h1': heading })
    const { event } = closing()
    returnFocus(event, { current: trigger })
    expect(trigger.focused).toBe(true)
    doc.activeElement = trigger
    // The reset is done: its button is removed, the browser drops the focus.
    trigger.isConnected = false
    doc.activeElement = doc.body
    watchers.forEach((w) => w())
    expect(heading.focused).toBe(true)
  })
})

describe('Monitoring badges (issues 3 and 4)', () => {
  const status = (over: Partial<MonitoringStatus> = {}): MonitoringStatus => ({
    graphite: { reachable: false, host: '', port: null },
    carbon: { reachable: false, host: '', port: 2003 },
    grafana: { reachable: false, url: 'http://localhost:3000', version: '' },
    ...over,
  })

  it('Grafana never set up is not a fault', () => {
    const badge = grafanaBadgeState(status().grafana, false)
    expect(badge.state).toBe('off')
    expect(badge.label).toBe('Grafana: not set up')
    expect(grafanaBadgeState(status().grafana, true).state).toBe('error')
  })

  it('the store is not "working" while its port is not open', () => {
    const listener = { enabled: true, listening: false, running: true, host: '127.0.0.1', port: 2003,
                       error: 'Port 2003 is already used by another program.', connections: 0, lines: 0, accepted: 0 }
    const s = status({ builtin: { store: null, listener } as MonitoringStatus['builtin'] })
    expect(storeBadgeState(s).state).toBe('error')
    expect(storeBadgeState(s).label).toBe('Store: not receiving')
    const open = status({ builtin: { store: null, listener: { ...listener, listening: true, error: null } } as MonitoringStatus['builtin'] })
    expect(storeBadgeState(open).label).toBe('Store: working')
    expect(source('components/monitoring-settings.tsx')).not.toContain('until then')
  })
})

describe('Force reset says the same thing on both pages (issue 5)', () => {
  it('one text, used by the dashboard and the phone run bar', () => {
    const text = forceResetText(6).join(' ')
    expect(text).toContain('closed in the Logbook')
    expect(text).not.toContain('stay open')
    expect(text).toContain('the next run gets a new number')
    for (const file of ['components/run-control-buttons.tsx', 'components/run-bar.tsx']) {
      expect(source(file)).toContain('forceResetText(')
    }
  })
})

describe('the Stop confirm (issue 6)', () => {
  it('says the run length as a duration, not like a clock time', () => {
    expect(stopRunText(706)).toBe('Acquisition ends for every board after 11 min 46 s.')
    expect(stopRunText(0)).toBe('Acquisition ends for every board.')
  })
})

describe('the last run is the latest started (issue 7)', () => {
  const rows = [
    { run_number: 50, start_time: '2026-12-07T23:45:00Z', end_time: '2026-12-07T23:45:07Z' },
    { run_number: 4, start_time: '2026-12-07T23:45:30Z', end_time: '2026-12-07T23:45:38Z' },
    { run_number: 3, start_time: '2026-12-07T23:42:00Z', end_time: '2026-12-07T23:42:15Z' },
  ]
  it('not the highest number', () => {
    expect(lastFinishedRun(rows)?.run_number).toBe(4)
    expect(latestFirst(rows).map((r) => r.run_number)).toEqual([4, 50, 3])
  })
})

describe('the run header with Save off (issue 9)', () => {
  const current: RunField = { key: 'beam_current', label: 'Beam current', type: 'number', unit: 'µA' } as RunField
  it('shows the number read, or nothing', () => {
    expect(parameterLine(current, '10 uA')).toBe('')
    expect(parameterLine(current, '10,5')).toBe('Beam current 10.5 µA')
    expect(parameterLine(current, '2.0')).toBe('Beam current 2.0 µA')
    expect(parameterLine({ ...current, type: 'text', unit: undefined } as RunField, 'p')).toBe('Beam current p')
  })
})
