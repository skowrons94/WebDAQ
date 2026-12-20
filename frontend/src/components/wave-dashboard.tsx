'use client'

import { useRunStatus } from '@/hooks/use-run-status'
import React, { useState, useEffect, useRef, useCallback } from 'react'
import { hasPage, isCaen, offersWaveforms } from '@/lib/daq-drivers'
import { useAccount } from '@/hooks/use-account'
import { getBoardsWithDrivers, getExperimentStats, getWaveform1, getWaveform2, getProbe1, getProbe2, getBoardSettings, setSetting, readViewCache, writeViewCache } from '@/lib/api'
import { pickChannel } from '@/components/tuner/use-channel-rates'
import { Pause, Play } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import { useToast } from "@/components/ui/use-toast"
import { loadJSROOT } from '@/lib/load-jsroot'
import { useVisualizationStore } from '@/store/visualization-settings-store'
import { useJsrootTheme } from '@/lib/jsroot-theme'
import { boardTiming, channelTraceSettings, timingKnown } from '@/components/tuner/units'
import { boardLabel } from '@/lib/board-label'
import { registerContext } from '@/lib/caen-family'
import { ProbeControls } from '@/components/tuner/waveform-panel'
import { probeBits, probeSet, type ProbeSet } from '@/components/tuner/probes'
import { drawTrace } from '@/components/tuner/trace-plot'
import { EventKindPicker, KIND_LABELS, useEventKind } from '@/components/tuner/event-kind'
import { TraceNumbers, traceNumbers, type TraceNumber } from '@/components/tuner/trace-numbers'
import { findRegKey } from '@/components/tuner/controls-panel'
import { inputMetrics, trapezoidMetrics, windowOnTop } from '@/lib/trace-metrics'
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
  amc_firmware?: string;
  vendor?: string;   // 'sis3316': raw ADC samples, no CAEN probes or trace registers
  // The board's driver, from /daq/boards: only a CAEN board has probes and trace registers.
  driver?: string;
  pages?: string[];
  generic?: boolean;
  capabilities?: import('@/lib/api').DaqCapabilities | null;
}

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
  // Board Configuration (0x8000) of each CAEN board: dual trace and the probes.
  const boardConfigOf = (settings: BoardSettings | undefined): { key: string, reg: RegisterData } | null => {
    const key = Object.keys(settings ?? {}).find((k) => (settings![k] as RegisterData).name?.includes('Board Configuration'))
    return key ? { key, reg: settings![key] as RegisterData } : null
  }
  const dualOf = (settings: BoardSettings | undefined) => {
    const c = boardConfigOf(settings)
    return c ? (c.reg.value_dec & (1 << 11)) !== 0 : false
  }
  // Read by the drawing pass (dual trace halves the sample rate) without
  // making it a dependency that restarts the refresh.
  const boardSettingsRef = useRef(boardSettings)
  useEffect(() => { boardSettingsRef.current = boardSettings }, [boardSettings])
  useEffect(() => {
    if (!isRunning) { setRunCfgs((r) => (Object.keys(r).length ? {} : r)); return }
    setRunCfgs((r) => {
      const next = { ...r }
      for (const [id, st] of Object.entries(boardSettings)) {
        const c = boardConfigOf(st)
        if (c && next[id] === undefined) next[id] = c.reg.value_dec
      }
      return Object.keys(next).length === Object.keys(r).length ? r : next
    })
  }, [isRunning, boardSettings]) // eslint-disable-line react-hooks/exhaustive-deps
  /** What a board's traces and probes are: as the run started, else as set. */
  const probesOf = (board: BoardData, settings = boardSettingsRef.current, runs = runCfgsRef.current): ProbeSet | null => {
    const c = boardConfigOf(settings[board.id])
    const v = runs[board.id] ?? c?.reg.value_dec
    return isCaen(board) && v !== undefined ? probeSet(v, board.dpp, registerContext(board.name, board.dpp, board.amc_firmware)) : null
  }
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
  // Which event's trace to show, as on the Tuner (this browser only).
  const [eventKind, setEventKind] = useEventKind()
  // Board Configuration of each board at run start: the traces and probes on
  // screen are those, while a change made now applies from the next run.
  const [runCfgs, setRunCfgs] = useState<Record<string, number>>({})
  const runCfgsRef = useRef(runCfgs)
  useEffect(() => { runCfgsRef.current = runCfgs }, [runCfgs])
  // The numbers read off each plot's trace.
  const [traceNums, setTraceNums] = useState<{ [histoId: string]: TraceNumber[] }>({})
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

    results.forEach(({ boardId, settings }) => {
      newBoardSettings[boardId] = settings
    })

    setBoardSettings(newBoardSettings)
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
          // an added driver delivers its samples and nothing else. The probes
          // are of the latest event only (spy.py).
          const sis = !isCaen(board)
          const names = probesOf(board)
          const shown = names ? names.traces[waveformNum - 1] ?? names.traces[0] : null
          const latest = eventKind === 'any'
          const [waveData, p1Data, p2Data] = await Promise.all([
            waveformNum === 1
              ? getWaveform1(board.id, channelIndex.toString(), eventKind)
              : getWaveform2(board.id, channelIndex.toString(), eventKind),
            sis || !latest ? null : getProbe1(board.id, channelIndex.toString()).catch(() => null),
            sis || !latest ? null : getProbe2(board.id, channelIndex.toString()).catch(() => null),
          ])

          if (stale()) return
          const histogram = window.JSROOT.parse(waveData)
          // The plot's own header names the channel; an internal name on the
          // canvas ("wave1_b0_ch0") only takes room. An explanation (an empty
          // trace says why) is kept.
          if (/^wave\d_b\d+_ch\d+(_dual)?$/.test(String(histogram.fTitle))) histogram.fTitle = ''
          // Time in ns, as on the Tuner, when the model's sample period is
          // known (doubled in dual-trace mode, where each trace keeps every
          // other sample); otherwise in samples rather than invented ns.
          const timing = boardTiming(board.name ?? '', board.amc_firmware)
          const known = !sis && timingKnown(timing)
          // "_dual": this run records two traces (the server says so).
          const dualNow = String(histogram.fName).endsWith('_dual')
          if (histogram.fName !== 'no_data') setRecordsDual((d) => (d[board.id] === dualNow ? d : { ...d, [board.id]: dualNow }))
          const ns = timing.sampleNs * (dualNow ? 2 : 1)
          const parse = (d: unknown) => (d ? window.JSROOT.parse(d) : null)
          const drawn = await drawTrace(histoElement, {
            name: `wave_${histoId}`, trace: histogram, sampleNs: ns, timeKnown: known,
            yTitle: shown ? `${shown.name} (LSB)` : 'ADC (LSB)',
            probes: names ? [{ data: parse(p1Data), label: names.digital[0] ?? 'Probe 1' }, { data: parse(p2Data), label: names.digital[1] ?? 'Probe 2' }] : [],
          })
          // The numbers of this trace, from the channel's registers (CAEN only).
          let nums: TraceNumber[] = []
          const st = boardSettingsRef.current[board.id]
          if (drawn.samples && shown && st && Object.keys(st).length) {
            const ts = channelTraceSettings((a) => { const k = findRegKey(st, channelIndex, a); return k ? st[k].value_dec : null }, board.dpp, timing)
            // Pre-trigger in points of this trace (half as many in dual trace).
            const pre = ts.preSamples !== null ? ts.preSamples / (dualNow ? 2 : 1) : null
            const x = drawn.samples
            const input = shown.kind === 'input' ? inputMetrics(x, { preSamples: pre, adcMax: timing.adcMax, negative: ts.pulsesDown }) : null
            const trap = shown.kind === 'trapezoid' && ts.riseNs ? trapezoidMetrics(x, { preSamples: pre, sampleNs: ns, riseNs: ts.riseNs, flatNs: ts.flatNs }) : null
            const win = trap && names?.digital[0] === 'Peaking' && drawn.probes[0] ? windowOnTop(x, drawn.probes[0], { preSamples: pre }) : null
            nums = traceNumbers({ input, trap, window: win, sampleNs: known ? ns : 1, adcMax: timing.adcMax, rangeMv: ts.rangeMv, decayNs: ts.decayNs })
          }
          setTraceNums((prev) => (JSON.stringify(prev[histoId] ?? []) === JSON.stringify(nums) ? prev : { ...prev, [histoId]: nums }))
          if (histogram.fName !== 'no_data') {
            lastDrawRef.current = Date.now()
            setHasTrace(true)
          }
          // Why a plot is empty, said on it: the plot style shows no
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

  // Dual trace and the probes (Board Configuration, 0x8000): saved at once,
  // the board takes them at the next run.
  const writeBoardConfig = async (boardId: string, newValue: number, label: string) => {
    const settings = boardSettings[boardId]
    const c = boardConfigOf(settings)
    if (!c) {
      toast({ title: "Board Configuration register not found", variant: "destructive" })
      return
    }
    try {
      await setSetting(boardId, c.key, newValue.toString())
      setBoardSettings(prev => ({
        ...prev,
        [boardId]: { ...settings, [c.key]: { ...c.reg, value_dec: newValue, value_hex: `0x${newValue.toString(16).toUpperCase()}` } },
      }))
      // Without dual trace there is no trace 2 to show.
      if (!(newValue & (1 << 11))) {
        userPickedRef.current = true
        setSelectedWaveform(prev => ({ ...prev, [boardId]: 1 }))
      }
      toast({ title: `${label} set, ${boardTitle(boardId)}`, description: isRunning ? 'From the next run' : undefined })
    } catch (error) {
      toast({ title: `${label} not changed`, variant: "destructive" })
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
            <EventKindPicker value={eventKind} onChange={setEventKind} />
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
          const cfg = boardConfigOf(boardSettings[board.id])
          const dual = dualOf(boardSettings[board.id])
          const names = probesOf(board, boardSettings, runCfgs)
          const nextRun = isRunning && cfg !== null && runCfgs[board.id] !== undefined
            && probeBits(runCfgs[board.id], board.dpp) !== probeBits(cfg.reg.value_dec, board.dpp)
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
                  {cfg && (dual || (isRunning && recordsDual[board.id])) ? (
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
                            {names?.traces[n - 1]?.name ?? `Trace ${n}`}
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
                {cfg && isCaen(board) && (
                  <div className="text-sm text-muted-foreground">
                    <ProbeControls
                      dpp={board.dpp}
                      ctx={registerContext(board.name, board.dpp, board.amc_firmware)}
                      boardConfig={cfg.reg.value_dec}
                      readOnly={!canOperate}
                      label={`, board ${board.id}`}
                      onChange={(v, label) => void writeBoardConfig(board.id, v, label)}
                    />
                    {nextRun && <p className="mt-2 text-xs font-medium text-warning">Probe change applies from the next run.</p>}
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
                              {st && st.lost > 0 && <span className="font-medium text-warning">Lost <span className="font-mono">{rateText(st.lost)}</span></span>}
                            </div>
                          </div>
                          <div className="relative">
                            <div
                              ref={(el: HTMLDivElement | null) => { histogramRefs.current[histoId] = el }}
                              className="w-full h-96 max-md:h-auto max-md:aspect-[4/3] border rounded-sm"
                            ></div>
                            {/* Why the plot is empty (no event of this kind yet, trace 2 of
                                Latest only), on the plot where it is seen. */}
                            {plotNotes[histoId] && !plotErrors[histoId] && (
                              <p className="pointer-events-none absolute inset-x-4 top-1/2 -translate-y-1/2 rounded-md bg-background/90 p-2 text-center text-sm text-muted-foreground">
                                {plotNotes[histoId]}
                              </p>
                            )}
                          </div>
                          {!plotNotes[histoId] && <div className="mt-2"><TraceNumbers items={traceNums[histoId] ?? []} /></div>}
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