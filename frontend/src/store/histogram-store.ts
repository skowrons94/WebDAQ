/**
 * Histogram dashboard state, backed by the server.
 *
 * Deliberately NOT wrapped in zustand's `persist`: the server owns this state
 * now, and a localStorage copy would only give each browser its own quietly
 * diverging version of the dashboard — which is the problem this replaces.
 *
 * What lives here is the configuration (from the server) plus the live
 * measurements derived from it (integrals and rates), which are not persisted
 * anywhere because they are re-read every tick.
 */

import { create } from 'zustand'
import { toast } from '@/components/ui/use-toast'
import {
  type DashboardSettings,
  type HistogramConfig,
  type HistogramZoom,
  type ROI,
  type ROIIntegral,
  DEFAULT_DASHBOARD_SETTINGS,
  addHistogram as apiAddHistogram,
  addROI as apiAddROI,
  clearAllHistogramZoom as apiClearZoom,
  deleteHistogram as apiDeleteHistogram,
  deleteROI as apiDeleteROI,
  getHistogramConfigRevision,
  getHistogramDashboardConfig,
  getROIIntegrals,
  reorderHistograms as apiReorder,
  roiKey,
  setHistogramZoom as apiSetZoom,
  updateDashboardSettings as apiUpdateSettings,
  updateHistogram as apiUpdateHistogram,
  updateROI as apiUpdateROI,
} from '@/lib/histogram-config'

/** Counts per minute, derived between two integral reads. */
interface RateSample {
  integral: number
  at: number
  rate: number
}

// Outside the store: a measurement scratchpad, not state anything renders from
// directly, and re-rendering on every sample would defeat the point.
const rateSamples: Record<string, RateSample> = {}

/**
 * Zoom is written on every wheel event a user makes, so it is coalesced here
 * rather than in each caller. The last write for a given histogram wins.
 */
const zoomTimers: Record<string, ReturnType<typeof setTimeout>> = {}
const ZOOM_SAVE_DELAY_MS = 400

let settingsSeq = 0
const histogramSeq = new Map<string, number>()
let settingsTimer: ReturnType<typeof setTimeout> | null = null
const SETTINGS_SAVE_DELAY_MS = 300

// This page's writes not yet answered: a reload in between would show the
// configuration from before them for a moment.
let writing = 0
function tracked<T>(request: Promise<T>): Promise<T> {
  writing++
  return request.finally(() => { writing-- })
}

interface HistogramStore {
  settings: DashboardSettings
  histograms: HistogramConfig[]
  /** Per board id: whether its views can leave pile-up and saturated events out. */
  eventClasses: Record<string, boolean>
  integrals: Record<string, ROIIntegral>
  rates: Record<string, number>
  loaded: boolean
  loadError: string | null
  /** The server's revision of what is shown. */
  revision: number | null

  load: () => Promise<void>
  /** Reads the configuration again if someone changed it since; `hold` while
   *  this page has an edit open. */
  pickUpChanges: (hold?: boolean) => Promise<void>
  refreshIntegrals: () => Promise<void>

  setSettings: (partial: Partial<DashboardSettings>) => void
  addHistogram: (histogram: Partial<HistogramConfig>) => Promise<HistogramConfig | null>
  updateHistogram: (id: string, partial: Partial<HistogramConfig>) => Promise<void>
  removeHistogram: (id: string) => Promise<void>
  reorder: (ids: string[]) => Promise<void>
  setZoom: (id: string, zoom: HistogramZoom | null) => void
  clearZoom: () => Promise<void>
  addRoi: (histogramId: string, roi: Partial<ROI>) => Promise<void>
  /** `base`: the ROI as the edit was made on it, for a refusal instead of
   *  overwriting someone else's change. */
  updateRoi: (histogramId: string, roiId: string, roi: Partial<ROI>, base?: Partial<ROI>) => Promise<boolean>
  removeRoi: (histogramId: string, roiId: string) => Promise<void>
}

const byOrder = (a: HistogramConfig, b: HistogramConfig) => a.order - b.order

// Set by the page from the account's role: a viewer's display settings are
// applied in the page only (the server refuses their write).
let settingsLocalOnly = false
export function setSettingsLocalOnly(local: boolean) { settingsLocalOnly = local }

