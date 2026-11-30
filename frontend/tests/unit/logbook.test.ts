import { describe, expect, it } from 'vitest'
import {
  NO_LOGBOOK_FILTERS, activeFilterCount, appendOlder, attachmentProblem, badgeClass, dayHeading,
  entryAuthor, entryTitle, filterProblem, filtersToQuery, formatBytes, formatDuration, groupByDay,
  itemKey, parseTags, pastedName, serverMessage, splitRunNotes, typeValueFromName,
  type LogEntry, type TimelineItem, type TimelineRun,
} from '@/lib/logbook'

const entry = (id: string, at: string, extra: Partial<LogEntry> = {}): TimelineItem => ({
  kind: 'entry', at,
  entry: {
    id, created: at, author: 'oleg', signed: null, type: 'note', type_label: 'Note', color: 'slate',
    type_exists: true, trackable: false, subject: `Entry ${id}`, text: '', run_number: null, reply_to: null,
    tags: [], edited: null, edited_by: null, revision_count: 0, resolved: null, resolved_by: null,
    attachments: [], elog_id: null, ...extra,
  },
})
const run: TimelineRun = {
  run_number: 41, name: 'LiF', run_type: 'longrun', run_type_label: 'Long run', username: 'oleg',
  start: '2026-03-14T07:00:00Z', end: '2026-03-14T08:00:00Z', duration_s: 3600, charge: 12.5, flag: 'good', notes: '',
}
const started: TimelineItem = { kind: 'run_start', at: run.start!, run }
const stopped: TimelineItem = { kind: 'run_stop', at: run.end!, run }

describe('logbook filters', () => {
  it('no filter asks for everything', () => {
    expect(filtersToQuery(NO_LOGBOOK_FILTERS)).toEqual({})
    expect(activeFilterCount(NO_LOGBOOK_FILTERS)).toBe(0)
  })
  it('the filters become the query the server reads', () => {
    const f = { ...NO_LOGBOOK_FILTERS, show: 'entries' as const, types: ['problem', 'todo'], author: ' Olga ',
                run: ' 41 ', tag: ' Beam ', q: '  chiller  alarm ' }
    expect(filtersToQuery(f)).toEqual({ show: 'entries', type: 'problem,todo', author: 'Olga', run: '41',
                                        tag: 'beam', q: 'chiller  alarm' })
    expect(activeFilterCount(f)).toBe(6)
  })
  it('days are the reader\'s own, sent as instants, the last day whole', () => {
    const q = filtersToQuery({ ...NO_LOGBOOK_FILTERS, from: '2026-03-14', to: '2026-03-14' })
    expect(new Date(q.from).getTime()).toBe(new Date(2026, 2, 14).getTime())
    expect(new Date(q.to).getTime()).toBe(new Date(2026, 2, 15).getTime())
    expect(filtersToQuery({ ...NO_LOGBOOK_FILTERS, from: 'yesterday' })).toEqual({})
  })
  it('what cannot be asked is said, not sent', () => {
    expect(filterProblem({ ...NO_LOGBOOK_FILTERS, run: '4a' })).toMatch(/number/)
    expect(filtersToQuery({ ...NO_LOGBOOK_FILTERS, run: '4a' })).toEqual({})
    expect(filterProblem({ ...NO_LOGBOOK_FILTERS, from: '2026-03-15', to: '2026-03-14' })).toMatch(/ends before/)
    expect(filterProblem({ ...NO_LOGBOOK_FILTERS, from: '2026-03-14', to: '2026-03-14' })).toBeNull()
  })
})

describe('the timeline', () => {
  it('is cut into days in the order given', () => {
    const items = [entry('c', '2026-03-15T09:00:00Z'), stopped, entry('b', '2026-03-14T07:30:00Z'), started,
                   entry('a', '2026-03-13T22:00:00Z')]
    const groups = groupByDay(items, (iso) => iso.slice(0, 10))
    expect(groups.map((g) => [g.day, g.items.map(itemKey)])).toEqual([
      ['2026-03-15', ['entry:c']],
      ['2026-03-14', ['run_stop:41', 'entry:b', 'run_start:41']],
      ['2026-03-13', ['entry:a']],
    ])
    expect(groupByDay([])).toEqual([])
  })
  it('older pages are added once', () => {
    const shown = [entry('c', '2026-03-15T09:00:00Z'), stopped]
    const merged = appendOlder(shown, [stopped, started, entry('a', '2026-03-13T22:00:00Z')])
    expect(merged.map(itemKey)).toEqual(['entry:c', 'run_stop:41', 'run_start:41', 'entry:a'])
  })
  it('a day is named in words, today and yesterday said', () => {
    expect(dayHeading('2026-03-14', '2026-03-20')).toBe('Saturday 14 March 2026')
    expect(dayHeading('2026-03-14', '2026-03-14')).toBe('Today · Saturday 14 March 2026')
    expect(dayHeading('2026-02-28', '2026-03-01')).toBe('Yesterday · Saturday 28 February 2026')
    expect(dayHeading('')).toBe('Undated')
  })
})

