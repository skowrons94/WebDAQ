'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { Pencil } from 'lucide-react'

import { Card } from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { StatusBadge } from '@/components/ui/status-badge'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { formatElapsed } from '@/components/run-status-indicator'
import { useRunBadge } from '@/hooks/use-run-badge'
import { useRunStatus } from '@/hooks/use-run-status'
import { useAccount } from '@/hooks/use-account'
import { getRunMetadataIfAny, runGoingRefusal, setRunNumber } from '@/lib/api'
import { runHref } from '@/lib/run-rows'
import type { SaveMode } from '@/lib/save-mode'
import type { Saving } from '@/hooks/use-saving'
import { cn } from '@/lib/utils'

const TONE = {
  ok: 'text-muted-foreground', muted: 'text-muted-foreground',
  warning: 'font-semibold text-warning', danger: 'font-semibold text-destructive',
}

/** The last finished run (the one before the next number) and how many
 *  seconds it lasted, while no run is going: people copy it into their notes. */
function useLastRun(isRunning: boolean, runNumber: number | null): { number: number; seconds: number } | null {
  const [last, setLast] = useState<{ number: number; seconds: number } | null>(null)
  useEffect(() => {
    if (isRunning || runNumber === null || runNumber < 1) { setLast(null); return }
    let active = true
    const number = runNumber - 1
    getRunMetadataIfAny(number).then((res) => {
      const r = res?.data
      const start = r?.start_time ? new Date(r.start_time).getTime() : NaN
      const end = r?.end_time ? new Date(r.end_time).getTime() : NaN
      if (active) setLast(Number.isFinite(start) && Number.isFinite(end) && end >= start
        ? { number, seconds: Math.floor((end - start) / 1000) } : null)
    }).catch(() => { if (active) setLast(null) })
    return () => { active = false }
  }, [isRunning, runNumber])
  return last
}

/**
 * The first card of the Overview: which run (the next one is changed here, in
 * place), its state and time, and whether it is saved (the switch, then what
 * is actually written). Start and Stop are in the run panel below.
 */
