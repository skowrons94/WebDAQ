'use client'

import { StatusBadge } from '@/components/ui/status-badge'
import { useRunBadge } from '@/hooks/use-run-badge'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, AlertTriangle, HeartPulse, Pause, RefreshCw } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { InfoTooltip } from '@/components/ui/info-tooltip'
import { boardLabel } from '@/lib/board-label'
import { useDashboardTabStore } from '@/store/dashboard-tab-store'
import { formatHz } from '@/lib/format-rate'
import {
  getBoardDiagnostics, getBoardConfiguration, getBoardConnectivity,
  type BoardCounters, type BoardDiagnostics,
} from '@/lib/api'

/**
 * Board Health — the readout counters caendaq keeps for each board this run.
 *
 * The board status on the dashboard answers one question ("is this board
 * failed?"). This page answers the one asked next: what has the board actually
 * done — blocks read, bytes read and written, blocks the write queue refused,
 * CAEN read errors, events decoded — and is it still doing it right now.
 *
 * Counters are cumulative for the run, so the numbers that tell you something in
 * the moment are their rates; both are shown, the rate from the change since the
 * previous poll.
 */

const POLL_MS = 1000

// A board is called stalled once it has read no new block for this long: long
// enough not to fire between two slow blocks, short enough to notice.
const STALL_AFTER_S = 10

type BoardRow = {
  id: string
  name: string
  counters: BoardCounters
  buffersPerSecond: number | null
  bytesPerSecond: number | null
  eventsPerSecond: number | null
  stalledFor: number | null
}

type Sample = { counters: BoardCounters; at: number }