describe('reading an entry', () => {
  it('the author is the name signed, with the account behind it', () => {
    expect(entryAuthor({ author: 'shift', signed: 'Anna' })).toBe('Anna (shift)')
    expect(entryAuthor({ author: 'anna', signed: 'Anna' })).toBe('Anna')
    expect(entryAuthor({ author: 'shift', signed: null })).toBe('shift')
    expect(entryAuthor({ author: null, signed: null })).toBe('unknown')
  })
  it('an entry without a subject is called by its first line', () => {
    expect(entryTitle({ subject: ' Chiller ', text: 'x' })).toBe('Chiller')
    expect(entryTitle({ subject: '', text: '\nFirst line\nsecond' })).toBe('First line')
    expect(entryTitle({ subject: '', text: 'x'.repeat(200) })).toHaveLength(80)
  })
  it('durations and sizes', () => {
    expect(formatDuration(3900)).toBe('1 h 05 min')
    expect(formatDuration(750)).toBe('12 min 30 s')
    expect(formatDuration(45)).toBe('45 s')
    expect(formatDuration(null)).toBe('')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(2048)).toBe('2.0 kB')
    expect(formatBytes(5 * 1024 * 1024)).toBe('5.0 MB')
    expect(formatBytes(null)).toBe('')
  })
})

describe('a run\'s notes', () => {
  it('stamped quick notes are pieces of their own, free text stays in its place', () => {
    const notes = '## Run notes\nTarget changed before the run.\n\n[14 Mar 08:10 Anna] Beam retuned\n\n'
      + '[14 Mar 23:59] no name\n[15 Mar 00:05 Oleg K.] second line follows\nand continues\n'
    expect(splitRunNotes(notes)).toEqual([
      { stamp: null, author: null, text: '## Run notes\nTarget changed before the run.' },
      { stamp: '14 Mar 08:10', author: 'Anna', text: 'Beam retuned' },
      { stamp: '14 Mar 23:59', author: null, text: 'no name' },
      { stamp: '15 Mar 00:05', author: 'Oleg K.', text: 'second line follows\nand continues' },
    ])
  })
  it('the auto-restart note and brackets that are not a stamp are plain text', () => {
    expect(splitRunNotes('[AUTO-RESTART] Automatically started after a failure')).toEqual([
      { stamp: null, author: null, text: '[AUTO-RESTART] Automatically started after a failure' }])
    expect(splitRunNotes('')).toEqual([])
    expect(splitRunNotes(null)).toEqual([])
    expect(splitRunNotes('a\r\n\r\nb')).toHaveLength(2)
  })
})

describe('writing an entry', () => {
  it('tags are lower-case words, each once', () => {
    expect(parseTags(' Beam, vacuum  pump ,beam,, ')).toEqual(['beam', 'vacuum pump'])
    expect(parseTags('')).toEqual([])
  })
  it('a pasted screenshot gets a name of its own', () => {
    const at = new Date(2026, 2, 14, 8, 5, 9)
    expect(pastedName('image/png', at)).toBe('screenshot-20260314-080509.png')
    expect(pastedName('image/jpeg', at)).toBe('screenshot-20260314-080509.jpg')
    expect(pastedName('image/x-unknown', at)).toMatch(/\.png$/)
  })
  it('a file that is empty or too large is refused before it is sent', () => {
    expect(attachmentProblem({ name: 'a.png', size: 0 }, 20)).toMatch(/empty/)
    expect(attachmentProblem({ name: 'a.png', size: 20 * 1024 * 1024 + 1 }, 20)).toMatch(/larger than 20 MB/)
    expect(attachmentProblem({ name: 'a.png', size: 20 * 1024 * 1024 }, 20)).toBeNull()
  })
  it('a type value is made from its name the way the server makes it', () => {
    expect(typeValueFromName('Vacuum incident')).toBe('vacuum_incident')
    expect(typeValueFromName('  To do! ')).toBe('to_do')
    expect(typeValueFromName('x'.repeat(50))).toHaveLength(32)
  })
  it('an unknown colour is drawn as the neutral one', () => {
    expect(badgeClass('nope')).toBe(badgeClass('slate'))
    expect(badgeClass('red')).not.toBe(badgeClass('slate'))
  })
  it('the server\'s own words are shown where it gave any', () => {
    expect(serverMessage({ response: { data: { message: 'Run 9 is not in the logbook.' } } }, 'x')).toBe('Run 9 is not in the logbook.')
    expect(serverMessage(new Error('boom'), 'Not saved')).toBe('Not saved')
    expect(serverMessage(null, 'Not saved')).toBe('Not saved')
  })
})
