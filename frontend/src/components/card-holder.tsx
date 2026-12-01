'use client'

import { hasWaveformSwitch, isGeneric, type DriverBoard } from '@/lib/daq-drivers'
import {
  useState,
  useEffect,
  useRef,
  useCallback,
  Fragment,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react'
import {
  Activity,
  BarChart,
  BatteryCharging,
  HardDrive,
  CheckCircle,
  XCircle,
  MinusCircle,
  Plus,
  Cpu,
  Wifi,
  WifiOff,
  Save,
  AudioWaveform,
  Server,
  GripHorizontal,
  Pencil,
  ChevronDown,
} from "lucide-react"

import Link from "next/link"
import { ScrollArea } from "@/components/ui/scroll-area"
import { StatusBadge, type StatusState } from "@/components/ui/status-badge"
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Switch } from "@/components/ui/switch"
import { cn } from "@/lib/utils"
import { useToast } from '@/components/ui/use-toast'
import { useVisualizationStore } from '@/store/visualization-settings-store'
import { useMetricsStore } from '@/store/metrics-store'
import { useStatsStore } from '@/store/stats-store'
import { useRunBadge } from '@/hooks/use-run-badge'
import { useRunStatus } from '@/hooks/use-run-status'
import { boardLabel, channelLabel } from '@/lib/board-label'
import { QuickNoteButton } from '@/components/run-notes-editor'
import { formatHz } from '@/lib/format-rate'
import useRunControlStore from '@/store/run-control-store'
import { formatElapsed } from '@/components/run-status-indicator'
import {
  getFileBandwidth,
  getConnectedCurrent,
  getIpCurrent,
  getPortCurrent,
  getMetricData,
  getBoardStatus,
  getBoardsWithDrivers,
  getBoardConnectivity,
  getStatsPaths,
  getStatsMetricLastValue,
  getCurrentModuleType,
  getCurrentModuleSettings,
  getRunMetadataAll,
  getSaveData,
  getWaveformStatusPerBoard,
  activateWaveformBoard,
  deactivateWaveformBoard,
  getCurrentStatus,
  getStatsRunStatus,
  getExperimentStats,
  setRunNumber,
  runGoingRefusal,
  setSaveData,
} from '@/lib/api'
import {
  type ROI,
  getHistogramDashboardConfig,
  getROIIntegrals,
  roiKey,
} from '@/lib/histogram-config'
import { Slider } from "@/components/ui/slider"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Button } from "@/components/ui/button"
import { runHref } from '@/lib/run-rows'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { formatTime } from '@/lib/datetime'

/**
 * An ROI plus what it currently reads. The definition comes from the server;
 * `integral`, `rate` and `lastUpdateTime` are measurements this component
 * derives between refreshes and are deliberately not part of the stored record.
 */
type ROIMeasurement = ROI & {
  integral: number;
  rate: number;
  lastUpdateTime: number;
}

type ROICardData = {
  histogramId: string;
  histogramLabel: string;
  customLabel: string;
  boardId: string;
  channel: number;
  roi: ROIMeasurement;
}

type BoardStatus = {
  failed: boolean;
  last_value: number;
}

type BoardConnectivity = {
  connected: boolean;
  ready: boolean;
  failed: boolean;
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
  timer: number
  startTime: string | null
  runNumber: number | null
  expandForBeam?: boolean
  // Let the run status card push the run number and the data saving flag back
  // to whoever owns them, so the whole dashboard agrees without a round trip.
  onRunNumberChange?: (runNumber: number) => void
  onSaveDataChange?: (save: boolean) => void
}

// How far the run number slider reaches on either side of where it starts. Wide
// enough to jump back over a spoiled series, narrow enough to stay usable; the
// number box next to it takes anything.
const RUN_SLIDER_SPAN = 25

const MAX_STATUS_PANEL_ROWS = 3
const DEFAULT_STATUS_PANEL_ROWS = 2
const STATUS_PANEL_STORAGE_KEY = 'overview-status-panel-rows'
const LEGACY_STATUS_PANEL_HEIGHTS = [220, 428, 636]
const LEGACY_STATUS_PANEL_STORAGE_KEY = 'overview-status-panel-height-v3'
// Phones: the status cards can fold to a short summary; they show in full
// unless folded on this device (the choice is remembered there).
const PHONE_CARDS_OPEN_KEY = 'overview-phone-status-open-v2'