export function RunCard({ runNumber, isRunning, elapsed, saving, onRunNumberChange }: {
  runNumber: number | null
  isRunning: boolean
  elapsed: number
  saving: Saving
  onRunNumberChange: (n: number) => void
}) {
  const { toast } = useToast()
  const runBadge = useRunBadge()
  const unreachable = useRunStatus((st) => st.unreachable)
  const viewer = !useAccount().canOperate
  const { checking, recording, mode } = saving
  const showMode = saving.offerCoincidences || mode === 'both' || mode === 'coinc'

  // The next run's number, typed in place: Enter or leaving the box sets it, Esc keeps it.
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const canEdit = !isRunning && !checking && !viewer && runNumber !== null && !runBadge.tuning
  // A run started elsewhere ends the edit: during a run the number is the run being taken.
  useEffect(() => { if (isRunning) setEditing(false) }, [isRunning])
  useEffect(() => { if (editing) inputRef.current?.select() }, [editing])
  const startEdit = () => {
    if (!canEdit) return
    setDraft(String(runNumber))
    setEditing(true)
  }
  const commit = async () => {
    if (!editing || busy) return
    const target = parseInt(draft, 10)
    if (!Number.isInteger(target) || target < 0 || target > 2147483647 || target === runNumber) {
      setEditing(false)
      return
    }
    setBusy(true)
    try {
      await setRunNumber(target)
      onRunNumberChange(target)
      toast({ title: `Next run is ${target}` })
    } catch (error) {
      const refusal = runGoingRefusal(error)
      toast({ title: refusal ? 'A run is going' : 'Run number not set', description: refusal, variant: 'destructive' })
    } finally {
      setBusy(false)
      setEditing(false)
    }
  }

  const lastRun = useLastRun(isRunning || checking, runNumber)
  const number = runBadge.tuning ? '—' : runNumber === null ? '…' : String(runNumber)

  return (
    <Card className="flex flex-col gap-1 p-3 xl:px-4">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-semibold">
          {runBadge.tuning ? 'Tuner session' : isRunning ? 'Run' : 'Next run'}
        </p>
        <StatusBadge
          state={checking && !unreachable ? 'unknown' : runBadge.state}
          label={checking && !unreachable ? 'Checking' : runBadge.label}
          title={runBadge.title}
        />
      </div>

      <div className="mt-1 flex items-baseline justify-between gap-3">
        {editing ? (
          <input
            ref={inputRef}
            type="number"
            min={0}
            aria-label="Next run number"
            value={draft}
            disabled={busy}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={() => { void commit() }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void commit()
              if (e.key === 'Escape') setEditing(false)
            }}
            className="h-9 w-28 rounded-md border border-input bg-background px-2 text-3xl font-semibold tabular-nums focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none"
          />
        ) : isRunning && runNumber !== null && !runBadge.tuning ? (
          <Link href={runHref(runNumber)} title="Open in the Logbook"
                className="text-3xl font-semibold tabular-nums hover:underline">
            {number}
          </Link>
        ) : canEdit ? (
          <button type="button" onClick={startEdit} title={saving.saveData ? 'Change. Goes up by one after each saved run.' : 'Change. Stays the same while saving is off.'}
                  className="group inline-flex items-center gap-1.5 rounded-sm text-3xl font-semibold tabular-nums hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            {number}
            <Pencil className="h-4 w-4 text-muted-foreground opacity-60 group-hover:opacity-100" aria-hidden="true" />
          </button>
        ) : (
          <span className="text-3xl font-semibold tabular-nums">{number}</span>
        )}
        {isRunning && !checking ? (
          <time className="text-2xl font-semibold tabular-nums" title={`Run time, ${formatElapsed(elapsed)}`}>
            {Math.floor(elapsed)} s
          </time>
        ) : lastRun && !runBadge.tuning && (
          <span className="text-right leading-tight" title={`Run ${lastRun.number} lasted ${formatElapsed(lastRun.seconds)}`}>
            <span className="block text-xs text-muted-foreground">Run {lastRun.number}</span>
            <span className="text-2xl font-semibold tabular-nums text-muted-foreground">{lastRun.seconds} s</span>
          </span>
        )}
      </div>

      {/* Saving on or off; with a gate that writes the coincidence file, what
          a saved run keeps is chosen beside it. */}
      <div className="mt-auto grid gap-1 border-t pt-2">
        <div className="flex min-w-0 items-center justify-between gap-2">
          <span className="flex min-w-0 items-center gap-2">
            <Label htmlFor="save-data-switch" className="text-sm">Save</Label>
            {showMode && saving.saveData && (
              <Select value={mode} onValueChange={(v) => { void saving.changeSave(v as SaveMode) }}
                      disabled={isRunning || checking || viewer}>
                <SelectTrigger className="h-7 w-auto min-w-0 gap-1 px-2 text-xs" aria-label="What is saved"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="raw">Binary</SelectItem>
                  <SelectItem value="both">Binary + coincidences</SelectItem>
                  <SelectItem value="coinc">Coincidences only</SelectItem>
                </SelectContent>
              </Select>
            )}
          </span>
          <Switch id="save-data-switch" aria-describedby="save-data-state"
                  checked={saving.saveData && saving.saveKnown}
                  disabled={isRunning || checking || !saving.saveKnown || viewer}
                  onCheckedChange={(on) => { void saving.toggleSaving(on) }} />
        </div>
        <p id="save-data-state" className={cn('truncate text-xs', TONE[recording.tone])}
           title={saving.alsoWritten ? `Also written: ${saving.alsoWritten}` : undefined}>
          {recording.kind === 'checking' ? '…'
            : saving.coincidencesOnly && isRunning && saving.coincBytes !== null
              ? `Coincidence file ${(saving.coincBytes / 1e6).toFixed(1)} MB`
              : recording.text}
          {saving.alsoWritten && recording.tone !== 'danger' && (
            <span className="text-muted-foreground"> · also {saving.alsoWritten}</span>
          )}
        </p>
        {saving.coincidencesOnly && saving.startRefused && (
          <p className="text-xs font-medium text-destructive">Will not start: {saving.startRefused}.</p>
        )}
      </div>
    </Card>
  )
}
