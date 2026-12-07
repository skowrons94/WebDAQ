import { describe, expect, it } from 'vitest'
import {
  DOUBT_MS, HEARTBEAT_MS, MISSES_BEFORE_AWAY, RESTART_PATIENCE_MS, RESTART_POLL_MS, answered, awayFor, expectRestart,
  hurry, initialLink, missed, readProbe, restartingAsAsked, retryDelayMs, retryNow, secondsToRetry, type LinkState,
} from '@/lib/reconnect'
import { SERVICE_HELP } from '@/lib/service-commands'

const T0 = 1_000_000

function after(state: LinkState, events: ('ok' | 'miss')[], instance = 'a', stepMs = 1000): LinkState {
  let now = T0
  for (const event of events) {
    now += stepMs
    state = event === 'ok' ? answered(state, instance, now) : missed(state, now)
  }
  return state
}

describe('whether the DAQ server answers', () => {
  it('one answer is enough to say it is there', () => {
    const state = answered(initialLink(T0), 'a', T0 + 5)
    expect(state.status).toBe('connected')
    expect(state.nextProbeAt).toBe(T0 + 5 + HEARTBEAT_MS)
    expect(state.instance).toBe('a')
  })

  it('a miss or two changes nothing on the page, and is asked again sooner', () => {
    let state = answered(initialLink(T0), 'a', T0)
    state = missed(state, T0 + 3000)
    expect(state.status).toBe('connected')
    expect(state.nextProbeAt).toBe(T0 + 3000 + DOUBT_MS)
    state = missed(state, T0 + 4500)
    expect([state.status, state.misses]).toEqual(['connected', 2])
    // One answer and the count starts again.
    state = answered(state, 'a', T0 + 6000)
    expect([state.status, state.misses, state.generation]).toEqual(['connected', 0, 0])
  })

  it(`${MISSES_BEFORE_AWAY} misses in a row is "away", from the first page load too`, () => {
    const fromConnected = after(answered(initialLink(T0), 'a', T0), ['miss', 'miss', 'miss'])
    expect(fromConnected.status).toBe('away')
    expect(fromConnected.awaySince).toBe(T0)        // its last answer, not the third miss
    expect(fromConnected.attempt).toBe(0)
    const neverSeen = after(initialLink(T0), ['miss', 'miss'])
    expect(neverSeen.status).toBe('unknown')
    expect(after(neverSeen, ['miss']).status).toBe('away')
  })

  it('while away it retries quickly at first, then every ten seconds, for ever', () => {
    expect([0, 1, 2, 3, 4, 5, 6, 50].map(retryDelayMs)).toEqual([2000, 2000, 3000, 5000, 8000, 10000, 10000, 10000])
    let state = after(answered(initialLink(T0), 'a', T0), ['miss', 'miss', 'miss'])
    const since = state.awaySince
    let now = T0 + 3000
    const waits: number[] = []
    for (let i = 0; i < 7; i++) {
      waits.push(state.nextProbeAt - now)
      now = state.nextProbeAt
      state = missed(state, now)
    }
    expect(waits).toEqual([2000, 2000, 3000, 5000, 8000, 10000, 10000])
    expect(state.status).toBe('away')
    expect(state.awaySince).toBe(since)          // when it went away does not move
  })

  it('the same server coming back carries on; another one makes the pages load afresh', () => {
    const away = after(answered(initialLink(T0), 'a', T0), ['miss', 'miss', 'miss', 'miss'])
    const same = answered(away, 'a', T0 + 9000)
    expect([same.status, same.generation, same.awaySince, same.attempt]).toEqual(['connected', 0, null, 0])
    const restarted = answered(away, 'b', T0 + 9000)
    expect([restarted.status, restarted.generation, restarted.instance]).toEqual(['connected', 1, 'b'])
    // Also when it was back before anyone noticed it had gone.
    const quick = answered(answered(initialLink(T0), 'a', T0), 'b', T0 + 3000)
    expect(quick.generation).toBe(1)
    // A server that does not say what it is (an older one) never forces a reload.
    expect(answered(away, null, T0 + 9000).generation).toBe(0)
    expect(answered(answered(initialLink(T0), null, T0), 'b', T0 + 1).generation).toBe(0)
  })

  it('a failed request of a page brings the next probe forward and counts nothing', () => {
    const calm = answered(initialLink(T0), 'a', T0)
    const hurried = hurry(calm, T0 + 500)
    expect([hurried.nextProbeAt, hurried.misses, hurried.status]).toEqual([T0 + 500, 0, 'connected'])
    // Already about to ask, or already away: left as it is.
    expect(hurry(calm, T0 + HEARTBEAT_MS - 100)).toBe(calm)
    const away = after(calm, ['miss', 'miss', 'miss'])
    expect(hurry(away, T0 + 3100)).toBe(away)
  })

  it('the countdown, "try now" and how long it has been away', () => {
    const away = after(answered(initialLink(T0), 'a', T0), ['miss', 'miss', 'miss'])
    const at = T0 + 3000
    expect(secondsToRetry(away, at)).toBe(2)
    expect(secondsToRetry(away, at + 1001)).toBe(1)
    expect(secondsToRetry(away, at + 5000)).toBe(0)
    expect(secondsToRetry(retryNow(away, at + 100), at + 100)).toBe(0)
    expect(awayFor(away, T0 + 40_000)).toBe('40 s')
    expect(awayFor(away, T0 + 3 * 60_000)).toBe('3 min')
    expect(awayFor(away, T0 + 2 * 3600_000)).toBe('2 h')
    expect(awayFor(answered(away, 'a', at), at)).toBe('')
  })

  it('only the DAQ server\'s own answer counts as an answer', () => {
    expect(readProbe(true, { running: true, instance: 'abc', currentDirectory: '/data/exp', testMode: true }))
      .toEqual({ alive: true, instance: 'abc', directory: '/data/exp', testMode: true })
    expect(readProbe(true, { running: true })).toEqual({ alive: true, instance: null, directory: null, testMode: false })
    // A proxy's error page, a 502, another program on the port, the old launcher saying "not running".
    for (const [ok, body] of [[false, { running: true }], [true, null], [true, 'Bad Gateway'], [true, { running: false }], [true, []]] as const) {
      expect(readProbe(ok, body).alive).toBe(false)
    }
  })
})

