'use client'

import { useRunStatus } from '@/hooks/use-run-status'
import React, { useState, useEffect, useRef, useCallback } from 'react'
import { hasPage, isCaen, offersWaveforms } from '@/lib/daq-drivers'
import { useAccount } from '@/hooks/use-account'
import { getBoardsWithDrivers, getExperimentStats, getWaveform1, getWaveform2, getProbe1, getProbe2, getBoardSettings, setSetting, readViewCache, writeViewCache, type WaveformKind } from '@/lib/api'
import { pickChannel } from '@/components/tuner/use-channel-rates'
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Pause, Play } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useToast } from "@/components/ui/use-toast"
import { loadJSROOT } from '@/lib/load-jsroot'
import { useVisualizationStore } from '@/store/visualization-settings-store'
import { useJsrootTheme } from '@/lib/jsroot-theme'
import { plotHex, seriesOption } from '@/lib/jsroot-style'
import { boardTiming, timingKnown } from '@/components/tuner/units'
import { boardLabel } from '@/lib/board-label'
import { formatHz } from '@/lib/format-rate'
import { frozenAge } from '@/lib/hardware-views'

type BoardData = {
  id: string;
  name: string;
  vme: string;
  link_type: string;
  link_num: string;
  dpp: string;
  chan: string;
  vendor?: string;   // 'sis3316': raw ADC samples, no CAEN probes or trace registers
  // The board's driver, from /daq/boards: only a CAEN board has probes and trace registers.
  driver?: string;
  pages?: string[];
  generic?: boolean;
  capabilities?: import('@/lib/api').DaqCapabilities | null;
}

const KIND_LABELS: Record<WaveformKind, string> = {
  any: "Latest", good: "Clean", pileup: "Pile-up", saturated: "Saturated",
}
const KIND_STORAGE_KEY = 'waveform-event-kind'

// The site's one rate format (lib/format-rate.ts).
const rateText = formatHz

interface RegisterData {
  name: string
  value_dec: number
  value_hex: string
  channel: number
  address: string
}

interface BoardSettings {
  [reg_name: string]: RegisterData
}

interface WaveformConfig {
  dualTrace: boolean
  trace1Type: string
  trace2Type: string
  digitalProbe: number
}

// Trace type options for different board types
const PHA_TRACE1_OPTIONS = [
  { value: 0, label: "Input" },
  { value: 1, label: "RC-CR" },
  { value: 2, label: "RC-CR2" },
  { value: 3, label: "Trapezoid" }
]

const PHA_TRACE2_OPTIONS = [
  { value: 0, label: "Input" },
  { value: 1, label: "Threshold" },
  { value: 2, label: "Trapezoid - Baseline" },
  { value: 3, label: "Baseline" }
]

const PSD_TRACE1_OPTIONS = [
  { value: 0, label: "Input" },
  { value: 1, label: "CFD" },
  { value: 2, label: "Input" },
  { value: 3, label: "Reserved" }
]

const PSD_TRACE2_OPTIONS = [
  { value: 0, label: "Baseline" },
  { value: 1, label: "Baseline" },
  { value: 2, label: "CFD" },
  { value: 3, label: "Reserved" }
]

const DIGITAL_PROBE_OPTIONS = [
  { value: 0,  label: "Peaking" },
  { value: 1,  label: "RC-CR2 Crossing" },
  { value: 3,  label: "Pile-up" },
  { value: 6,  label: "Baseline Freeze" },
  { value: 7,  label: "Trigger Hold-Off" },
  { value: 10, label: "RC-CR Crossing" },
]

