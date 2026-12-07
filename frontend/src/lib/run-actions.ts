/**
 * Run actions shared by the dashboard's Run control card and the phone run bar,
 * so both stop a run in exactly the same way.
 */
import {
  getCurrentRunNumber,
  appendRunNoteApi,
  getSaveData,
  reset,
  setRunNumber,
  stopAcquisitionCurrent,
  stopRun,
  stopStatsRun,
} from '@/lib/api'
import { pauseAlertNonBlocking } from '@/lib/grafana-api'
import { noteRunAction } from '@/hooks/use-run-status'
import { restoreTunerSaveFlag, tunerRunRecordStarted } from '@/lib/tuner-save'
import useRunControlStore from '@/store/run-control-store'
import { useGrafanaAlertsStore } from '@/store/grafana-alerts-store'
import { useVisualizationStore } from '@/store/visualization-settings-store'

export interface StopRunResult {
  /** Side effects that did not complete; the DAQ itself is stopped. */
  warnings: string[]
  /** No run was going: someone stopped it already, e.g. from another page. */
  alreadyStopped?: boolean
}

/** The server's answer to a Stop with no run going. */
export function isNotRunning(error: unknown): boolean {
  const response = (error as { response?: { status?: number, data?: { code?: string } } })?.response
  return response?.status === 409 && response.data?.code === 'not_running'
}

/** The toast after a Stop. */
export function stopToast({ warnings, alreadyStopped }: StopRunResult) {
  if (alreadyStopped) return { title: 'Run already stopped' }
  return {
    title: warnings.length ? 'Run stopped with warnings' : 'Run stopped',
    description: warnings.length ? `${warnings.join(' and ')}.`.replace(/^./, (c) => c.toUpperCase()) : undefined,
    variant: warnings.length ? 'destructive' as const : undefined,
  }
}

/**
 * Stop the DAQ, then the current log and stats.csv if this run was saving
 * them, then pause the auto-managed Grafana alerts. The order is the one the
 * dashboard always used. Throws only if the DAQ stop itself fails, in which
 * case nothing else is touched and the run is still going.
 *
 * `saveData`: whether this run is being saved. When the caller does not know
 * it (the run bar), it is read from the server, where it cannot change during
 * a run.
 */
export async function stopRunSequence(saveData?: boolean): Promise<StopRunResult> {
  const warnings: string[] = []
  // Read with a deadline: a hung request must not hold up a Stop. Unknown
  // counts as "saving", so the current log and stats.csv are closed.
  const saving = saveData ?? Boolean(await Promise.race([
    getSaveData().catch(() => true),
    new Promise<boolean>((resolve) => setTimeout(() => resolve(true), 4000)),
  ]))
  const currentEnabled = useVisualizationStore.getState().settings.currentEnabled !== false

  try {
    // The server stops the run even when one backend did not stop, and says so.
    const res = await stopRun()
    const said = (res as { data?: { warnings?: unknown } } | undefined)?.data?.warnings
    if (Array.isArray(said)) warnings.push(...said.filter((w): w is string => typeof w === 'string'))
  } catch (error) {
    if (!isNotRunning(error)) throw error
    // Whoever stopped it closed its files too.
    useRunControlStore.getState().update({ isRunning: false, startTime: null, known: true })
    noteRunAction()
    return { warnings, alreadyStopped: true }
  }
  // The DAQ is stopped: say so now, and ignore any poll sent before the stop
  // (its answer would put "Running" back for a moment).
  useRunControlStore.getState().update({ isRunning: false, startTime: null, known: true })
  noteRunAction()
  // A run the Tuner started had saving switched off: switch it back.
  if ((await restoreTunerSaveFlag()) === null && tunerRunRecordStarted()) {
    warnings.push('saving still off after the Tuner run')
  }

  if (saving) {
    if (currentEnabled) {
      try {
        await stopAcquisitionCurrent()
      } catch (error) {
        console.error('Current recording did not stop:', error)
        warnings.push('beam current log did not stop')
      }
    }
    try {
      await stopStatsRun()
    } catch (error) {
      console.error('stats.csv did not stop:', error)
      warnings.push('metrics log did not stop')
    }
  }

  useGrafanaAlertsStore.getState().autoManageUids.forEach((uid) => pauseAlertNonBlocking(uid))
  return { warnings }
}

