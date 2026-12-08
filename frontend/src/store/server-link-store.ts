import { useEffect } from 'react'
import { create } from 'zustand'

import {
  PROBE_TIMEOUT_MS, answered, expectRestart, hurry, initialLink, missed, readProbe, retryNow,
  type LinkState,
} from '@/lib/reconnect'

/**
 * Whether the DAQ server answers: one probe for every page, asked every few
 * seconds (lib/reconnect.ts decides what the answers mean). Read by the
 * indicator in the header and by ServerGate, which replaces the page with
 * one calm state while the server is away.
 *
 * The probe is the server's public "I am here" (GET /api/server-control):
 * it needs no session, so it works on the login page, and a session that is
 * still good is never spent or lost on it.
 */
type ServerLink = {
  link: LinkState
  /** The experiment directory the server runs in, as it last said. */
  directory: string | null
  testMode: boolean
  /** A probe is on its way. */
  probing: boolean
}

export const useServerLink = create<ServerLink>(() => ({
  link: initialLink(Date.now()),
  directory: null,
  testMode: false,
  probing: false,
}))

// Where the server is asked. lib/api/client.ts sets it (it knows the server's
// address when the pages come from somewhere else — the development server).
let probeAddress = '/api/server-control'
export function setProbeAddress(address: string) { probeAddress = address }

let timer: ReturnType<typeof setTimeout> | null = null
let watchers = 0
let inFlight = false

function schedule() {
  if (timer) clearTimeout(timer)
  timer = null
  if (!watchers) return
  const wait = Math.max(0, useServerLink.getState().link.nextProbeAt - Date.now())
  timer = setTimeout(probe, wait)
}

async function ask(): Promise<ReturnType<typeof readProbe>> {
  const controller = new AbortController()
  const giveUp = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS)
  try {
    const response = await fetch(probeAddress, { cache: 'no-store', signal: controller.signal })
    return readProbe(response.ok, await response.json().catch(() => null))
  } catch {
    return readProbe(false, null)
  } finally {
    clearTimeout(giveUp)
  }
}

async function probe() {
  if (inFlight) return
  inFlight = true
  useServerLink.setState({ probing: true })
  const found = await ask()
  inFlight = false
  const now = Date.now()
  const { link } = useServerLink.getState()
  if (found.alive) {
    useServerLink.setState({
      link: answered(link, found.instance, now), directory: found.directory, testMode: found.testMode, probing: false,
    })
  } else {
    useServerLink.setState({ link: missed(link, now), probing: false })
  }
  schedule()
}

function change(next: (state: LinkState, now: number) => LinkState) {
  const { link } = useServerLink.getState()
  const changed = next(link, Date.now())
  if (changed !== link) {
    useServerLink.setState({ link: changed })
    schedule()
  }
}

/** A request got no answer at all (lib/api/client.ts): ask now, not at the next beat. */
export const noteRequestFailed = () => change(hurry)
/** "Try now". */
export const probeNow = () => change(retryNow)
/** The server accepted a restart asked for from this page. */
export const noteRestartAsked = () => change((state, now) => expectRestart(state, now))

/** Mounted by ServerGate: keeps the probe going while a page is open. */
export function useServerLinkProbe() {
  useEffect(() => {
    watchers += 1
    schedule()
    // A tab that was in the background has its timers slowed to a crawl:
    // ask as soon as someone looks at it again.
    const onVisible = () => { if (document.visibilityState === 'visible') change(retryNow) }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('online', onVisible)
    return () => {
      watchers -= 1
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('online', onVisible)
      if (!watchers && timer) { clearTimeout(timer); timer = null }
    }
  }, [])
}
