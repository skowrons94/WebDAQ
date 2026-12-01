'use client'

import { useEffect } from 'react'
import { create } from 'zustand'

import { getAlarmSummary, type AlarmSummary } from '@/lib/alarms-api'

/**
 * The alarms that are on, for every page at once.
 *
 * The header of every page shows them, the Alerts page lists them, and the
 * open dashboard rings for a critical one: one poller for all three, started
 * by the first component that asks and stopped with the last.
 */

const POLL_MS = 10_000

interface AlarmState {
  known: boolean
  summary: AlarmSummary | null
  /** Epoch seconds of the last answer; the header says when it has no answer. */
  at: number | null
  set: (summary: AlarmSummary) => void
}

const useAlarmStore = create<AlarmState>((set) => ({
  known: false,
  summary: null,
  at: null,
  set: (summary) => set({ known: true, summary, at: Date.now() / 1000 }),
}))

async function pollOnce() {
  useAlarmStore.getState().set(await getAlarmSummary())
}

let subscribers = 0
let timer: ReturnType<typeof setInterval> | null = null

function subscribe() {
  subscribers += 1
  if (subscribers === 1) {
    // No answer: keep what was last known. The header must never be what breaks.
    void pollOnce().catch(() => undefined)
    timer = setInterval(() => { void pollOnce().catch(() => undefined) }, POLL_MS)
  }
  return () => {
    subscribers -= 1
    if (subscribers === 0 && timer) {
      clearInterval(timer)
      timer = null
    }
  }
}

/** Ask again now (after acknowledging, muting, saving a rule). */
export function refreshAlarms(): Promise<void> {
  return pollOnce().catch(() => undefined)
}

export function useAlarms() {
  useEffect(subscribe, [])
  return useAlarmStore()
}
