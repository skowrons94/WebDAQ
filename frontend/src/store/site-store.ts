import { useEffect } from 'react'
import { create } from 'zustand'
import api from '@/lib/api'

/**
 * What the laboratory set for its installation (Settings → Installation,
 * server/app/services/site.py): what the program is called, and which optional
 * parts are in use. A module that is switched off is not offered anywhere.
 *
 * Asked without a session (the login page shows the name) and remembered in
 * the browser, so the name does not flash from the default on every load.
 */
export type SiteModule = 'monitoring' | 'elog' | 'sis3316' | 'coincidences' | 'analysis' | 'tuner'

export const DEFAULT_SITE_NAME = 'LUNADAQ'
const STORAGE_KEY = 'siteSettings'

type SiteState = {
  name: string
  /** Missing means on: a module this page does not know of is not hidden. */
  modules: Partial<Record<SiteModule, boolean>>
  asked: boolean
  load: (force?: boolean) => Promise<void>
}

const remembered = (): { name: string; modules: SiteState['modules'] } => {
  try {
    const saved = typeof window !== 'undefined' ? localStorage.getItem(STORAGE_KEY) : null
    const parsed = saved ? JSON.parse(saved) : null
    if (parsed && typeof parsed.name === 'string') return { name: parsed.name, modules: parsed.modules ?? {} }
  } catch {
    /* nothing remembered */
  }
  return { name: DEFAULT_SITE_NAME, modules: {} }
}

const useSiteStore = create<SiteState>((set, get) => ({
  // The default on the server and in the first client render alike (the saved
  // one is read in load), so the page's HTML and its hydration agree.
  name: DEFAULT_SITE_NAME,
  modules: {},
  asked: false,
  load: async (force = false) => {
    if (get().asked && !force) return
    set({ asked: true, ...remembered() })
    try {
      const { data } = await api.get('/site', { timeout: 4000 })
      const site = { name: String(data.name || DEFAULT_SITE_NAME), modules: data.modules ?? {} }
      set(site)
      try { localStorage.setItem(STORAGE_KEY, JSON.stringify(site)) } catch { /* private mode */ }
    } catch {
      // The server is down: keep what was remembered, and ask again next time.
      set({ asked: false })
    }
  },
}))

/** The installation's name and modules; asks the server once per page load. */
export function useSite() {
  const name = useSiteStore((s) => s.name)
  const modules = useSiteStore((s) => s.modules)
  const load = useSiteStore((s) => s.load)
  useEffect(() => { load() }, [load])
  return {
    name,
    modules,
    /** Whether this laboratory uses a module (unknown ones: yes). */
    has: (module: SiteModule) => modules[module] !== false,
  }
}

export default useSiteStore
