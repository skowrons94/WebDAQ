'use client'

import { useState, useEffect, useRef } from 'react'
import {
  AlertTriangle,
  ChevronDown,
  PlayCircle,
  Plug,
  StopCircle,
  Wifi,
  Wrench,
} from "lucide-react"

import { Label } from "@/components/ui/label"
import { Input } from "@/components/ui/input"
import { Select, SelectTrigger, SelectContent, SelectItem, SelectValue } from "@/components/ui/select"
import { ConfirmAction } from "@/components/ui/confirm-action"
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button, buttonVariants } from "@/components/ui/button"
import { formatRunDate } from "@/lib/run-rows"
import { cn } from "@/lib/utils"
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { useToast } from '@/components/ui/use-toast'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import {
  startRun,
  setSaveData,
  setLimitDataSize,
  setDataSizeLimit,
  setRunNumber,
  checkRunDirectoryExists,
  getStartTime,
  startAcquisitionCurrent,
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
  startStatsRun,
  stopStatsRun,
  stopAcquisitionCurrent,
  getRunStatus,
  runGoingRefusal,
  getSaveData,
} from '@/lib/api'
import useRunControlStore from '@/store/run-control-store'
import { useVisualizationStore } from '@/store/visualization-settings-store'
import { useGrafanaAlertsStore } from '@/store/grafana-alerts-store'
import { unpauseAlertNonBlocking } from '@/lib/grafana-api'
import type { RunParameters } from '@/lib/api'
import {
  RunParameterInputs, parameterPayload, parameterProblem, runTypeLabel, useRunFields, useRunTypes,
} from '@/components/run-parameters'
import { runTypeChoices } from '@/lib/run-parameters'
import { useCurrentModuleType } from '@/hooks/use-current-module'
import { forceResetSequence, stopRunSequence } from '@/lib/run-actions'
import { noteRunAction } from '@/hooks/use-run-status'
import { StopRunBody } from '@/components/stop-run-body'
import { runSideEffects } from '@/lib/side-effects'
import { notifyRunsChanged } from '@/components/recent-runs'

/** The toast for a start that failed. A 409 is the server refusing because a
 *  run is going (started from another page): said as such, not as a fault. */