export default function WaveformDashboard() {
  const [boards, setBoards] = useState<BoardData[]>([])
  // From the app's shared run-status poller (hooks/use-run-status.ts).
  const isRunning = useRunStatus((s) => s.isRunning)
  const runNumber = useRunStatus((s) => s.runNumber)
  const [jsrootLoaded, setJsrootLoaded] = useState(false)
  // Plots follow the light/dark theme like the rest of the page.
  useJsrootTheme(jsrootLoaded)
  const [updateTrigger, setUpdateTrigger] = useState(0)
  const [selectedWaveform, setSelectedWaveform] = useState<{[boardId: string]: number}>({})
  // Saved to the server only once somebody picks a trace: opening the page writes nothing.
  const userPickedRef = useRef(false)
  // Boards whose running run records two traces (the server marks them "_dual"):
  // trace 2 stays on offer when Dual trace is unticked for the next run.
  const [recordsDual, setRecordsDual] = useState<Record<string, boolean>>({})
  const [boardSettings, setBoardSettings] = useState<{[boardId: string]: BoardSettings}>({})
  const [waveformConfigs, setWaveformConfigs] = useState<{[boardId: string]: WaveformConfig}>({})
  // Read by the drawing pass (dual trace halves the sample rate) without
  // making it a dependency that restarts the refresh.
  const waveformConfigsRef = useRef(waveformConfigs)
  useEffect(() => { waveformConfigsRef.current = waveformConfigs }, [waveformConfigs])
  const histogramRefs = useRef<{[key: string]: HTMLDivElement | null}>({})
  const { toast } = useToast()
  // Viewers look; the board settings (dual trace, traces, probe) are not theirs.
  // Only a known viewer is held back: while the account is still being
  // read (or could not be), an operator's controls stay usable and the
  // server refuses what is not allowed.
  const canOperate = useAccount().role !== 'viewer'
  const initialFetchDone = useRef(false)
  const { settings, updateBoardChannelSelection, hydrateFromServer, hydrated } = useVisualizationStore()
  const storeReady = hydrated
  const waveConfigSaveTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const waveConfigLoadedRef = useRef(false)
  const waveConfigSavedRef = useRef<string | null>(null)
  // Which event's trace to show, remembered in this browser only.
  const [eventKind, setEventKind] = useState<WaveformKind>(() => {
    try {
      const v = typeof window !== 'undefined' ? window.localStorage.getItem(KIND_STORAGE_KEY) : null
      return (v && v in KIND_LABELS ? v : 'any') as WaveformKind
    } catch { return 'any' }
  })
  useEffect(() => {
    try { window.localStorage.setItem(KIND_STORAGE_KEY, eventKind) } catch { /* private mode */ }
  }, [eventKind])
  // Frozen: keep the traces on screen to look at them.
  const [frozen, setFrozen] = useState(false)
  const frozenRef = useRef(false)
  useEffect(() => { frozenRef.current = frozen }, [frozen])
  // When a trace was last drawn: nothing to freeze before the first one, and
  // frozen traces carry their age (a frozen plot must not pass for a live one).
  const lastDrawRef = useRef<number | null>(null)
  const [hasTrace, setHasTrace] = useState(false)
  const [frozenAt, setFrozenAt] = useState<number | null>(null)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!frozen) return
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [frozen])
  const toggleFreeze = () => {
    if (frozen) { setFrozen(false); setFrozenAt(null); return }
    setFrozenAt(lastDrawRef.current ?? Date.now())
    setNow(Date.now())
    setFrozen(true)
  }
  const frozenLabel = frozen && frozenAt !== null ? `Frozen, ${frozenAge(frozenAt, now)} old` : null
  // Per-plot problems, shown on the plot rather than as a toast per channel per tick.
  const [plotErrors, setPlotErrors] = useState<{ [histoId: string]: string }>({})
  // Why a plot is empty (the server's reason), per plot.
  const [plotNotes, setPlotNotes] = useState<{ [histoId: string]: string }>({})
  const [runStats, setRunStats] = useState<unknown>(null)
  useEffect(() => {
    if (!isRunning) { setRunStats(null); return }
    let alive = true
    const poll = () => getExperimentStats().then((s) => { if (alive) setRunStats(s) }).catch(() => {})
    poll()
    const id = setInterval(poll, 2000)
    return () => { alive = false; clearInterval(id) }
  }, [isRunning])

  useEffect(() => {
    hydrateFromServer()
  }, [hydrateFromServer])

  // Load per-board waveform 1/2 selection from server (cross-device sync)
  useEffect(() => {
    let cancelled = false
    readViewCache<{ selectedWaveform?: Record<string, unknown> }>('wave-config')
      .then(data => {
        if (cancelled) return
        if (data?.selectedWaveform) {
          setSelectedWaveform(prev => {
            const next = { ...prev, ...(data.selectedWaveform as typeof prev) }
            // What the server holds: not written back just for having been read.
            waveConfigSavedRef.current = JSON.stringify(next)
            return next
          })
        }
        waveConfigLoadedRef.current = true
      })
      .catch(err => {
        console.error('Failed to load wave-config from server:', err)
        waveConfigLoadedRef.current = true
      })
    return () => { cancelled = true }
  }, [])

  // Persist selectedWaveform to server whenever it changes (debounced)
  useEffect(() => {
    if (!waveConfigLoadedRef.current || !userPickedRef.current) return
    // A viewer's choice stays on this page (the shared one is not theirs).
    if (!canOperate) return
    const text = JSON.stringify(selectedWaveform)
    if (text === waveConfigSavedRef.current) return
    if (waveConfigSaveTimeoutRef.current) clearTimeout(waveConfigSaveTimeoutRef.current)
    waveConfigSaveTimeoutRef.current = setTimeout(() => {
      // A viewer may not save it (403): the choice then stays on this page.
      waveConfigSavedRef.current = text
      writeViewCache('wave-config', { selectedWaveform })
        .catch(err => { if (err?.response?.status !== 403) console.error('Failed to persist wave-config:', err) })
    }, 400)
    return () => {
      if (waveConfigSaveTimeoutRef.current) clearTimeout(waveConfigSaveTimeoutRef.current)
    }
  }, [selectedWaveform])

  useEffect(() => {
    fetchBoardConfiguration()

    loadJSROOT()
      .then(() => {
        setJsrootLoaded(true)
        setTimeout(initializeBlankHistograms, 0)
      })
      .catch((error) => {
        console.error('Failed to load JSROOT:', error)
        toast({
          title: "Plotting library not loaded",
          variant: "destructive",
        })
      })

  }, [])

  useEffect(() => {
    if (jsrootLoaded && boards.length > 0) {
      if (!initialFetchDone.current) {
        initialFetchDone.current = true
        updateHistograms()
      }
    }
  }, [jsrootLoaded, boards])

  useEffect(() => {
    if (jsrootLoaded) {
      const updateInterval = setInterval(() => {
        if (!frozenRef.current) setUpdateTrigger(prev => prev + 1)
      }, 2000)
      return () => clearInterval(updateInterval)
    }
  }, [jsrootLoaded])

  const fetchBoardConfiguration = async () => {
    try {
      // A board whose driver records no waveforms has nothing to show here.
      const all = await getBoardsWithDrivers()
      const response = { data: (all.data as unknown as BoardData[]).filter((board) => offersWaveforms(board)) }
      setBoards(response.data)

      // Initialize waveform selection for each board, preserving any loaded values
      setSelectedWaveform(prev => {
        const next: {[boardId: string]: number} = { ...prev }
        response.data.forEach((board: BoardData) => {
          if (next[board.id] === undefined) next[board.id] = 1
        })
        return next
      })

      // Fetch board settings for waveform configuration
      await fetchAllBoardSettings(response.data)
    } catch (error) {
      console.error('Failed to fetch board configuration:', error)
      toast({
        title: "Could not read the board list",
        variant: "destructive",
      })
    }
  }

  const fetchAllBoardSettings = async (boardList: BoardData[]) => {
    // CAEN register settings drive the trace/probe controls; an SIS3316 or a
    // board of an added driver has none.
    const settingsPromises = boardList.map(async (board) => {
      if (!isCaen(board)) return { boardId: board.id, settings: {} }
      try {
        const settings = await getBoardSettings(board.id)
        return { boardId: board.id, settings }
      } catch (error) {
        console.error(`Failed to fetch settings for board ${board.id}:`, error)
        return { boardId: board.id, settings: {} }
      }
    })

    const results = await Promise.all(settingsPromises)
    const newBoardSettings: {[boardId: string]: BoardSettings} = {}
    const newWaveformConfigs: {[boardId: string]: WaveformConfig} = {}

    results.forEach(({ boardId, settings }) => {
      newBoardSettings[boardId] = settings
      newWaveformConfigs[boardId] = parseWaveformConfig(settings)
    })

    setBoardSettings(newBoardSettings)
    setWaveformConfigs(newWaveformConfigs)
  }

  const parseWaveformConfig = (settings: BoardSettings): WaveformConfig => {
    // Look for "Board Configuration" register
    const boardConfigReg = Object.values(settings).find(
      (reg): reg is RegisterData => (reg as RegisterData).name?.includes("Board Configuration")
    )

    if (!boardConfigReg) {
      return {
        dualTrace: false,
        trace1Type: "Input",
        trace2Type: "Input",
        digitalProbe: 0
      }
    }

    const value = boardConfigReg.value_dec
    const dualTrace = (value & (1 << 11)) !== 0

    // Find the board type from settings to determine PHA vs PSD
    const isPSD = Object.values(settings).some((reg): reg is RegisterData =>
      (reg as RegisterData).name?.toLowerCase().includes('psd')
    )

    const bits12_13 = (value >> 12) & 0x3
    const bits14_15 = (value >> 14) & 0x3

    let trace1Type: string
    let trace2Type: string

    if (isPSD) {
      // PSD waveform types
      switch (bits12_13) {
        case 0: trace1Type = "Input"; break
        case 1: trace1Type = "CFD"; break
        case 2: trace1Type = "Input"; break
        case 3: trace1Type = "Reserved"; break
        default: trace1Type = "Input"
      }

      switch (bits14_15) {
        case 0: trace2Type = "Baseline"; break
        case 1: trace2Type = "Baseline"; break
        case 2: trace2Type = "CFD"; break
        case 3: trace2Type = "Reserved"; break
        default: trace2Type = "Baseline"
      }
    } else {
      // PHA waveform types
      switch (bits12_13) {
        case 0: trace1Type = "Input"; break
        case 1: trace1Type = "RC-CR"; break
        case 2: trace1Type = "RC-CR2"; break
        case 3: trace1Type = "Trapezoid"; break
        default: trace1Type = "Input"
      }

      switch (bits14_15) {
        case 0: trace2Type = "Input"; break
        case 1: trace2Type = "Threshold"; break
        case 2: trace2Type = "Trapezoid - Baseline"; break
        case 3: trace2Type = "Baseline"; break
        default: trace2Type = "Input"
      }
    }

    const digitalProbe = (value >> 20) & 0xF

    return {
      dualTrace,
      trace1Type,
      trace2Type,
      digitalProbe
    }
  }



  const createBlankHistogram = useCallback((name: string) => {
    if (window.JSROOT) {
      const hist = window.JSROOT.createHistogram("TH1F", 100)
      hist.fName = name
      hist.fTitle = `Histogram for ${name}`
      return hist
    }
    return null
  }, [])

  const initializeBlankHistograms = useCallback(() => {
    if (window.JSROOT) {
      Object.keys(histogramRefs.current).forEach(histoId => {
        const histoElement = histogramRefs.current[histoId]
        if (histoElement) {
          const blankHist = createBlankHistogram(histoId)
          if (blankHist) {
            window.JSROOT.redraw(histoElement, blankHist, "hist")
          }
        }
      })
    }
  }, [createBlankHistogram])

  const getSelectedChannels = useCallback((boardId: string): number[] => {
    if (!storeReady || !settings?.selectedBoardsChannelsWaveform) return []
    const selection = settings.selectedBoardsChannelsWaveform.find((sel: { boardId: string; channels: number[] }) => sel.boardId === boardId)
    return selection ? selection.channels : []
  }, [storeReady, settings?.selectedBoardsChannelsWaveform])

  const isChannelSelected = useCallback((boardId: string, channel: number): boolean => {
    const selectedChannels = getSelectedChannels(boardId)
    return selectedChannels.includes(channel)
  }, [getSelectedChannels])

  const handleChannelToggle = useCallback((boardId: string, channel: number, checked: boolean) => {
    const currentSelection = getSelectedChannels(boardId)
    let newSelection: number[]

    if (checked) {
      newSelection = [...currentSelection, channel].sort((a, b) => a - b)
    } else {
      newSelection = currentSelection.filter((ch: number) => ch !== channel)
    }

    updateBoardChannelSelection('Waveform', boardId, newSelection)
  }, [getSelectedChannels, updateBoardChannelSelection])

  const handleSelectAllChannels = useCallback((boardId: string, checked: boolean) => {
    const board = boards.find((b: BoardData) => b.id === boardId)
    if (!board) return

    const allChannels = Array.from({ length: parseInt(board.chan) }, (_, i) => i)
    updateBoardChannelSelection('Waveform', boardId, checked ? allChannels : [])
  }, [boards, updateBoardChannelSelection])

  const handleShowAllChannels = useCallback(() => {
    boards.forEach((board: BoardData) => {
      const allChannels = Array.from({ length: parseInt(board.chan) }, (_, i) => i)
      updateBoardChannelSelection('Waveform', board.id, allChannels)
    })
  }, [boards, updateBoardChannelSelection])

  const handleHideAllChannels = useCallback(() => {
    boards.forEach((board: BoardData) => {
      updateBoardChannelSelection('Waveform', board.id, [])
    })
  }, [boards, updateBoardChannelSelection])

  // Each refresh pass gets a number; a pass that is no longer the latest (the
  // event kind changed, or the page was frozen) stops drawing, so a trace of
  // the old kind never lands under the new label.
  const passRef = useRef(0)
  const updateHistograms = useCallback(async () => {
    const pass = ++passRef.current
    const stale = () => pass !== passRef.current || frozenRef.current
    for (const board of boards) {
      const selectedChannels = getSelectedChannels(board.id)
      if (selectedChannels.length === 0) continue

      for (const channelIndex of selectedChannels) {
        const histoId = `board${board.id}_channel${channelIndex}`
        const histoElement = histogramRefs.current[histoId]
        if (stale()) return
        if (!histoElement || !window.JSROOT) continue

        try {
          const waveformNum = selectedWaveform[board.id] || 1
          // Only a CAEN board has probes to overlay: an SIS3316 or a board of
          // an added driver delivers its samples and nothing else.
          const sis = !isCaen(board)
          const [waveData, p1Data, p2Data] = await Promise.all([
            waveformNum === 1
              ? getWaveform1(board.id, channelIndex.toString(), eventKind)
              : getWaveform2(board.id, channelIndex.toString(), eventKind),
            sis ? null : getProbe1(board.id, channelIndex.toString()).catch(() => null),
            sis ? null : getProbe2(board.id, channelIndex.toString()).catch(() => null),
          ])

          if (stale()) return
          const histogram = window.JSROOT.parse(waveData)
          // The plot's own header names the channel; an internal name on the
          // canvas ("wave1_b0_ch0") only takes room. An explanation (an empty
          // trace says why) is kept.
          if (/^wave\d_b\d+_ch\d+(_dual)?$/.test(String(histogram.fTitle))) histogram.fTitle = ''
          histogram.fStats = 0
          // The server sends one bin per sample and no axis titles. Fonts and
          // offsets come from lib/jsroot-style.ts; only the words are set here.
          // Time is in ns, as on the Tuner, when the model's sample period
          // is known (doubled in dual-trace mode, where each trace keeps
          // every other sample); otherwise in samples rather than invented ns.
          if (histogram.fName !== 'no_data') {
            const timing = boardTiming(board.name ?? '')
            const known = !sis && timingKnown(timing)
            const xa = histogram.fXaxis
            if (xa && known && !xa.fTitle) {
              const n = Number(histogram.fXaxis.fNbins) || 0
              // "_dual": this run records two traces (the server says so).
              const dualNow = String(histogram.fName).endsWith('_dual')
              setRecordsDual((d) => (d[board.id] === dualNow ? d : { ...d, [board.id]: dualNow }))
              const ns = timing.sampleNs * (dualNow ? 2 : 1)
              if (n > 0) { xa.fXmin = 0; xa.fXmax = n * ns }
            }
            if (xa && !xa.fTitle) xa.fTitle = known ? 'Time (ns)' : 'Time (samples)'
            if (histogram.fYaxis && !histogram.fYaxis.fTitle) histogram.fYaxis.fTitle = 'ADC (LSB)'
          }
          // Build a fresh TCanvas every tick so probes never stack from previous frames.
          const canvas = window.JSROOT.create('TCanvas')
          canvas.fName = `wave_${histoId}`
          // The trace in the shared series colour; the probes in green and
          // red as on the Tuner, given as hex pre-inverted for JSROOT's dark
          // mode (an index such as 2 or 3 would come out cyan or magenta).
          canvas.fPrimitives.Add(histogram, seriesOption('hist', false))

          // The digital probes are 0/1 per sample: drawn as steps in the
          // lower part of the trace's range, as on an oscilloscope.
          const values: number[] = Array.from(histogram.fArray ?? []).slice(1, -1) as number[]
          const lo = values.length ? Math.min(...values) : 0
          const hi = values.length ? Math.max(...values) : 1
          const span = hi > lo ? hi - lo : 1
          const addProbe = (data: unknown, level: number, colour: string) => {
            if (!data || histogram.fName === 'no_data') return
            const probe = window.JSROOT.parse(data)
            if (probe.fName === 'no_data' || !probe.fArray) return
            probe.fArray = Array.from(probe.fArray as number[]).map((v: number, i: number, a: number[]) =>
              i === 0 || i === a.length - 1 ? 0 : lo + (v ? level : 0) * span)
            if (histogram.fXaxis && probe.fXaxis) { probe.fXaxis.fXmin = histogram.fXaxis.fXmin; probe.fXaxis.fXmax = histogram.fXaxis.fXmax }
            canvas.fPrimitives.Add(probe, `hist same line_${plotHex(colour)}`)
          }
          addProbe(p1Data, 0.25, '16a34a')
          addProbe(p2Data, 0.12, 'dc2626')

          await window.JSROOT.redraw(histoElement, canvas)
          if (histogram.fName !== 'no_data') {
            lastDrawRef.current = Date.now()
            setHasTrace(true)
          }
          // Why a plot is empty, said under it: the plot style shows no
          // canvas title, so the server's reason was never seen.
          const note = histogram.fName === 'no_data' ? String(histogram.fTitle || '') : ''
          setPlotNotes((prev) => (prev[histoId] ?? '') === note ? prev : { ...prev, [histoId]: note })
          setPlotErrors((prev) => {
            if (!(histoId in prev)) return prev
            const next = { ...prev }
            delete next[histoId]
            return next
          })
        } catch (error) {
          console.error(`Failed to fetch histogram for ${histoId}:`, error)
          setPlotErrors((prev) => ({ ...prev, [histoId]: "Waveform not read. Is the server up?" }))
        }
      }
    }
  }, [boards, selectedWaveform, getSelectedChannels, eventKind])

  useEffect(() => {
    if (jsrootLoaded && boards.length > 0 && !frozenRef.current) {
      updateHistograms()
    }
  }, [jsrootLoaded, boards, updateTrigger, selectedWaveform, eventKind])

  const boardTitle = (boardId: string) => {
    const b = boards.find((x: BoardData) => x.id === boardId)
    return b ? boardLabel(b) : `board ${boardId}`
  }

  const handleWaveformSwitch = (boardId: string, waveformNum: number) => {
    userPickedRef.current = true
    setSelectedWaveform(prev => ({
      ...prev,
      [boardId]: waveformNum
    }))
  }

  const handleDualTraceToggle = async (boardId: string, enabled: boolean) => {
    try {
      const settings = boardSettings[boardId]
      const boardConfigReg = Object.values(settings).find(
        (reg): reg is RegisterData => (reg as RegisterData).name?.includes("Board Configuration")
      )

      if (!boardConfigReg) {
        toast({
          title: "Board Configuration register not found",
          variant: "destructive",
        })
        return
      }

      // Find the register name key
      const regName = Object.keys(settings).find(key => settings[key] === boardConfigReg)
      if (!regName) return

      // Toggle bit 11 (dual trace)
      let newValue = boardConfigReg.value_dec
      if (enabled) {
        newValue |= (1 << 11) // Set bit 11
      } else {
        newValue &= ~(1 << 11) // Clear bit 11
        // Also switch to waveform 1 if dual trace is disabled
        userPickedRef.current = true
        setSelectedWaveform(prev => ({
          ...prev,
          [boardId]: 1
        }))
      }

      // Update the register
      await setSetting(boardId, regName, newValue.toString())

      // Update local state
      const updatedSettings = {
        ...settings,
        [regName]: {
          ...boardConfigReg,
          value_dec: newValue,
          value_hex: `0x${newValue.toString(16).toUpperCase()}`
        }
      }

      setBoardSettings(prev => ({
        ...prev,
        [boardId]: updatedSettings
      }))

      setWaveformConfigs(prev => ({
        ...prev,
        [boardId]: parseWaveformConfig(updatedSettings)
      }))

      toast({
        title: `Dual trace ${enabled ? 'on' : 'off'}, ${boardTitle(boardId)}`,
        description: isRunning ? 'From the next run' : undefined,
      })
    } catch (error) {
      toast({
        title: "Dual trace not changed",
        variant: "destructive",
      })
    }
  }

  const handleTraceTypeChange = async (boardId: string, traceNumber: 1 | 2, newValue: number) => {
    try {
      const settings = boardSettings[boardId]
      const boardConfigReg = Object.values(settings).find(
        (reg): reg is RegisterData => (reg as RegisterData).name?.includes("Board Configuration")
      )

      if (!boardConfigReg) {
        toast({
          title: "Board Configuration register not found",
          variant: "destructive",
        })
        return
      }

      // Find the register name key
      const regName = Object.keys(settings).find(key => settings[key] === boardConfigReg)
      if (!regName) return

      let newRegValue = boardConfigReg.value_dec

      // Update the appropriate bits based on trace number
      if (traceNumber === 1) {
        // Clear bits 12-13 and set new value
        newRegValue = (newRegValue & ~(0x3 << 12)) | (newValue << 12)
      } else {
        // Clear bits 14-15 and set new value
        newRegValue = (newRegValue & ~(0x3 << 14)) | (newValue << 14)
      }

      // Update the register
      await setSetting(boardId, regName, newRegValue.toString())

      // Update local state
      const updatedSettings = {
        ...settings,
        [regName]: {
          ...boardConfigReg,
          value_dec: newRegValue,
          value_hex: `0x${newRegValue.toString(16).toUpperCase()}`
        }
      }

      setBoardSettings(prev => ({
        ...prev,
        [boardId]: updatedSettings
      }))

      setWaveformConfigs(prev => ({
        ...prev,
        [boardId]: parseWaveformConfig(updatedSettings)
      }))

      toast({
        title: `Trace ${traceNumber} set, ${boardTitle(boardId)}`,
        description: isRunning ? 'From the next run' : undefined,
      })
    } catch (error) {
      toast({
        title: `Trace ${traceNumber} not changed`,
        variant: "destructive",
      })
    }
  }

  const getTraceOptions = (boardId: string, traceNumber: 1 | 2) => {
    const settings = boardSettings[boardId]
    if (!settings) return []

    const isPSD = Object.values(settings).some((reg): reg is RegisterData =>
      (reg as RegisterData).name?.toLowerCase().includes('psd')
    )

    if (traceNumber === 1) {
      return isPSD ? PSD_TRACE1_OPTIONS : PHA_TRACE1_OPTIONS
    } else {
      return isPSD ? PSD_TRACE2_OPTIONS : PHA_TRACE2_OPTIONS
    }
  }


  const getCurrentTraceValue = (boardId: string, traceNumber: 1 | 2) => {
    const settings = boardSettings[boardId]
    if (!settings) return 0

    const boardConfigReg = Object.values(settings).find(
      (reg): reg is RegisterData => (reg as RegisterData).name?.includes("Board Configuration")
    )
    if (!boardConfigReg) return 0

    const value = boardConfigReg.value_dec
    if (traceNumber === 1) {
      return (value >> 12) & 0x3
    } else {
      return (value >> 14) & 0x3
    }
  }

  const getCurrentDigitalProbeValue = (boardId: string) => {
    const settings = boardSettings[boardId]
    if (!settings) return 0
    const boardConfigReg = Object.values(settings).find(
      (reg): reg is RegisterData => (reg as RegisterData).name?.includes("Board Configuration")
    )
    if (!boardConfigReg) return 0
    return (boardConfigReg.value_dec >> 20) & 0xF
  }

  const handleDigitalProbeChange = async (boardId: string, newValue: number) => {
    try {
      const settings = boardSettings[boardId]
      const boardConfigReg = Object.values(settings).find(
        (reg): reg is RegisterData => (reg as RegisterData).name?.includes("Board Configuration")
      )
      if (!boardConfigReg) {
        toast({ title: "Board Configuration register not found", variant: "destructive" })
        return
      }
      const regName = Object.keys(settings).find(key => settings[key] === boardConfigReg)
      if (!regName) return

      const newRegValue = (boardConfigReg.value_dec & ~(0xF << 20)) | (newValue << 20)
      await setSetting(boardId, regName, newRegValue.toString())

      const updatedSettings = {
        ...settings,
        [regName]: {
          ...boardConfigReg,
          value_dec: newRegValue,
          value_hex: `0x${newRegValue.toString(16).toUpperCase()}`
        }
      }
      setBoardSettings(prev => ({ ...prev, [boardId]: updatedSettings }))
      setWaveformConfigs(prev => ({ ...prev, [boardId]: parseWaveformConfig(updatedSettings) }))

      toast({ title: `Digital probe set, ${boardTitle(boardId)}`, description: isRunning ? 'From the next run' : undefined })
    } catch (error) {
      toast({ title: "Digital probe not changed", variant: "destructive" })
    }
  }

  // Only boards that still exist: a selection kept for a removed board would
  // otherwise be counted ("across 4 boards" with two configured).
  const liveSelections = (storeReady && settings?.selectedBoardsChannelsWaveform
    ? settings.selectedBoardsChannelsWaveform : [])
    .filter((sel: { boardId: string; channels: number[] }) =>
      sel.channels.length > 0 && boards.some((b: BoardData) => b.id === sel.boardId))
  const totalChannels = boards.reduce((n: number, b: BoardData) => n + (parseInt(b.chan) || 0), 0)
  const totalSelectedChannels = liveSelections.reduce(
    (total: number, board: { boardId: string; channels: number[] }) => total + board.channels.length, 0)

  return (
    <div className="flex flex-col bg-background text-foreground">
      <div className="flex-1 pb-4">
        {/* One row on a desktop; on a phone the summary sits above the
            controls, which wrap, rather than squeezing into a column. */}
        <div className="mb-4 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="text-sm text-muted-foreground">
            {`${totalSelectedChannels} of ${totalChannels} channels shown`}
            {frozenLabel && <span className="ml-2 font-medium text-foreground">· {frozenLabel}</span>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm text-muted-foreground">Show</span>
            <ToggleGroup type="single" value={eventKind} size="sm"
                         onValueChange={(v) => v && setEventKind(v as WaveformKind)}
                         aria-label="Event kind">
              {(Object.keys(KIND_LABELS) as WaveformKind[]).map((k) => (
                <ToggleGroupItem key={k} value={k} className="px-3 text-xs"
                                 title={k === 'any' ? 'Latest event'
                                       : `Latest ${KIND_LABELS[k].toLowerCase()} event`}>
                  {KIND_LABELS[k]}
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
            <Button variant={frozen ? "default" : "outline"} size="sm" onClick={toggleFreeze}
                    disabled={!frozen && (!hasTrace || totalSelectedChannels === 0)}
                    title={frozen ? undefined : hasTrace ? undefined : "No trace yet"}>
              {frozen ? <Play className="h-4 w-4 mr-1.5" /> : <Pause className="h-4 w-4 mr-1.5" />}
              {frozen ? "Resume" : "Freeze"}
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={handleShowAllChannels}
            >
              Show all
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={handleHideAllChannels}
            >
              Hide all
            </Button>
          </div>
        </div>
        {boards.map((board: BoardData) => {
          const config = waveformConfigs[board.id]
          const selectedChannels = getSelectedChannels(board.id)
          const allChannels = Array.from({ length: parseInt(board.chan) }, (_, i) => i)
          const channelsToShow = selectedChannels // Only show explicitly selected channels
          const isAllSelected = selectedChannels.length === allChannels.length && selectedChannels.length > 0

          return (
            <Card key={board.id} className="mb-6">
              <CardHeader>
                <CardTitle className="flex flex-wrap items-center justify-between gap-2">
                  <span>{boardLabel(board)}</span>
                  {/* Which trace is drawn. With one trace there is nothing to
                      choose, so nothing is shown; with two, a neutral
                      segmented switch (not a primary action button). */}
                  {config && (config.dualTrace || (isRunning && recordsDual[board.id])) ? (
                    <div role="group" aria-label={`Trace shown, board ${board.id}`} className="inline-flex rounded-md border p-0.5 text-sm font-normal">
                      {[1, 2].map(n => {
                        const on = (selectedWaveform[board.id] || 1) === n
                        return (
                          <button
                            key={n}
                            type="button"
                            aria-pressed={on}
                            onClick={() => handleWaveformSwitch(board.id, n)}
                            className={`rounded px-3 py-1 transition-colors pointer-coarse:min-h-11 ${on ? 'bg-muted font-medium text-foreground' : 'text-muted-foreground hover:text-foreground'}`}
                          >
                            Waveform {n}
                          </button>
                        )
                      })}
                    </div>
                  ) : null}
                </CardTitle>
                {hasPage(board, 'sis3316') && (
                  <p className="text-sm text-muted-foreground">
                    Raw ADC samples. Length is set in the SIS3316 settings. No saturation flag,
                    so Saturated stays empty.
                  </p>
                )}
                {config && isCaen(board) && (
                  <div className="text-sm text-muted-foreground space-y-2">
                    <div className="flex items-center space-x-4">
                      <div className="flex items-center space-x-2">
                        <Checkbox
                          aria-label={`Dual trace, board ${board.id}`}
                          checked={config.dualTrace}
                          onCheckedChange={(checked: boolean) => handleDualTraceToggle(board.id, checked)}
                          disabled={!canOperate}
                        />
                        <Label className="text-sm cursor-pointer" onClick={() => handleDualTraceToggle(board.id, !config.dualTrace)}>
                          Dual trace
                        </Label>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                      <div className="flex w-full items-center gap-2 sm:w-auto">
                        <Label className="min-w-16 text-sm">Trace 1:</Label>
                        <Select
                          value={getCurrentTraceValue(board.id, 1).toString()}
                          onValueChange={(value: string) => handleTraceTypeChange(board.id, 1, parseInt(value))}
                          disabled={!canOperate}
                        >
                          <SelectTrigger className="h-8 min-w-0 flex-1 text-xs sm:w-48 sm:flex-none" aria-label={`Trace 1, board ${board.id}`}>
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {getTraceOptions(board.id, 1).map((option) => (
                              <SelectItem key={option.value} value={option.value.toString()}>
                                {option.label}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                      {config.dualTrace && (
                        <div className="flex w-full items-center gap-2 sm:w-auto">
                          <Label className="min-w-16 text-sm">Trace 2:</Label>
                          <Select
                            value={getCurrentTraceValue(board.id, 2).toString()}
                            onValueChange={(value: string) => handleTraceTypeChange(board.id, 2, parseInt(value))}
                          disabled={!canOperate}
                          >
                            <SelectTrigger className="h-8 min-w-0 flex-1 text-xs sm:w-48 sm:flex-none" aria-label={`Trace 2, board ${board.id}`}>
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {getTraceOptions(board.id, 2).map((option) => (
                                <SelectItem key={option.value} value={option.value.toString()}>
                                  {option.label}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>
                      )}
                      <div className="flex w-full items-center gap-2 sm:w-auto">
                        <Label className="min-w-16 text-sm">Digital probe:</Label>
                        <Select
                          value={getCurrentDigitalProbeValue(board.id).toString()}
                          onValueChange={(value: string) => handleDigitalProbeChange(board.id, parseInt(value))}
                          disabled={!canOperate}
                        >
                          <SelectTrigger className="h-8 min-w-0 flex-1 text-xs sm:w-48 sm:flex-none" aria-label={`Digital probe, board ${board.id}`}>
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {DIGITAL_PROBE_OPTIONS.map((option) => (
                              <SelectItem key={option.value} value={option.value.toString()}>
                                {option.label}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                    </div>
                  </div>
                )}
                <div className="flex flex-col space-y-4 mt-4">
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                    <div className="flex items-center space-x-2">
                      <Checkbox
                        id={`select-all-wave-${board.id}`}
                        checked={isAllSelected}
                        onCheckedChange={(checked: boolean) => handleSelectAllChannels(board.id, checked)}
                      />
                      <Label htmlFor={`select-all-wave-${board.id}`} className="text-sm font-medium">
                        All channels
                      </Label>
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {allChannels.map(channelIndex => {
                      const shown = isChannelSelected(board.id, channelIndex)
                      const st = isRunning ? pickChannel(runStats, board.id, channelIndex) : null
                      return (
                        <button
                          key={channelIndex}
                          type="button"
                          aria-pressed={shown}
                          onClick={() => handleChannelToggle(board.id, channelIndex, !shown)}
                          title={`${shown ? 'Hide' : 'Show'} channel ${channelIndex}`}
                          className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs transition-colors pointer-coarse:min-h-10 pointer-coarse:px-2.5 ${
                            shown ? 'border-primary bg-primary text-primary-foreground' : 'bg-background hover:bg-muted'
                          }`}
                        >
                          <span className={`h-1.5 w-1.5 rounded-full ${st && st.event > 0 ? 'bg-green-500' : 'bg-muted-foreground/40'}`} />
                          Ch {channelIndex}
                          {st && <span className="font-mono tabular-nums opacity-80">{rateText(st.event)}</span>}
                        </button>
                      )
                    })}
                  </div>
                </div>
              </CardHeader>
              {/* Nothing chosen on this board: the chips above are the one
                  action, so no second instruction here. */}
              {channelsToShow.length > 0 && (
              <CardContent>
                  {/* One plot takes the whole width; never an empty column. */}
                  <div className={`grid grid-cols-1 gap-4 ${channelsToShow.length > 1 ? "lg:grid-cols-2" : ""} ${channelsToShow.length > 2 ? "min-[1800px]:grid-cols-3" : ""}`}>
                    {channelsToShow.map((channelIndex: number) => {
                      const histoId = `board${board.id}_channel${channelIndex}`
                      const st = isRunning ? pickChannel(runStats, board.id, channelIndex) : null
                      return (
                        <div key={histoId} className="relative">
                          <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-3">
                            <h3 className="text-base font-semibold">{boardLabel(board)} · ch {channelIndex}</h3>
                            <div className="flex gap-3 text-xs text-muted-foreground">
                              {(selectedWaveform[board.id] || 1) === 1 && eventKind !== 'any' && (
                                <span className="rounded bg-muted px-1.5 py-0.5 text-foreground">{KIND_LABELS[eventKind]}</span>
                              )}
                              {frozenLabel && <span className="rounded-sm bg-muted px-1.5 py-0.5 text-foreground">{frozenLabel}</span>}
                              {st && <span>Rate <span className="font-mono text-foreground">{rateText(st.event)}</span></span>}
                              {st && <span>Pile-up <span className="font-mono text-foreground">{rateText(st.pileup)}</span></span>}
                            </div>
                          </div>
                          <div
                            ref={(el: HTMLDivElement | null) => { histogramRefs.current[histoId] = el }}
                            className="w-full h-96 max-md:h-auto max-md:aspect-[4/3] border rounded-sm"
                          ></div>
                          {plotNotes[histoId] && !plotErrors[histoId] && (
                            <p className="mt-1 text-sm text-muted-foreground">{plotNotes[histoId]}</p>
                          )}
                          {plotErrors[histoId] && (
                            <p className="mt-1 text-xs text-destructive">{plotErrors[histoId]}</p>
                          )}
                        </div>
                      )
                    })}
                  </div>
              </CardContent>
              )}
            </Card>
          )
        })}
      </div>
    </div>
  )
}