/** What a Force reset does, said the same on the dashboard and in the phone
 *  run bar. The server closes the run's record (end time, charge, a note). */
export function forceResetText(runNumber: number | null): string[] {
  const run = runNumber !== null ? `Run ${runNumber}` : 'The run'
  return [
    `${run} may lose its last data. Grafana alerts are paused.`,
    `With saving on, ${run.toLowerCase()} is closed in the Logbook with a note, and the next run gets a new number.`,
  ]
}

export interface ForceResetResult {
  warnings: string[]
  /** The run number the next Start will use, when it was advanced. */
  nextRun: number | null
}

/**
 * Last resort after a failed Stop (dashboard and run bar): the server's reset
 * tears the CAEN acquisition down and clears the running flag whatever state
 * it is in. Then, as a Stop does: close the current log and stats.csv, pause
 * the auto-managed Grafana alerts, put back data saving after a Tuner run.
 * The reset does not advance the run number the way a Stop with saving does,
 * so it is advanced here: the next Start must not land on the partial run.
 */
export async function forceResetSequence(runNumber: number | null, saveData?: boolean): Promise<ForceResetResult> {
  const warnings: string[] = []
  const saving = saveData ?? Boolean(await Promise.race([
    getSaveData().catch(() => true),
    new Promise<boolean>((resolve) => setTimeout(() => resolve(true), 4000)),
  ]))
  // Forced: this is the way out of a run whose Stop failed.
  const result = await reset(true)
  if (result === -1) throw new Error('reset refused')
  useRunControlStore.getState().update({ isRunning: false, startTime: null, known: true, stopFailed: false })
  noteRunAction()
  try { await stopAcquisitionCurrent() } catch { warnings.push('beam current log did not stop') }
  try { await stopStatsRun() } catch { warnings.push('metrics log did not stop') }
  useGrafanaAlertsStore.getState().autoManageUids.forEach((uid) => pauseAlertNonBlocking(uid))
  await restoreTunerSaveFlag()
  let nextRun: number | null = null
  if (saving && runNumber !== null) {
    try {
      const current = await getCurrentRunNumber()
      // Advance only if the server has not already moved past the run.
      if (current === runNumber) {
        await setRunNumber(runNumber + 1)
        nextRun = runNumber + 1
        useRunControlStore.getState().setRunNumber(nextRun)
      } else if (typeof current === 'number') {
        nextRun = current
      }
    } catch {
      warnings.push(`the run number was not advanced: set it before the next Start, or run ${runNumber} is offered for overwriting`)
    }
  }
  return { warnings, nextRun }
}


/** The name a shifter signs quick notes with, remembered in this browser. */
const AUTHOR_KEY = 'run-note-author'

export function savedNoteAuthor(): string {
  try { return localStorage.getItem(AUTHOR_KEY) ?? '' } catch { return '' }
}

export function rememberNoteAuthor(name: string): void {
  try { localStorage.setItem(AUTHOR_KEY, name.trim()) } catch { /* private mode */ }
}

/**
 * Add a note to a run's notes, below what is there: "[14:05 Anna] text".
 * The server appends it under a lock and stamps its own time, so a note
 * another shifter adds at the same moment is never lost. Returns the notes
 * as they now are.
 */
export async function appendRunNote(runNumber: number, text: string, author: string): Promise<string> {
  const body = text.trim()
  if (!body) throw new Error('The note is empty')
  const who = author.trim()
  try { localStorage.setItem(AUTHOR_KEY, who) } catch { /* private mode */ }
  const res = await appendRunNoteApi(runNumber, body, who)
  return res.notes as string
}