const useHistogramStore = create<HistogramStore>()((set, get) => ({
  settings: DEFAULT_DASHBOARD_SETTINGS,
  histograms: [],
  eventClasses: {},
  integrals: {},
  rates: {},
  loaded: false,
  loadError: null,
  revision: null,

  load: async () => {
    try {
      const config = await getHistogramDashboardConfig()
      set({
        revision: config.revision ?? null,
        settings: { ...DEFAULT_DASHBOARD_SETTINGS, ...config.settings },
        histograms: [...(config.histograms ?? [])].sort(byOrder),
        eventClasses: config.eventClasses ?? {},
        loaded: true,
        loadError: null,
      })
    } catch (error: any) {
      console.error('Failed to load the histogram dashboard configuration:', error)
      set({ loaded: true, loadError: error?.message ?? 'Could not load the dashboard' })
    }
  },

  pickUpChanges: async (hold = false) => {
    if (hold || writing > 0 || settingsTimer || Object.keys(zoomTimers).length) return
    try {
      const revision = await getHistogramConfigRevision()
      if (revision === get().revision || hold || writing > 0) return
      await get().load()
    } catch {
      // No answer: the page says so elsewhere; try at the next refresh.
    }
  },

  refreshIntegrals: async () => {
    try {
      const results = await getROIIntegrals()
      if (results.length === 0) {
        // Don't clear what is on screen: an empty answer usually means the
        // spectra are not readable this instant, not that the ROIs are gone.
        return
      }
      const now = Date.now()
      const integrals: Record<string, ROIIntegral> = {}
      const rates = { ...get().rates }

      for (const result of results) {
        const key = roiKey(result.histogramId, result.roiId)
        integrals[key] = result
        const previous = rateSamples[key]
        let rate = previous?.rate ?? 0
        if (previous) {
          const minutes = (now - previous.at) / 60000
          if (minutes > 0.0016 && previous.integral !== result.net) {
            rate = Math.abs(result.net - previous.integral) / minutes
          }
        }
        rateSamples[key] = { integral: result.net, at: now, rate }
        rates[key] = Math.max(0, rate)
      }
      set({ integrals, rates })
    } catch (error) {
      console.error('Failed to refresh ROI integrals:', error)
    }
  },

  setSettings: (partial) => {
    // Applied locally at once so the controls feel immediate, then written
    // behind a short debounce — a slider would otherwise be one PUT per pixel.
    set((state) => ({ settings: { ...state.settings, ...partial } }))
    // A viewer's layout stays in this page: the shared settings are not theirs to write.
    if (settingsLocalOnly) return
    if (settingsTimer) clearTimeout(settingsTimer)
    settingsTimer = setTimeout(() => {
      settingsTimer = null
      // Two saves in flight: only the latest answer is taken, an older one
      // landing last would put back what was changed since.
      const mine = ++settingsSeq
      tracked(apiUpdateSettings(get().settings))
        .then((settings) => { if (mine === settingsSeq) set({ settings }) })
        .catch((error) => console.error('Failed to save dashboard settings:', error))
    }, SETTINGS_SAVE_DELAY_MS)
  },

  addHistogram: async (histogram) => {
    try {
      const created = await tracked(apiAddHistogram(histogram))
      set((state) => ({ histograms: [...state.histograms, created].sort(byOrder) }))
      return created
    } catch (error) {
      console.error('Failed to add the histogram:', error)
      return null
    }
  },

  updateHistogram: async (id, partial) => {
    // The same: of two edits of one histogram in flight, the later answer wins.
    const mine = (histogramSeq.get(id) ?? 0) + 1
    histogramSeq.set(id, mine)
    try {
      const updated = await tracked(apiUpdateHistogram(id, partial))
      if (histogramSeq.get(id) !== mine) return
      set((state) => ({
        histograms: state.histograms.map((h) => (h.id === id ? updated : h)).sort(byOrder),
      }))
    } catch (error) {
      console.error(`Failed to update histogram ${id}:`, error)
      toast({ title: 'Histogram not saved', description: serverError(error), variant: 'destructive' })
    }
  },

  removeHistogram: async (id) => {
    try {
      await tracked(apiDeleteHistogram(id))
      set((state) => ({ histograms: state.histograms.filter((h) => h.id !== id) }))
    } catch (error) {
      console.error(`Failed to remove histogram ${id}:`, error)
    }
  },

  reorder: async (ids) => {
    // Optimistic: dragging a card that snaps back while the request lands is
    // worse than briefly showing an order the server has not confirmed.
    const rank = new Map(ids.map((id, index) => [id, index]))
    set((state) => ({
      histograms: [...state.histograms]
        .map((h) => ({ ...h, order: rank.get(h.id) ?? h.order }))
        .sort(byOrder),
    }))
    try {
      const histograms = await tracked(apiReorder(ids))
      set({ histograms: [...histograms].sort(byOrder) })
    } catch (error) {
      console.error('Failed to save the histogram order:', error)
      void get().load()
    }
  },

  setZoom: (id, zoom) => {
    set((state) => ({
      histograms: state.histograms.map((h) => (h.id === id ? { ...h, zoom } : h)),
    }))
    if (zoomTimers[id]) clearTimeout(zoomTimers[id])
    zoomTimers[id] = setTimeout(() => {
      delete zoomTimers[id]
      tracked(apiSetZoom(id, zoom)).catch((error) =>
        console.error(`Failed to save the zoom for ${id}:`, error))
    }, ZOOM_SAVE_DELAY_MS)
  },

  clearZoom: async () => {
    Object.values(zoomTimers).forEach(clearTimeout)
    Object.keys(zoomTimers).forEach((id) => { delete zoomTimers[id] })
    set((state) => ({ histograms: state.histograms.map((h) => ({ ...h, zoom: null })) }))
    try {
      const histograms = await tracked(apiClearZoom())
      set({ histograms: [...histograms].sort(byOrder) })
    } catch (error) {
      console.error('Failed to clear the saved zooms:', error)
    }
  },

  addRoi: async (histogramId, roi) => {
    try {
      const created = await tracked(apiAddROI(histogramId, roi))
      set((state) => ({
        histograms: state.histograms.map((h) =>
          h.id === histogramId ? { ...h, rois: [...h.rois, created] } : h),
      }))
    } catch (error) {
      console.error(`Failed to add an ROI to ${histogramId}:`, error)
      toast({ title: 'ROI not added', description: serverError(error), variant: 'destructive' })
    }
  },

  updateRoi: async (histogramId, roiId, roi, base) => {
    try {
      const updated = await tracked(apiUpdateROI(histogramId, roiId, roi, base))
      set((state) => ({
        histograms: state.histograms.map((h) =>
          h.id === histogramId
            ? { ...h, rois: h.rois.map((r) => (r.id === roiId ? updated : r)) }
            : h),
      }))
      return true
    } catch (error) {
      console.error(`Failed to update ROI ${roiId}:`, error)
      const status = (error as { response?: { status?: number } })?.response?.status
      // Changed or deleted by someone else: show what is there now.
      const description = status === 404 ? 'It was deleted elsewhere.'
        : status === 409 ? 'Changed by someone else. Reloaded.' : serverError(error)
      toast({ title: 'ROI not saved', description, variant: 'destructive' })
      if (status === 404 || status === 409) void get().load()
      return false
    }
  },

  removeRoi: async (histogramId, roiId) => {
    try {
      await tracked(apiDeleteROI(histogramId, roiId))
      delete rateSamples[roiKey(histogramId, roiId)]
      set((state) => ({
        histograms: state.histograms.map((h) =>
          h.id === histogramId
            ? { ...h, rois: h.rois.filter((r) => r.id !== roiId) }
            : h),
      }))
    } catch (error) {
      console.error(`Failed to remove ROI ${roiId}:`, error)
      if ((error as { response?: { status?: number } })?.response?.status === 404) {
        // Already gone: deleted elsewhere. Show the dashboard as it is.
        void get().load()
        return
      }
      toast({ title: 'ROI not removed', description: serverError(error), variant: 'destructive' })
    }
  },
}))

/** The server's reason, when it gave one. */
function serverError(error: unknown): string | undefined {
  const data = (error as { response?: { data?: { error?: string; message?: string } } })?.response?.data
  return data?.error ?? data?.message
}

export default useHistogramStore