export function CardHolder({
  isRunning,
  timer,
  startTime,
  runNumber,
  expandForBeam = false,
  onRunNumberChange,
  onSaveDataChange,
}: CardHolderProps) {
  const { toast } = useToast()
  const { settings } = useVisualizationStore()
  // Treat a missing flag (older persisted settings) as enabled.
  const currentEnabled = settings.currentEnabled !== false
  const { metrics } = useMetricsStore()
  const { paths, currentValues, setPaths, setCurrentValue } = useStatsStore()
  const [visibleMetrics, setVisibleMetrics] = useState(() => metrics.filter(metric => metric.isVisible))

  const [roiCards, setRoiCards] = useState<ROICardData[]>([])
  const [fileBandwidth, setFileBandwidth] = useState<number>(0)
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
  const [metricValues, setMetricValues] = useState<{ [key: string]: number }>({})
  const [boardStatus, setBoardStatus] = useState<{ [key: string]: BoardStatus }>({})
  const [boardConnectivity, setBoardConnectivity] = useState<{ [key: string]: BoardConnectivity }>({})
  // Events per second of each board (sum of its channels, the server's last
  // 1 s window), only while a run is going: the server sends none otherwise.
  const [boardRates, setBoardRates] = useState<{ [id: string]: number }>({})
  useEffect(() => {
    if (!isRunning) { setBoardRates({}); return }
    let alive = true
    const poll = () => getExperimentStats().then((stats: any) => {
      if (!alive || !Array.isArray(stats)) return
      const rates: { [id: string]: number } = {}
      for (const b of stats) {
        const id = String(b.webdaq_id ?? b.board_id)
        rates[id] = (b.channels ?? []).reduce((sum: number, c: any) => sum + (Number(c.event_rate) || 0), 0)
      }
      setBoardRates(rates)
    }).catch(() => {})
    poll()
    const id = setInterval(poll, 2000)
    return () => { alive = false; clearInterval(id) }
  }, [isRunning])
  const [boards, setBoards] = useState<BoardInfo[]>([])
  // Only an answered "no boards" shows the empty state, not the first render.
  const [boardsLoaded, setBoardsLoaded] = useState(false)
  // The most recent finished run: its number and how long it lasted, shown
  // under the run number on the status card.
  const [lastRun, setLastRun] = useState<{ number: number; duration: number } | null>(null)
  const [dataSavingEnabled, setDataSavingEnabled] = useState<boolean>(false)
  // A run stopped unsaved keeps its number for the next run (by design): say
  // so instead of "no previous run".
  const unsavedRun = useRunStatus((s) => s.unsavedRun)
  // The same, read from the server's records (any browser, after a restart):
  // the next number already has a record that never ended.
  const leftoverRun = useRunStatus((s) => s.leftoverRun)
  const [phoneCardsOpen, setPhoneCardsOpen] = useState(true)
  // Run number editor, opened by clicking the run number on the status card.
  const [runEditorOpen, setRunEditorOpen] = useState(false)
  const [runDraft, setRunDraft] = useState<number>(0)
  const [runDraftText, setRunDraftText] = useState<string>('')
  const [savingRunNumber, setSavingRunNumber] = useState(false)
  // Pinned when the editor opens: bounds that moved with the draft would make
  // the handle crawl instead of slide.
  const [runSliderMin, setRunSliderMin] = useState(0)
  const [runSliderMax, setRunSliderMax] = useState(RUN_SLIDER_SPAN)
  const [boardWaveforms, setBoardWaveforms] = useState<{ [boardId: string]: boolean }>({})
  const [currentAcquiring, setCurrentAcquiring] = useState<boolean>(false)
  // The device is sampling (independent of whether a run is logging it).
  const [currentSampling, setCurrentSampling] = useState<boolean>(false)
  const [statsCollecting, setStatsCollecting] = useState<boolean>(false)
  const [statsCount, setStatsCount] = useState<number>(0)
  const intervalRefs = useRef<{ [key: string]: NodeJS.Timeout }>({})
  const roiDataHistoryRef = useRef<{ [key: string]: ROIMeasurement }>({})
  const [statusPanelRows, setStatusPanelRows] = useState(DEFAULT_STATUS_PANEL_ROWS)
  const minimumStatusPanelRows = expandForBeam ? 2 : 1
  const displayedStatusPanelRows = Math.max(statusPanelRows, minimumStatusPanelRows)
  const [isResizingStatusPanel, setIsResizingStatusPanel] = useState(false)
  const statusGridRef = useRef<HTMLDivElement>(null)
  const [hiddenStatusCards, setHiddenStatusCards] = useState(0)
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

  // From xl up the cards sit in a scroller: a board that reports
  // FAIL is scrolled into it (and ringed in red), never left below the fold.
  const failingBoards = Object.entries(boardStatus).filter(([, st]) => st?.failed).map(([id]) => id).join(',')
  useEffect(() => {
    if (!failingBoards || !isRunning) return
    const card = statusGridRef.current?.querySelector<HTMLElement>('[data-board-fail="true"]')
    const viewport = card?.closest<HTMLElement>('[data-radix-scroll-area-viewport]')
    if (!card || !viewport) return
    const c = card.getBoundingClientRect()
    const v = viewport.getBoundingClientRect()
    if (c.top < v.top || c.bottom > v.bottom) {
      const inset = parseFloat(getComputedStyle(viewport).scrollPaddingTop) || 0
      viewport.scrollTo({ top: viewport.scrollTop + (c.top - v.top) - inset, behavior: 'smooth' })
    }
  }, [failingBoards, isRunning])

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

  // Update last run duration when run stops
  useEffect(() => {
    if (!isRunning) {
      updateLastRunDuration()
    }
  }, [isRunning])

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

    const roiInterval = setInterval(updateROIData, 1000)
    const bandwidthInterval = setInterval(updateBandwidthData, 1000)
    const boardStatusInterval = setInterval(updateBoardStatus, 2000)
    const boardConnectivityInterval = setInterval(updateBoardConnectivity, 5000) // Check every 5 seconds
    const statsInterval = setInterval(updateStatsValues, 5000) // Refresh stats every 5 seconds
    const daqStatusInterval = setInterval(updateDaqStatuses, 3000)

    return () => {
      clearInterval(roiInterval)
      clearInterval(bandwidthInterval)
      clearInterval(boardStatusInterval)
      clearInterval(boardConnectivityInterval)
      clearInterval(statsInterval)
      clearInterval(daqStatusInterval)
    }
  }, [])

  useEffect(() => {
    visibleMetrics.forEach(metric => {
      if (intervalRefs.current[metric.id]) return

      const fetchMetricData = async () => {
        try {
          const data = await getMetricData(metric.entityName)
          const latestValue = Array.isArray(data) && data.length > 0 ?
            data[0][1] :
            0;

          setMetricValues(prev => ({
            ...prev,
            [metric.id]: latestValue * (metric.multiplier || 1)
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

  /**
   * Refresh the ROI cards.
   *
   * Two requests, made together, whatever the number of ROIs: the configuration
   * (which the DAQ server owns) and every integral in one batch. This used to be
   * one request per ROI, awaited one after another inside a nested loop, so ten
   * regions meant ten serialised round trips — and ten separate reads of the
   * same spectra — before a single card could update.
   */
  const updateROIData = async () => {
    try {
      const [config, integrals] = await Promise.all([
        getHistogramDashboardConfig(),
        getROIIntegrals(),
      ])

      const counts = new Map(
        integrals.map((result) => [roiKey(result.histogramId, result.roiId), result]),
      )
      const now = Date.now()
      const newRoiCards: ROICardData[] = []

      for (const histogram of config.histograms) {
        if (!histogram.visible || !histogram.rois?.length) continue

        for (const roi of histogram.rois) {
          if (!roi.enabled) continue

          const key = roiKey(histogram.id, roi.id)
          const integral = counts.get(key)?.net ?? 0

          // Counts per minute, from the change since the previous refresh.
          const previous = roiDataHistoryRef.current[key]
          let rate = previous?.rate ?? 0
          if (previous) {
            const minutes = (now - (previous.lastUpdateTime || now)) / 60000
            if (minutes > 0.0016 && previous.integral !== integral) {
              rate = Math.abs(integral - previous.integral) / minutes
            }
          }

          const measured: ROIMeasurement = {
            ...roi,
            integral,
            rate: Math.max(0, rate),
            lastUpdateTime: now,
          }
          roiDataHistoryRef.current[key] = measured

          newRoiCards.push({
            histogramId: histogram.id,
            histogramLabel: histogram.customLabel || histogram.label,
            customLabel: histogram.customLabel || '',
            boardId: histogram.boardId,
            channel: histogram.channel,
            roi: measured,
          })
        }
      }

      setRoiCards(newRoiCards)
    } catch (error) {
      console.error('Failed to update ROI data:', error)
    }
  }

  const updateBandwidthData = async () => {
    try {
      const fileBW = await getFileBandwidth()
      setFileBandwidth(fileBW)
    } catch (error) {
      console.error('Failed to update bandwidth data:', error)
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
      const [save, waves, currentStatus, currentConnected, statsStatus] = await Promise.all([
        getSaveData().catch(() => null),
        getWaveformStatusPerBoard().catch(() => null),
        getCurrentStatus().catch(() => null),
        getConnectedCurrent().catch(() => null),
        getStatsRunStatus().catch(() => null),
      ])
      if (save !== null && save !== undefined) {
        setDataSavingEnabled(Boolean(save))
        // Keep the Run control's copy in step too: Start posts it back, and a
        // stale "off" (left by a Tuner run, say) would start a run unsaved.
        onSaveDataChange?.(Boolean(save))
      }
      if (waves) setBoardWaveforms(waves)
      if (currentConnected !== null) setIsConnectedCurrent(Boolean(currentConnected))
      if (currentStatus) {
        // Two different things, and they were being confused:
        //   running   — per-run current logging, which only starts with a run
        //               that saves data. This is what the DAQ status row means.
        //   acquiring — the picoammeter itself is producing samples, which it
        //               does continuously once initialised. This is what the
        //               device card means by "reading".
        setCurrentAcquiring(Boolean(currentStatus.running))
        setCurrentSampling(Boolean(currentStatus.acquiring ?? currentStatus.thread_alive))
      }
      if (statsStatus) {
        setStatsCollecting(Boolean(statsStatus.collecting))
        setStatsCount(Number(statsStatus.enabled_paths_count ?? 0))
      }
    } catch (error) {
      console.error('Failed to update DAQ statuses:', error)
    }
  }

  // ── Run number editor ────────────────────────────────────────────────────
  // Only reachable while the DAQ is stopped: during a run the number shown is
  // the run being taken, and moving it would divorce the files already on disk
  // from the metadata still to be written.

  const openRunEditor = () => {
    if (isRunning) return
    const start = runNumber ?? 0
    setRunDraft(start)
    setRunDraftText(String(start))
    setRunSliderMin(Math.max(0, start - RUN_SLIDER_SPAN))
    setRunSliderMax(Math.max(RUN_SLIDER_SPAN, start + RUN_SLIDER_SPAN))
    setRunEditorOpen(true)
  }

  const applyRunDraft = (value: number) => {
    const clamped = Math.max(0, Math.floor(value))
    setRunDraft(clamped)
    setRunDraftText(String(clamped))
  }

  // A run can be started from another browser or from the Tuner. If that
  // happens while this dialog is open, close it rather than let someone commit
  // a run number under a live acquisition.
  useEffect(() => {
    if (isRunning) setRunEditorOpen(false)
  }, [isRunning])

  const commitRunNumber = async () => {
    const target = Math.max(0, Math.floor(runDraft))
    if (target === runNumber) { setRunEditorOpen(false); return }
    setSavingRunNumber(true)
    try {
      await setRunNumber(target)
      onRunNumberChange?.(target)
      setRunEditorOpen(false)
      toast({
        title: 'Run number set',
        description: `The next run will be run ${target}.`,
      })
    } catch (error) {
      console.error('Failed to set the run number:', error)
      const refusal = runGoingRefusal(error)
      toast({
        title: refusal ? 'A run is going' : 'Error',
        description: refusal ?? 'Could not set the run number.',
        variant: 'destructive',
      })
    } finally {
      setSavingRunNumber(false)
    }
  }

  const toggleDataSaving = async (checked: boolean) => {
    const previous = dataSavingEnabled
    setDataSavingEnabled(checked)   // optimistic: the switch must feel immediate
    try {
      await setSaveData(checked)
      onSaveDataChange?.(checked)
      useRunControlStore.getState().update({ saving: checked })
    } catch (error) {
      console.error('Failed to change data saving:', error)
      setDataSavingEnabled(previous)
      toast({
        title: 'Error',
        description: 'Could not change data saving.',
        variant: 'destructive',
      })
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
      toast({
        title: "Error",
        description: `Failed to change waveform status for board ${boardId}.`,
        variant: "destructive",
      })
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
          }
        } catch (error) {
          console.error(`Failed to fetch value for ${path.path}:`, error)
        }
      }
    } catch (error) {
      console.error('Failed to update stats values:', error)
    }
  }, [setCurrentValue])

  const updateLastRunDuration = async () => {
    try {
      const response = await getRunMetadataAll()
      if (response.data && response.data.length > 0) {
        // Pick the highest finished run rather than an end of the array: the
        // endpoint sorts by run number descending, so the last element is the
        // OLDEST run, and a run still in progress has no end_time yet.
        const previous = response.data
          .filter((run: any) => run.start_time && run.end_time)
          .reduce(
            (latest: any, run: any) =>
              latest === null || run.run_number > latest.run_number ? run : latest,
            null,
          )
        if (previous) {
          const startTime = new Date(previous.start_time)
          const endTime = new Date(previous.end_time)
          const durationSeconds = Math.round((endTime.getTime() - startTime.getTime()) / 1000)
          setLastRun({ number: previous.run_number, duration: durationSeconds })
        }
      }
    } catch (error) {
      console.error('Failed to fetch last run duration:', error)
    }
  }

  const enabledStatsPaths = paths.filter((path: any) => path.enabled)
  const hasMonitoringCards =
    (settings.showROIs && roiCards.length > 0) ||
    (settings.showMetrics && visibleMetrics.length > 0) ||
    (settings.showStats && enabledStatsPaths.length > 0)

  const showStatusPanel = settings.showStatus || hasMonitoringCards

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

    // Running and connected: Running. A FAIL during the run: error.
    // Stopped and connected: Ready. Not connected: error.
    const badge: { state: StatusState; label: string } = !isConnected
      ? { state: "error", label: "Disconnected" }
      : isRunning
        // The server reports only that the board set its FAIL flag, and in
        // how many data blocks — there is no failure type to decode.
        ? (!isOk ? { state: "error", label: "Board failure" } : { state: "running", label: "Running" })
        : { state: "ready", label: "Ready" }

    const waveformsOn = boardWaveforms[board.id] ?? false

    return (
      <Card
        key={`board-status-${board.id}`}
        data-board-fail={isRunning && !isOk ? 'true' : undefined}
        className={isRunning && !isOk ? 'ring-2 ring-destructive' : undefined}
      >
        <CardHeader className="flex flex-row items-start justify-between space-y-0 pb-2">
          <div className="flex flex-col min-w-0">
            <CardTitle className="text-sm font-semibold truncate">{boardLabel(board)}</CardTitle>
            {isRunning && boardRates[board.id] !== undefined && (
              <p className="text-xs text-muted-foreground tabular-nums" title="Events per second, all channels, last second">
                {formatHz(boardRates[board.id])}
              </p>
            )}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            {isConnected ? (
              <Wifi className="h-4 w-4 text-success" />
            ) : (
              <WifiOff className="h-4 w-4 text-destructive" />
            )}
            {isOk ? (
              <CheckCircle className="h-4 w-4 text-success" />
            ) : (
              <XCircle className="h-4 w-4 text-destructive" />
            )}
            <Cpu className="h-4 w-4 text-muted-foreground" />
          </div>
        </CardHeader>
        <CardContent className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <StatusBadge state={badge.state} label={badge.label} size="md" />
            {/* The next step, from where the failure is seen. */}
            {isRunning && !isOk && (
              <Link href="/troubleshoot" className="truncate text-xs font-medium text-destructive underline underline-offset-2">
                What to do
              </Link>
            )}
          </div>
          <p className="text-xs text-muted-foreground truncate">
            {/* A board of an added driver has no firmware or link to name: its driver instead. */}
            {(isGeneric(board) && board.driver_label
              ? [board.driver_label, `${board.chan} ch`]
              : [board.dpp, `${board.chan} ch`, board.link_type]).filter(Boolean).join(' · ')}
          </p>
          {/* Only where recording waveforms can be switched for this board. */}
          {hasWaveformSwitch(board) && (
          <div className="flex items-center justify-between border-t pt-2">
            <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <AudioWaveform className="h-3.5 w-3.5" />
              Waveforms
            </span>
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium w-6 text-right">
                {waveformsOn ? 'On' : 'Off'}
              </span>
              <Switch
                checked={waveformsOn}
                onCheckedChange={(checked) => handleBoardWaveformToggle(String(board.id), checked)}
                disabled={isRunning}
                aria-label={`Waveforms of ${boardLabel(board)}`}
              />
            </div>
          </div>
          )}
        </CardContent>
      </Card>
    )
  }

  // A board that failed during this run goes first, ahead of the run status:
  // on a phone it was the fourth card, below the fold.
  const boardFailedNow = (board: BoardInfo) => isRunning && Boolean(boardStatus[board.id]?.failed)
  const failedBoards = settings.showStatus ? boards.filter(boardFailedNow) : []
  const healthyBoards = boards.filter((b) => !boardFailedNow(b))
  const runBadge = useRunBadge({ boardFailed: failedBoards.length > 0 })
  const longRunNumber = !runBadge.tuning && runNumber !== null && String(runNumber).length >= 4
  const leftoverHere = runNumber !== null && leftoverRun?.run_number === runNumber
  const reusedUnsaved = runNumber !== null
    && (unsavedRun === runNumber || (leftoverHere && leftoverRun?.has_data === false))
  const leftoverUnfinished = !reusedUnsaved && leftoverHere

  return (
    <div className="h-full">
      {showStatusPanel && (
        <section className="h-full">
          <div className="relative mb-2">
            <div className="rounded-md border">
              <div className="flex items-center justify-between gap-2 p-4 pb-0">
                <h2 className="text-sm font-semibold">System status</h2>
                <div className="flex items-center gap-1">
                  {/* Discovering and adding boards lives on /board; this is the
                      way there from where the boards are shown. */}
                  <Button asChild variant="ghost" size="sm" className="-my-2 h-8 gap-1.5 px-2 text-xs">
                    <Link href="/board">
                      <Plus className="h-3.5 w-3.5" />
                      <span className="max-sm:sr-only">Add / discover boards</span>
                      <span className="sm:hidden">Boards</span>
                    </Link>
                  </Button>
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
              {/* Phones, folded: one line per thing that matters, and any board
                  that failed this run as its full card. */}
              {!phoneCardsOpen && (
                <div className="grid gap-3 p-4 pt-3 md:hidden">
                  {failedBoards.map(renderBoardCard)}
                  <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 text-sm">
                    <dt className="self-center text-muted-foreground">
                      <Label htmlFor="save-data-switch-phone">Save to disk</Label>
                    </dt>
                    <dd className={cn('flex items-center justify-end gap-2 font-semibold', !dataSavingEnabled && 'text-destructive')}>
                      {dataSavingEnabled ? 'On' : 'Off: nothing is written'}
                      <Switch
                        id="save-data-switch-phone"
                        aria-label="Save to disk"
                        checked={dataSavingEnabled}
                        onCheckedChange={toggleDataSaving}
                        disabled={isRunning}
                      />
                    </dd>
                    {/* Each board on its line, with its state and, during a
                        run, its rate: "2 connected" said nothing of either. */}
                    {!boardsLoaded || boards.length === 0 ? (
                      <>
                        <dt className="text-muted-foreground">Boards</dt>
                        <dd className="text-right font-semibold">{!boardsLoaded ? '…' : 'None configured'}</dd>
                      </>
                    ) : boards.map((b) => {
                      const connected = boardConnectivity[b.id]?.connected ?? false
                      const failed = isRunning && Boolean(boardStatus[b.id]?.failed)
                      const rate = boardRates[b.id]
                      return (
                        <Fragment key={`phone-board-${b.id}`}>
                          <dt className="truncate text-muted-foreground">{boardLabel(b)}</dt>
                          <dd className={cn('text-right font-semibold tabular-nums', (!connected || failed) && 'text-destructive')}>
                            {!connected ? 'Disconnected'
                              : failed ? 'Board failure'
                              : isRunning ? (rate !== undefined ? formatHz(rate) : 'Running') : 'Ready'}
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
                    {currentEnabled && currentModuleType !== null && PICOAMMETER_MODULES.has(currentModuleType) && (
                      <>
                        <dt className="text-muted-foreground">{currentModuleName}</dt>
                        <dd className={cn('text-right font-semibold', !isConnectedCurrent && 'text-destructive')}>
                          {isConnectedCurrent ? (currentSampling ? 'Reading' : 'Not sampling') : 'Disconnected'}
                        </dd>
                      </>
                    )}
                    <dt className="text-muted-foreground">File bandwidth</dt>
                    <dd className="text-right font-semibold tabular-nums">
                      {fileBandwidth < 0.1
                        ? `${(fileBandwidth * 1024).toFixed(2)} kB/s`
                        : `${fileBandwidth.toFixed(2)} MB/s`}
                    </dd>
                  </dl>
                </div>
              )}
              {/* Below 1280 px (phones and tablets): no inner scroller and no
                  fixed row height, so every card — and any board FAIL — is on
                  the page. On desktop the viewport fits whole grid rows. */}
              <ScrollArea
                className={cn(
                  '[--status-card-row:13rem] [--status-card-gap:1.5rem] [--status-card-inset:1rem]',
                  !phoneCardsOpen && 'max-md:hidden',
                )}
                viewportClassName={cn(
                  'xl:max-h-[var(--status-panel-height)] xl:snap-y xl:snap-mandatory xl:scroll-py-[var(--status-card-inset)]',
                  'motion-safe:xl:transition-[max-height] motion-safe:xl:duration-150 motion-safe:xl:ease-out',
                )}
                style={{
                  '--status-panel-height': `calc(${displayedStatusPanelRows} * var(--status-card-row) + ${displayedStatusPanelRows - 1} * var(--status-card-gap) + 2 * var(--status-card-inset))`,
                } as CSSProperties}
              >
                <div ref={statusGridRef} className="relative grid grid-cols-1 gap-3 p-4 pb-5 sm:grid-cols-2 xl:auto-rows-[var(--status-card-row)] xl:grid-cols-[repeat(auto-fit,minmax(16rem,1fr))] xl:gap-[var(--status-card-gap)] xl:p-[var(--status-card-inset)] xl:[&>*]:h-full xl:[&>*]:overflow-hidden xl:[&>*]:snap-start">
        {failedBoards.map(renderBoardCard)}

        {/* Run Status Card */}
        {settings.showStatus && (
          <Card>
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
              <div className="flex items-center gap-2">
                <CardTitle className="text-sm font-semibold">
                  Run status
                </CardTitle>
              </div>
              {/* Whether this run is recorded: full size and labelled (it was
                  scaled to 29 x 16 px). In the header, so the fixed-height card
                  body keeps room for the bandwidth line. */}
              <div className="flex items-center gap-2" title={isRunning
                  ? "Data saving cannot be changed while a run is going"
                  : dataSavingEnabled
                    ? "Data is being written to disk"
                    : "Nothing will be written to disk"}>
                {/* Off is said in red: a run taken like this is not recorded. */}
                <Label
                  htmlFor="save-data-switch"
                  className={cn("text-xs", dataSavingEnabled
                    ? "font-medium text-muted-foreground"
                    : "flex items-center gap-1 font-semibold text-destructive")}
                >
                  {dataSavingEnabled ? 'Save to disk' : <><XCircle className="h-3.5 w-3.5" aria-hidden="true" />Not saving</>}
                </Label>
                <Switch
                  id="save-data-switch"
                  aria-label="Save to disk"
                  checked={dataSavingEnabled}
                  onCheckedChange={toggleDataSaving}
                  disabled={isRunning}
                />
              </div>
            </CardHeader>
            <CardContent>
              {/* While a run is live the number is the run being taken and is
                  read only. Stopped, the same number is the run that WILL be
                  taken next, so it says so and can be clicked to change it. */}
              {/* A run number of four digits or more takes the smaller size: in
                  a 16 rem card the badge then wraps onto a line that still fits
                  the fixed card height. */}
              <div className={cn('flex flex-wrap items-center gap-x-2 gap-y-1 font-bold', longRunNumber ? 'text-xl' : 'text-2xl')}>
                {runBadge.tuning ? (
                  // A Tuner acquisition has no run number and no Logbook entry.
                  <span>Tuner session</span>
                ) : runNumber !== null && (
                  isRunning ? (
                    // The run being taken, one click from its Logbook page.
                    <Link
                      href={runHref(runNumber)}
                      className="rounded-sm underline-offset-4 hover:underline"
                      title={`Open run ${runNumber} in the Logbook`}
                    >
                      Run {runNumber}
                    </Link>
                  ) : (
                    <button
                      type="button"
                      onClick={() => runEditorOpen ? setRunEditorOpen(false) : openRunEditor()}
                      title="Click to change the run number"
                      className="group inline-flex items-baseline gap-1.5 rounded-sm hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      {/* Stopped, the number is the run to come: "Run 4 ·
                          Stopped" read as if run 4 had been taken. */}
                      <span>Next: run {runNumber}</span>
                      <Pencil className="h-3.5 w-3.5 self-center opacity-40 transition-opacity group-hover:opacity-100" />
                    </button>
                  )
                )}
                {/* The header's rule (hooks/use-run-badge.ts): a board FAIL wins
                    over "Running", and a Tuner acquisition is not a production run. */}
                <StatusBadge state={runBadge.state} label={runBadge.label} title={runBadge.title} size={longRunNumber ? 'sm' : 'md'} />
              </div>
              {/* Unsaved, a run keeps its number for the next one (by design):
                  said here so a reused number is not a surprise. */}
              <div className="mt-1.5 flex items-center justify-between gap-2">
              <p
                className="min-w-0 truncate text-xs text-muted-foreground"
                title={isRunning && !runBadge.tuning && !dataSavingEnabled
                  ? 'Save to disk is off: nothing of this run is written, and the next run gets the same number'
                  : !isRunning && reusedUnsaved
                    ? `Run ${runNumber} was taken with Save to disk off: nothing was written, so the next run is run ${runNumber} again`
                  : !isRunning && leftoverUnfinished
                    ? `Run ${runNumber} started but never stopped properly (the server went down?): Start asks before overwriting it`
                    : undefined}
              >
                {isRunning
                  ? <>
                      running {formatElapsed(timer)}
                      {!runBadge.tuning && !dataSavingEnabled && (
                        <span className="font-semibold text-destructive"> · not saved</span>
                      )}
                    </>
                  : reusedUnsaved
                    ? <>
                        <span className="font-semibold text-destructive">run {runNumber} not saved</span>
                        {' · number reused'}
                      </>
                  : leftoverUnfinished
                    ? <>
                        <Link href={runHref(runNumber)} className="font-semibold text-warning underline underline-offset-2">
                          run {runNumber} never stopped
                        </Link>
                      </>
                  : lastRun !== null
                    ? <>
                        <Link href={runHref(lastRun.number)} className="underline underline-offset-2 hover:text-foreground">
                          last run ({lastRun.number})
                        </Link>
                        {`: ${lastRun.duration}s`}
                      </>
                    : 'no finished run yet'}
              </p>
              {/* A note for this run's Logbook entry, from where the run is
                  watched (a Tuner session or an unsaved run has no entry). On
                  this line: beside the run number it wrapped in a narrow card. */}
              {isRunning && !runBadge.tuning && dataSavingEnabled && (
                <QuickNoteButton runNumber={runNumber} className="h-7 shrink-0 px-2 text-xs" />
              )}
              </div>

              <div className="mt-2 flex items-center justify-between border-t pt-2 text-sm">
                <span className="flex items-center gap-1.5 text-muted-foreground">
                  <HardDrive className="h-3.5 w-3.5" />
                  File bandwidth
                </span>
                <span className="font-semibold">
                  {fileBandwidth < 0.1
                    ? `${(fileBandwidth * 1024).toFixed(2)} kB/s`
                    : `${fileBandwidth.toFixed(2)} MB/s`}
                </span>
              </div>

              {/* A dialog rather than an inline panel: the status cards have a
                  fixed height and hide their overflow, so anything unfolded in
                  place would be clipped. */}
              <Dialog
                open={runEditorOpen}
                onOpenChange={(open) => open ? openRunEditor() : setRunEditorOpen(false)}
              >
                <DialogContent className="sm:max-w-md">
                  <DialogHeader>
                    <DialogTitle>Next run</DialogTitle>
                    <DialogDescription>
                      Sets the number the next run will be given. It can only be
                      changed while the DAQ is stopped.
                    </DialogDescription>
                  </DialogHeader>

                  <div className="space-y-5 py-2">
                    <div className="space-y-2">
                      <div className="flex items-center justify-between">
                        <Label htmlFor="run-number-draft">Run number</Label>
                        <span className="text-2xl font-bold tabular-nums">{runDraft}</span>
                      </div>
                      <div className="flex items-center gap-3">
                        <Slider
                          className="flex-1"
                          value={[runDraft]}
                          min={runSliderMin}
                          max={runSliderMax}
                          step={1}
                          onValueChange={([v]) => applyRunDraft(v)}
                        />
                        <Input
                          id="run-number-draft"
                          type="number"
                          min={0}
                          className="h-9 w-24"
                          value={runDraftText}
                          onChange={(e) => {
                            setRunDraftText(e.target.value)
                            const parsed = parseInt(e.target.value, 10)
                            if (!isNaN(parsed) && parsed >= 0) setRunDraft(parsed)
                          }}
                          onBlur={() => applyRunDraft(runDraft)}
                        />
                      </div>
                      <p className="text-xs text-muted-foreground">
                        The slider covers ±{RUN_SLIDER_SPAN} runs; type any number in the box.
                      </p>
                    </div>

                    {/* The toggle itself lives on the card. Repeated here it
                        would be a second control for one setting; what belongs
                        here is what it means for the number above. */}
                    <p className="border-t pt-4 text-xs text-muted-foreground">
                      <Save className="mr-1 inline h-3 w-3 align-[-2px]" />
                      {dataSavingEnabled
                        ? 'Data saving is on: files are written and this number advances after each run.'
                        : 'Data saving is off: nothing is written and this number stays where it is.'}
                    </p>
                  </div>

                  <DialogFooter>
                    <Button variant="ghost" onClick={() => setRunEditorOpen(false)}>
                      Cancel
                    </Button>
                    <Button onClick={commitRunNumber} disabled={savingRunNumber}>
                      {savingRunNumber ? 'Setting…' : 'Set run number'}
                    </Button>
                  </DialogFooter>
                </DialogContent>
              </Dialog>
            </CardContent>
          </Card>
        )}

        {/* DAQ Status Card — data saving / waveforms */}
        {settings.showStatus && (() => {
          const okIcon = <CheckCircle className="h-3.5 w-3.5 text-success" />
          // Off is a setting, not a fault: neutral, never red.
          const offIcon = <MinusCircle className="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />

          // Waveforms are configured per-board; summarise how many are active.
          const waveformBoardCount = Object.values(boardWaveforms).filter(Boolean).length
          const anyWaveforms = waveformBoardCount > 0

          return (
            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-sm font-semibold">DAQ status</CardTitle>
                <Server className="h-4 w-4 text-muted-foreground" />
              </CardHeader>
              <CardContent>
                <div className="space-y-1.5 text-sm">
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 text-muted-foreground">
                      <Save className="h-3.5 w-3.5" />
                      Save to disk
                    </span>
                    {/* Saving off is the one "off" that loses data: red, not neutral. */}
                    <span className={cn("flex items-center gap-1 font-semibold", !dataSavingEnabled && "text-destructive")}>
                      {dataSavingEnabled ? 'On' : 'Off'}
                      {dataSavingEnabled ? okIcon : <XCircle className="h-3.5 w-3.5 text-destructive" aria-hidden="true" />}
                    </span>
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 text-muted-foreground">
                      <AudioWaveform className="h-3.5 w-3.5" />
                      Waveforms
                    </span>
                    <span className="flex items-center gap-1 font-semibold">
                      {boards.length > 0 && anyWaveforms ? `${waveformBoardCount} of ${boards.length} boards` : 'Off'}
                      {anyWaveforms ? okIcon : offIcon}
                    </span>
                  </div>
                  {/* These two are the per-run files (current log, stats.csv),
                      not the devices: the picoammeter card next to this one
                      can say "reading" while nothing is written. */}
                  <div className="flex items-center justify-between"
                       title="Whether the beam current is being written to this run's directory">
                    <span className="flex items-center gap-1.5 whitespace-nowrap text-muted-foreground">
                      <BatteryCharging className="h-3.5 w-3.5" />
                      Current to file
                    </span>
                    <span className="flex items-center gap-1 font-semibold">
                      {!currentEnabled ? 'Disabled' : currentAcquiring ? 'Writing' : 'Off'}
                      {currentEnabled && (currentAcquiring ? okIcon : offIcon)}
                    </span>
                  </div>
                  <div className="flex items-center justify-between"
                       title="Whether the monitored metrics are being written to this run's stats.csv">
                    <span className="flex items-center gap-1.5 whitespace-nowrap text-muted-foreground">
                      <Activity className="h-3.5 w-3.5" />
                      Stats to file
                    </span>
                    <span className="flex items-center gap-1 font-semibold">
                      {statsCollecting ? (statsCount > 0 ? `Writing (${statsCount})` : 'Writing') : 'Off'}
                      {statsCollecting ? okIcon : offIcon}
                    </span>
                  </div>
                </div>
              </CardContent>
            </Card>
          )
        })()}


        {/* Picoammeter card — the settings that change how the reading behaves,
            so a number that looks wrong can be explained without opening
            Settings: which input is integrated, the range, and how much
            averaging sits between the beam and the value on screen.

            Only for an actual picoammeter. When the current is read from a
            monitored Graphite metric there is no device here to describe, and
            the card was showing that case as a TetrAMM. */}
        {settings.showStatus && currentEnabled
          && currentModuleType !== null
          && PICOAMMETER_MODULES.has(currentModuleType) && (() => {
          const deviceSettings = currentModuleInfo?.settings ?? {}
          const isTetramm = currentModuleType === 'tetramm'
          // Two rows only — where the device is, and the setting that decides
          // how the reading behaves. Everything else is one click away in
          // Settings, and a card taller than its neighbours breaks the grid.
          const rows: [string, string][] = isTetramm
            ? [
                ['Address', `${currentModuleInfo?.ip ?? ipCurrent}:${currentModuleInfo?.port ?? portCurrent}`],
                ['Range', deviceSettings.RNG || 'AUTO'],
              ]
            : [
                // The RBD is on a serial port; it has no IP.
                ['Port', String(currentModuleInfo?.port ?? 'not set')],
                // R0 is the RBD's autorange code; R1…R7 are fixed ranges.
                ['Range', deviceSettings.range === 'R0'
                  ? 'AUTO'
                  : (deviceSettings.range || 'AUTO')],
              ]

          return (
            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-sm font-semibold">{currentModuleName}</CardTitle>
                <BatteryCharging className="h-4 w-4 text-muted-foreground" />
              </CardHeader>
              <CardContent>
                <div className="flex items-baseline gap-2">
                  <span className={`text-2xl font-bold ${
                    isConnectedCurrent ? '' : 'text-destructive'}`}>
                    {isConnectedCurrent ? 'Connected' : 'Disconnected'}
                  </span>
                  {isConnectedCurrent && (
                    <span className={`text-xs ${
                      currentSampling ? 'text-success' : 'text-warning'}`}>
                      {currentSampling ? 'reading' : 'not sampling'}
                    </span>
                  )}
                </div>

                {/* The label takes only its own width, so host:port fits in
                    full; on a card too narrow for it, it wraps rather than
                    losing the port to an ellipsis. */}
                <dl className="mt-3 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 border-t pt-2 text-xs">
                  {rows.map(([label, value]) => (
                    <div key={label} className="contents">
                      <dt className="text-muted-foreground">{label}</dt>
                      <dd className="break-all text-right font-medium" title={value}>{value}</dd>
                    </div>
                  ))}
                </dl>
              </CardContent>
            </Card>
          )
        })()}

        {/* Board Status Cards. Failed boards were placed first (above). */}
        {settings.showStatus && healthyBoards.map(renderBoardCard)}

        {/* No boards yet: say so where they would be, with the way to add one. */}
        {settings.showStatus && boardsLoaded && boards.length === 0 && (
          <Card className="border-dashed">
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-semibold">No boards</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-xs text-muted-foreground">
                No digitizer is configured, so a run has nothing to read.
              </p>
              <Button asChild size="sm" variant="outline">
                <Link href="/board">
                  <Plus className="mr-1.5 h-4 w-4" />
                  Discover and add boards
                </Link>
              </Button>
            </CardContent>
          </Card>
        )}

        {/* ROI Cards */}
        {settings.showROIs &&
          roiCards.map((cardData) => (
            <Card key={`${cardData.histogramId}_${cardData.roi.id}`}>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <div className="flex flex-col min-w-0">
                  <CardTitle className="text-sm font-semibold truncate">
                    {cardData.customLabel || channelLabel(boards.find((b) => String(b.id) === String(cardData.boardId)), cardData.channel, cardData.boardId)}
                  </CardTitle>
                  <p
                    className="text-xs font-medium truncate flex items-center gap-1.5"
                    style={{ color: cardData.roi.color }}
                  >
                    <span
                      className="inline-block h-2 w-2 rounded-sm shrink-0"
                      style={{ backgroundColor: cardData.roi.color }}
                    />
                    {cardData.roi.name}
                  </p>
                </div>
                <BarChart className="h-4 w-4 text-muted-foreground shrink-0" />
              </CardHeader>
              <CardContent>
                {/* The number alone ("9724") did not say what it counts. The
                    rate is the run average: the integral over the run's time. */}
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <span className="text-2xl font-bold tabular-nums">{Math.round(cardData.roi.integral).toLocaleString("en-US")}</span>
                  <span className="text-xs text-muted-foreground">
                    {isRunning ? 'counts since run start' : 'counts, last run'}
                  </span>
                </div>
                {isRunning && timer > 0 && (
                  <p className="text-xs text-muted-foreground tabular-nums">
                    {(cardData.roi.integral / timer).toFixed(cardData.roi.integral / timer < 10 ? 2 : 1)} counts/s, run average
                  </p>
                )}
                <p className="text-xs text-muted-foreground">
                  Range: {Number(cardData.roi.low).toLocaleString(undefined, { maximumFractionDigits: 2 })} – {Number(cardData.roi.high).toLocaleString(undefined, { maximumFractionDigits: 2 })}
                </p>
              </CardContent>
            </Card>
          ))
        }

        {/* Custom Metrics Cards */}
        {settings.showMetrics && visibleMetrics.map(metric => (
          <Card key={metric.id}>
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
              <CardTitle className="text-sm font-semibold">
                {metric.metricName.split('_').map(word =>
                  word.charAt(0).toUpperCase() + word.slice(1)
                ).join(' ')}
              </CardTitle>
              <Activity className="h-4 w-4 text-muted-foreground" />
            </CardHeader>
            <CardContent>
              <div className="text-2xl font-bold">
                {metricValues[metric.id] !== undefined
                  ? formatReading(Number(metricValues[metric.id]))
                  : 'Loading...'} {metric.unit && displayUnit(metric.unit)}
              </div>
              <p className="text-xs text-muted-foreground">
                Last updated: {formatTime(new Date())}
              </p>
            </CardContent>
          </Card>
        ))}

        {/* Stats/Graphite Metric Cards */}
        {settings.showStats &&
          enabledStatsPaths.map((path: any) => (
            <Card key={path.path}>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-sm font-semibold">
                  {path.alias}
                </CardTitle>
                <Activity className="h-4 w-4 text-muted-foreground" />
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold">
                  {currentValues[path.path]?.value !== undefined && currentValues[path.path]?.value !== null
                    ? <>
                        {formatReading(Number(currentValues[path.path].value))}
                        {path.unit && (
                          <span className="ml-1 text-base font-semibold text-muted-foreground">
                            {displayUnit(path.unit)}
                          </span>
                        )}
                      </>
                    : 'N/A'}
                </div>
                <p className="text-xs text-muted-foreground">
                  {currentValues[path.path]?.timestamp
                    ? formatTime(currentValues[path.path].timestamp!)
                    : 'No data'}
                </p>
              </CardContent>
            </Card>
          ))
        }
                </div>
              </ScrollArea>
            </div>
            <button
              type="button"
              role="separator"
              aria-label={hiddenStatusCards > 0
                ? `Resize overview status cards (${hiddenStatusCards} more below)`
                : 'Resize overview status cards'}
              aria-orientation="horizontal"
              aria-valuemin={minimumStatusPanelRows}
              aria-valuemax={MAX_STATUS_PANEL_ROWS}
              aria-valuenow={displayedStatusPanelRows}
              title="Drag to show one card row less or more. Use ↑ and ↓ with the keyboard."
              onPointerDown={handleStatusResizeStart}
              onPointerMove={handleStatusResizeMove}
              onPointerUp={handleStatusResizeEnd}
              onPointerCancel={handleStatusResizeEnd}
              onLostPointerCapture={handleStatusResizeEnd}
              onKeyDown={handleStatusResizeKey}
              className={`absolute -bottom-3 left-1/2 z-10 hidden h-6 min-w-16 gap-1 px-2 xl:flex -translate-x-1/2 touch-none items-center justify-center rounded-full border bg-background shadow-sm transition-colors hover:border-primary/50 hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                isResizingStatusPanel ? 'cursor-grabbing border-primary bg-muted' : 'cursor-row-resize'
              }`}
            >
              <GripHorizontal className="h-4 w-4 text-muted-foreground" />
              {hiddenStatusCards > 0 && (
                <span className="whitespace-nowrap text-xs font-medium text-muted-foreground" aria-hidden="true">
                  +{hiddenStatusCards} card{hiddenStatusCards === 1 ? '' : 's'}
                </span>
              )}
            </button>
          </div>
        </section>
      )}
    </div>
  )
}
