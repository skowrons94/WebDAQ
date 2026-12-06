import { describe, expect, it } from 'vitest'

import {
  FIRST_WRITE_GRACE_S, MIN_STALE_MS, UNKNOWN_CADENCE_STALE_MS, formatBytesPerSecond, freshness, freshnessText, latestSample, medianStep,
  recordingState, runBasis, seriesCadence, shortAge, staleLimit,
} from '@/lib/measurement'

const T0 = Date.parse('2026-12-01T19:00:00Z')
const iso = (ms: number) => new Date(ms).toISOString()
const clock = (ms: number) => new Date(ms).toISOString().slice(11, 19)

describe('the sample a metric card shows', () => {
  it('is the newest non-null point, with its own time', () => {
    const series = [[iso(T0), 1], [iso(T0 + 1000), 2], [iso(T0 + 2000), null]]
    expect(latestSample(series)).toEqual({ value: 2, at: T0 + 1000 })
  })

  it('is none when the window has no value (not a zero)', () => {
    expect(latestSample([[iso(T0), null]])).toBeNull()
    expect(latestSample([])).toBeNull()
    expect(latestSample(null)).toBeNull()
  })

  it('keeps zero as a measurement', () => {
    expect(latestSample([[iso(T0), 0]])).toEqual({ value: 0, at: T0 })
  })

  it('reads the HTTP-date form Flask gives a datetime', () => {
    expect(latestSample([['Tue, 01 Dec 2026 19:00:00 GMT', 5]])).toEqual({ value: 5, at: T0 })
  })
})

describe('the expected cadence', () => {
  it('is the median spacing of the timed values', () => {
    const series = [[iso(T0), 1], [iso(T0 + 10_000), 1], [iso(T0 + 20_000), null], [iso(T0 + 30_000), 1], [iso(T0 + 40_000), 1]]
    expect(seriesCadence(series)).toBe(10_000)
  })
  it('is unknown with fewer than two values', () => {
    expect(seriesCadence([[iso(T0), 1]])).toBeNull()
    expect(medianStep([])).toBeNull()
  })
})

describe('freshness', () => {
  it('says "No sample yet" before the first reading', () => {
    expect(freshnessText(freshness(null, T0), clock)).toBe('No sample yet')
  })

  it('is bound to the sample, not to the moment of rendering', () => {
    const a = freshnessText(freshness(T0, T0 + 1000, { pollMs: 1000 }), clock)
    const b = freshnessText(freshness(T0, T0 + 5000, { pollMs: 1000 }), clock)
    expect(a).toBe('Sample 19:00:00')
    expect(b).toBe(a)
  })

  it('says "Last received" when only the arrival time is known', () => {
    expect(freshnessText(freshness(T0, T0, { received: true }), clock)).toBe('Last received 19:00:00')
  })

  it('turns stale after three expected intervals of the source', () => {
    expect(staleLimit(60_000, 5000)).toBe(180_000)
    expect(freshness(T0, T0 + 170_000, { cadenceMs: 60_000, pollMs: 5000 }).kind).toBe('fresh')
    const old = freshness(T0, T0 + 190_000, { cadenceMs: 60_000, pollMs: 5000 })
    expect(old.kind).toBe('stale')
    expect(freshnessText(old, clock)).toBe('Stale: sample 19:00:00, 3 min ago')
  })

  it('waits longer before calling a source of unknown cadence stale, never under the minimum', () => {
    expect(staleLimit(null, 10_000)).toBe(UNKNOWN_CADENCE_STALE_MS)
    expect(staleLimit(null, 60_000)).toBe(180_000)
    expect(staleLimit(1000, 1000)).toBe(MIN_STALE_MS)
  })

  it('does not go negative when the server clock is ahead', () => {
    const f = freshness(T0 + 5000, T0)
    expect(f.kind).toBe('fresh')
    if (f.kind !== 'none') expect(f.ageMs).toBe(0)
  })

  it('writes short ages', () => {
    expect(shortAge(12_000)).toBe('12 s')
    expect(shortAge(4 * 60_000)).toBe('4 min')
    expect(shortAge(3 * 3_600_000)).toBe('3 h')
  })
})

describe('recording: requested against observed', () => {
  const base = { known: true, running: false, saveRequested: true, writeRate: 0, elapsedS: 0 }

  it('a coincidences-only run writes no raw data, and that is not a fault', () => {
    const c = { ...base, coincidencesOnly: true }
    expect(recordingState(c).text).toBe('Coincidences only')
    const live = recordingState({ ...c, running: true, elapsedS: 600, writeRate: 0 })
    expect(live.kind).toBe('writing')
    expect(live.tone).toBe('ok')
    // Without it the same zero rate is the warning it always was.
    expect(recordingState({ ...base, running: true, elapsedS: 600 }).kind).toBe('not-writing')
    expect(recordingState({ ...c, running: true, saveRequested: false }).kind).toBe('not-saving')
  })

  it('says "Checking run state" until the server has answered', () => {
    expect(recordingState({ ...base, known: false }).kind).toBe('checking')
    expect(recordingState({ ...base, saveRequested: null }).text).toBe('Checking')
  })

  it('before Start, says prominently when nothing will be saved', () => {
    expect(recordingState(base).text).toBe('On')
    const off = recordingState({ ...base, saveRequested: false })
    expect(off.tone).toBe('danger')
    expect(off.text).toBe('Off. The next run is not saved.')
  })

  it('during a run, shows the bytes actually written', () => {
    const r = recordingState({ ...base, running: true, writeRate: 23.2 * 1024, elapsedS: 30 })
    expect(r).toMatchObject({ kind: 'writing', text: 'Writing 23 kB/s', tone: 'ok' })
  })

  it('says when saving is on but nothing is written, after a grace period', () => {
    expect(recordingState({ ...base, running: true, writeRate: 0, elapsedS: FIRST_WRITE_GRACE_S - 1 }).kind).toBe('writing')
    const r = recordingState({ ...base, running: true, writeRate: 0, elapsedS: 60 })
    expect(r).toMatchObject({ kind: 'not-writing', tone: 'warning' })
  })

  it('a Tuner session is never a recorded run', () => {
    expect(recordingState({ ...base, running: true, tuning: true, saveRequested: false }).kind).toBe('tuning')
  })

  it('formats bandwidth', () => {
    expect(formatBytesPerSecond(0)).toBe('0 kB/s')
    expect(formatBytesPerSecond(5 * 1024)).toBe('5.0 kB/s')
    expect(formatBytesPerSecond(3 * 1024 * 1024)).toBe('3.00 MB/s')
  })
})

describe('the time basis of a run-bound number', () => {
  it('names the run', () => {
    expect(runBasis(true, 7, 6)).toBe('Run 7, since start')
    expect(runBasis(false, 8, 7)).toBe('Run 7, completed')
    expect(runBasis(false, 8, null)).toBe('Last run')
  })
})