function startFailedToast(error: unknown) {
  const refusal = runGoingRefusal(error)
  if (refusal) {
    return { title: 'A run is going', description: `${refusal} Nothing was started.`, variant: 'destructive' as const }
  }
  const serverMessage = (error as { response?: { data?: { message?: string } } })?.response?.data?.message
  return {
    title: 'Error',
    description: serverMessage
      ? `Failed to start the run: ${serverMessage}`
      : 'Failed to start the run. Please check all parameters and try again.',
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
}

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
}: RunControlButtonsProps) {
  const { toast } = useToast()
  const setIsRunningStore = useRunControlStore((state) => state.setIsRunning)
  const setStartTimeStore = useRunControlStore((state) => state.setStartTime)
  const currentWanted = useVisualizationStore((state) => state.settings.currentEnabled !== false)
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
  // On a phone during a run the form (all greyed out) is folded to one line;
  // this opens it to read the run's details.
  const [phoneDetailsOpen, setPhoneDetailsOpen] = useState(false)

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
  useEffect(() => {
    setParameters((typed) => {
      const next: Record<string, string> = {}
      for (const field of runFields) {
        const last = lastParameters[field.key]?.value
        next[field.key] = typed[field.key] ?? (field.carry_over && last != null ? String(last) : '')
      }
      return next
    })
  }, [runFields, lastParameters])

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
    if (runNumber === null) {
      toast({
        title: 'Error',
        description: 'Run number is not set. Please set a run number before starting.',
        variant: 'destructive',
      })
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
      await startRunProcess()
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
        : { title: 'Error', description: `Could not set the run number to ${next}.`, variant: 'destructive' })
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
          description: 'A run was started from somewhere else: this page was out of date and has changed nothing. Stop that run first.',
          variant: 'destructive',
        })
        return
      }
      await setRunNumber(runNumber!)
      const directoryExists = await checkRunDirectoryExists()
      await setSaveData(save)
      onSaveDataChange?.(save)

      // Only confirm when the run directory already exists (would be overwritten).
      if (directoryExists) {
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
  const startRunProcess = async (n: number | null = runNumber) => {
    if (n === null) {
      toast({
        title: 'Error',
        description: 'Run number is not set. Please set a run number before starting.',
        variant: 'destructive',
      })
      return
    }

    const saveData = pendingSave.current
    // What this start opened before the DAQ itself, to close again if the
    // DAQ does not start: left on, they kept writing into data/run<N>.
    let currentStarted = false
    let statsStarted = false
    let daqStarted = false
    try {
      toast({
        title: 'Starting run…',
        description: `Please wait while run ${n} is being started.`,
      })

      // Configure acquisition parameters
      await setSaveData(saveData)
      await setLimitDataSize(limitFileSize)
      if (limitFileSize) {
        await setDataSizeLimit(parseInt(fileSizeLimit))
      }

      // Waveform recording is configured per-board ahead of time (see the
      // board cards), so its persisted register state is used as-is here.

      // Start current measurement if data saving is enabled and current
      // acquisition has not been disabled in the settings.
      //
      // Neither of these may stop the run. They used to be awaited bare, so a
      // picoammeter that was conRunNumberected but not sampling answered 4xx, threw,
      // and the DAQ was never started at all — the operator saw only "Failed to
      // start the run" and lost beam time to a monitor. A run without its
      // current log or its stats.csv is worth far more than no run.
      const sideEffects: string[] = []
      if (saveData) {
        if (currentEnabled) {
          try {
            await startAcquisitionCurrent(String(n))
            currentStarted = true
          } catch (error) {
            console.error('Current recording did not start:', error)
            sideEffects.push('beam current is not being recorded')
          }
        }
        try {
          await startStatsRun(n)
          statsStarted = true
        } catch (error) {
          console.error('stats.csv did not start:', error)
          sideEffects.push('stats.csv is not being written')
        }
      }

      // (The dashboard takes its own reference for "since run start" from the
      // first reading of the run, so nothing needs to be stashed here: a value
      // in this browser's localStorage was useless to every other browser, and
      // wrong for a run started from the Tuner.)

      // Start the actual DAQ run
      await startRun()
      daqStarted = true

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
          warning: 'the run start time could not be read',
          run: async () => {
            const newStartTime = await getStartTime()
            if (typeof newStartTime === 'string') {
              onStartTimeChange(newStartTime)
              setStartTimeStore(newStartTime)
            }
          },
        },
        saveData && {
          warning: 'the run name and type were not saved to the Logbook',
          run: () => addRunMetadata(n, targetName, runType, parameterPayload(runFields, parameters)),
        },
        {
          // Activate (unpause) Grafana alerts selected for auto-management
          warning: 'the auto-managed Grafana alerts were not unpaused',
          run: () => autoManageUids.forEach((uid) => unpauseAlertNonBlocking(uid)),
        },
      ]))
      // Recent runs re-reads now that the name and type are recorded: read at
      // the moment the run started, the row was still "Untitled run".
      notifyRunsChanged()

      toast({
        title: sideEffects.length ? 'Run started (with warnings)' : 'Run started',
        description: sideEffects.length
          ? `Run ${n} is acquiring, but ${sideEffects.join(' and ')}.`
          : `Run ${n} started successfully with all parameters set.`,
        variant: sideEffects.length ? 'destructive' : undefined,
      })
    } catch (error) {
      console.error('Failed to start run:', error)
      if (!daqStarted) {
        // Best effort: a failure here is only logged, the toast below says
        // what matters (the run did not start).
        if (currentStarted) await stopAcquisitionCurrent().catch((e) => console.error('Current recording did not stop:', e))
        if (statsStarted) await stopStatsRun().catch((e) => console.error('stats.csv did not stop:', e))
      }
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
      toast({
        title: 'Stopping run…',
        description: 'Please wait while the run is being stopped.',
      })

      // Stop DAQ, then current measurement and stats.csv (lib/run-actions.ts,
      // shared with the phone run bar). The displayed state is cleared only
      // once the DAQ has really stopped: a failed stop leaves it running.
      const { warnings } = await stopRunSequence(saveData)

      onIsRunningChange(false)
      onStartTimeChange(null)
      setIsRunningStore(false)
      setStartTimeStore(null)

      toast({
        title: warnings.length ? 'Run stopped (with warnings)' : 'Run stopped',
        description: warnings.length
          ? `The DAQ is stopped, but ${warnings.join(' and ')}.`
          : 'The run has been stopped.',
        variant: warnings.length ? 'destructive' : undefined,
      })

      setStopFailed(false)
      notifyRunsChanged()
      // Update run number for next run
      const newRunNumber = await getCurrentRunNumber()
      onRunNumberChange(newRunNumber)
    } catch (error) {
      console.error('Failed to stop run:', (error as Error)?.message ?? error)
      // The run may be stuck as "running" on the server. Offer the forced
      // reset (below the Stop button), which Reset acquisition otherwise is
      // not during a run.
      setStopFailed(true)
      toast({
        title: 'The run is still going',
        description: 'Failed to stop the run. Try again; if it keeps failing, use "Force reset acquisition".',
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
    try {
      const { warnings, nextRun } = await forceResetSequence(runNumber, saveData)
      onIsRunningChange(false)
      onStartTimeChange(null)
      if (nextRun !== null) onRunNumberChange(nextRun)
      toast({
        title: 'Acquisition reset',
        description: [
          `The DAQ is stopped. Run ${runNumber ?? ''} may be incomplete: check it in the Logbook.`,
          nextRun !== null ? `The next run is ${nextRun}.` : '',
          warnings.length ? `Also: ${warnings.join('; ')}.` : '',
        ].filter(Boolean).join(' '),
        variant: warnings.length ? 'destructive' : undefined,
      })
    } catch (error) {
      console.error('Force reset failed:', (error as Error)?.message ?? error)
      toast({ title: 'Reset failed', description: 'The acquisition could not be reset. See Troubleshoot, or stop the server.', variant: 'destructive' })
    }
  }


  /**
   * Stops any running acquisition and resets the current measurement device.
   */
  const handleReset = async () => {
    try {
      toast({
        title: 'Resetting acquisition…',
        description: 'Please wait while the acquisition is reset.',
      })

      // reset() resolves to 0 on success and -1 on failure. The current
      // device is reset only after the DAQ reset succeeded. The button is
      // disabled during a run (as on Troubleshoot): the server's reset tears
      // the acquisition down without closing the run's current log or stats.
      const result = await reset()
      if (result === -1) {
        toast({
          title: 'Error',
          description: 'Failed to reset the acquisition.',
          variant: 'destructive',
        })
        return
      }
      if (currentEnabled) {
        await resetDeviceCurrent()
      }

      toast({
        title: 'Acquisition reset',
        description: 'The acquisition has been reset.',
      })
    } catch (error) {
      console.error('Failed to reset parameters:', error)
      toast({
        title: 'Error',
        description: 'Failed to reset the acquisition. Please try again.',
        variant: 'destructive',
      })
    }
  }

  const handleConnectCurrentModule = async () => {
    try {
      const moduleType = await getCurrentModuleType()
      if (moduleType.module_type === 'tetramm') {
        await setIpPortCurrent(ipCurrent, portCurrent)
      }
      await connectCurrent()
      toast({
        title: 'Current module connected',
        description: 'The current module is ready for beam monitoring.',
      })
    } catch (error) {
      console.error('Failed to connect current module:', error)
      toast({
        title: 'Connection failed',
        description: 'Could not connect the current module.',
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
        description: error.response?.data?.message || 'Could not refresh board connections.',
        variant: 'destructive',
      })
    }
  }

  const stopConfirm = (trigger: React.ReactElement) => (
    <ConfirmAction
      trigger={trigger}
      title={runNumber !== null ? `Stop run ${runNumber}?` : 'Stop the run?'}
      description={<StopRunBody elapsed={elapsed} saving={saveData} />}
      confirmLabel={runNumber !== null ? `Stop run ${runNumber}` : 'Stop run'}
      onConfirm={handleStopRun}
    />
  )

  // Phones, during a run: one line (what is being taken, and Stop) instead of
  // a screen of disabled fields above the beam and the rates.
  const folded = isRunning && !phoneDetailsOpen

  return (
    <Card id="run-control" ref={cardRef} className="scroll-mt-28">
      <CardHeader className={cn('pb-4', folded && 'max-md:p-3')}>
        <CardTitle className={cn(folded && 'max-md:hidden')}>Run setup &amp; control</CardTitle>
        {isRunning && (
          <div className="flex items-center gap-2 md:hidden">
            <button
              type="button"
              onClick={() => setPhoneDetailsOpen((o) => !o)}
              aria-expanded={phoneDetailsOpen}
              className="flex min-h-10 min-w-0 flex-1 items-center gap-1.5 rounded-md text-left text-sm"
            >
              <span className="min-w-0 truncate">
                <span className="font-semibold">{runNumber !== null ? `Run ${runNumber}` : 'Run'}</span>
                {' · '}{targetName.trim() || 'Untitled'}{runType ? ` · ${runTypeLabel(runTypes, runType)}` : ''}
              </span>
              <ChevronDown className={cn('h-4 w-4 shrink-0 text-muted-foreground transition-transform', phoneDetailsOpen && 'rotate-180')} aria-hidden="true" />
              <span className="sr-only">{phoneDetailsOpen ? 'Fold the run details' : 'Show the run details'}</span>
            </button>
            {stopConfirm(
              <Button variant="destructive" className="h-10 shrink-0" disabled={stopping}>
                <StopCircle className="mr-1.5 h-4 w-4" />
                Stop…
              </Button>,
            )}
          </div>
        )}
      </CardHeader>
      <CardContent className={cn('grid gap-4', folded && 'max-md:hidden')}>
        {/* Metadata Input Fields */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-2">
            <Label htmlFor="targetName">Run name</Label>
            <Input
              id="targetName"
              type="text"
              value={targetName}
              onChange={(e) => setTargetName(e.target.value)}
              disabled={isRunning}
            />
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor="targetType">Run type</Label>
            <Select value={runType} onValueChange={(value) => setRunType(value)} disabled={isRunning}>
              <SelectTrigger id="targetType">
                <SelectValue placeholder="Select" />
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
            onChange={(key, value) => setParameters((p) => ({ ...p, [key]: value }))}
            disabled={isRunning}
            idPrefix="run-parameter"
          />
        </div>
        {!isRunning && parametersProblem && (
          <p role="alert" className="text-sm text-destructive">
            {parametersProblem} It would not be saved to the Logbook.
          </p>
        )}

        {/* Primary Control Buttons. Start is green and Stop red, never the
            brand rose, so the two cannot be mistaken for each other. Stop asks
            first: it ends the run for everyone. */}
        <div className="grid grid-cols-2 gap-3 border-t pt-4">
          <Button
            onClick={handleStartRun}
            className="w-full"
            variant={isRunning ? 'outline' : 'success'}
            disabled={isRunning || starting}
          >
            <PlayCircle className="mr-2 h-4 w-4" />
            Start run
          </Button>
          {stopConfirm(
            <Button
              variant={isRunning ? 'destructive' : 'outline'}
              className="w-full"
              disabled={!isRunning || stopping}
            >
              <StopCircle className="mr-2 h-4 w-4" />
              Stop run
            </Button>,
          )}
        </div>

        {/* Not a block — a run can start without them — but the Logbook entry
            would read "Untitled run" / "Unspecified run type". */}
        {!isRunning && (!targetName.trim() || !runType) && (
          <p className="-mt-2 text-xs text-muted-foreground" role="note">
            {!targetName.trim() && !runType
              ? 'No run name or run type: the Logbook entry will be untitled and of unspecified type.'
              : !runType
                ? 'No run type: the Logbook entry will say "Unspecified run type".'
                : 'No run name: the Logbook entry will say "Untitled run".'}
          </p>
        )}

        {stopFailed && isRunning && (
          <div className="rounded-md border border-destructive bg-destructive/10 p-3" role="alert">
            <p className="mb-2 text-sm font-semibold text-destructive">The run did not stop.</p>
            <p className="mb-3 text-xs text-muted-foreground">
              Try Stop run again first. If the DAQ is stuck, force a reset.
            </p>
            <ConfirmAction
              trigger={
                <Button type="button" variant="destructive" className="w-full">
                  <AlertTriangle className="mr-2 h-4 w-4" />
                  Force reset acquisition
                </Button>
              }
              title="Force a reset of the acquisition?"
              description={
                <>
                  <p className="font-semibold text-destructive">
                    Use this only when Stop run keeps failing.
                  </p>
                  <p>
                    The CAEN acquisition is torn down and the server&apos;s running flag is
                    cleared, whatever state they are in; the current log and stats.csv are
                    closed. Run{runNumber !== null ? ` ${runNumber}` : ''} may be incomplete: its last
                    data may be missing, and it may not be closed in the Logbook. The
                    auto-managed Grafana alerts are paused, and with saving on the run number
                    moves on{runNumber !== null ? ` to ${runNumber + 1}` : ''}, so the next Start does not overwrite it.
                  </p>
                </>
              }
              confirmLabel="Force reset acquisition"
              onConfirm={handleForceReset}
            />
          </div>
        )}

        <Collapsible open={maintenanceOpen} onOpenChange={setMaintenanceOpen}>
          {/* Reset total charge is no longer here, next to Stop run: it lives
              in the Beam control card's menu, with the total it zeroes. */}
          <div className="grid items-start gap-2">
            <CollapsibleTrigger asChild>
              <Button type="button" variant="ghost" className="w-full justify-between px-2">
                <span className="flex items-center">
                  <Wrench className="mr-2 h-4 w-4" />
                  Maintenance
                </span>
                <ChevronDown className={`h-4 w-4 transition-transform ${
                  maintenanceOpen ? 'rotate-180' : ''
                }`} />
              </Button>
            </CollapsibleTrigger>
            <CollapsibleContent className="pt-2">
              <div className="grid gap-2 rounded-md border bg-muted/20 p-3 sm:grid-cols-2">
                <Button
                  type="button"
                  onClick={handleConnectCurrentModule}
                  variant="outline"
                >
                  <Plug className="mr-2 h-4 w-4" />
                  Connect current module
                </Button>
                <Button
                  type="button"
                  onClick={handleRefreshBoardConnections}
                  variant="outline"
                  disabled={isRunning}
                >
                  <Wifi className="mr-2 h-4 w-4" />
                  Refresh board connections
                </Button>
                <div className="rounded-md border border-destructive/30 bg-destructive/5 p-3 sm:col-span-2">
                  <p className="mb-3 text-xs text-muted-foreground">
                    {isRunning
                      ? 'Stop the run first: the acquisition cannot be reset while a run is going.'
                      : 'Reset the acquisition only when recovery is required.'}
                  </p>
                  <ConfirmAction
                    trigger={
                      <Button
                        type="button"
                        className="w-full"
                        variant="destructive"
                        disabled={isRunning}
                      >
                        <AlertTriangle className="mr-2 h-4 w-4" />
                        Reset acquisition
                      </Button>
                    }
                    title="Reset the acquisition?"
                    description={
                      <p>
                        The CAEN acquisition and board monitoring are torn down and the boards
                        are handed back to the probe layer, ready to start again
                        {currentEnabled ? '; the current module is reset and stops logging' : ''}.
                        Use it only to recover from a stuck acquisition. Saved runs are not touched.
                      </p>
                    }
                    confirmLabel="Reset acquisition"
                    onConfirm={handleReset}
                  />
                </div>
              </div>
            </CollapsibleContent>
          </div>
        </Collapsible>
      </CardContent>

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
                  Run {runNumber} already has a data directory. Starting it again writes into it
                  and overwrites the files of the earlier run {runNumber}.
                </p>
                {overwriteInfo?.known && (
                  <p className="rounded-md border bg-muted/40 px-3 py-2 text-foreground">
                    <span className="font-semibold">{overwriteInfo.name || 'Untitled run'}</span>
                    {overwriteInfo.start && <>, started {formatRunDate(overwriteInfo.start)}</>}
                    {overwriteInfo.end
                      ? <>, ended {formatRunDate(overwriteInfo.end)}.</>
                      : <>: <span className="font-semibold text-warning">never stopped properly</span> (the server went down during it?).</>}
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
    </Card>
  )
}
