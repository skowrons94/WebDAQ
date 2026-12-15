'use client'

import { useAccount } from '@/hooks/use-account'
import { hasWaveformSwitch, isGeneric, type DriverBoard } from '@/lib/daq-drivers'
import {
  useState,
  useEffect,
  useRef,
  useCallback,
  Fragment,
  type CSSProperties,
  type ReactNode,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react'
import {
  BatteryCharging,
  Plus,
  WifiOff,
  AudioWaveform,
  GripHorizontal,
  ChevronDown,
} from "lucide-react"

import Link from "next/link"
import { ScrollArea } from "@/components/ui/scroll-area"
import { StatusBadge, type StatusState } from "@/components/ui/status-badge"
import { Card } from "@/components/ui/card"
import { Switch } from "@/components/ui/switch"
import { cn } from "@/lib/utils"
import { useToast } from '@/components/ui/use-toast'
import { useVisualizationStore } from '@/store/visualization-settings-store'
import { useMetricsStore } from '@/store/metrics-store'
import { useStatsStore } from '@/store/stats-store'
import { boardLabel } from '@/lib/board-label'
import { formatHz } from '@/lib/format-rate'
import { boardKey, formatPercent, formatWriteRate, summarizeBoard, type BoardSummary, type StatsBoard } from '@/lib/board-summary'
import { Sparkline } from '@/components/stats/sparkline'
import { ChannelLink } from '@/components/channel-link'
import { freshness, freshnessText, latestSample, medianStep, seriesCadence } from '@/lib/measurement'
import {
  getConnectedCurrent,
  getIpCurrent,
  getPortCurrent,
  getMetricData,
  getBoardStatus,
  getBoardsWithDrivers,
  getBoardConnectivity,
  getStatsPaths,
  getStatsMetricLastValue,
  getStatsMetricSeries,
  getCurrentModuleType,
  getCurrentModuleSettings,
  getWaveformStatusPerBoard,
  activateWaveformBoard,
  deactivateWaveformBoard,
  getCurrentStatus,
  getExperimentStats,
  getCurrentHistory,
} from '@/lib/api'
import { Button } from "@/components/ui/button"
import { formatTime } from '@/lib/datetime'
import { useIsPhone } from '@/hooks/use-is-phone'
import { useCurrentInUse } from '@/hooks/use-current-module'

type BoardStatus = {
  failed: boolean;
  last_value: number;
}

type BoardConnectivity = {
  connected: boolean;
  ready: boolean;
  failed: boolean;
  /** Between runs: the board still acquires (true), or did not answer (null). */
  acquiring?: boolean | null;
}

type BoardInfo = {
  id: string;
  name: string;
  link_type: string;
  link_num: number;
  vme: string;
  dpp: string;
  chan: number;
} & DriverBoard


// What each beam-current source is called on screen. An unrecognised one keeps
// its own name: showing it under another module's is how a Graphite metric came
// to be labelled "TetrAMM".
const CURRENT_MODULE_LABELS: Record<string, string> = {
  tetramm: 'TetrAMM',
  rbd9103: 'RBD 9103',
  graphite: 'Monitored value',
}

// Sources that are a physical picoammeter, and so have a device card worth
// showing: an address to reach, a range, a connection that can drop. A
// monitored Graphite metric has none of those — it is a number the accelerator
// already publishes — so it gets no such card.
const PICOAMMETER_MODULES = new Set(['tetramm', 'rbd9103'])


/**
 * A monitored reading with fixed decimals, never "0.00000e+0": zero is "0",
 * ordinary magnitudes get 3 significant decimals at most, and only a really
 * tiny or huge value falls back to exponent notation.
 */
export function formatReading(value: number): string {
  if (!Number.isFinite(value)) return '—'
  const abs = Math.abs(value)
  if (abs === 0) return '0'
  if (abs < 1e-3 || abs >= 1e7) return value.toExponential(2)
  if (abs >= 1000) return value.toFixed(0)
  if (abs >= 100) return value.toFixed(1)
  if (abs >= 1) return value.toFixed(2)
  return value.toFixed(3)
}

/** "uA" as typed in a stats path → "µA". */
const displayUnit = (unit: string) => unit.replace(/^u(?=[A-Za-z])/, 'µ')

interface CardHolderProps {
  isRunning: boolean
  expandForBeam?: boolean
  /** The first card (the run card). */
  lead?: ReactNode
  /** Cards after the boards and the picoammeter (the ROI cards). */
  extra?: ReactNode
  /** Folded phone view: more <dt>/<dd> lines. */
  phoneLines?: ReactNode
  /** Left of the panel's header line. */
  note?: ReactNode
  /** Under the cards, inside the panel. */
  below?: ReactNode
}

/** A metric card's last good reading: held across failed polls and windows
 *  with no value, so a frozen source shows its age instead of a new time. */
type HeldSample = { value: number; at: number; cadenceMs: number | null; received: boolean; trail?: number[] }

/** Graphite-style metric name → "Terminal Voltage". */
const metricTitle = (name: string) => name.split('_').map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')

// Two minutes of the board's total rate at the 2 s poll.
const RATE_TRAIL_POINTS = 60
// A reading's sparkline: a custom metric's last 60 samples; a monitored
// path's last half hour, read again every 30 s.
const READING_TRAIL_POINTS = 60
const STATS_TRAIL_WINDOW = '-30min'
const STATS_TRAIL_POLL_MS = 30000

const MAX_STATUS_PANEL_ROWS = 4
const DEFAULT_STATUS_PANEL_ROWS = 2
const STATUS_PANEL_STORAGE_KEY = 'overview-status-panel-rows'
const LEGACY_STATUS_PANEL_HEIGHTS = [220, 428, 636]
const LEGACY_STATUS_PANEL_STORAGE_KEY = 'overview-status-panel-height-v3'
// Phones: the status cards can fold to a short summary; they show in full
// unless folded on this device (the choice is remembered there).
const PHONE_CARDS_OPEN_KEY = 'overview-phone-status-open-v2'

/** A connected board between runs: its Acquisition Status as the server read it. */
export function idleBadge(acquiring: boolean | null | undefined): { state: StatusState; label: string } {
  if (acquiring) return { state: "warning", label: "Still acquiring" }
  if (acquiring === null) return { state: "error", label: "No answer" }
  return { state: "ready", label: "Ready" }
}

export function CardHolder({
  isRunning,
  expandForBeam = false,
  lead,
  extra,
  phoneLines,
  note,
  below,
}: CardHolderProps) {
  const isPhone = useIsPhone()
  const { toast } = useToast()
  const viewer = !useAccount().canOperate
  const { settings } = useVisualizationStore()
  // Treat a missing flag (older persisted settings) as enabled.
  const currentEnabled = settings.currentEnabled !== false
  const { metrics } = useMetricsStore()
  const { paths, currentValues, setPaths, setCurrentValue } = useStatsStore()
  const [visibleMetrics, setVisibleMetrics] = useState(() => metrics.filter(metric => metric.isVisible))

  const [isConnectedCurrent, setIsConnectedCurrent] = useState(false)
  const [ipCurrent, setIpCurrent] = useState<string>('')
  const [portCurrent, setPortCurrent] = useState<string>('')
  // null until the server has said which module is configured. Defaulting to a
  // device would flash that device's card at someone using a different one.
  const [currentModuleType, setCurrentModuleType] = useState<string | null>(null)
  const [currentModuleName, setCurrentModuleName] = useState<string>('')
  // Device settings as the server reports them. The address differs by module:
  // the TetrAMM has ip + port, the RBD 9103 has a serial port and no ip at all.
  const [currentModuleInfo, setCurrentModuleInfo] = useState<{
    module_type?: string
    ip?: string
    port?: string | number
    settings?: Record<string, string>
  } | null>(null)
  const [metricValues, setMetricValues] = useState<{ [key: string]: HeldSample }>({})
  // Successive sample times of each monitored path, for its cadence.
  const statsTimesRef = useRef<{ [path: string]: number[] }>({})
  // The last half hour of each monitored path, for its sparkline.
  const [statsTrails, setStatsTrails] = useState<{ [path: string]: number[] }>({})
  const [boardStatus, setBoardStatus] = useState<{ [key: string]: BoardStatus }>({})
  const [boardConnectivity, setBoardConnectivity] = useState<{ [key: string]: BoardConnectivity }>({})
  // Events per second of each board (sum of its channels, the server's last
  // 1 s window), only while a run is going: the server sends none otherwise.
  // With it, each board's channels counting, pile-up, lost and disk rate, and
  // the total rate of the last two minutes for the trend line.
  const [boardSummaries, setBoardSummaries] = useState<{ [id: string]: BoardSummary }>({})
  const [boardTrails, setBoardTrails] = useState<{ [id: string]: number[] }>({})
  // After Stop, the last run's figures stay on the cards, greyed; a new run starts afresh.
  useEffect(() => {
    if (!isRunning) return
    setBoardSummaries({}); setBoardTrails({})
    let alive = true
    const poll = () => getExperimentStats().then((stats: any) => {
      if (!alive || !Array.isArray(stats)) return
      const sums: { [id: string]: BoardSummary } = {}
      for (const b of stats as StatsBoard[]) sums[boardKey(b)] = summarizeBoard(b)
      setBoardSummaries(sums)
      setBoardTrails((prev) => {
        const next: { [id: string]: number[] } = {}
        for (const [id, sum] of Object.entries(sums)) next[id] = [...(prev[id] ?? []), sum.rate].slice(-RATE_TRAIL_POINTS)
        return next
      })
    }).catch(() => {})
    poll()
    const id = setInterval(poll, 2000)
    return () => { alive = false; clearInterval(id) }
  }, [isRunning])
  const boardRates: { [id: string]: number } = Object.fromEntries(
    Object.entries(boardSummaries).map(([id, sum]) => [id, sum.rate]))
  // The picoammeter's latest current and how often it samples, for its card.
  const [picoReading, setPicoReading] = useState<{ value: number; intervalS: number | null } | null>(null)
  // The device card is for a meter in use (hooks/use-current-module.ts): one
  // that never answered gets no card, rather than an empty "Disconnected" one.
  const currentInUse = useCurrentInUse()
  const picoInUse = currentEnabled && currentModuleType !== null && PICOAMMETER_MODULES.has(currentModuleType)
    && currentInUse
  const picoShown = settings.showStatus && picoInUse
  useEffect(() => {
    if (!picoShown) { setPicoReading(null); return }
    let alive = true
    const poll = () => getCurrentHistory({ seconds: 3 }).then((h) => {
      if (!alive) return
      const last = h.samples[h.samples.length - 1]
      setPicoReading(last ? { value: last[1], intervalS: h.sample_interval_s } : null)
    }).catch(() => { if (alive) setPicoReading(null) })
    poll()
    const id = setInterval(poll, 2000)
    return () => { alive = false; clearInterval(id) }
  }, [picoShown])
  const [boards, setBoards] = useState<BoardInfo[]>([])
  // Only an answered "no boards" shows the empty state, not the first render.
  const [boardsLoaded, setBoardsLoaded] = useState(false)
  const [phoneCardsOpen, setPhoneCardsOpen] = useState(true)
  const [boardWaveforms, setBoardWaveforms] = useState<{ [boardId: string]: boolean }>({})
  // The device is sampling (independent of whether a run is logging it).
  const [currentSampling, setCurrentSampling] = useState<boolean>(false)
  const intervalRefs = useRef<{ [key: string]: NodeJS.Timeout }>({})
  const [statusPanelRows, setStatusPanelRows] = useState(DEFAULT_STATUS_PANEL_ROWS)
  const minimumStatusPanelRows = expandForBeam ? 2 : 1
  const displayedStatusPanelRows = Math.max(statusPanelRows, minimumStatusPanelRows)
  const [isResizingStatusPanel, setIsResizingStatusPanel] = useState(false)
  const statusGridRef = useRef<HTMLDivElement>(null)
  const [hiddenStatusCards, setHiddenStatusCards] = useState(0)
  // Rows the cards actually take: the panel is never taller than that, and
  // with one row there is nothing to resize.
  const [contentRows, setContentRows] = useState(1)
  const shownStatusRows = Math.max(minimumStatusPanelRows, Math.min(displayedStatusPanelRows, contentRows))
  const statusPanelDragRef = useRef<{
    pointerId: number
    startY: number
    startRows: number
    previousRows: number
    rowStep: number
  } | null>(null)

  useEffect(() => {
    try {
      setPhoneCardsOpen(window.localStorage.getItem(PHONE_CARDS_OPEN_KEY) !== '0')
    } catch { /* stays open */ }
  }, [])

  const togglePhoneCards = () => {
    setPhoneCardsOpen((open) => {
      try { window.localStorage.setItem(PHONE_CARDS_OPEN_KEY, open ? '0' : '1') } catch { /* not remembered */ }
      return !open
    })
  }

  useEffect(() => {
    try {
      const stored = window.localStorage.getItem(STATUS_PANEL_STORAGE_KEY)
      const legacyHeight = Number(window.localStorage.getItem(LEGACY_STATUS_PANEL_STORAGE_KEY))
      const rows = stored === null ? LEGACY_STATUS_PANEL_HEIGHTS.indexOf(legacyHeight) + 1 : Number(stored)
      if (Number.isInteger(rows) && rows >= 1 && rows <= MAX_STATUS_PANEL_ROWS) {
        setStatusPanelRows(rows)
      }
    } catch { /* use the default */ }
  }, [])

  const clampStatusPanelRows = (rows: number) =>
    Math.min(MAX_STATUS_PANEL_ROWS, Math.max(minimumStatusPanelRows, rows))

  const saveStatusPanelRows = (rows: number) => {
    setStatusPanelRows(rows)
    try {
      window.localStorage.setItem(STATUS_PANEL_STORAGE_KEY, String(rows))
    } catch { /* resize still works */ }
  }

  const handleStatusResizeStart = (event: ReactPointerEvent<HTMLButtonElement>) => {
    const grid = statusGridRef.current
    if (!grid || event.button !== 0) return
    const style = getComputedStyle(grid)
    const rowStep = parseFloat(style.gridAutoRows) + parseFloat(style.rowGap)
    if (!(rowStep > 0)) return

    event.preventDefault()
    event.currentTarget.setPointerCapture(event.pointerId)
    statusPanelDragRef.current = {
      pointerId: event.pointerId,
      startY: event.clientY,
      startRows: displayedStatusPanelRows,
      previousRows: statusPanelRows,
      rowStep,
    }
    setIsResizingStatusPanel(true)
  }

  const draggedStatusPanelRows = (drag: NonNullable<typeof statusPanelDragRef.current>, y: number) =>
    clampStatusPanelRows(drag.startRows + Math.round((y - drag.startY) / drag.rowStep))

  const handleStatusResizeMove = (event: ReactPointerEvent<HTMLButtonElement>) => {
    const drag = statusPanelDragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    setStatusPanelRows(draggedStatusPanelRows(drag, event.clientY))
  }

  const handleStatusResizeEnd = (event: ReactPointerEvent<HTMLButtonElement>) => {
    const drag = statusPanelDragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    statusPanelDragRef.current = null
    setIsResizingStatusPanel(false)
    const rows = draggedStatusPanelRows(drag, event.clientY)
    if (event.type !== 'pointerup' || rows === drag.startRows) {
      setStatusPanelRows(drag.previousRows)
    } else {
      saveStatusPanelRows(rows)
    }
  }

  const handleStatusResizeKey = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    const direction = event.key === 'ArrowDown' ? 1 : event.key === 'ArrowUp' ? -1 : 0
    if (!direction) return
    event.preventDefault()
    const rows = clampStatusPanelRows(displayedStatusPanelRows + direction)
    if (rows !== displayedStatusPanelRows) saveStatusPanelRows(rows)
  }

  useEffect(() => {
    setVisibleMetrics(metrics.filter(metric => metric.isVisible))
  }, [metrics])

  // A monitored path's sample times, kept to estimate how often it updates.
  const noteStatsTime = (path: string, timestamp: unknown) => {
    const at = timestamp ? new Date(String(timestamp)).getTime() : NaN
    if (!Number.isFinite(at)) return
    const list = statsTimesRef.current[path] ?? []
    if (list[list.length - 1] !== at) statsTimesRef.current[path] = [...list, at].slice(-8)
  }

  // Load stats paths on mount
  useEffect(() => {
    const loadStatsPaths = async () => {
      try {
        const data = await getStatsPaths()
        setPaths(data || [])
        // Immediately fetch values after loading paths to avoid showing N/A on page refresh
        if (data && data.length > 0) {
          for (const path of data.filter((p: any) => p.enabled)) {
            try {
              const valueData = await getStatsMetricLastValue(path.path)
              if (valueData && valueData.value !== undefined && valueData.value !== null) {
                setCurrentValue(path.path, valueData.value, valueData.timestamp)
                noteStatsTime(path.path, valueData.timestamp)
              }
            } catch (error) {
              console.error(`Failed to fetch initial value for ${path.path}:`, error)
            }
          }
        }
      } catch (error) {
        console.error('Failed to fetch stats paths:', error)
      }
    }

    loadStatsPaths()
  }, [setPaths, setCurrentValue])

  useEffect(() => {
    const fetchInitialData = async () => {
      try {
        const [ip, port, isConnected, moduleType, moduleSettings] = await Promise.all([
          getIpCurrent(),
          getPortCurrent(),
          getConnectedCurrent(),
          getCurrentModuleType(),
          // Range, averaging and the charge channel decide how the reading
          // behaves; without them the card says only "Connected".
          getCurrentModuleSettings().catch(() => null),
        ])
        setIpCurrent(ip)
        setPortCurrent(port)
        setIsConnectedCurrent(isConnected)
        setCurrentModuleType(moduleType.module_type)
        setCurrentModuleName(CURRENT_MODULE_LABELS[moduleType.module_type] ?? moduleType.module_type)
        if (moduleSettings) setCurrentModuleInfo(moduleSettings)
      } catch (error) {
        console.error('Failed to fetch initial current device data:', error)
      }
    }

    fetchInitialData()
    fetchBoardConfiguration()
    updateBoardConnectivity() // Initial connectivity check on page load
    updateDaqStatuses() // Initial DAQ status check

    // Call updateStatsValues immediately and then set up interval
    // Small delay to ensure paths are loaded from store
    setTimeout(updateStatsValues, 500)

    const boardStatusInterval = setInterval(updateBoardStatus, 2000)
    const boardConnectivityInterval = setInterval(updateBoardConnectivity, 5000) // Check every 5 seconds
    const statsInterval = setInterval(updateStatsValues, 5000) // Refresh stats every 5 seconds
    const daqStatusInterval = setInterval(updateDaqStatuses, 3000)

    return () => {
      clearInterval(boardStatusInterval)
      clearInterval(boardConnectivityInterval)
      clearInterval(statsInterval)
      clearInterval(daqStatusInterval)
    }
  }, [])

  useEffect(() => {
    visibleMetrics.forEach(metric => {
      if (intervalRefs.current[metric.id]) return

      // The newest sample of the last few minutes, with its own time. It took
      // the OLDEST point of a 10 s window, showed 0 for a window with no
      // value, and stamped the card with the time of rendering.
      const fetchMetricData = async () => {
        try {
          const window = `-${Math.max(300, 10 * (metric.refreshInterval || 0))}s`
          const data = await getMetricData(metric.entityName, window)
          const sample = latestSample(data)
          if (!sample) return   // nothing new: keep the held sample and let it age
          setMetricValues(prev => ({
            ...prev,
            [metric.id]: {
              value: sample.value * (metric.multiplier || 1),
              at: sample.at,
              cadenceMs: seriesCadence(data),
              received: false,
              trail: (Array.isArray(data) ? data : [])
                .map((p: any) => (Array.isArray(p) && typeof p[1] === 'number' ? p[1] * (metric.multiplier || 1) : null))
                .filter((v: number | null): v is number => v !== null && Number.isFinite(v))
                .slice(-READING_TRAIL_POINTS),
            },
          }))
        } catch (error) {
          console.error(`Failed to fetch metric ${metric.entityName}/${metric.metricName}:`, error)
        }
      }

      fetchMetricData()

      if (metric.refreshInterval && metric.refreshInterval > 0) {
        const intervalMs = metric.refreshInterval * 1000
        intervalRefs.current[metric.id] = setInterval(fetchMetricData, intervalMs)
      }
    })

    return () => {
      Object.keys(intervalRefs.current).forEach(clearMetricInterval)
    }
  }, [visibleMetrics])

  const clearMetricInterval = (metricId: string) => {
    if (intervalRefs.current[metricId]) {
      clearInterval(intervalRefs.current[metricId])
      delete intervalRefs.current[metricId]
    }
  }

  const fetchBoardConfiguration = async () => {
    try {
      const response = await getBoardsWithDrivers() as unknown as { data: BoardInfo[] }
      setBoards(response.data || [])
      setBoardsLoaded(true)
    } catch (error) {
      console.error('Failed to fetch board configuration:', error)
    }
  }

  const updateBoardStatus = async () => {
    try {
      const status = await getBoardStatus()
      setBoardStatus(status)
    } catch (error) {
      console.error('Failed to update board status:', error)
    }
  }

  const updateBoardConnectivity = async () => {
    try {
      const connectivity = await getBoardConnectivity()
      setBoardConnectivity(connectivity)
    } catch (error) {
      console.error('Failed to update board connectivity:', error)
    }
  }

  const updateDaqStatuses = async () => {
    try {
      const [waves, currentStatus, currentConnected] = await Promise.all([
        getWaveformStatusPerBoard().catch(() => null),
        getCurrentStatus().catch(() => null),
        getConnectedCurrent().catch(() => null),
      ])
      if (waves) setBoardWaveforms(waves)
      if (currentConnected !== null) setIsConnectedCurrent(Boolean(currentConnected))
      if (currentStatus) {
        // The picoammeter itself producing samples (it does so continuously
        // once initialised), not the per-run current log, which the run
        // panel reports.
        setCurrentSampling(Boolean(currentStatus.acquiring ?? currentStatus.thread_alive))
      }
    } catch (error) {
      console.error('Failed to update DAQ statuses:', error)
    }
  }

  /**
   * Activates or deactivates waveform recording for a single board.
   * Optimistically updates the toggle and reverts if the request fails.
   */
  const handleBoardWaveformToggle = async (boardId: string, enabled: boolean) => {
    setBoardWaveforms(prev => ({ ...prev, [boardId]: enabled }))
    try {
      if (enabled) {
        await activateWaveformBoard(boardId)
      } else {
        await deactivateWaveformBoard(boardId)
      }
    } catch (error) {
      console.error(`Failed to toggle waveforms for board ${boardId}:`, error)
      setBoardWaveforms(prev => ({ ...prev, [boardId]: !enabled }))
      toast({ title: `Waveforms not changed for board ${boardId}`, variant: "destructive" })
    }
  }

  const updateStatsValues = useCallback(async () => {
    try {
      // Get current paths from store instead of closure
      const currentPaths = useStatsStore.getState().paths
      for (const path of currentPaths.filter(p => p.enabled)) {
        try {
          const data = await getStatsMetricLastValue(path.path)
          // Graphite sometimes returns null briefly (ingestion lag, transient
          // render errors). Don't overwrite a previously good value with null —
          // keep showing the last reading instead of flipping the card to N/A.
          if (data && data.value !== undefined && data.value !== null) {
            setCurrentValue(path.path, data.value, data.timestamp)
            noteStatsTime(path.path, data.timestamp)
          }
        } catch (error) {
          console.error(`Failed to fetch value for ${path.path}:`, error)
        }
      }
    } catch (error) {
      console.error('Failed to update stats values:', error)
    }
  }, [setCurrentValue])

  const enabledStatsPaths = paths.filter((path: any) => path.enabled)
  const enabledStatsKey = enabledStatsPaths.map((p: any) => p.path).join('\n')
  useEffect(() => {
    if (!settings.showStats || !enabledStatsKey) return
    let alive = true
    const load = () => {
      for (const path of enabledStatsKey.split('\n')) {
        getStatsMetricSeries(path, STATS_TRAIL_WINDOW).then((series) => {
          if (!alive) return
          const values = (Array.isArray(series) ? series : [])
            .map((p) => (Array.isArray(p) ? p[1] : null))
            .filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
          setStatsTrails((t) => ({ ...t, [path]: values }))
        }).catch(() => { /* keep the last trail */ })
      }
    }
    load()
    const id = setInterval(load, STATS_TRAIL_POLL_MS)
    return () => { alive = false; clearInterval(id) }
  }, [enabledStatsKey, settings.showStats])
  const hasMonitoringCards =
    (settings.showMetrics && visibleMetrics.length > 0) ||
    (settings.showStats && enabledStatsPaths.length > 0)

  const showStatusPanel = settings.showStatus || hasMonitoringCards || Boolean(lead) || Boolean(extra)

  useEffect(() => {
    const grid = statusGridRef.current
    const viewport = grid?.closest<HTMLElement>('[data-radix-scroll-area-viewport]')
    if (!grid || !viewport) return

    const measure = () => {
      const bottom = viewport.getBoundingClientRect().bottom
      const cardsBelow = Array.from(grid.children).filter(
        (card) => card.getBoundingClientRect().bottom > bottom + 1,
      )
      setHiddenStatusCards(cardsBelow.length)
      const tops = new Set(Array.from(grid.children).map((card) => Math.round((card as HTMLElement).offsetTop)))
      setContentRows(Math.max(1, tops.size))
    }
    measure()
    viewport.addEventListener('scroll', measure, { passive: true })
    const resize = new ResizeObserver(measure)
    resize.observe(grid)
    resize.observe(viewport)
    // A card can be added or removed without changing the number of rows.
    const children = new MutationObserver(measure)
    children.observe(grid, { childList: true })
    return () => {
      viewport.removeEventListener('scroll', measure)
      resize.disconnect()
      children.disconnect()
    }
  }, [showStatusPanel])

  const renderBoardCard = (board: BoardInfo) => {
    const status = boardStatus[board.id];
    const connectivity = boardConnectivity[board.id];
    const isOk = !status || !status.failed;
    const isConnected = connectivity?.connected ?? false;
    const failedNow = isRunning && !isOk
    const summary = boardSummaries[board.id]

    // Running and connected: Running. A FAIL during the run: error.
    // Stopped and connected: Ready, unless the board says it still acquires
    // (or does not answer that). Not connected: error.
    const badge: { state: StatusState; label: string } = !isConnected
      ? { state: "error", label: "Disconnected" }
      : isRunning
        // The server reports only that the board set its FAIL flag, and in
        // how many data blocks — there is no failure type to decode.
        ? (!isOk ? { state: "error", label: "Board failure" } : { state: "running", label: "Running" })
        : idleBadge(connectivity?.acquiring)

    const waveformsOn = boardWaveforms[board.id] ?? false
    const waveformSwitch = (
      <Switch
        checked={waveformsOn}
        onCheckedChange={(checked) => handleBoardWaveformToggle(String(board.id), checked)}
        disabled={isRunning || viewer}
        aria-label={`Waveforms of ${boardLabel(board)}`}
      />
    )

    return (
      <Card
        key={`board-status-${board.id}`}
        data-board-fail={failedNow ? 'true' : undefined}
        className={cn('flex flex-col gap-1 p-3 xl:px-4', failedNow && 'border-destructive ring-1 ring-destructive')}
      >
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            {/* The board's rates, one click away, with this board selected. */}
            <ChannelLink view="runstats" selection={{ board: String(board.id) }}
                         className="block truncate text-sm font-semibold hover:underline">
              {boardLabel(board)}
            </ChannelLink>
            <p className="truncate text-xs text-muted-foreground"
               title={[board.link_type && `${board.link_type} link ${board.link_num}`, board.vme && board.vme !== '0' && `VME ${board.vme}`].filter(Boolean).join(' · ') || undefined}>
              {/* A board of an added driver has no firmware or link to name: its driver instead. */}
              {(isGeneric(board) && board.driver_label
                ? [board.driver_label, `${board.chan} ch`]
                : [board.dpp, `${board.chan} ch`, board.link_type]).filter(Boolean).join(' · ')}
            </p>
          </div>
          <StatusBadge state={badge.state} label={badge.label} />
        </div>
        {/* Live during a run; after Stop the last run's, greyed; none yet: dashes. */}
        <div className="mt-1 flex items-center justify-between gap-3">
          <p className={cn('whitespace-nowrap text-3xl font-semibold tabular-nums', !isRunning && 'text-muted-foreground')}
             title={isRunning ? 'All channels, last second' : summary ? 'Last run' : undefined}>
            {summary ? formatHz(summary.rate) : '—'}
          </p>
          {(boardTrails[board.id]?.length ?? 0) > 1 && (
            <Sparkline values={boardTrails[board.id]} fromZero height={28}
                       className={cn('min-w-0 max-w-32 flex-1', isRunning ? 'text-primary' : 'text-muted-foreground')} />
          )}
        </div>
        <dl className={cn('grid grid-cols-[repeat(2,minmax(0,1fr))] gap-x-4 gap-y-0.5 text-sm', !isRunning && 'text-muted-foreground')}>
          {([
            ['Saturated', summary ? formatPercent(summary.saturated) : '—', isRunning && (summary?.saturated ?? 0) > 0.01],
            ['Pile-up', summary ? formatPercent(summary.pileup) : '—', false],
            ['Lost', summary ? formatPercent(summary.lost) : '—', isRunning && (summary?.lost ?? 0) > 0.01],
            ['Binary', summary ? formatWriteRate(summary.writeBps) : '—', false],
          ] as [string, string, boolean][]).map(([label, value, warn]) => (
            <div key={label} className="flex justify-between gap-2">
              <dt className="truncate text-muted-foreground">{label}</dt>
              <dd className={cn('whitespace-nowrap tabular-nums', warn && 'font-medium text-warning')}>{value}</dd>
            </div>
          ))}
        </dl>
        {/* The next step, from where the failure is seen. */}
        {failedNow && (
          <p className="flex gap-3 text-xs font-medium text-destructive">
            <ChannelLink view="health" selection={{ board: String(board.id) }} className="underline underline-offset-2">
              Board health
            </ChannelLink>
            <Link href="/troubleshoot" className="underline underline-offset-2">What to do</Link>
          </p>
        )}
        {/* Only where recording waveforms can be switched for this board. */}
        {hasWaveformSwitch(board) && (
          <div className="mt-auto flex items-center justify-between gap-2 text-xs">
            <span className="flex items-center gap-1.5 text-muted-foreground">
              <AudioWaveform className="h-3.5 w-3.5" aria-hidden="true" />
              Waveforms
            </span>
            {waveformSwitch}
          </div>
        )}
      </Card>
    )
  }

  // A board that failed during this run is pinned above the scroller, where it
  // is always seen; it is not one more card to scroll to.
  const boardFailedNow = (board: BoardInfo) => isRunning && Boolean(boardStatus[board.id]?.failed)
  const failedBoards = settings.showStatus ? boards.filter(boardFailedNow) : []
  const healthyBoards = boards.filter((b) => !boardFailedNow(b))
  const now = Date.now()
  const clock = (ms: number) => formatTime(ms)

  // A reading: name, value with its unit, and when it was sampled. Zero is a
  // value; "No sample yet" is not a zero.
  const readingCard = (key: string, title: string, value: number | null, unit: string | undefined, line: string, stale: boolean, trail?: number[]) => (
    <Card key={key} className="flex flex-col gap-1 p-3 xl:px-4">
      <p className="truncate text-sm font-semibold" title={title}>{title}</p>
      <p className={cn('truncate text-xs', stale ? 'font-medium text-warning' : 'text-muted-foreground')} title={line}>{line}</p>
      <p className={cn('mt-1 text-3xl font-semibold tabular-nums', (value === null || stale) && 'text-muted-foreground')}>
        {value === null ? '—' : formatReading(value)}
        {unit && <span className="ml-1 text-sm font-medium text-muted-foreground">{displayUnit(unit)}</span>}
      </p>
      {trail && trail.length > 1 && <Sparkline values={trail} height={32} className="mt-auto min-w-0 text-primary" />}
    </Card>
  )

  return (
    <div className="h-full">
      {showStatusPanel && (
        <section className="h-full" aria-labelledby="overview-boards-heading">
          {/* Beside the beam panel (xl) the panel is as tall as the row, so
              the two end on one line. */}
          <div className={cn('relative mb-2', expandForBeam && 'xl:flex xl:h-[calc(100%-0.5rem)] xl:flex-col')}>
            <div className={cn('rounded-lg border', expandForBeam && 'xl:flex-1')}>
              <div className="flex items-center justify-between gap-2 px-4 pt-3">
                <h2 id="overview-boards-heading" className="sr-only">Status</h2>
                <div className="min-w-0">{note}</div>
                <div className="flex items-center gap-1">
                  {/* Discovering and adding boards lives on /board. */}
                  {!viewer && <Button asChild variant="ghost" size="sm" className="-my-2 h-8 gap-1.5 px-2 text-xs">
                    <Link href="/board">
                      <Plus className="h-3.5 w-3.5" />
                      Boards
                    </Link>
                  </Button>}
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="-my-2 h-8 gap-1 px-2 text-xs md:hidden"
                    onClick={togglePhoneCards}
                    aria-expanded={phoneCardsOpen}
                  >
                    {phoneCardsOpen ? 'Compact' : 'All cards'}
                    <ChevronDown className={cn('h-3.5 w-3.5 transition-transform', phoneCardsOpen && 'rotate-180')} />
                  </Button>
                </div>
              </div>
              {failedBoards.length > 0 && (
                <div className="grid gap-3 px-4 pt-3 sm:grid-cols-2 xl:grid-cols-[repeat(auto-fill,minmax(18rem,1fr))]">
                  {failedBoards.map(renderBoardCard)}
                </div>
              )}
              {/* Phones, folded: the run card, then one line per board, device and ROI. */}
              {isPhone && !phoneCardsOpen && lead && <div className="px-4 pt-3">{lead}</div>}
              {!phoneCardsOpen && (
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 p-4 pt-3 text-sm md:hidden">
                  {!boardsLoaded || boards.length === 0 ? (
                    <>
                      <dt className="text-muted-foreground">Boards</dt>
                      <dd className="text-right font-semibold">{!boardsLoaded ? '…' : 'None configured'}</dd>
                    </>
                  ) : healthyBoards.map((b) => {
                    const connected = boardConnectivity[b.id]?.connected ?? false
                    const rate = boardRates[b.id]
                    return (
                      <Fragment key={`phone-board-${b.id}`}>
                        <dt className="truncate text-muted-foreground">{boardLabel(b)}</dt>
                        <dd className={cn('text-right font-semibold tabular-nums', !connected && 'text-destructive')}>
                          {!connected ? 'Disconnected'
                            : isRunning ? (rate !== undefined ? formatHz(rate) : 'Running')
                            : idleBadge(boardConnectivity[b.id]?.acquiring).label}
                        </dd>
                      </Fragment>
                    )
                  })}
                  {isRunning && Object.keys(boardRates).length > 1 && (
                    <>
                      <dt className="text-muted-foreground">Total rate</dt>
                      <dd className="text-right font-semibold tabular-nums">
                        {formatHz(Object.values(boardRates).reduce((sum, r) => sum + r, 0))}
                      </dd>
                    </>
                  )}
                  {picoInUse && (
                    <>
                      <dt className="text-muted-foreground">{currentModuleName}</dt>
                      <dd className={cn('text-right font-semibold', !isConnectedCurrent && 'text-destructive')}>
                        {isConnectedCurrent ? (currentSampling ? 'Reading' : 'Not sampling') : 'Disconnected'}
                      </dd>
                    </>
                  )}
                  {phoneLines}
                </dl>
              )}
              {/* Below 1280 px (phones and tablets): no inner scroller and no
                  fixed row height, so every card is on the page. On desktop the
                  viewport fits whole grid rows. The gap between rows equals
                  the inset: the panel's lower edge (rows + one inset) is then
                  exactly where the next row starts, with no sliver of it showing. */}
              <ScrollArea
                className={cn(
                  '[--status-card-row:11rem] [--status-card-gap:1rem] [--status-card-inset:1rem]',
                  !phoneCardsOpen && 'max-md:hidden',
                )}
                viewportClassName={cn(
                  'xl:max-h-[var(--status-panel-height)]',
                  'motion-safe:xl:transition-[max-height] motion-safe:xl:duration-150 motion-safe:xl:ease-out',
                )}
                style={{
                  '--status-panel-height': `calc(${shownStatusRows} * var(--status-card-row) + ${shownStatusRows - 1} * var(--status-card-gap) + 2 * var(--status-card-inset))`,
                } as CSSProperties}
              >
                <div ref={statusGridRef} className="relative grid grid-cols-1 gap-3 p-4 pb-5 sm:grid-cols-2 xl:auto-rows-[var(--status-card-row)] xl:grid-cols-[repeat(auto-fill,minmax(18rem,1fr))] xl:gap-[var(--status-card-gap)] xl:p-[var(--status-card-inset)] xl:[&>*]:h-full xl:[&>*]:overflow-hidden">

        {!(isPhone && !phoneCardsOpen) && lead}

        {settings.showStatus && healthyBoards.map(renderBoardCard)}

        {/* No boards yet: say so where they would be, with the way to add one. */}
        {settings.showStatus && boardsLoaded && boards.length === 0 && (
          <Card className="grid content-start gap-2 border-dashed p-4">
            <p className="text-sm font-semibold">No digitizer configured</p>
            <Button asChild size="sm" variant="outline" className="justify-self-start">
              <Link href="/board">
                <Plus className="mr-1.5 h-4 w-4" />
                Add a board
              </Link>
            </Button>
          </Card>
        )}

        {/* The picoammeter: whether it reads, where it is and its range — what
            explains a beam current that looks wrong. Only for an actual
            picoammeter in use, not for a current read from a monitored metric. */}
        {picoShown && currentModuleType !== null && (() => {
          const deviceSettings = currentModuleInfo?.settings ?? {}
          const isTetramm = currentModuleType === 'tetramm'
          const interval = picoReading?.intervalS
          const sampling: [string, string][] = isConnectedCurrent && interval
            ? [['Samples', interval >= 1 ? `every ${Number(interval.toPrecision(3))} s` : `${Number((1 / interval).toPrecision(3))} per s`]]
            : []
          const rows: [string, string][] = isTetramm
            ? [
                ['Address', `${currentModuleInfo?.ip ?? ipCurrent}:${currentModuleInfo?.port ?? portCurrent}`],
                ['Range', deviceSettings.RNG || 'AUTO'],
                ...sampling,
              ]
            : [
                // The RBD is on a serial port; it has no IP.
                ['Port', String(currentModuleInfo?.port ?? 'not set')],
                // R0 is the RBD's autorange code; R1…R7 are fixed ranges.
                ['Range', deviceSettings.range === 'R0' ? 'AUTO' : (deviceSettings.range || 'AUTO')],
                ...sampling,
              ]
          return (
            <Card className="flex flex-col gap-1 p-3 xl:px-4">
              <div className="flex items-start justify-between gap-2">
                <p className="flex items-center gap-1.5 text-sm font-semibold">
                  <BatteryCharging className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
                  {currentModuleName}
                </p>
                <StatusBadge
                  state={!isConnectedCurrent ? 'error' : currentSampling ? 'ready' : 'warning'}
                  label={!isConnectedCurrent ? 'Disconnected' : currentSampling ? 'Reading' : 'Not sampling'}
                />
              </div>
              {isConnectedCurrent && picoReading && (
                <p className="mt-1 text-3xl font-semibold tabular-nums">
                  {formatReading(picoReading.value)}{' '}
                  <span className="text-sm font-medium text-muted-foreground">µA</span>
                </p>
              )}
              {/* host:port in full: on a narrow card it wraps rather than
                  losing the port to an ellipsis. */}
              <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
                {rows.map(([label, value]) => (
                  <div key={label} className="contents">
                    <dt className="text-muted-foreground">{label}</dt>
                    <dd className="break-all text-right font-mono" title={value}>{value}</dd>
                  </div>
                ))}
              </dl>
            </Card>
          )
        })()}

        {extra}

        {/* Custom metric cards: the value of the newest sample and its time. */}
        {settings.showMetrics && visibleMetrics.map(metric => {
          const held = metricValues[metric.id]
          const f = freshness(held?.at, now, {
            cadenceMs: held?.cadenceMs ?? null,
            pollMs: metric.refreshInterval ? metric.refreshInterval * 1000 : null,
            received: held?.received,
          })
          return readingCard(metric.id, metricTitle(metric.metricName), held ? held.value : null,
            metric.unit, freshnessText(f, clock), f.kind === 'stale', held?.trail)
        })}

        {/* Monitored paths (Settings → Monitoring). The time is the sample's;
            without one from the server it is when the page received it. */}
        {settings.showStats &&
          enabledStatsPaths.map((path: any) => {
            const reading = currentValues[path.path]
            const has = reading?.value !== undefined && reading?.value !== null
            const sampleAt = reading?.timestamp ? new Date(reading.timestamp).getTime() : null
            const f = freshness(has ? sampleAt : null, now, {
              cadenceMs: medianStep(statsTimesRef.current[path.path] ?? []),
              pollMs: 5000,
            })
            return readingCard(path.path, path.alias, has ? Number(reading.value) : null, path.unit,
              freshnessText(f, clock), f.kind === 'stale', statsTrails[path.path])
          })
        }
                </div>
              </ScrollArea>
              {below}
            </div>
            {/* Only when there is something to uncover or the panel was made
                taller: with every card in view the grip has nothing to do. */}
            {contentRows > minimumStatusPanelRows && (
            <button
              type="button"
              role="separator"
              aria-label={hiddenStatusCards > 0
                ? `Resize panel, ${hiddenStatusCards} more below`
                : 'Resize panel'}
              aria-orientation="horizontal"
              aria-valuemin={minimumStatusPanelRows}
              aria-valuemax={MAX_STATUS_PANEL_ROWS}
              aria-valuenow={displayedStatusPanelRows}
              title="Drag, or use ↑ and ↓"
              onPointerDown={handleStatusResizeStart}
              onPointerMove={handleStatusResizeMove}
              onPointerUp={handleStatusResizeEnd}
              onPointerCancel={handleStatusResizeEnd}
              onLostPointerCapture={handleStatusResizeEnd}
              onKeyDown={handleStatusResizeKey}
              className={`absolute -bottom-3 left-1/2 z-10 hidden h-6 min-w-16 gap-1 px-2 xl:flex -translate-x-1/2 touch-none items-center justify-center rounded-md border border-input bg-background transition-colors hover:border-primary/60 hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                isResizingStatusPanel ? 'cursor-grabbing border-primary bg-muted' : 'cursor-row-resize'
              }`}
            >
              <GripHorizontal className="h-4 w-4 text-foreground/70" aria-hidden="true" />
              {hiddenStatusCards > 0 && (
                <span className="whitespace-nowrap text-xs font-medium text-muted-foreground" aria-hidden="true">
                  +{hiddenStatusCards} card{hiddenStatusCards === 1 ? '' : 's'}
                </span>
              )}
            </button>
            )}
          </div>
        </section>
      )}
    </div>
  )
}
