import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import { LET_GO_LABEL, STILL_ACQUIRING_LABEL } from '@/hooks/use-run-badge'

const source = (path: string) => readFileSync(fileURLToPath(new URL(`../../src/${path}`, import.meta.url)), 'utf8')

describe('boards still acquiring: one state on every page (round 16)', () => {
  it('the phone run bar asks the one rule with it, and offers Reset, not Start', () => {
    const bar = source('components/run-bar.tsx')
    expect(bar).toContain('deriveRunBadge({ known, isRunning, startTime, boardError, unreachable, acquiring })')
    expect(bar).toMatch(/stillAcquiring \? \(\s*\/\/[^\n]*\n\s*<Button[^>]*\n?[^>]*aria-label="Reset acquisition"/)
  })

  it('Board health and the Boards page do not say "Run in progress" or "Connected"', () => {
    expect(source('components/board-health.tsx')).toContain('stillAcquiring ? STILL_ACQUIRING_LABEL')
    expect(source('components/board.tsx')).toContain('label: STILL_ACQUIRING_LABEL')
  })

  it('a board let go of by a Force reset is never "Ready"', () => {
    expect(LET_GO_LABEL).not.toBe('Ready')
    expect(source('components/card-holder.tsx')).toContain('label: LET_GO_LABEL')
    expect(source('components/board.tsx')).toContain('label: LET_GO_LABEL')
    expect(source('hooks/use-run-status.ts')).toContain('runNumber.v?.let_go')
    expect(STILL_ACQUIRING_LABEL).toBe('Still acquiring')
  })
})
