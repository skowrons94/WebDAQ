'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { usePathname, useRouter } from 'next/navigation'
import { AlertTriangle, PlayCircle, StopCircle } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { StatusBadge } from '@/components/ui/status-badge'
import { useToast } from '@/components/ui/use-toast'
import { formatElapsed, useElapsed } from '@/components/run-status-indicator'
import { useRunStatus } from '@/hooks/use-run-status'
import { deriveRunBadge } from '@/hooks/use-run-badge'
import { getDataCurrent, getSaveData } from '@/lib/api'
import { StopRunBody, stopRunTitle } from '@/components/stop-run-body'
import { useAccount } from '@/hooks/use-account'
import { QuickNoteButton } from '@/components/run-notes-editor'
import { forceResetSequence, forceResetText, stopRunSequence, stopToast } from '@/lib/run-actions'
import useRunControlStore from '@/store/run-control-store'
import { formatHz } from '@/lib/format-rate'
import { useDashboardTabStore } from '@/store/dashboard-tab-store'
import { useVisualizationStore } from '@/store/visualization-settings-store'
import { signed } from '@/lib/run-rows'
import { runHref } from '@/lib/run-rows'

// One rate format on every page (lib/format-rate.ts).
export const formatRate = (hz: number) => formatHz(hz)

/**
 * The phone's run bar: fixed at the bottom of every page below 768 px, so the
 * run state, the total rate, the beam current and the way to Start or Stop
 * are always one thumb away (the run controls are three screens down on the
 * overview).
 *
 * - Running: Stop, behind the same confirmation as the dashboard's Stop Run,
 *   and the same stop sequence (lib/run-actions.ts).
 * - Stopped: "Start…" opens the dashboard's Run control (run name, type,
 *   saving and the overwrite check all live there), it does not start a run
 *   by itself.
 *
 * The layout mounts it (lazily) only on a phone-width screen, so it costs
 * desktops neither code nor polling.
 */
