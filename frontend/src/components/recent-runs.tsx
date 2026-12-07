'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { ChevronRight, History } from 'lucide-react'

import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { StatusBadge } from '@/components/ui/status-badge'
import { formatElapsed } from '@/components/run-status-indicator'
import { useRunStatus } from '@/hooks/use-run-status'
import { useRunBadge } from '@/hooks/use-run-badge'
import { getRunMetadataAll } from '@/lib/api'
import { runRowNote, runRowState } from '@/lib/run-rows'
import { runHref } from '@/lib/run-rows'
import { cn } from '@/lib/utils'

interface RunRow {
  run_number: number
  target_name?: string
  run_type?: string
  start_time?: string
  end_time?: string | null
  has_data?: boolean
  flag?: string
  /** Taken in demo or test mode: not measured data. */
  simulated?: boolean
}

const SHOWN = 5
// Beside the beam panel the list fills the column, up to this many runs.
const MOST = 15

// Start records the run's name and type a moment after the run itself; a list
// read when isRunning flipped showed "Untitled run". Whoever writes run
// metadata says so, and the list reads again.
export const RUNS_CHANGED = 'webdaq:runs-changed'

export function notifyRunsChanged() {
  if (typeof window !== 'undefined') window.dispatchEvent(new Event(RUNS_CHANGED))
}

/**
 * The last few runs, each one click from its Logbook page (they used to be
 * reached only through the Logbook table). Re-read when a run starts or stops,
 * not on a timer: the endpoint returns every run ever taken.
 */
export function RecentRuns({ fill = false }: {
  /** Fill the height the column gives it (xl, beside the beam panel) with as
   *  many runs as fit, instead of five and an empty band under them. */
  fill?: boolean
}) {
  const isRunning = useRunStatus((s) => s.isRunning)
  const runNumber = useRunStatus((s) => s.runNumber)
  // An unsaved run has no Logbook row of its own: the row with its number is
  // an earlier run, which must not be shown as the one running.
  const saving = useRunStatus((s) => s.saving)
  // The live run is named by the header's rule: "Board failure" wins over
  // "Running", and a Tuner acquisition says "Tuning".
  const badge = useRunBadge()
  const [runs, setRuns] = useState<RunRow[] | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let active = true
    const load = () => getRunMetadataAll()
      .then((res) => {
        if (!active) return
        const rows: RunRow[] = Array.isArray(res.data) ? res.data : []
        setRuns([...rows].sort((a, b) => b.run_number - a.run_number).slice(0, MOST))
        setFailed(false)
      })
      .catch(() => { if (active) setFailed(true) })
    load()
    window.addEventListener(RUNS_CHANGED, load)
    // A run started elsewhere (another browser, the Tuner) has no event here:
    // one more read a few seconds in picks up its name.
    const later = isRunning ? setTimeout(load, 5000) : undefined
    return () => {
      active = false
      window.removeEventListener(RUNS_CHANGED, load)
      if (later) clearTimeout(later)
    }
  }, [isRunning, runNumber])

  // How many whole rows fit the space the column leaves (null: not filling).
  const listRef = useRef<HTMLDivElement>(null)
  const [fits, setFits] = useState<number | null>(null)
  const loaded = runs !== null && runs.length > 0
  useEffect(() => {
    const el = listRef.current
    if (!fill || !el || typeof ResizeObserver === 'undefined') { setFits(null); return }
    const wide = window.matchMedia('(min-width: 1280px)')
    const measure = () => {
      if (!wide.matches) { setFits(null); return }
      // A row's own height (min-h-11), not a measured one: the rows below
      // are stretched to share what is left, which would feed back.
      const row = 2.75 * parseFloat(getComputedStyle(document.documentElement).fontSize)
      // Rows after the first carry a 1 px divider.
      setFits(Math.max(1, Math.floor((el.clientHeight + 1) / (row + 1))))
    }
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    wide.addEventListener('change', measure)
    measure()
    return () => { observer.disconnect(); wide.removeEventListener('change', measure) }
  }, [fill, loaded])
  const shown = runs?.slice(0, fits ?? SHOWN) ?? null
  // Cut by the space: the rows share the remainder (less than one row)
  // rather than leaving it as an empty band at the bottom.
  const stretch = fits !== null && shown !== null && shown.length === fits

  return (
    <Card className={cn(fill && 'xl:flex xl:flex-1 xl:flex-col')}>
      <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
        <CardTitle className="flex items-center gap-2 text-sm font-semibold">
          <History className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
          Recent runs
        </CardTitle>
        <Link href="/logbook" className="text-xs font-medium text-muted-foreground underline-offset-2 hover:text-foreground hover:underline">
          All runs
        </Link>
      </CardHeader>
      <CardContent className={cn('px-2 pb-2 sm:px-3', fill && 'xl:flex xl:min-h-[8.5rem] xl:flex-1 xl:basis-0 xl:flex-col')}>
        <div ref={listRef} className={cn(fill && 'xl:min-h-0 xl:flex-1 xl:overflow-hidden')}>
        {failed ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">The runs did not load.</p>
        ) : runs === null ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">Loading…</p>
        ) : !shown || shown.length === 0 ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">
            No runs yet
          </p>
        ) : (
          <ul className={cn('divide-y', stretch && 'xl:flex xl:h-full xl:flex-col')}>
            {shown.map((run) => {
              const now = { isRunning, runNumber, saving }
              const live = runRowState(run, now) === 'live'
              // A run that never ended says why it has no duration.
              const note = runRowNote(run, now)
              const seconds = run.start_time && run.end_time
                ? Math.max(0, (new Date(run.end_time).getTime() - new Date(run.start_time).getTime()) / 1000)
                : null
              return (
                <li key={run.run_number} className={cn(stretch && 'xl:flex xl:flex-1 xl:flex-col')}>
                  <Link
                    href={runHref(run.run_number)}
                    className={cn('flex min-h-11 items-center gap-3 rounded-md px-2 py-2 hover:bg-muted', stretch && 'xl:flex-1')}
                  >
                    <span className="min-w-16 shrink-0 whitespace-nowrap font-semibold tabular-nums">Run {run.run_number}</span>
                    <span className="min-w-0 flex-1 truncate text-sm text-muted-foreground">
                      {run.simulated && (
                        <span className="mr-1.5 rounded border border-warning/50 px-1 text-xs text-warning" title="Simulated data">
                          Simulated
                        </span>
                      )}
                      {/* No date: the name needs the room, the run's page has the time. */}
                      {run.target_name || 'Untitled run'}
                    </span>
                    {live ? (
                      <StatusBadge state={badge.state} label={badge.label} title={badge.title} />
                    ) : note ? (
                      <span className="shrink-0 text-right text-xs text-warning">{note}</span>
                    ) : seconds !== null ? (
                      <span className="shrink-0 font-mono text-xs tabular-nums text-muted-foreground">
                        {formatElapsed(seconds)}
                      </span>
                    ) : null}
                    <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                  </Link>
                </li>
              )
            })}
          </ul>
        )}
        </div>
      </CardContent>
    </Card>
  )
}
