import { create } from 'zustand'

import { clearSnooze, getSnoozes, setSnooze } from '@/lib/api'

/**
 * The warnings this person has hidden for a while ("Hide for 8 hours"): kept
 * with their account by the server, so on every computer they log in from,
 * and back when the time is up. Loaded once; `now` ticks every minute so a
 * warning returns on its own.
 */
type SnoozeState = {
  hidden: Record<string, number>
  now: number
  loaded: boolean
  load: () => Promise<void>
  hide: (keys: string[], minutes: number) => Promise<void>
  show: (key: string) => Promise<void>
}

export const useSnoozeStore = create<SnoozeState>((set, get) => ({
  hidden: {},
  now: Date.now() / 1000,
  loaded: false,
  load: async () => {
    try { set({ hidden: (await getSnoozes()).hidden, loaded: true, now: Date.now() / 1000 }) } catch { set({ loaded: true }) }
  },
  hide: async (keys, minutes) => {
    // At once on this page; the server's answer then stands.
    const until = Date.now() / 1000 + minutes * 60
    set({ hidden: { ...get().hidden, ...Object.fromEntries(keys.map((k) => [k, until])) } })
    let hidden = get().hidden
    for (const key of keys) hidden = await setSnooze(key, minutes)
    set({ hidden })
  },
  show: async (key) => {
    const { [key]: _, ...rest } = get().hidden
    set({ hidden: rest })
    set({ hidden: await clearSnooze(key) })
  },
}))

let ticking = false
/** Whether a key is hidden now. Starts the load and the minute tick once. */
export function useHidden(): (key: string) => boolean {
  const { hidden, now, loaded, load } = useSnoozeStore()
  if (typeof window !== 'undefined' && !loaded && !ticking) {
    ticking = true
    void load()
    setInterval(() => useSnoozeStore.setState({ now: Date.now() / 1000 }), 60_000)
  }
  return (key: string) => (hidden[key] ?? 0) > now
}

export const HIDE_CHOICES: { minutes: number; label: string }[] = [
  { minutes: 60, label: '1 hour' },
  { minutes: 8 * 60, label: '8 hours' },
  { minutes: 24 * 60, label: 'a day' },
  { minutes: 7 * 24 * 60, label: 'a week' },
]
