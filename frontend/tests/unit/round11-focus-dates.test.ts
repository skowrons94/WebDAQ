import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { afterEach, describe, expect, it } from 'vitest'

import { returnFocus } from '@/components/ui/dialog'
import { formatDate, formatTime } from '@/lib/datetime'

const source = (path: string) => readFileSync(fileURLToPath(new URL(`../../src/${path}`, import.meta.url)), 'utf8')

// A stand-in element and document: the tests run without a DOM.
function element(name: string) {
  const attributes = new Map<string, string>()
  return {
    name, isConnected: true, focused: false,
    hasAttribute: (a: string) => attributes.has(a),
    setAttribute: (a: string, v: string) => { attributes.set(a, v) },
    focus() { this.focused = true },
  }
}

function closing() {
  let prevented = false
  return { event: { preventDefault: () => { prevented = true }, get defaultPrevented() { return prevented } } as unknown as Event,
           prevented: () => prevented }
}

const g = globalThis as { document?: unknown }
afterEach(() => { delete g.document })

describe('the focus when a dialog closes', () => {
  it('goes to the heading when nothing was remembered and there is no trigger', () => {
    // Round 12: left to Radix, a dialog without a Trigger dropped it on the body.
    const heading = element('h1')
    g.document = { querySelector: (s: string) => (s === 'main h1' ? heading : null) }
    const { event, prevented } = closing()
    returnFocus(event, { current: null })
    expect(prevented()).toBe(true)
    expect(heading.focused).toBe(true)
  })

  it('goes to the heading, not <main>, when the opener is gone', () => {
    // <main> comes first in the page: one selector list answered it.
    const main = element('main'), heading = element('main h1')
    const found: Record<string, unknown> = { 'main h1': heading, main }
    g.document = { querySelector: (s: string) => (s.includes(',') ? main : found[s] ?? null) }
    const gone = { ...element('button'), isConnected: false } as unknown as HTMLElement
    const { event, prevented } = closing()
    returnFocus(event, { current: gone })
    expect(prevented()).toBe(true)
    expect(heading.focused).toBe(true)
    expect(main.focused).toBe(false)
  })
})

describe('the run table dates', () => {
  const display = { timeZone: 'UTC', dateFormat: 'mdy' as const }
  it('keep AM/PM in the time', () => {
    expect(formatDate('2026-10-22T21:45:00Z', { display })).toBe('10/22/2026')
    expect(formatTime('2026-10-22T21:45:00Z', { display, seconds: false })).toBe('9:45 PM')
  })

  it('are not cut out of one formatted text', () => {
    expect(source('components/logbook-table/columns.tsx')).not.toMatch(/formatRunDate\(.*\)\.split/)
  })
})

describe('the board controls', () => {
  it('wait for a role that may use them', () => {
    const board = source('components/board.tsx')
    expect(board).toContain('!useAccount().canOperate')
    expect(board).not.toContain("role === 'viewer'")
  })
})
