'use client'

import { cloneElement, useState, useEffect, useRef } from 'react'
import Link from 'next/link'
import {
  AlertTriangle,
  ChevronDown,
  Cog,
  Pencil,
  PlayCircle,
  Plug,
  StopCircle,
  Wifi,
  Wrench,
} from "lucide-react"

import { Label } from "@/components/ui/label"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog"
import { StatusBadge } from "@/components/ui/status-badge"
import { Select, SelectTrigger, SelectContent, SelectItem, SelectValue } from "@/components/ui/select"
import { ConfirmAction } from "@/components/ui/confirm-action"
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button, buttonVariants } from "@/components/ui/button"
import { formatRunDate, lastFinishedRun, runHref } from "@/lib/run-rows"
import { serverMessage } from "@/lib/logbook"
import { cn } from "@/lib/utils"
import { Card } from "@/components/ui/card"
import { useToast } from '@/components/ui/use-toast'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import {
  startRun,
  setSaveData,
  setRunNumber,
  checkRunDirectoryExists,
  getStartTime,
  addRunMetadata,
  reset,
  resetDeviceCurrent,
  setIpPortCurrent,
  connectCurrent,
  getCurrentModuleType,
  getCurrentRunNumber,
  getRunMetadataAll,
  getRunMetadata,
  getNextFreeRun,
  refreshBoardConnections,
  getRunStatus,
  runGoingRefusal,
  getSaveData,
  getFileBandwidth,
  getWaveformStatusPerBoard,
  getCurrentStatus,
  getStatsRunStatus,
  getCoincConfig,
  getCoincStatus,
  putCoincConfig,
} from '@/lib/api'
import useRunControlStore from '@/store/run-control-store'
import { useVisualizationStore } from '@/store/visualization-settings-store'
import { useGrafanaAlertsStore } from '@/store/grafana-alerts-store'
import { unpauseAlertNonBlocking } from '@/lib/api'
import type { CoincConfig, RunParameters } from '@/lib/api'
import { hasWritingGate, saveMode, SAVE_MODE_LABELS, type SaveMode } from '@/lib/save-mode'
import {
  RunParameterInputs, parameterPayload, parameterProblem, refusedText, runTypeLabel, useRunFields, useRunTypes,
} from '@/components/run-parameters'
import { parameterLine, runTypeChoices } from '@/lib/run-parameters'
import { useCurrentModuleType } from '@/hooks/use-current-module'
import { forceResetSequence, forceResetText, stopRunSequence, stopToast } from '@/lib/run-actions'
import { noteRunAction, useRunStatus } from '@/hooks/use-run-status'
import { useRunBadge } from '@/hooks/use-run-badge'
import { StopRunBody, stopRunTitle } from '@/components/stop-run-body'
import { runSideEffects } from '@/lib/side-effects'
import { notifyRunsChanged, RUNS_CHANGED } from '@/components/recent-runs'
import { formatElapsed } from '@/components/run-status-indicator'
import { QuickNoteButton } from '@/components/run-notes-editor'
import { DAQState } from '@/components/daq-state'
import { ViewerReadOnly } from '@/components/viewer-read-only'
import { useAccount } from '@/hooks/use-account'
import { recordingState } from '@/lib/measurement'

/** The toast for a start that failed, with the server's reason. */
function startFailedToast(error: unknown) {
  return {
    title: 'Run not started',
    description: serverMessage(error, '') || undefined,
    variant: 'destructive' as const,
  }
}

interface RunControlButtonsProps {
  /** Seconds since the run started, for the Stop confirmation. */
  elapsed?: number
  saveData: boolean
  /** Told when Start switches saving on, so the overview agrees at once. */
  onSaveDataChange?: (save: boolean) => void
  limitFileSize: boolean
  fileSizeLimit: string
  runNumber: number | null
  isRunning: boolean
  ipCurrent: string
  portCurrent: string
  onStartTimeChange: (startTime: string | null) => void
  onIsRunningChange: (isRunning: boolean) => void
  onRunNumberChange: (runNumber: number) => void
  /** Opens the acquisition settings (size limit, auto-restart, current device). */
  onOpenSettings?: () => void
}

// How far the run number slider reaches on either side of where it starts. Wide
// enough to jump back over a spoiled series, narrow enough to stay usable; the
// number box next to it takes anything.
const RUN_SLIDER_SPAN = 25
const DETAILS_POLL_MS = 3000

/**
 * RunControlButtons Component
 * 
 * Handles experiment control actions including starting/stopping runs,
 * resetting systems, and managing run metadata. Contains the main
 * experiment control logic and user interface elements.
 */
