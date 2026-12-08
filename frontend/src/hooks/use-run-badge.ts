'use client'

import type { StatusState } from '@/components/ui/status-badge'
import { useRunStatus } from '@/hooks/use-run-status'
import { tunerOwnsRun } from '@/lib/tuner-save'
import type { RunControlState } from '@/store/run-control-store'

/**
 * The one rule for what the run state is called, so the header, the phone run
 * bar, the dashboard's Run status card, Recent runs and every tab say the same
 * thing at the same moment. In order of precedence:
 *
 *   No answer            the last poll failed: nothing else is claimed
 *   Unknown              no answer yet
 *   Board failure        running, and a board reported FAIL this run (red):
 *                        an error always wins over "Running"
 *   Tuning               running, but it is the Tuner's acquisition from this
 *                        browser (saving is off; it is not a production run)
 *   Running              acquiring
 *   Still acquiring      no run, but boards a Stop did not stop still acquire
 *   Stopped              no run
 */
export interface RunBadge {
  state: StatusState
  label: string
  /** A sentence for a title attribute / tooltip. */
  title: string
  running: boolean
  failed: boolean
  tuning: boolean
}

type RunFields = Pick<RunControlState, 'known' | 'unreachable' | 'isRunning' | 'boardError' | 'startTime'>
  & Partial<Pick<RunControlState, 'acquiring'>>

export const BOARD_FAILURE_LABEL = 'Board failure'
export const STILL_ACQUIRING_LABEL = 'Still acquiring'
/** A board a Force reset let go of without its stopping (until the next run). */
export const LET_GO_LABEL = 'Did not stop'
export const LET_GO_TITLE = 'Let go of by a Force reset: it may still be acquiring. Check it.'

export function deriveRunBadge(s: RunFields, opts: { boardFailed?: boolean } = {}): RunBadge {
  const running = s.isRunning
  const failed = running && (s.boardError || Boolean(opts.boardFailed))
  const tuning = running && tunerOwnsRun(s.startTime)
  const base = { running, failed, tuning }
  if (s.unreachable) {
    return { ...base, state: 'warning', label: 'No answer',
      title: 'Run state unknown until the DAQ server answers' }
  }
  if (!s.known) return { ...base, state: 'unknown', label: 'Unknown', title: 'Waiting for the DAQ server' }
  if (failed) {
    return { ...base, state: 'error', label: BOARD_FAILURE_LABEL,
      title: 'A board set its FAIL flag. Data may be incomplete.' }
  }
  if (tuning) {
    return { ...base, state: 'tuning', label: 'Tuning',
      title: 'The Tuner is acquiring. Nothing is saved.' }
  }
  if (running) return { ...base, state: 'running', label: 'Running', title: 'Acquiring' }
  if (s.acquiring) {
    return { ...base, state: 'warning', label: STILL_ACQUIRING_LABEL,
      title: 'No run, but boards did not stop. Use Reset acquisition.' }
  }
  return { ...base, state: 'stopped', label: 'Stopped', title: 'No run' }
}

/** deriveRunBadge on the shared run-status poller. */
export function useRunBadge(opts: { boardFailed?: boolean } = {}): RunBadge {
  const s = useRunStatus()
  return deriveRunBadge(s, opts)
}