function formatBytes(bytes: number | null): string {
  if (bytes === null) return '—'
  const units = ['B', 'kB', 'MB', 'GB', 'TB']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(value < 10 && unit > 0 ? 1 : 0)} ${units[unit]}`
}

function formatCount(value: number | null): string {
  return value === null ? '—' : value.toLocaleString()
}

function formatRate(value: number | null, unit: string): string {
  if (value === null) return '—'
  return `${value < 10 ? value.toFixed(1) : Math.round(value).toLocaleString()} ${unit}`
}

export default function BoardHealth() {
  const [diagnostics, setDiagnostics] = useState<BoardDiagnostics | null>(null)
  const [names, setNames] = useState<Record<string, string>>({})
  const [rows, setRows] = useState<BoardRow[]>([])
  const [error, setError] = useState<string | null>(null)
  // The last poll failed: the counters below are the last known ones.
  const [stale, setStale] = useState(false)
  const [loading, setLoading] = useState(true)

  // The previous poll, to turn cumulative counters into rates, and the moment
  // each board's block count last moved, to spot one that has stopped.
  const previous = useRef<Record<string, Sample>>({})
  const lastProgress = useRef<Record<string, { buffers: number; at: number }>>({})

  // Connection is the board's own state, not a run counter: it is read (and
  // shown) whether or not a run is going.
  const [connected, setConnected] = useState<Record<string, { connected: boolean; failed: boolean }>>({})

  // A link from another view names a board: shown marked and scrolled to,
  // once its card is on the page.
  const linked = useDashboardTabStore((s) => s.selection)
  const setLinked = useDashboardTabStore((s) => s.setSelection)
  const [marked, setMarked] = useState<string | null>(null)
  useEffect(() => {
    if (!linked || !rows.some((r) => String(r.id) === linked.board)) return
    setMarked(linked.board)
    setLinked(null)
    requestAnimationFrame(() => document.getElementById(`board-health-${linked.board}`)
      ?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }))
  }, [linked, rows, setLinked])
  useEffect(() => {
    const read = () => getBoardConnectivity()
      .then((data) => { if (data && typeof data === 'object' && !data.error) setConnected(data) })
      .catch(() => {})
    read()
    const t = setInterval(read, 5000)
    return () => clearInterval(t)
  }, [])

  useEffect(() => {
    getBoardConfiguration()
      .then((res) => {
        const map: Record<string, string> = {}
        for (const board of res.data || []) map[String(board.id)] = board.name
        setNames(map)
      })
      .catch(() => setNames({}))
  }, [])

  const poll = useCallback(async () => {
    try {
      const data = await getBoardDiagnostics()
      const now = Date.now()
      setError(null)
      setStale(false)
      setDiagnostics(data)

      if (!data.running) {
        // Counters live with the run: between runs there is nothing to rate.
        previous.current = {}
        lastProgress.current = {}
        setRows([])
        return
      }

      const next: BoardRow[] = Object.entries(data.boards).map(([id, counters]) => {
        const before = previous.current[id]
        const seconds = before ? (now - before.at) / 1000 : 0
        const rate = (key: keyof BoardCounters) => {
          const current = counters[key]
          const earlier = before?.counters[key]
          if (!seconds || typeof current !== 'number' || typeof earlier !== 'number') {
            return null
          }
          return Math.max(0, (current - earlier) / seconds)
        }

        const buffers = counters.buffers_read
        const progress = lastProgress.current[id]
        if (typeof buffers === 'number' && (!progress || progress.buffers !== buffers)) {
          lastProgress.current[id] = { buffers, at: now }
        }
        const since = lastProgress.current[id]
        const stalledFor = since && typeof buffers === 'number'
          ? (now - since.at) / 1000
          : null

        previous.current[id] = { counters, at: now }
        return {
          id,
          name: names[id] ?? '',
          counters,
          buffersPerSecond: rate('buffers_read'),
          bytesPerSecond: rate('bytes_read'),
          eventsPerSecond: rate('events_decoded'),
          stalledFor,
        }
      })
      // Forget boards that are no longer reported, so one that comes back is not
      // rated against a reading from before it disappeared.
      const present = new Set(Object.keys(data.boards))
      for (const key of Object.keys(previous.current)) {
        if (!present.has(key)) delete previous.current[key]
      }
      for (const key of Object.keys(lastProgress.current)) {
        if (!present.has(key)) delete lastProgress.current[key]
      }
      // Failed boards first (then by id): the one that needs attention is the
      // first card, not the fourth.
      setRows(next.sort((a, b) =>
        Number(Boolean(b.counters.failed)) - Number(Boolean(a.counters.failed))
        || a.id.localeCompare(b.id, undefined, { numeric: true })))
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Could not read the board counters')
      setStale(true)
      // Whatever is on screen is now history: rates computed against a failed
      // poll would be wrong, and a frozen number reads as a live one.
      previous.current = {}
    } finally {
      setLoading(false)
    }
  }, [names])

  useEffect(() => {
    poll()
    const timer = setInterval(poll, POLL_MS)
    return () => clearInterval(timer)
  }, [poll])

  const running = diagnostics?.running ?? false
  const anyFailed = rows.some((r) => r.counters.failed)
  const runBadge = useRunBadge()

  return (
    <div className="space-y-4">
      {/* A compact status row: the tab already names the view, so the header
          only carries what changes — whether a run is in progress. */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
          <HeartPulse className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
          <span className="text-muted-foreground">Connection:</span>
          {Object.keys(connected).length === 0
            ? <span className="text-muted-foreground">unknown</span>
            : Object.entries(connected).map(([id, c]) => (
              <span key={id} className={c.failed ? 'font-medium text-destructive' : c.connected ? '' : 'text-warning'}>
                {boardLabel({ id, name: names[id] })} {c.failed ? 'failed' : c.connected ? 'connected' : 'disconnected'}
              </span>
            ))}
        </div>
        <div className="flex items-center gap-2">
          {/* The header's rule: a FAIL on any board wins over "Run in progress". */}
          <StatusBadge
            state={!running ? 'stopped' : anyFailed ? 'error' : runBadge.tuning ? 'tuning' : 'running'}
            label={!running ? 'No run' : anyFailed ? 'Board failure' : runBadge.tuning ? runBadge.label : 'Run in progress'}
          />
          <Button variant="outline" size="icon" onClick={poll} title="Refresh now">
            <RefreshCw className="h-4 w-4" />
          </Button>
        </div>
      </div>

      {error && (
        <Card className="border-destructive">
          <CardContent className="py-4 text-sm text-destructive">{error}</CardContent>
        </Card>
      )}

      {!running ? (
        <Card>
          <CardContent className="py-16 text-center text-muted-foreground">
            {loading ? 'Reading the counters…' : 'Counters are available during a run.'}
          </CardContent>
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {rows.map((row) => {
            const unknown = row.counters.buffers_read === null
            const stalled = !unknown && row.stalledFor !== null
              && row.stalledFor >= STALL_AFTER_S
            const dropped = row.counters.blocks_dropped ?? 0
            const commErrors = row.counters.comm_errors ?? 0
            const failed = row.counters.failed
            const accent = failed || dropped > 0
              ? 'border-destructive'
              : stalled || commErrors > 0
                ? 'border-warning'
                : ''

            return (
              <Card key={row.id} id={`board-health-${row.id}`}
                className={[accent, marked === String(row.id) ? 'ring-2 ring-primary' : ''].join(' ')}>
                <CardHeader className="pb-2">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <CardTitle>{boardLabel({ id: row.id, name: row.name })}</CardTitle>
                    </div>
                    {failed ? (
                      <Badge variant="destructive" className="gap-1">
                        <AlertTriangle className="h-3 w-3" />
                        FAIL flag
                      </Badge>
                    ) : stale ? (
                      <Badge variant="outline" className="gap-1"
                             title="The last request failed — these are the last known counters">
                        <Pause className="h-3 w-3" />
                        No answer
                      </Badge>
                    ) : unknown ? (
                      <Badge variant="outline" className="gap-1"
                             title="This CaenDAQ build does not report the data-block counter">
                        Not reported
                      </Badge>
                    ) : stalled ? (
                      <Badge className="gap-1 bg-warning/10 text-warning">
                        <Pause className="h-3 w-3" />
                        No data for {Math.round(row.stalledFor ?? 0)} s
                      </Badge>
                    ) : (
                      <Badge className="gap-1 bg-success/10 text-success">
                        <Activity className="h-3 w-3" />
                        Reading
                      </Badge>
                    )}
                  </div>
                </CardHeader>
                <CardContent className="space-y-3">
                  <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                    <Counter label="Data blocks" value={formatCount(row.counters.buffers_read)}
                             rate={stale ? '—' : formatRate(row.buffersPerSecond, '/s')} />
                    <Counter label="Events decoded" value={formatCount(row.counters.events_decoded)}
                             rate={stale ? '—' : `${formatHz(row.eventsPerSecond)} (last 1 s)`} />
                    <Counter label="Read from board" value={formatBytes(row.counters.bytes_read)}
                             rate={stale || row.bytesPerSecond === null ? '—'
                               : `${formatBytes(row.bytesPerSecond)}/s`} />
                    {/* The SIS3316 file holds decoded events (sis3316daq's HDF5
                        table: a few fields per hit), not the board's raw words
                        with their headers, so less is written than read with
                        nothing lost. */}
                    <Counter label="Sent to file" value={formatBytes(row.counters.bytes_written)}
                             hint={/sis3316/i.test(row.name)
                               ? 'Less than read, and nothing is lost: the file stores each decoded hit (time stamp, energies, flags; waveforms if recorded), not the raw words with their event headers as they come from the board.'
                               : undefined} />
                  </div>

                  <div className="grid grid-cols-3 gap-2 border-t pt-3 text-sm">
                    <Problem label="FAIL blocks" value={row.counters.board_failures} />
                    <Problem label="Dropped" value={row.counters.blocks_dropped} />
                    <Problem label="Read errors" value={row.counters.comm_errors} />
                  </div>
                  {(row.counters.incomplete_events ?? 0) > 0 && (
                    <p className="rounded-md border border-destructive/40 bg-destructive/5 p-2 text-xs text-destructive">
                      This board sends events without an energy or a time stamp: its Board
                      Configuration (0x8000) has time stamp or energy recording (bits 18/19, which
                      the CAEN manual says must be 1) switched off. Spectra and coincidences of
                      this board are empty. Restarting the run switches them back on.
                    </p>
                  )}
                  {(row.counters.decode_dropped ?? 0) > 0 && (
                    <p className="text-xs text-muted-foreground">
                      The online decoder fell behind and skipped {formatCount(row.counters.decode_dropped ?? 0)} block(s):
                      spectra, rates and coincidences miss them; the data file has them all.
                    </p>
                  )}
                </CardContent>
              </Card>
            )
          })}
        </div>
      )}

      {running && rows.length === 0 && !loading && (
        <Card>
          <CardContent className="py-10 text-center text-muted-foreground">
            The run is active but no board reported any counter yet.
          </CardContent>
        </Card>
      )}

      {/* The exact meanings, one level down: needed when reading a FAIL or
          a dash, not on every look. */}
      <details className="px-1 text-sm text-muted-foreground">
        <summary className="cursor-pointer select-none rounded-sm font-medium text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Details</summary>
        <div className="mt-2 space-y-2">
          {diagnostics?.fail_meaning && (
            <p><span className="font-medium text-foreground">FAIL flag:</span> {diagnostics.fail_meaning}</p>
          )}
          <p>Every counter is cumulative for the current run and starts again at zero with the
            next one. A dash means the installed CaenDAQ build does not report that counter.</p>
        </div>
      </details>
    </div>
  )
}

function Counter({ label, value, rate, hint }: { label: string; value: string; rate?: string; hint?: string }) {
  return (
    <div>
      <p className="flex items-center gap-1 text-xs text-muted-foreground">
        {label}
        {hint && <InfoTooltip text={hint} />}
      </p>
      <p className="text-base tabular-nums">{value}</p>
      {rate && <p className="text-xs tabular-nums text-muted-foreground">{rate}</p>}
    </div>
  )
}

function Problem({ label, value }: { label: string; value: number | null }) {
  const bad = (value ?? 0) > 0
  return (
    <div>
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className={`text-base tabular-nums ${bad ? 'text-destructive font-semibold' : ''}`}>
        {formatCount(value)}
      </p>
    </div>
  )
}