export function RunControlButtons({
  elapsed = 0,
  saveData,
  onSaveDataChange,
  limitFileSize,
  fileSizeLimit,
  runNumber,
  isRunning,
  ipCurrent,
  portCurrent,
  onStartTimeChange,
  onIsRunningChange,
  onRunNumberChange,
  onOpenSettings,
}: RunControlButtonsProps) {
  const { toast } = useToast()
  const setIsRunningStore = useRunControlStore((state) => state.setIsRunning)
  const setStartTimeStore = useRunControlStore((state) => state.setStartTime)
  const currentWanted = useVisualizationStore((state) => state.settings.currentEnabled !== false)
  const confirmStop = useVisualizationStore((state) => state.settings.confirmStop !== false)
  const autoManageUids = useGrafanaAlertsStore((state) => state.autoManageUids)

  // Dialog states
  const [showOverrideDialog, setShowOverrideDialog] = useState(false)
  // What the overwrite question says about the earlier run, and the number offered instead.
  const [overwriteInfo, setOverwriteInfo] = useState<{
    name: string | null; start: string | null; end: string | null; known: boolean; nextFree: number | null
  } | null>(null)
  const [stopping, setStopping] = useState(false)
  const [starting, setStarting] = useState(false)
  // Also a ref: a double click lands before React re-renders the disabled
  // button, so the guard must not wait for state.
  const startingRef = useRef(false)
  const setStartBusy = (busy: boolean) => { startingRef.current = busy; setStarting(busy) }
  // The saving setting this start goes with (used by startRunProcess, also
  // when it runs later from the overwrite dialog).
  const pendingSave = useRef(saveData)
  // The last Stop failed while the run still shows as going: offer the forced
  // reset. Shared with the phone run bar (store), cleared once the DAQ stops.
  const stopFailed = useRunControlStore((st) => st.stopFailed)
  const setStopFailed = (v: boolean) => useRunControlStore.getState().update({ stopFailed: v })
  const [maintenanceOpen, setMaintenanceOpen] = useState(false)

  // Run identity: the one poller's view (hooks/use-run-status.ts). Until it has
  // answered, nothing here claims a state and Start is held back.
  const known = useRunStatus((st) => st.known)
  const unreachable = useRunStatus((st) => st.unreachable)
  const startTime = useRunStatus((st) => st.startTime)
  const unsavedRun = useRunStatus((st) => st.unsavedRun)
  const leftoverRun = useRunStatus((st) => st.leftoverRun)
  // No run, but boards a Stop did not stop: Reset acquisition stands in for
  // Start; after a reset that failed too, Force reset lets go of them.
  const acquiring = useRunStatus((st) => st.acquiring) && !isRunning
  const [resetFailed, setResetFailed] = useState(false)
  const runBadge = useRunBadge()
  const checking = !known || unreachable

  // What is written, as seen, not as asked: the file bandwidth and the per-run
  // logs. Read here because this is where saving is switched and started.
  const [details, setDetails] = useState<{
    writeMBs: number | null; waveforms: number; waveformBoards: number; currentLog: boolean; statsLog: boolean; statsCount: number
  }>({ writeMBs: null, waveforms: 0, waveformBoards: 0, currentLog: false, statsLog: false, statsCount: 0 })
  useEffect(() => {
    let alive = true
    // One poll at a time, each with a deadline: a server that hangs on one
    // of these must not pile polls up behind it.
    let busy = false
    const within = <T,>(p: Promise<T>): Promise<T | null> => Promise.race([
      p.catch(() => null),
      new Promise<null>((resolve) => setTimeout(() => resolve(null), 8000)),
    ])
    const poll = async () => {
      if (busy) return
      busy = true
      const [bw, save, waves, current, stats] = await Promise.all([
        within(getFileBandwidth()),
        within(getSaveData()),
        within(getWaveformStatusPerBoard()),
        within(getCurrentStatus()),
        within(getStatsRunStatus()),
      ]).finally(() => { busy = false })
      if (!alive) return
      // Keep the page's copy of saving in step: Start posts it back, and a
      // stale "off" (left by a Tuner run, say) would start a run unsaved.
      if (save !== null && save !== undefined) onSaveDataChange?.(Boolean(save))
      setDetails((d) => ({
        writeMBs: typeof bw === 'number' && Number.isFinite(bw) ? bw : d.writeMBs,
        waveforms: waves ? Object.values(waves as Record<string, boolean>).filter(Boolean).length : d.waveforms,
        waveformBoards: waves ? Object.keys(waves).length : d.waveformBoards,
        // The per-run current log, not the device: it only starts with a saved run.
        currentLog: current ? Boolean(current.running) : d.currentLog,
        statsLog: stats ? Boolean(stats.collecting) : d.statsLog,
        statsCount: stats ? Number(stats.enabled_paths_count ?? 0) : d.statsCount,
      }))
    }
    poll()
    const id = setInterval(poll, DETAILS_POLL_MS)
    return () => { alive = false; clearInterval(id) }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // What a saved run keeps: the raw data, the coincidence file, or both
  // (services/coincidences.py). Read at each start and stop, and when the
  // window comes back (gates are set to write on the Coincidences page).
  const [coinc, setCoinc] = useState<CoincConfig | null>(null)
  // Save is "coincidences" and the next run cannot keep only that file: why
  // Start will be refused.
  const [startRefused, setStartRefused] = useState<string | null>(null)
  // With the coincidence file the run's only record, what reaches the disk is
  // that file: its size, while the run goes.
  const [coincBytes, setCoincBytes] = useState<number | null>(null)
  useEffect(() => {
    let alive = true
    const load = () => {
      getCoincConfig().then((cfg) => { if (alive) setCoinc(cfg) }).catch(() => {})
      getCoincStatus().then((st) => {
        if (!alive) return
        setStartRefused(isRunning ? null : st.start_refused ?? null)
        setCoincBytes(isRunning && st.file?.writing ? st.file.bytes : null)
      }).catch(() => {})
    }
    load()
    window.addEventListener('focus', load)
    const timer = isRunning ? setInterval(load, 5000) : undefined
    return () => { alive = false; window.removeEventListener('focus', load); if (timer) clearInterval(timer) }
  }, [isRunning])
  const mode = saveMode(saveData, coinc)
  const coincidencesOnly = mode === 'coinc'
  const offerCoincidences = hasWritingGate(coinc)
  const changeSave = async (next: SaveMode) => {
    if (next === 'none') return toggleSaving(false)
    if (coinc) {
      const raw = next !== 'coinc'
      const file = next !== 'raw'
      if (coinc.raw_data !== raw || coinc.coincidence_file !== file) {
        try {
          // Only the Save choice changes: the gates are read fresh, so a
          // colleague's gate change since this page loaded is kept.
          const fresh = await getCoincConfig()
          setCoinc(await putCoincConfig({ ...fresh, raw_data: raw, coincidence_file: file }, fresh.revision))
        } catch (error: any) {
          toast({ title: 'Not changed', description: error?.response?.data?.error ?? String(error), variant: 'destructive' })
          return
        }
      }
    }
    if (!saveData) await toggleSaving(true)
  }

  const recording = recordingState({
    known: !checking,
    running: isRunning,
    tuning: runBadge.tuning,
    saveRequested: checking ? null : saveData,
    writeRate: details.writeMBs === null ? null : details.writeMBs * 1024 * 1024,
    elapsedS: elapsed,
    coincidencesOnly,
  })

  // The last finished run, for the line under "Next: run N".
  const [lastRun, setLastRun] = useState<{ number: number; duration: number } | null>(null)
  useEffect(() => {
    if (isRunning) return
    let alive = true
    const load = () => getRunMetadataAll().then((response) => {
      if (!alive) return
      // The latest finished run by start time, not the highest number.
      const previous: any = lastFinishedRun(response.data ?? [])
      if (previous) {
        setLastRun({
          number: previous.run_number,
          // Not rounded: formatElapsed floors, as Recent runs does.
          duration: (new Date(previous.end_time).getTime() - new Date(previous.start_time).getTime()) / 1000,
        })
      }
    }).catch(() => { /* keep what is shown */ })
    load()
    window.addEventListener(RUNS_CHANGED, load)
    return () => { alive = false; window.removeEventListener(RUNS_CHANGED, load) }
  }, [isRunning])

  // A run stopped unsaved keeps its number for the next run (by design); the
  // server's records say the same after a restart (leftoverRun).
  const leftoverHere = runNumber !== null && leftoverRun?.run_number === runNumber
  const reusedUnsaved = runNumber !== null
    && (unsavedRun === runNumber || (leftoverHere && leftoverRun?.has_data === false))
  const leftoverUnfinished = !reusedUnsaved && leftoverHere

  // Saving is switched here, before Start; the server refuses it during a run.
  const toggleSaving = async (checked: boolean) => {
    const previous = saveData
    onSaveDataChange?.(checked)   // optimistic: the switch must feel immediate
    useRunControlStore.getState().update({ saving: checked })
    try {
      await setSaveData(checked)
    } catch (error) {
      console.error('Failed to change data saving:', error)
      onSaveDataChange?.(previous)
      useRunControlStore.getState().update({ saving: previous })
      const refusal = runGoingRefusal(error)
      toast({ title: refusal ? 'A run is going' : 'Saving not changed', description: refusal, variant: 'destructive' })
    }
  }

  // ── Run number editor (stopped only) ──────────────────────────────────────
  // During a run the number is the run being taken: moving it would divorce
  // the files on disk from the metadata still to be written.
  const [runEditorOpen, setRunEditorOpen] = useState(false)
  const [runDraft, setRunDraft] = useState(0)
  const [runDraftText, setRunDraftText] = useState('')
  const [savingRunNumber, setSavingRunNumber] = useState(false)
  // Pinned when the editor opens: bounds that moved with the draft would make
  // the handle crawl instead of slide.
  const [runSliderMin, setRunSliderMin] = useState(0)
  const [runSliderMax, setRunSliderMax] = useState(RUN_SLIDER_SPAN)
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
  // A run started elsewhere while the dialog is open closes it.
  useEffect(() => { if (isRunning) setRunEditorOpen(false) }, [isRunning])
  const commitRunNumber = async () => {
    const target = Math.max(0, Math.floor(runDraft))
    if (target === runNumber) { setRunEditorOpen(false); return }
    setSavingRunNumber(true)
    try {
      await setRunNumber(target)
      onRunNumberChange(target)
      setRunEditorOpen(false)
      toast({ title: `Next run is ${target}` })
    } catch (error) {
      console.error('Failed to set the run number:', error)
      const refusal = runGoingRefusal(error)
      toast({ title: refusal ? 'A run is going' : 'Run number not set', description: refusal, variant: 'destructive' })
    } finally {
      setSavingRunNumber(false)
    }
  }

  // Run metadata states
  const [targetName, setTargetName] = useState<string>('')
  const [runType, setRunType] = useState<string>('')
  // The experiment's run parameters (Settings → Run parameters), as typed.
  const runFields = useRunFields()
  const runTypes = useRunTypes()
  // An experiment that measures no beam current (Settings → Current module).
  const noCurrentModule = useCurrentModuleType() === 'none'
  const currentEnabled = currentWanted && !noCurrentModule
  const [parameters, setParameters] = useState<Record<string, string>>({})
  const parametersProblem = parameterProblem(runFields, parameters)

  // Starting a run changes the height of what is above and in this card (the
  // status cards fill in, and on a phone this card folds to one line): the
  // page jumped, or the browser's scroll anchoring scrolled it away. For a
  // moment after the start, this card is kept where the operator saw it,
  // unless they scroll themselves.
  const cardRef = useRef<HTMLDivElement>(null)
  const holdCardInPlace = () => {
    const el = cardRef.current
    if (!el || typeof window === 'undefined') return
    const top = el.getBoundingClientRect().top
    const until = Date.now() + 2500
    let cancelled = false
    const cancel = () => { cancelled = true }
    const opts = { passive: true, once: true } as const
    window.addEventListener('wheel', cancel, opts)
    window.addEventListener('touchstart', cancel, opts)
    window.addEventListener('keydown', cancel, opts)
    const fix = () => {
      const node = cardRef.current
      if (cancelled || !node || Date.now() > until) {
        window.removeEventListener('wheel', cancel)
        window.removeEventListener('touchstart', cancel)
        window.removeEventListener('keydown', cancel)
        return
      }
      const drift = node.getBoundingClientRect().top - top
      if (Math.abs(drift) > 1) window.scrollBy(0, drift)
      requestAnimationFrame(fix)
    }
    requestAnimationFrame(fix)
  }

  // What the last run recorded: the parameters that carry over start from it.
  const [lastParameters, setLastParameters] = useState<RunParameters>({})
  // The fields the person has typed in: those keep what was typed; the others
  // follow the last run (its record arrives after the fields are known, so an
  // empty field is not yet a choice).
  const editedParameters = useRef<Set<string>>(new Set())
  useEffect(() => {
    setParameters((typed) => {
      const next: Record<string, string> = {}
      for (const field of runFields) {
        const last = lastParameters[field.key]?.value
        const carried = field.carry_over && last != null ? String(last) : ''
        next[field.key] = editedParameters.current.has(field.key) ? (typed[field.key] ?? '') : carried
      }
      return next
    })
  }, [runFields, lastParameters])

  // The running run's name and type (or, stopped, the last run's, to start
  // from): read again when the run state changes.
  // The run this page started: its form already holds the name and type, and
  // the record may not have them yet (they are written after the start).
  const startedHereRef = useRef<number | null>(null)
  useEffect(() => {
    if (isRunning && startedHereRef.current !== runNumber) fetchLastRunMetadata()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRunning, runNumber])

  // Fetch last run metadata on component mount
  useEffect(() => {
    fetchLastRunMetadata()
    // Opened from the phone run bar ("Start…"): bring the controls into view.
    if (window.location.hash === '#run-control') {
      setTimeout(() => document.getElementById('run-control')?.scrollIntoView({ block: 'start' }), 300)
    }
  }, [])

  /**
   * Fetches metadata from the most recent run to pre-populate form fields
   */
  const fetchLastRunMetadata = async () => {
    try {
      const metadata = await getRunMetadataAll();
      if (metadata.data && metadata.data.length > 0) {
        const lastRun = metadata.data[0];
        setTargetName(lastRun.target_name || '');
        setRunType(lastRun.run_type || '');
        setLastParameters(lastRun.parameters ?? {});
      }
    } catch (error) {
      // No previous runs (empty database) is a normal state, not an error:
      // just leave the form fields at their defaults without alerting the user.
      console.error('Failed to fetch last run metadata:', error);
    }
  };

  /**
   * Initiates the run start process with validation and confirmation dialogs
   */
  const handleStartRun = async () => {
    // One start at a time, from the first click on (also during the saving read).
    if (startingRef.current) return
    // Until the server has said whether a run is going, Start is not offered.
    if (checking) return
    // A run parameter the server would refuse is fixed first (it is marked).
    if (saveData && parametersProblem) {
      toast({ title: 'Run not started', description: parametersProblem, variant: 'destructive' })
      return
    }
    if (runNumber === null) {
      toast({ title: 'Set a run number first', variant: 'destructive' })
      return
    }
    setStartBusy(true)
    // Saving may have been switched off from anywhere (the Tuner, another
    // computer): start with what the server says, not this page's copy. The
    // operators know their saving switch, so there is no extra question.
    let serverSave = saveData
    try {
      serverSave = Boolean(await Promise.race([
        getSaveData(),
        new Promise((_, reject) => setTimeout(() => reject(new Error('deadline')), 4000)),
      ]))
    } catch {
      // No answer: use the page's copy.
    }
    await beginStart(serverSave)
  }

  /** From the overwrite dialog: guarded like Start itself. */
  const startAfterOverwrite = async () => {
    if (startingRef.current) return
    setStartBusy(true)
    try {
      await startRunProcess(runNumber, true)
    } finally {
      setStartBusy(false)
    }
  }

  /** From the overwrite dialog: leave the earlier run alone and start under the next free number. */
  const startAsNextFree = async () => {
    const next = overwriteInfo?.nextFree
    if (next == null || startingRef.current) return
    setShowOverrideDialog(false)
    setStartBusy(true)
    try {
      await setRunNumber(next)
      onRunNumberChange(next)
      useRunControlStore.getState().update({ runNumber: next })
      await startRunProcess(next)
    } catch (error) {
      console.error('Failed to start under the next free number:', error)
      toast(runGoingRefusal(error)
        ? startFailedToast(error)
        : { title: `Run number ${next} not set`, variant: 'destructive' })
    } finally {
      setStartBusy(false)
    }
  }

  /** Set up and start with the saving setting the operator confirmed. */
  const beginStart = async (save: boolean) => {
    pendingSave.current = save
    setStartBusy(true)
    try {
      // A page left open while a run was started elsewhere (another browser,
      // the Tuner) still offers Start: ask the server before touching the run
      // number, the saving switch or the limits of the run that is going.
      if (await getRunStatus() === true) {
        onIsRunningChange(true)
        setIsRunningStore(true)
        toast({
          title: 'A run is going',
          description: 'Started elsewhere. Nothing was changed.',
          variant: 'destructive',
        })
        return
      }
      await setRunNumber(runNumber!)
      const directoryExists = await checkRunDirectoryExists()
      await setSaveData(save)
      onSaveDataChange?.(save)

      // Only confirm when a saved run would overwrite one (unsaved, nothing is written or archived).
      if (save && directoryExists) {
        // Say which run would be lost, and offer the next free number.
        const [record, nextFree] = await Promise.all([
          getRunMetadata(runNumber!).then((r) => r.data).catch(() => null),
          getNextFreeRun().catch(() => NaN),
        ])
        setOverwriteInfo({
          name: record?.target_name || null,
          start: record?.start_time || null,
          end: record?.end_time || null,
          known: Boolean(record),
          nextFree: Number.isFinite(nextFree) && nextFree > runNumber! ? nextFree : null,
        })
        setStartBusy(false)
        setShowOverrideDialog(true)
        return
      }

      await startRunProcess()
    } catch (error) {
      console.error('Failed to start run:', (error as Error)?.message ?? error)
      toast(startFailedToast(error))
    } finally {
      setStartBusy(false)
    }
  }

  /**
   * Core run start process that configures all systems and starts data acquisition
   */
  const startRunProcess = async (n: number | null = runNumber, overwrite = false) => {
    if (n === null) {
      toast({ title: 'Set a run number first', variant: 'destructive' })
      return
    }

    const saveData = pendingSave.current
    try {
      toast({ title: `Starting run ${n}…` })

      // Configure acquisition parameters. The file-size limit is not sent:
      // the acquisition settings save it themselves, and this page's copy
      // may be stale (another page changed it) or never loaded.
      await setSaveData(saveData)

      // The server starts the beam current and stats.csv of a saved run
      // itself, and says in `warnings` what did not start.
      const sideEffects: string[] = []

      // Start the actual DAQ run
      let refusedNote: string | null = null
      startedHereRef.current = n
      const started = await startRun({ overwrite })
      sideEffects.push(...((started.data?.warnings as string[] | undefined) ?? []))

      // The run is on: say so now, and make the shared poller ignore any
      // answer to a poll sent before the start (it would show Stopped again).
      holdCardInPlace()
      onIsRunningChange(true)
      setIsRunningStore(true)
      noteRunAction()
      // From here on the run is acquiring: nothing may turn into "Failed to
      // start the run". Each step on its own; a failure is a warning, and the
      // next step still runs (the alerts are unpaused even if the Logbook
      // entry could not be completed).
      sideEffects.push(...await runSideEffects([
        {
          warning: 'start time not read',
          run: async () => {
            const newStartTime = await getStartTime()
            if (typeof newStartTime === 'string') {
              onStartTimeChange(newStartTime)
              setStartTimeStore(newStartTime)
            }
          },
        },
        saveData && {
          warning: 'run name and type not saved to the Logbook',
          run: async () => {
            const res = await addRunMetadata(n, targetName, runType, parameterPayload(runFields, parameters))
            // The rest was saved; a refused parameter is named, with where to fix it.
            const said = refusedText(runFields, res?.data?.refused)
            if (said) refusedNote = `${said}. Fix it in Logbook → Runs → Edit`
          },
        },
        {
          // Activate (unpause) Grafana alerts selected for auto-management
          warning: 'Grafana alerts still paused',
          run: () => autoManageUids.forEach((uid) => unpauseAlertNonBlocking(uid)),
        },
      ]))
      if (refusedNote) sideEffects.push(refusedNote)
      // Recent runs re-reads now that the name and type are recorded: read at
      // the moment the run started, the row was still "Untitled run".
      notifyRunsChanged()

      toast({
        title: sideEffects.length ? `Run ${n} started with warnings` : `Run ${n} started`,
        description: sideEffects.length
          ? `${sideEffects.join(' and ')}.`.replace(/^./, (c) => c.toUpperCase())
          : undefined,
        variant: sideEffects.length ? 'destructive' : undefined,
      })
    } catch (error) {
      console.error('Failed to start run:', error)
      toast(startFailedToast(error))
    }
  }

  /**
   * Stops the current run and all associated data acquisition
   */
  const handleStopRun = async () => {
    // One stop at a time: a second confirmation during a slow stop_run would
    // repeat the teardown (and could advance the run number twice).
    if (stopping) return
    setStopping(true)
    try {
      toast({ title: 'Stopping run…' })

      // Stop DAQ, then current measurement and stats.csv (lib/run-actions.ts,
      // shared with the phone run bar). The displayed state is cleared only
      // once the DAQ has really stopped: a failed stop leaves it running.
      const result = await stopRunSequence(saveData)

      onIsRunningChange(false)
      onStartTimeChange(null)
      setIsRunningStore(false)
      setStartTimeStore(null)

      toast(stopToast(result))

      setStopFailed(false)
      notifyRunsChanged()
      // The next run's number. The DAQ has stopped: a failed read is not a
      // failed Stop (the run-status poller brings the number in anyway).
      try {
        onRunNumberChange(await getCurrentRunNumber())
      } catch (error) {
        console.error('Next run number not read:', (error as Error)?.message ?? error)
      }
    } catch (error) {
      console.error('Failed to stop run:', (error as Error)?.message ?? error)
      // The run may be stuck as "running" on the server. Offer the forced
      // reset (below the Stop button), which Reset acquisition otherwise is
      // not during a run.
      setStopFailed(true)
      toast({
        title: 'Run did not stop',
        description: 'Try again. If it keeps failing, use Force reset.',
        variant: 'destructive',
      })
    } finally {
      setStopping(false)
    }
  }

  /**
   * Last resort after a failed Stop: the server's reset tears the CAEN
   * acquisition down and clears the running flag whatever state it is in.
   * The current log and stats.csv are closed too, as a Stop would.
   */
  const handleForceReset = async () => {
    const withoutRun = !isRunning
    try {
      const { warnings, nextRun } = await forceResetSequence(runNumber, saveData)
      onIsRunningChange(false)
      onStartTimeChange(null)
      setResetFailed(false)
      if (nextRun !== null) onRunNumberChange(nextRun)
      toast({
        title: 'Acquisition reset',
        description: [
          withoutRun ? '' : `Run ${runNumber ?? ''} may be incomplete. Check it in the Logbook.`,
          nextRun !== null ? `Next run is ${nextRun}.` : '',
          warnings.length ? `Also: ${warnings.join('; ')}.` : '',
        ].filter(Boolean).join(' '),
        variant: warnings.length ? 'destructive' : undefined,
      })
    } catch (error) {
      console.error('Force reset failed:', (error as Error)?.message ?? error)
      toast({ title: 'Reset failed', description: 'See Troubleshoot, or stop the server.', variant: 'destructive' })
    }
  }


  /**
   * Stops any running acquisition and resets the current measurement device.
   */
  const handleReset = async () => {
    try {
      toast({ title: 'Resetting acquisition…' })

      // The current device is reset only after the DAQ reset succeeded. The
      // button is disabled during a run: the server's reset tears the
      // acquisition down without closing the run's current log or stats.
      try {
        await reset()
      } catch (error) {
        // Boards that still do not stop: Force reset is offered.
        setResetFailed((error as any)?.response?.data?.code === 'reset_failed')
        throw error
      }
      setResetFailed(false)
      noteRunAction()
      if (currentEnabled) {
        await resetDeviceCurrent()
      }

      toast({ title: 'Acquisition reset' })
    } catch (error) {
      console.error('Failed to reset parameters:', error)
      toast({ title: 'Reset failed', description: serverMessage(error, '') || undefined, variant: 'destructive' })
    }
  }

  const handleConnectCurrentModule = async () => {
    try {
      const moduleType = await getCurrentModuleType()
      if (moduleType.module_type === 'tetramm') {
        await setIpPortCurrent(ipCurrent, portCurrent)
      }
      await connectCurrent()
      toast({ title: 'Current module connected' })
    } catch (error) {
      console.error('Failed to connect current module:', error)
      toast({
        title: 'Current module not connected',
        variant: 'destructive',
      })
    }
  }

  const handleRefreshBoardConnections = async () => {
    try {
      const response = await refreshBoardConnections()
      toast({
        title: 'Board connections refreshed',
        description: response.data.message,
      })
    } catch (error: any) {
      console.error('Failed to refresh board connections:', error)
      toast({
        title: 'Refresh failed',
        description: error.response?.data?.message,
        variant: 'destructive',
      })
    }
  }

  // Without the question (Settings, Appearance): the button stops the run.
  const stopConfirm = (trigger: React.ReactElement) => !confirmStop
    ? cloneElement(trigger, { onClick: () => { void handleStopRun() } })
    : (
    <ConfirmAction
      trigger={trigger}
      title={stopRunTitle(runNumber, elapsed)}
      description={<StopRunBody saving={saveData} />}
      confirmLabel={runNumber !== null ? `Stop run ${runNumber}` : 'Stop run'}
      onConfirm={handleStopRun}
    />
  )

  const typeLabel = runType ? runTypeLabel(runTypes, runType) : ''
  // Running: what is being taken, as one line (the inputs, greyed out, said
  // the same at four times the height).
  const runDescription = [
    targetName.trim() || 'Untitled run',
    typeLabel,
    ...runFields.map((f) => parameterLine(f, parameters[f.key])),
  ].filter(Boolean).join(' · ')

  const waveformText = details.waveforms > 0
    ? `waveforms (${details.waveforms} of ${details.waveformBoards} board${details.waveformBoards === 1 ? '' : 's'})`
    : ''
  // What else goes into the run directory, as seen: one quiet line.
  // Nothing is written with saving off, so nothing is listed then.
  const alsoWritten = !saveData ? ''
    : isRunning
      ? [details.currentLog && 'beam current', details.statsLog && (details.statsCount ? `${details.statsCount} monitored value${details.statsCount === 1 ? '' : 's'}` : 'stats.csv (no values chosen)'), waveformText].filter(Boolean).join(', ')
      : waveformText

  // A viewer sees the run, not the controls the server would refuse them.
  const viewer = !useAccount().canOperate

  const recordingTone = {
    ok: 'text-muted-foreground', muted: 'text-muted-foreground',
    warning: 'font-semibold text-warning', danger: 'font-semibold text-destructive',
  }[recording.tone]

  return (
    <Card id="run-control" ref={cardRef} className="scroll-mt-28">
      <ViewerReadOnly>
      {/* A flex column, not a grid: the folding run form below takes back
          its gap with a negative margin, which a grid row cannot. */}
      <div className="flex flex-col gap-3 p-4">
        {/* Which run, its state and time, in one line. */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h2 className="text-xl font-semibold tabular-nums">
            {runBadge.tuning ? 'Tuner session'
              : runNumber === null ? 'Run'
              : isRunning ? (
                <Link href={runHref(runNumber)} className="rounded-sm underline-offset-4 hover:underline"
                      title="Open in the Logbook">
                  Run {runNumber}
                </Link>
              ) : (
                <button type="button" onClick={openRunEditor} disabled={checking}
                        title="Change run number"
                        className="group inline-flex items-baseline gap-1.5 rounded-sm hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:hover:text-foreground">
                  Next: run {runNumber}
                  <Pencil className="h-3.5 w-3.5 self-center opacity-50 group-hover:opacity-100" aria-hidden="true" />
                </button>
              )}
          </h2>
          <StatusBadge
            state={checking && !unreachable ? 'unknown' : runBadge.state}
            label={checking && !unreachable ? 'Checking' : runBadge.label}
            title={runBadge.title}
          />
          {isRunning && !checking && (
            <time className="text-sm tabular-nums text-muted-foreground" title="Run time">{formatElapsed(elapsed)}</time>
          )}
          {/* Kept mounted after the run stops, so a note being typed is not lost. */}
          {!viewer && (
            <QuickNoteButton runNumber={runNumber} className="ml-auto h-8 px-2 text-xs"
                             hidden={!(isRunning && !runBadge.tuning && saveData)} />
          )}
        </div>
        {isRunning ? (
          !runBadge.tuning && <p className="-mt-2 truncate text-sm text-muted-foreground" title={runDescription}>{runDescription}</p>
        ) : (reusedUnsaved || leftoverUnfinished || lastRun) && (
          <p className="-mt-2 truncate text-sm text-muted-foreground">
            {reusedUnsaved ? (
              <span className="text-destructive">
                Run {runNumber} was not saved. Its number is used again.
              </span>
            ) : leftoverUnfinished ? (
              <Link href={runHref(runNumber!)} className="font-medium text-warning underline underline-offset-2"
                    title="Start asks before overwriting it">
                Run {runNumber} never stopped properly
              </Link>
            ) : lastRun && (
              <>Last: <Link href={runHref(lastRun.number)} className="underline underline-offset-2 hover:text-foreground">run {lastRun.number}</Link>, {formatElapsed(lastRun.duration)}</>
            )}
          </p>
        )}

        {/* Whether raw data is written, and the one action, together. */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-t pt-3">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
            {/* What the run keeps, in one place: nothing, the raw data, the
                coincidence file, or both. The coincidence choices appear once
                a gate writes to the file (Coincidences page). */}
            <Label htmlFor="save-data-select" className="shrink-0">Save</Label>
            <Select value={checking ? undefined : mode} onValueChange={(v) => changeSave(v as SaveMode)}
                    disabled={isRunning || checking}>
              <SelectTrigger id="save-data-select" className="h-8 w-auto gap-1 pointer-coarse:h-10"
                             aria-describedby="save-data-state"><SelectValue placeholder="…" /></SelectTrigger>
              <SelectContent>
                <SelectItem value="none">{SAVE_MODE_LABELS.none}</SelectItem>
                <SelectItem value="raw">{SAVE_MODE_LABELS.raw}</SelectItem>
                {(offerCoincidences || mode === 'both') && <SelectItem value="both">{SAVE_MODE_LABELS.both}</SelectItem>}
                {(offerCoincidences || mode === 'coinc') && <SelectItem value="coinc">{SAVE_MODE_LABELS.coinc}</SelectItem>}
              </SelectContent>
            </Select>
            {coincidencesOnly && isRunning && coincBytes !== null && (
              <span className="text-sm text-muted-foreground">Coincidence file {(coincBytes / 1e6).toFixed(1)} MB</span>
            )}
            {coincidencesOnly && startRefused && (
              <span className="basis-full text-xs font-medium text-destructive">
                Will not start: {startRefused}.
              </span>
            )}
            {recording.kind !== 'checking' && recording.kind !== 'will-save' && !(coincidencesOnly && recording.kind === 'writing') && (
              <span id="save-data-state" className={cn('text-sm', recordingTone)}>
                {recording.text}
              </span>
            )}
          </div>
          {viewer ? null : acquiring ? (
            <Button onClick={handleReset} variant="destructiveOutline" className="min-w-32">
              <AlertTriangle className="mr-2 h-4 w-4" />
              Reset acquisition
            </Button>
          ) : isRunning ? stopConfirm(
            <Button variant="destructive" className="min-w-32" disabled={stopping}>
              <StopCircle className="mr-2 h-4 w-4" />
              Stop run
            </Button>,
          ) : (
            <Button onClick={handleStartRun} variant="success" className="min-w-32"
                    disabled={starting || checking || !!(coincidencesOnly && startRefused)
                      || !!(saveData && parametersProblem)}
                    title={saveData && parametersProblem ? parametersProblem : undefined}>
              <PlayCircle className="mr-2 h-4 w-4" />
              {starting ? 'Starting…' : 'Start run'}
            </Button>
          )}
        </div>

        {((stopFailed && isRunning) || (resetFailed && acquiring)) && !viewer && (
          <div className="rounded-md border border-destructive bg-destructive/10 p-3" role="alert">
            <p className="mb-2 text-sm font-semibold text-destructive">
              {isRunning ? 'The run did not stop.' : 'The boards did not stop.'}
            </p>
            <p className="mb-3 text-xs text-muted-foreground">
              {isRunning ? 'Try Stop run again first.' : 'Try Reset acquisition again first.'}
            </p>
            <ConfirmAction
              trigger={
                <Button type="button" variant="destructive" className="w-full">
                  <AlertTriangle className="mr-2 h-4 w-4" />
                  Force reset acquisition
                </Button>
              }
              title="Force reset the acquisition?"
              description={<>{forceResetText(runNumber, !isRunning).map((line) => <p key={line}>{line}</p>)}</>}
              confirmLabel="Force reset acquisition"
              onConfirm={handleForceReset}
            />
          </div>
        )}

        {/* The next run's description: only before Start (during a run it is
            the line under the run number). It folds away rather than vanishing:
            the rows collapse to nothing (and back on Stop) in 200 ms; the
            negative margin takes back the card's gap so nothing is left. Kept
            mounted while folded, so inert keeps it out of the tab order. */}
        {!viewer && <div
          className={cn(
            'grid motion-safe:transition-[grid-template-rows,opacity,margin] motion-safe:duration-200 motion-safe:ease-out',
            isRunning ? '-mt-3 grid-rows-[0fr] opacity-0' : 'grid-rows-[1fr] opacity-100',
          )}
          aria-hidden={isRunning || undefined}
          ref={(el) => { if (el) el.inert = isRunning }}
        >
          {/* Padded out and pulled back by the same 4 px so the inputs' focus
              rings are not clipped. */}
          <div className="-m-1 min-h-0 overflow-hidden p-1">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="targetName">Run name <span className="font-normal text-muted-foreground">(optional)</span></Label>
              <Input id="targetName" type="text" value={targetName} placeholder="Untitled run"
                     onChange={(e) => setTargetName(e.target.value)} />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="targetType">Run type <span className="font-normal text-muted-foreground">(optional)</span></Label>
              <Select value={runType} onValueChange={(value) => setRunType(value)}>
                <SelectTrigger id="targetType">
                  <SelectValue placeholder="Unspecified run type" />
                </SelectTrigger>
                <SelectContent position="popper">
                  {runTypeChoices(runTypes, runType).map((type) => (
                    <SelectItem key={type.value} value={type.value}>{type.label}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <RunParameterInputs
              fields={runFields}
              values={parameters}
              onChange={(key, value) => {
                editedParameters.current.add(key)
                setParameters((p) => ({ ...p, [key]: value }))
              }}
              idPrefix="run-parameter"
            />
          </div>
          </div>
        </div>}
        {!isRunning && !viewer && parametersProblem && (
          <p role="alert" className="text-sm text-destructive">
            {parametersProblem}{saveData ? ' Fix it to start the run.' : ''}
          </p>
        )}

        {/* One level down: what else is written, the acquisition settings and
            the recovery actions. */}
        <Collapsible open={maintenanceOpen} onOpenChange={setMaintenanceOpen}>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-t pt-2 text-xs text-muted-foreground">
            <span className="mr-auto min-w-0">{alsoWritten ? `Also written: ${alsoWritten}` : ''}</span>
            {onOpenSettings && !viewer && (
              <Button type="button" variant="ghost" size="sm" className="h-8 px-2 text-xs" onClick={onOpenSettings}>
                <Cog className="mr-1.5 h-3.5 w-3.5" />
                Acquisition settings
              </Button>
            )}
            {!viewer && <CollapsibleTrigger asChild>
              <Button type="button" variant="ghost" size="sm" className="h-8 px-2 text-xs">
                <Wrench className="mr-1.5 h-3.5 w-3.5" />
                Maintenance
                <ChevronDown className={cn('ml-1 h-3.5 w-3.5 transition-transform', maintenanceOpen && 'rotate-180')} />
              </Button>
            </CollapsibleTrigger>}
          </div>
          <CollapsibleContent className="pt-2">
            <div className="grid gap-2 sm:grid-cols-2">
              <Button type="button" onClick={handleConnectCurrentModule} variant="outline">
                <Plug className="mr-2 h-4 w-4" />
                Connect current module
              </Button>
              <Button type="button" onClick={handleRefreshBoardConnections} variant="outline" disabled={isRunning}>
                <Wifi className="mr-2 h-4 w-4" />
                Refresh board connections
              </Button>
              <ConfirmAction
                trigger={
                  <Button type="button" className="sm:col-span-2" variant="destructiveOutline" disabled={isRunning}
                          title={isRunning ? 'Stop the run first' : undefined}>
                    <AlertTriangle className="mr-2 h-4 w-4" />
                    Reset acquisition
                  </Button>
                }
                title="Reset the acquisition?"
                description={
                  <p>
                    For a stuck acquisition. The boards reconnect
                    {currentEnabled ? ' and the current module stops logging' : ''}.
                    Saved runs are kept.
                  </p>
                }
                confirmLabel="Reset acquisition"
                onConfirm={handleReset}
              />
            </div>
          </CollapsibleContent>
        </Collapsible>
      </div>

      <Dialog open={runEditorOpen} onOpenChange={(open) => open ? openRunEditor() : setRunEditorOpen(false)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Next run</DialogTitle>
            <DialogDescription>
              {saveData
                ? 'Goes up by one after each saved run.'
                : 'Stays the same while saving is off.'}
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-2 py-2">
            <Label htmlFor="run-number-draft">Run number</Label>
            <div className="flex items-center gap-3">
              <Input
                id="run-number-draft"
                type="number"
                min={0}
                className="h-9 w-24 tabular-nums"
                value={runDraftText}
                onChange={(e) => {
                  setRunDraftText(e.target.value)
                  const parsed = parseInt(e.target.value, 10)
                  if (!isNaN(parsed) && parsed >= 0 && parsed <= 2147483647) setRunDraft(parsed)
                }}
                onBlur={() => applyRunDraft(runDraft)}
                onKeyDown={(e) => { if (e.key === 'Enter') void commitRunNumber() }}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setRunEditorOpen(false)}>Cancel</Button>
            <Button onClick={commitRunNumber} disabled={savingRunNumber}>
              {savingRunNumber ? 'Setting…' : 'Set run number'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Directory Override Confirmation Dialog. Starting under the next free
          number is the main answer: an earlier run's files are only ever
          overwritten on purpose. */}
      <AlertDialog open={showOverrideDialog} onOpenChange={setShowOverrideDialog}>
        <AlertDialogContent className="w-[calc(100%-2rem)] max-w-md rounded-lg">
          <AlertDialogHeader>
            <AlertDialogTitle>{`Overwrite run ${runNumber}?`}</AlertDialogTitle>
            <AlertDialogDescription asChild>
              <div className="space-y-2 text-sm text-muted-foreground">
                <p>
                  It is archived as run{runNumber}.overwritten-&lt;time&gt;, with its record.
                </p>
                {overwriteInfo?.known && (
                  <p className="rounded-md border bg-muted/40 px-3 py-2 text-foreground">
                    <span className="font-semibold">{overwriteInfo.name || 'Untitled run'}</span>
                    {overwriteInfo.start && <>, started {formatRunDate(overwriteInfo.start)}</>}
                    {overwriteInfo.end
                      ? <>, ended {formatRunDate(overwriteInfo.end)}.</>
                      : <>, <span className="font-semibold text-warning">never stopped properly</span>.</>}
                  </p>
                )}
              </div>
            </AlertDialogDescription>
          </AlertDialogHeader>
          {/* Three buttons do not fit one line of this dialog: they wrap, the main one last. */}
          <AlertDialogFooter className="gap-2 max-sm:flex-col sm:flex-wrap sm:space-x-0">
            <AlertDialogCancel className="mt-0 pointer-coarse:min-h-11">Cancel</AlertDialogCancel>
            <AlertDialogAction
              className={cn(buttonVariants({ variant: 'outline' }), 'border-destructive/50 text-destructive hover:bg-destructive/10 hover:text-destructive pointer-coarse:min-h-11')}
              onClick={() => { void startAfterOverwrite() }}
            >
              Overwrite run {runNumber}
            </AlertDialogAction>
            {overwriteInfo?.nextFree != null && (
              <AlertDialogAction
                className={cn(buttonVariants({ variant: 'success' }), 'pointer-coarse:min-h-11')}
                onClick={() => { void startAsNextFree() }}
              >
                Start as run {overwriteInfo.nextFree} instead
              </AlertDialogAction>
            )}
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      </ViewerReadOnly>
    </Card>
  )
}
