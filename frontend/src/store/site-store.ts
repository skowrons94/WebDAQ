import { useEffect } from 'react'
import { create } from 'zustand'
import api from '@/lib/api'
import { accentCss } from '@/lib/accent'
import { setTimeDisplay, type DateFormat } from '@/lib/datetime'
import { DEFAULT_SITE_SYMBOL } from '@/lib/site-symbols'

/**
 * What the laboratory set for its installation (Settings → Installation,
 * server/app/services/site.py): what the program is called, and which optional
 * parts are in use. A module that is switched off is not offered anywhere.
 * Also how the installation looks and reads: its organisation, logo and
 * accent colour, and how dates and times are shown (lib/datetime).
 *
 * Asked without a session (the login page shows the name) and remembered in
 * the browser, so the name does not flash from the default on every load.
 */
export type SiteModule = 'monitoring' | 'elog' | 'sis3316' | 'coincidences' | 'analysis' | 'tuner'

export const DEFAULT_SITE_NAME = 'WebDAQ'
const STORAGE_KEY = 'siteSettings'

type SiteLook = {
  /** The laboratory, where it names itself; '' otherwise. */
  organisation: string
  /** '#rrggbb', or '' for the built-in colour. */
  accent: string
  /** Where the logo is served (a path on the DAQ server), or null. */
  logo: string | null
  /** The mark next to the name where there is no logo (lib/site-symbols). */
  symbol: string
  timeZone: string
  dateFormat: DateFormat
  /** Whether people may make their own account on the login page. */
  registration: 'off' | 'approval' | 'open'
}

const DEFAULT_LOOK: SiteLook = { organisation: '', accent: '', logo: null, symbol: DEFAULT_SITE_SYMBOL, timeZone: 'browser', dateFormat: 'browser', registration: 'off' }

/** From what the server sent or the browser remembered; anything odd is the default. */
function lookOf(raw: any): SiteLook {
  return {
    organisation: typeof raw?.organisation === 'string' ? raw.organisation : '',
    accent: typeof raw?.accent === 'string' ? raw.accent : '',
    logo: typeof raw?.logo === 'string' && raw.logo.startsWith('/site/logo') ? raw.logo : null,
    symbol: typeof raw?.symbol === 'string' ? raw.symbol : DEFAULT_SITE_SYMBOL,
    timeZone: typeof (raw?.time_zone ?? raw?.timeZone) === 'string' ? (raw.time_zone ?? raw.timeZone) : 'browser',
    dateFormat: (raw?.date_format ?? raw?.dateFormat ?? 'browser') as DateFormat,
    registration: ['off', 'approval', 'open'].includes(raw?.registration) ? raw.registration : 'off',
  }
}

/** Make the pages follow it: the clock everywhere, and the colour of this document. */
function applyLook(look: SiteLook) {
  setTimeDisplay({ timeZone: look.timeZone, dateFormat: look.dateFormat })
  if (typeof document === 'undefined') return
  const css = accentCss(look.accent)
  let style = document.getElementById('site-accent')
  if (!css) { style?.remove(); return }
  if (!style) {
    style = document.createElement('style')
    style.id = 'site-accent'
    document.head.appendChild(style)
  }
  if (style.textContent !== css) style.textContent = css
}

type SiteState = SiteLook & {
  name: string
  /** Missing means on: a module this page does not know of is not hidden. */
  modules: Partial<Record<SiteModule, boolean>>
  asked: boolean
  load: (force?: boolean) => Promise<void>
}

const remembered = (): { name: string; modules: SiteState['modules'] } & SiteLook => {
  try {
    const saved = typeof window !== 'undefined' ? localStorage.getItem(STORAGE_KEY) : null
    const parsed = saved ? JSON.parse(saved) : null
    if (parsed && typeof parsed.name === 'string') {
      return { name: parsed.name, modules: parsed.modules ?? {}, ...lookOf(parsed) }
    }
  } catch {
    /* nothing remembered */
  }
  return { name: DEFAULT_SITE_NAME, modules: {}, ...DEFAULT_LOOK }
}

const useSiteStore = create<SiteState>((set, get) => ({
  // The default on the server and in the first client render alike (the saved
  // one is read in load), so the page's HTML and its hydration agree.
  name: DEFAULT_SITE_NAME,
  modules: {},
  ...DEFAULT_LOOK,
  asked: false,
  load: async (force = false) => {
    if (get().asked && !force) return
    const before = remembered()
    applyLook(before)
    set({ asked: true, ...before })
    try {
      const { data } = await api.get('/site', { timeout: 4000 })
      const site = { name: String(data.name || DEFAULT_SITE_NAME), modules: data.modules ?? {}, ...lookOf(data) }
      applyLook(site)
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
  const organisation = useSiteStore((s) => s.organisation)
  const logo = useSiteStore((s) => s.logo)
  const symbol = useSiteStore((s) => s.symbol)
  // Read so that a page showing dates draws them again when the setting changes.
  const timeZone = useSiteStore((s) => s.timeZone)
  const dateFormat = useSiteStore((s) => s.dateFormat)
  const registration = useSiteStore((s) => s.registration)
  const load = useSiteStore((s) => s.load)
  useEffect(() => { load() }, [load])
  return {
    name,
    modules,
    organisation,
    logo,
    symbol,
    timeZone,
    dateFormat,
    registration,
    /** Whether this laboratory uses a module (unknown ones: yes). */
    has: (module: SiteModule) => modules[module] !== false,
  }
}

export default useSiteStore