export function RunBar() {
  const { toast } = useToast()
  const router = useRouter()
  const pathname = usePathname()
  const setDashboardTab = useDashboardTabStore((s) => s.setTab)
  const { known, isRunning, startTime, runNumber, boardError, totalRate, unreachable, stopFailed, saving, unsavedRun, leftoverRun, acquiring } = useRunStatus()
  // A viewer gets the status only: the server refuses their Start, Stop and notes.
  const viewer = !useAccount().canOperate
  const elapsed = useElapsed(isRunning, startTime)
  const currentEnabled = useVisualizationStore((s) => s.settings.currentEnabled !== false)
  const confirmStop = useVisualizationStore((s) => s.settings.confirmStop !== false)
  const [beam, setBeam] = useState<number | null>(null)
  const [stopping, setStopping] = useState(false)
  const [savingNow, setSavingNow] = useState<boolean | null>(null)
  // While a text field has the focus (a note, a run name) the on-screen
  // keyboard is up and this bar would sit on top of what is being typed:
  // step aside until the field is left.
  const [typing, setTyping] = useState(false)
  useEffect(() => {
    const isField = (el: EventTarget | null) => el instanceof HTMLElement
      && (el.tagName === 'TEXTAREA' || el.isContentEditable
        || (el.tagName === 'INPUT' && !['checkbox', 'radio', 'button', 'submit', 'range'].includes((el as HTMLInputElement).type)))
    const onIn = (e: FocusEvent) => { if (isField(e.target)) setTyping(true) }
    const onOut = () => setTimeout(() => setTyping(isField(document.activeElement)), 0)
    document.addEventListener('focusin', onIn)
    document.addEventListener('focusout', onOut)
    return () => {
      document.removeEventListener('focusin', onIn)
      document.removeEventListener('focusout', onOut)
    }
  }, [])

  useEffect(() => {
    if (!currentEnabled) { setBeam(null); return }
    let active = true
    const poll = () => getDataCurrent()
      .then((v) => { if (active) setBeam(Number(v)) })
      .catch(() => { if (active) setBeam(null) })
    poll()
    const id = setInterval(poll, 2000)
    return () => { active = false; clearInterval(id) }
  }, [currentEnabled])

  const stop = async () => {
    if (stopping) return
    setStopping(true)
    try {
      toast(stopToast(await stopRunSequence()))
    } catch (error) {
      console.error('Failed to stop run:', (error as Error)?.message ?? error)
      useRunControlStore.getState().update({ stopFailed: true })
      toast({ title: 'Run did not stop', description: 'Try again. If it keeps failing, use Force reset.', variant: 'destructive' })
    } finally {
      setStopping(false)
    }
  }

  const forceReset = async () => {
    try {
      const { warnings, nextRun } = await forceResetSequence(runNumber)
      toast({
        title: 'Acquisition reset',
        description: [
          `Run ${runNumber ?? ''} may be incomplete. Check it in the Logbook.`,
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

  const openRunControl = () => {
    setDashboardTab('overview')
    const onDashboard = (pathname || '').replace(/\/+$/, '') === '/dashboard'
    if (onDashboard) {
      document.getElementById('run-control')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    } else {
      router.push('/dashboard#run-control')
    }
  }

  // "No answer" outranks everything: a last-known "Running" is not shown as
  // fact. Board failure outranks Running, and a Tuner acquisition says so
  // (hooks/use-run-badge.ts, the same rule as the header).
  const badge = deriveRunBadge({ known, isRunning, startTime, boardError, unreachable, acquiring })
  const stillAcquiring = acquiring && !isRunning
  const beamText = beam !== null && Number.isFinite(beam) ? `${signed(beam, 2, false)} µA` : null

  return (
    <div
      className={`fixed inset-x-0 bottom-0 z-40 transition-transform ${typing ? 'translate-y-full' : ''} border-t bg-background/95 px-3 pt-2 shadow-[0_-4px_12px_rgba(0,0,0,0.08)] backdrop-blur-sm pb-[max(0.5rem,env(safe-area-inset-bottom))]`}
      aria-hidden={typing || undefined}
      role="region"
      aria-label="Run status"
    >
      <div className="flex items-center gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <StatusBadge state={badge.state} label={badge.label} title={badge.title} />
            {badge.tuning ? (
              // A Tuner acquisition has no run number and no Logbook entry.
              <span className="truncate text-sm text-muted-foreground">Tuner session</span>
            ) : runNumber !== null && (
              isRunning ? (
                <Link href={runHref(runNumber)} className="shrink-0 text-sm font-semibold underline-offset-2 hover:underline">
                  Run {runNumber}
                </Link>
              ) : (
                <span className="truncate text-sm text-muted-foreground">
                  Next: run {runNumber}{
                    unsavedRun === runNumber || (leftoverRun?.run_number === runNumber && leftoverRun.has_data === false)
                      ? ', reused'
                      : leftoverRun?.run_number === runNumber ? ', overwrites an unfinished run' : ''}
                </span>
              )
            )}
          </div>
          <p className="mt-0.5 truncate text-xs text-muted-foreground">
            {/* The elapsed time is on this line, not beside the run number:
                with the note button the first line has no room for both, and
                the run number must never be cut. */}
            {isRunning && !unreachable && (
              <span className="font-mono tabular-nums text-foreground">{formatElapsed(elapsed)} · </span>
            )}
            {/* Unsaved, the number is not used up: the next run gets it again. */}
            {isRunning && !unreachable && !badge.tuning && saving === false && (
              <span className="font-semibold text-destructive">Not saved · </span>
            )}
            {unreachable
              ? `No answer from the server${isRunning ? ', last seen running' : ''}`
              : badge.failed ? 'Board failure · see Troubleshoot'
              : stillAcquiring ? 'No run · boards still acquiring'
              : isRunning && totalRate !== null ? `${formatRate(totalRate)} total` : isRunning ? 'Rate …' : 'No run'}
            {beamText && <> · beam {beamText}</>}
          </p>
        </div>
        {/* A note for the run being taken, without going to the Logbook. Not
            for a Tuner session or an unsaved run: neither has a Logbook entry. */}
        {/* Kept mounted after the run stops, so a note being typed is not lost. */}
        {!viewer && (
          <QuickNoteButton runNumber={runNumber} compact className="h-11 w-11 shrink-0"
                           hidden={!(isRunning && !badge.tuning && saving !== false)} />
        )}
        {viewer ? null : isRunning && !confirmStop ? (
          <Button variant="destructive" className="h-11 shrink-0" disabled={stopping} aria-label="Stop run"
                  onClick={() => { void stop() }}>
            <StopCircle className="mr-1.5 h-4 w-4" />
            Stop
          </Button>
        ) : isRunning ? (
          <ConfirmAction
            trigger={
              <Button variant="destructive" className="h-11 shrink-0" disabled={stopping} aria-label="Stop run">
                <StopCircle className="mr-1.5 h-4 w-4" />
                Stop…
              </Button>
            }
            title={badge.tuning ? 'Stop the Tuner session?' : stopRunTitle(runNumber, elapsed)}
            onOpenChange={(open) => {
              if (!open) return
              setSavingNow(null)
              getSaveData().then((v) => setSavingNow(Boolean(v))).catch(() => setSavingNow(null))
            }}
            description={<StopRunBody saving={savingNow} />}
            confirmLabel={badge.tuning ? 'Stop the Tuner session' : runNumber !== null ? `Stop run ${runNumber}` : 'Stop run'}
            onConfirm={stop}
          />
        ) : stillAcquiring ? (
          // As on the Overview: Reset acquisition stands in for Start (it is there).
          <Button variant="outline" className="h-11 shrink-0 border-destructive text-destructive hover:text-destructive"
                  onClick={openRunControl} aria-label="Reset acquisition">
            <AlertTriangle className="mr-1.5 h-4 w-4" />
            Reset…
          </Button>
        ) : (
          <Button
            variant="outline"
            className="h-11 shrink-0"
            onClick={openRunControl}
            disabled={!known}
            aria-label="Start run"
          >
            <PlayCircle className="mr-1.5 h-4 w-4 text-success" />
            Start…
          </Button>
        )}
      </div>
      {/* After a failed Stop: the same forced reset the dashboard offers. */}
      {stopFailed && isRunning && !viewer && (
        <div className="mt-2 flex items-center justify-between gap-2 border-t pt-2" role="alert">
          <p className="text-xs font-semibold text-destructive">The run did not stop.</p>
          <ConfirmAction
            trigger={
              <Button variant="outline" className="h-11 shrink-0 border-destructive text-destructive hover:text-destructive">
                Force reset…
              </Button>
            }
            title="Force reset the acquisition?"
            description={<>{forceResetText(runNumber).map((line) => <p key={line}>{line}</p>)}</>}
            confirmLabel="Force reset acquisition"
            onConfirm={forceReset}
          />
        </div>
      )}
    </div>
  )
}
