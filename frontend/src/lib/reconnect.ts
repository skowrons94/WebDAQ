/**
 * Whether the DAQ server answers, as the pages see it — and what they do
 * while it does not.
 *
 * The server runs as a service: when it stops (a crash, an update, a restart
 * an administrator asked for) it comes back by itself within seconds. The
 * pages therefore neither start it nor report every failed request: one probe
 * (components/server-gate.tsx, store/server-link-store.ts) asks the server
 * every few seconds whether it is there, and after a few misses in a row the
 * whole page gives way to one calm state that retries until it is back.
 *
 * This file is the decisions, without timers or fetch: tested in
 * tests/unit/reconnect.test.ts.
 */

export type LinkStatus = 'unknown' | 'connected' | 'away'

export type LinkState = {
  status: LinkStatus
  /** Probes in a row without an answer. */
  misses: number
  /** Retries made since the server went away. */
  attempt: number
  /** When it stopped answering (ms), while away: its last answer. */
  awaySince: number | null
  /** When it last answered (ms). */
  lastAnswerAt?: number | null
  /** When the next probe is sent (ms). */
  nextProbeAt: number
  /** What the server last called itself: changes when it is started again. */
  instance: string | null
  /** Goes up when a different server answers: what the pages hold is then
   *  another server's, and they load everything afresh. */
  generation: number
  /** A restart was asked for from this page (System page, opening another
   *  experiment): the server that still answers is the one about to stop. */
  expecting: { instance: string | null; until: number; wentAway: boolean } | null
}

/** One good answer says "there"; it takes this many misses in a row to say
 *  "away". A server that is merely busy — a run starting, a heavy query —
 *  misses a probe now and then without anything being wrong. */
export const MISSES_BEFORE_AWAY = 3
/** Between probes while all is well. */
export const HEARTBEAT_MS = 3000
/** Between probes after a miss, until it is clear which way it goes. */
export const DOUBT_MS = 1500
/** Between probes while a restart that was asked for is on its way. */
export const RESTART_POLL_MS = 1000
/** How long a restart that was asked for may take before the page stops
 *  calling it one. */
export const RESTART_PATIENCE_MS = 90_000
/** How long one probe may take before it counts as a miss. */
export const PROBE_TIMEOUT_MS = 4000

/** Seconds to wait before retry number `attempt` (0 is the first) while away:
 *  quick at first — a restart takes a few seconds — then every ten. */
const RETRY_S = [2, 2, 3, 5, 8]
export function retryDelayMs(attempt: number): number {
  return (RETRY_S[Math.max(0, Math.floor(attempt))] ?? 10) * 1000
}

export function initialLink(now: number): LinkState {
  return {
    status: 'unknown', misses: 0, attempt: 0, awaySince: null, nextProbeAt: now, instance: null, generation: 0,
    expecting: null,
  }
}

/** The server answered a probe. `instance`: what it calls itself, if it said. */
export function answered(state: LinkState, instance: string | null, now: number): LinkState {
  const expecting = state.expecting
  if (expecting && now < expecting.until) {
    // The server that was told to restart is still answering (it is closing
    // the run), or — where it has no name — has not been away yet.
    const stillTheOld = expecting.instance && instance ? instance === expecting.instance : !expecting.wentAway
    if (stillTheOld) return { ...state, nextProbeAt: now + RESTART_POLL_MS }
  }
  const other = !!instance && !!state.instance && instance !== state.instance
  return {
    expecting: null,
    status: 'connected',
    misses: 0,
    attempt: 0,
    awaySince: null,
    lastAnswerAt: now,
    nextProbeAt: now + HEARTBEAT_MS,
    instance: instance ?? state.instance,
    generation: state.generation + (other ? 1 : 0),
  }
}

/** A probe got no answer (refused, timed out, or not the server's answer). */
export function missed(state: LinkState, now: number): LinkState {
  if (state.expecting && now < state.expecting.until) {
    // Expected: it is between the two servers. Ask again soon.
    return {
      ...state, misses: state.misses + 1, nextProbeAt: now + RESTART_POLL_MS,
      expecting: { ...state.expecting, wentAway: true },
    }
  }
  if (state.expecting) state = { ...state, expecting: null }
  if (state.status === 'away') {
    const attempt = state.attempt + 1
    return { ...state, misses: state.misses + 1, attempt, nextProbeAt: now + retryDelayMs(attempt) }
  }
  const misses = state.misses + 1
  if (misses >= MISSES_BEFORE_AWAY) {
    // Away since its last answer, not since the third miss (up to ~18 s later).
    return { ...state, status: 'away', misses, attempt: 0, awaySince: state.lastAnswerAt ?? now, nextProbeAt: now + retryDelayMs(0) }
  }
  // Not yet: keep showing what was shown, and ask again soon.
  return { ...state, misses, nextProbeAt: now + DOUBT_MS }
}

/** A request of a page failed without any answer: probe now rather than at
 *  the next heartbeat. Does not count as a miss by itself. */
export function hurry(state: LinkState, now: number): LinkState {
  if (state.status === 'away') return state
  return state.nextProbeAt <= now + 250 ? state : { ...state, nextProbeAt: now }
}

/**
 * A restart was asked for and accepted (the server answered 202): show the
 * waiting state at once, and do not take the old server's last answers for
 * the new one. If nothing has changed after `patienceMs`, it is an ordinary
 * "is it there" again.
 */
export function expectRestart(state: LinkState, now: number, patienceMs = RESTART_PATIENCE_MS): LinkState {
  return {
    ...state, status: 'away', misses: 0, attempt: 0, awaySince: now, nextProbeAt: now + RESTART_POLL_MS,
    expecting: { instance: state.instance, until: now + patienceMs, wentAway: false },
  }
}

/** Whether what is shown is "restarting, as asked" rather than "not answering". */
export function restartingAsAsked(state: LinkState, now: number): boolean {
  return state.status === 'away' && !!state.expecting && now < state.expecting.until
}

/** "Try now" on the page. */
export function retryNow(state: LinkState, now: number): LinkState {
  return { ...state, nextProbeAt: now }
}

/** Whole seconds until the next probe, for the countdown; 0 while it is due. */
export function secondsToRetry(state: LinkState, now: number): number {
  return Math.max(0, Math.ceil((state.nextProbeAt - now) / 1000))
}

/** "40 s", "3 min", "2 h": how long it has been away. */
export function awayFor(state: LinkState, now: number): string {
  if (state.awaySince === null) return ''
  const seconds = Math.max(0, Math.round((now - state.awaySince) / 1000))
  if (seconds < 90) return `${seconds} s`
  if (seconds < 90 * 60) return `${Math.round(seconds / 60)} min`
  return `${Math.round(seconds / 3600)} h`
}

/** What a probe's response says: the server's name for itself, or null when
 *  the answer is not the DAQ server's (a proxy's error page, something else
 *  on the port). */
export function readProbe(ok: boolean, body: unknown): { alive: boolean; instance: string | null; directory: string | null; testMode: boolean } {
  const data = (ok && body && typeof body === 'object' ? body : {}) as Record<string, unknown>
  if (data.running !== true) return { alive: false, instance: null, directory: null, testMode: false }
  return {
    alive: true,
    instance: typeof data.instance === 'string' && data.instance ? data.instance : null,
    directory: typeof data.currentDirectory === 'string' ? data.currentDirectory : null,
    testMode: data.testMode === true,
  }
}
