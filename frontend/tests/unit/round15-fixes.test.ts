import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

const source = (path: string) => readFileSync(fileURLToPath(new URL(`../../src/${path}`, import.meta.url)), 'utf8')

describe('a run problem alarm (M4)', () => {
  it('is not called a board', () => {
    expect(source('components/alarms/alarm-center.tsx')).not.toContain('` (board ${alarm.subject})` : \'\'}')
    expect(source('components/activity-log.tsx')).toContain('event.subject !== event.lines[0]')
  })
})
