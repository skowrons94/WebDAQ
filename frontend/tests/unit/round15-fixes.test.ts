import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import { deriveRunBadge, STILL_ACQUIRING_LABEL } from '@/hooks/use-run-badge'
import { forceResetText } from '@/lib/run-actions'

const source = (path: string) => readFileSync(fileURLToPath(new URL(`../../src/${path}`, import.meta.url)), 'utf8')
const idle = { known: true, unreachable: false, isRunning: false, boardError: false, startTime: null }

describe('boards still acquiring with no run (N2)', () => {
  it('are never called "Stopped"', () => {
    expect(deriveRunBadge({ ...idle, acquiring: true }).label).toBe(STILL_ACQUIRING_LABEL)
    expect(deriveRunBadge({ ...idle, acquiring: false }).label).toBe('Stopped')
    expect(deriveRunBadge({ ...idle, isRunning: true, acquiring: false }).label).toBe('Running')
  })

  it('come from the run status poll', () => {
    expect(source('hooks/use-run-status.ts')).toContain('patch.acquiring')
  })

  it('put Reset acquisition where Start is, and Force reset after it fails', () => {
    const page = source('components/run-control-buttons.tsx')
    expect(page).toMatch(/acquiring \? \(\s*<Button onClick=\{handleReset\}/)
    expect(page).toContain("setResetFailed((error as any)?.response?.data?.code === 'reset_failed')")
    expect(page).toContain('(resetFailed && acquiring)')
  })

  it('Force reset without a run says the boards may go on acquiring', () => {
    expect(forceResetText(null, true).join(' ')).toContain('may go on acquiring')
  })
})

describe('a run problem alarm (M4)', () => {
  it('is not called a board', () => {
    expect(source('components/alarms/alarm-center.tsx')).not.toContain('` (board ${alarm.subject})` : \'\'}')
    expect(source('components/activity-log.tsx')).toContain('event.subject !== event.lines[0]')
  })
})
