import { useEffect } from 'react'
import { create } from 'zustand'
import { getDemo, type DemoState } from '@/lib/api'

/**
 * Whether this experiment is in demo mode (simulated board and beam current;
 * server/app/services/demo.py). Asked once per page load, and again by
 * whoever switches it, so every page can say "simulated data" while it is on.
 */
type DemoStore = {
  state: DemoState | null
  asked: boolean
  load: (force?: boolean) => Promise<void>
  set: (state: DemoState) => void
}

const useDemoStore = create<DemoStore>((set, get) => ({
  state: null,
  asked: false,
  load: async (force = false) => {
    if (get().asked && !force) return
    set({ asked: true })
    try {
      set({ state: await getDemo() })
    } catch {
      // The server is down or the session not there yet: ask again next time.
      set({ asked: false })
    }
  },
  set: (state) => set({ state, asked: true }),
}))

/** The mode, once known. `simulated`: what is taken here is not measured data. */
export function useDemo() {
  const state = useDemoStore((s) => s.state)
  const load = useDemoStore((s) => s.load)
  useEffect(() => { load() }, [load])
  return {
    known: state !== null,
    enabled: state?.enabled === true,
    testMode: state?.test_mode === true,
    simulated: state?.enabled === true || state?.test_mode === true,
    state,
    reload: () => load(true),
  }
}

export default useDemoStore
