// Helpers changed after the frontend review: days on the installation's
// clock, the quiet timeline reload, a run's registers from its dump and the
// Tuner's channel rates by board.
import { describe, expect, it } from 'vitest'
import { midnightIn, setTimeDisplay, todayMidnight } from '@/lib/datetime'
import { dayHeading, filtersToQuery, NO_LOGBOOK_FILTERS, refreshNewest, type TimelineItem } from '@/lib/logbook'
import { settingsFromDump } from '@/lib/tuner-history'
import { pickChannel } from '@/components/tuner/use-channel-rates'

/** Runs `body` on a chosen installation clock, then back to the browser's. */
function inZone(zone: string, body: () => void) {
  setTimeDisplay({ timeZone: zone, dateFormat: 'iso' })
  try { body() } finally { setTimeDisplay(null) }
}

const item = (id: string): TimelineItem => ({
  kind: 'entry', at: '2026-03-14T08:00:00Z',
  entry: { id } as never,
}) as TimelineItem

describe('days on the installation clock', () => {
  it('midnight is the zone\'s, also on a clock-change day', () => {
    inZone('Asia/Tokyo', () => expect(midnightIn(2026, 3, 14).toISOString()).toBe('2026-03-13T15:00:00.000Z'))
    inZone('Europe/Rome', () => {
      // 29 March 2026: Rome goes from +01:00 to +02:00 at 02:00; midnight is still +01:00.
      expect(midnightIn(2026, 3, 29).toISOString()).toBe('2026-03-28T23:00:00.000Z')
      expect(midnightIn(2026, 3, 30).toISOString()).toBe('2026-03-29T22:00:00.000Z')
      // A day past the month's end rolls over.
      expect(midnightIn(2026, 2, 29).toISOString()).toBe(midnightIn(2026, 3, 1).toISOString())
    })
  })

  it('today and yesterday follow the zone, not the browser', () => {
    inZone('Asia/Tokyo', () => {
      // 23:30 UTC on the 14th is already the 15th in Tokyo.
      const now = new Date('2026-03-14T23:30:00Z')
      expect(todayMidnight(0, now).toISOString()).toBe('2026-03-14T15:00:00.000Z')
      expect(todayMidnight(-1, now).toISOString()).toBe('2026-03-13T15:00:00.000Z')
    })
  })

  it('the filter days are sent as the zone\'s midnights', () => {
    inZone('Asia/Tokyo', () => {
      const q = filtersToQuery({ ...NO_LOGBOOK_FILTERS, from: '2026-03-14', to: '2026-03-14' })
      expect(q.from).toBe('2026-03-13T15:00:00.000Z')
      expect(q.to).toBe('2026-03-14T15:00:00.000Z')
    })
  })

  it('yesterday in the heading is calendar arithmetic', () => {
    expect(dayHeading('2026-03-01', '2026-03-02')).toBe('Yesterday · Sunday 1 March 2026')
    expect(dayHeading('2025-12-31', '2026-01-01')).toBe('Yesterday · Wednesday 31 December 2025')
    expect(dayHeading('2026-03-14', '2026-03-14')).toBe('Today · Saturday 14 March 2026')
  })
})

describe('a quiet timeline reload', () => {
  it('keeps the older pages after the fresh page', () => {
    const shown = ['e', 'd', 'c', 'b', 'a'].map(item)
    const fresh = ['f', 'e', 'd'].map(item)
    const r = refreshNewest(shown, fresh)
    expect(r.kept).toBe(true)
    expect(r.items.map((i) => (i as { entry: { id: string } }).entry.id)).toEqual(['f', 'e', 'd', 'c', 'b', 'a'])
  })

  it('starts again when the fresh page does not meet the shown one', () => {
    const shown = ['e', 'd', 'c', 'b'].map(item)
    const fresh = ['z', 'y'].map(item)
    expect(refreshNewest(shown, fresh)).toEqual({ items: fresh, kept: false })
    expect(refreshNewest(fresh, ['z'].map(item)).kept).toBe(true)
  })
})

describe('a run\'s registers', () => {
  it('take the dump\'s values under the saved keys', () => {
    const base = {
      reg_1060: { name: 'Trigger Threshold', value_dec: 100, value_hex: '0x64', channel: 0, address: '0x1060' },
      reg_8000: { name: 'Board Configuration', value_dec: 1, value_hex: '0x1', channel: -1, address: '0x8000' },
    }
    const run = settingsFromDump(base, {
      reg_1060: { address: '0x1060', value: '0x78' },
    })
    expect(run.reg_1060.value_dec).toBe(120)
    expect(run.reg_1060.value_hex).toBe('0x78')
    expect(run.reg_8000.value_dec).toBe(1)          // not in the dump: as saved
  })
})

describe('the Tuner\'s channel rates', () => {
  it('are matched by the board\'s own id first', () => {
    const stats = [
      { webdaq_id: '1', board_id: 0, channels: [{ channel: 0, event_rate: 10 }] },
      { webdaq_id: '0', board_id: 0, channels: [{ channel: 0, event_rate: 99 }] },
    ]
    expect(pickChannel(stats, '0', 0)?.event).toBe(99)
    expect(pickChannel(stats, '1', 0)?.event).toBe(10)
  })
})