describe('a restart that was asked for from the page', () => {
  const connected = answered(initialLink(T0), 'a', T0)

  it('shows the waiting state at once and does not take the old server for the new one', () => {
    let state = expectRestart(connected, T0 + 100)
    expect(state.status).toBe('away')
    expect(restartingAsAsked(state, T0 + 200)).toBe(true)
    // Still closing its run: it answers, as itself.
    state = answered(state, 'a', T0 + 1100)
    expect([state.status, state.nextProbeAt]).toEqual(['away', T0 + 1100 + RESTART_POLL_MS])
    // Between the two servers nothing answers: expected, asked again every second.
    state = missed(missed(missed(missed(state, T0 + 2100), T0 + 3100), T0 + 4100), T0 + 5100)
    expect([state.status, state.attempt, state.nextProbeAt]).toEqual(['away', 0, T0 + 5100 + RESTART_POLL_MS])
    expect(restartingAsAsked(state, T0 + 5100)).toBe(true)
    // The new one: connected, and the pages load afresh.
    state = answered(state, 'b', T0 + 6100)
    expect([state.status, state.generation, state.expecting, state.awaySince]).toEqual(['connected', 1, null, null])
  })

  it('a server that tells no name counts once it has been away', () => {
    let state = expectRestart(answered(initialLink(T0), null, T0), T0)
    state = answered(state, null, T0 + 1000)
    expect(state.status).toBe('away')
    state = answered(missed(state, T0 + 2000), null, T0 + 3000)
    expect(state.status).toBe('connected')
  })

  it('after the time allowed it is an ordinary "not answering", or the old server as it was', () => {
    const waiting = expectRestart(connected, T0)
    const late = T0 + RESTART_PATIENCE_MS + 1
    expect(restartingAsAsked(waiting, late)).toBe(false)
    // Never restarted after all: the same server answers, and the page is shown again as it was.
    const same = answered(waiting, 'a', late)
    expect([same.status, same.generation, same.expecting]).toEqual(['connected', 0, null])
    // Still away: from here on the usual retries.
    const gone = missed(waiting, late)
    expect([gone.status, gone.expecting, gone.attempt, gone.nextProbeAt]).toEqual(['away', null, 1, late + retryDelayMs(1)])
  })
})

describe('what to do on the DAQ computer', () => {
  it('names the same four things on every system, with the service command of that system', () => {
    expect(SERVICE_HELP.map((h) => h.system)).toEqual(['linux', 'windows', 'container'])
    const linux = SERVICE_HELP[0], windows = SERVICE_HELP[1]
    expect(linux.steps.map((s) => s.what)).toEqual(windows.steps.map((s) => s.what))
    for (const step of linux.steps) expect(step.command).toMatch(/^python scripts\/standalone\.py service (status|start|logs|install <working directory>)$/)
    for (const step of windows.steps) expect(step.command).toMatch(/^webdaq service (status|start|logs|install <working directory>)$/)
  })
})
