'use client'

import { Fragment, useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, LineChart } from 'lucide-react'

import { Card } from '@/components/ui/card'
import { ChannelLink } from '@/components/channel-link'
import { RUNS_CHANGED } from '@/components/recent-runs'
import { RoiHistoryPlot } from '@/components/roi-history-plot'
import { Sparkline } from '@/components/stats/sparkline'
import { useRunStatus } from '@/hooks/use-run-status'
import { getBoardsWithDrivers, getCalibStatus, getRunMetadataAll, type CalibStatus } from '@/lib/api'
import { channelLabel } from '@/lib/board-label'
import { getHistogramDashboardConfig, getROIIntegrals, roiKey } from '@/lib/histogram-config'
import { runBasis } from '@/lib/measurement'
import {
  columnFor, columnSeries, formatYield, getRoiHistory, slopeThroughOrigin, yieldTrend, type RoiHistory,
} from '@/lib/roi-yield'
import { cn } from '@/lib/utils'

/**
 * The Overview's ROIs (the eye on the Histograms page), one card each in the
 * status grid: counts, counts per µC with its trend, the rate. A click puts
 * the ROI on the counts-against-charge plot under the grid.
 *
 * Two requests per refresh, whatever the number of ROIs: the configuration
 * and every integral in one batch (lib/histogram-config.ts).
 */

interface Row {
  key: string
  histogramId: string
  roiId: string
  boardId: string
  channel: number
  detector: string
  /** A coincidence sum spectrum: in keV whatever the channel's calibration. */
  keV?: boolean
  name: string
  color: string
  low: number
  high: number
  counts: number
  /** Poisson σ of the net counts: gross plus the subtracted background. */
  sigma: number
}

const POLL_MS = 1000
// The server samples every 10 s (services/roi_history.py); asking more often gains nothing.
const HISTORY_POLL_MS = 10000
// The rate trail on a card: the last 5 minutes of 10 s samples.
const TRAIL_SAMPLES = 30

// The plot is this browser's choice (shown or not, and which ROIs), kept over reloads.
const PLOT_KEY = 'roi-plot'
const readPlot = (): { show: boolean; keys: string[] } => {
  try {
    const v = JSON.parse(window.localStorage.getItem(PLOT_KEY) || 'null')
    if (v && typeof v.show === 'boolean' && Array.isArray(v.keys)) return v
  } catch { /* private window or bad value: plot hidden */ }
  return { show: false, keys: [] }
}

// Counts or yield, per ROI: this browser's choice, kept over reloads.
type Shown = 'counts' | 'yield'
const SHOWN_KEY = 'roi-card-shown'
const readShown = (): Record<string, Shown> => {
  try {
    const v = JSON.parse(window.localStorage.getItem(SHOWN_KEY) || '{}')
    if (v && typeof v === 'object') return v
  } catch { /* counts everywhere */ }
  return {}
}

const bound = (v: number) => Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })
const count = (v: number) => Number.isFinite(v) ? Math.round(v).toLocaleString('en-US') : '—'

export function useRoiReadings(isRunning: boolean, runNumber: number | null, elapsed: number) {
  const [rows, setRows] = useState<Row[] | null>(null)
  const [calib, setCalib] = useState<CalibStatus | null>(null)
  const boardsRef = useRef<any[]>([])
  const unsavedRun = useRunStatus((s) => s.unsavedRun)
  // The run a stopped spectrum came from: the highest run on record (a run
  // just stopped unsaved has none, and is named as such).
  const [lastRecord, setLastRecord] = useState<number | null>(null)
  const [history, setHistory] = useState<RoiHistory | null>(null)
  // Plot shown or not, and the ROIs picked for it (none picked: every ROI).
  const [showPlot, setShowPlot] = useState(false)
  const [open, setOpen] = useState<Set<string>>(new Set())
  const [shownMap, setShownMap] = useState<Record<string, Shown>>({})
  const setShown = (key: string, value: Shown) => setShownMap((m) => {
    const next = { ...m, [key]: value }
    try { window.localStorage.setItem(SHOWN_KEY, JSON.stringify(next)) } catch { /* see readShown */ }
    return next
  })
  useEffect(() => {
    setShownMap(readShown())
    const saved = readPlot()
    setShowPlot(saved.show)
    setOpen(new Set(saved.keys))
  }, [])
  const savePlot = (show: boolean, keys: Set<string>) => {
    setShowPlot(show)
    setOpen(keys)
    try { window.localStorage.setItem(PLOT_KEY, JSON.stringify({ show, keys: Array.from(keys) })) } catch { /* see readPlot */ }
  }

  useEffect(() => {
    getBoardsWithDrivers().then((r: any) => { boardsRef.current = r?.data ?? [] }).catch(() => {})
    getCalibStatus().then(setCalib).catch(() => {})
  }, [])

  useEffect(() => {
    let alive = true
    // One poll at a time: a slow server must not pile requests up.
    let busy = false
    const poll = async () => {
      if (busy) return
      busy = true
      try {
        const [config, integrals] = await Promise.all([getHistogramDashboardConfig(), getROIIntegrals()])
        if (!alive) return
        const byKey = new Map(integrals.map((r) => [roiKey(r.histogramId, r.roiId), r]))
        const next: Row[] = []
        for (const h of config.histograms) {
          if (!h.visible || !h.rois?.length || (h.coinc && !h.coinc.active)) continue
          const board = boardsRef.current.find((b) => String(b.id) === String(h.boardId))
          for (const roi of h.rois) {
            if (!roi.enabled) continue
            const key = roiKey(h.id, roi.id)
            const r = byKey.get(key)
            next.push({
              key,
              histogramId: h.id,
              roiId: roi.id,
              boardId: String(h.boardId),
              channel: h.channel,
              detector: h.customLabel || (h.coinc
                ? (h.coinc.sum ? h.label : `${h.label.replace(/: Board .*$/, '')}: ${channelLabel(board, h.channel, h.boardId)}`)
                : channelLabel(board, h.channel, h.boardId)),
              keV: !!h.coinc?.sum,
              name: roi.name,
              color: roi.color,
              low: roi.low,
              high: roi.high,
              // Zero is a measurement; a missing integral is not.
              counts: r ? r.net : NaN,
              sigma: r ? Math.sqrt(Math.max(0, r.gross + (r.background ?? 0))) : NaN,
            })
          }
        }
        setRows(next)
      } catch {
        // Keep the last cards: none would claim there are no ROIs.
      } finally {
        busy = false
      }
    }
    poll()
    const id = setInterval(poll, POLL_MS)
    return () => { alive = false; clearInterval(id) }
  }, [])

  useEffect(() => {
    let alive = true
    const load = () => getRoiHistory().then((h) => { if (alive) setHistory(h) }).catch(() => {})
    load()
    const id = isRunning ? setInterval(load, HISTORY_POLL_MS) : undefined
    return () => { alive = false; if (id) clearInterval(id) }
  }, [isRunning, runNumber])

  useEffect(() => {
    if (isRunning) return
    let alive = true
    const load = () => getRunMetadataAll().then((res) => {
      if (!alive) return
      const numbers: number[] = (Array.isArray(res.data) ? res.data : []).map((r: any) => r.run_number)
      setLastRecord(numbers.length ? Math.max(...numbers) : null)
    }).catch(() => {})
    load()
    window.addEventListener(RUNS_CHANGED, load)
    return () => { alive = false; window.removeEventListener(RUNS_CHANGED, load) }
  }, [isRunning])

  const unsavedJustNow = !isRunning && unsavedRun !== null && unsavedRun === runNumber
  const basis = unsavedJustNow ? `Run ${unsavedRun}, not saved` : runBasis(isRunning, runNumber, lastRecord)
  const unit = (r: Row) => r.keV || calib?.[r.boardId]?.[r.channel]?.calibrated ? 'keV' : 'ADC'
  const withCharge = !!history?.charge_known
  // A click while the plot is hidden shows it with that ROI alone.
  const toggle = (key: string) => {
    if (!showPlot) return savePlot(true, new Set([key]))
    const next = new Set(open)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    savePlot(true, next)
  }
  const picked = (key: string) => showPlot && open.has(key)
  const reading = (r: Row) => {
    const column = columnFor(history, r.histogramId, r.roiId)
    if (!history || column < 0) return { column, yield: null, trend: null, trail: [] as number[] }
    const series = columnSeries(history, column, 'charge')
    // Counts per second: during a run in each sampling interval of the last
    // minutes; after Stop over the whole run, in TRAIL_SAMPLES steps.
    const all = columnSeries(history, column, 'time')
    const step = isRunning ? 1 : Math.max(1, Math.ceil((all.length - 1) / TRAIL_SAMPLES))
    const byTime = isRunning ? all.slice(-(TRAIL_SAMPLES + 1)) : all.filter((_, i) => i % step === 0 || i === all.length - 1)
    const trail = byTime.slice(1).map((p, i) => {
      const dt = p.x - byTime[i].x
      return dt > 0 ? (p.y - byTime[i].y) / dt : NaN
    })
    return { column, yield: slopeThroughOrigin(series), trend: yieldTrend(series), trail }
  }
  const anyPicked = (rows ?? []).some((r) => open.has(r.key))
  const plotted = (showPlot ? (rows ?? []).filter((r) => !anyPicked || open.has(r.key)) : [])
    .map((r) => ({ r, column: reading(r).column }))
    .filter((p) => p.column >= 0)

  return {
    rows: rows ?? [], history, basis, unit, withCharge, toggle, picked, reading, plotted,
    showPlot, setShowPlot: (show: boolean) => savePlot(show, open), isRunning, elapsed,
    // Yield only once the charge is known; counts otherwise.
    shown: (key: string): Shown => (withCharge && shownMap[key] === 'yield' ? 'yield' : 'counts'),
    setShown,
  }
}

export type RoiReadings = ReturnType<typeof useRoiReadings>

const percent = (v: number) => (v < 1 ? v.toFixed(2) : v.toFixed(1))

/** One card per ROI, for the status grid. */
export function RoiCards({ roi }: { roi: RoiReadings }) {
  return (
    <>
      {roi.rows.map((r) => {
        const now = roi.reading(r)
        const shown = roi.shown(r.key)
        const rate = roi.isRunning && Number.isFinite(r.counts) && roi.elapsed > 0 ? r.counts / roi.elapsed : null
        const countsPct = r.counts > 0 && Number.isFinite(r.sigma) ? (100 * r.sigma) / r.counts : null
        const y = now.yield
        const yieldPct = y && y.slope > 0 ? (100 * y.sigma) / y.slope : null
        const trend = now.trend && (
          <span className="inline-flex items-center text-xs font-medium text-warning">
            {now.trend.change < 0
              ? <ArrowDown className="h-3 w-3" aria-label="falling" />
              : <ArrowUp className="h-3 w-3" aria-label="rising" />}
            {Math.abs(Math.round(now.trend.change * 100))} %
          </span>
        )
        return (
          <Card key={r.key} role="button" tabIndex={0} aria-pressed={roi.picked(r.key)}
                title={roi.picked(r.key) ? 'Remove from the plot' : 'Show on the plot'}
                onClick={() => roi.toggle(r.key)}
                onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); roi.toggle(r.key) } }}
                // On the plot: framed in the ROI's own colour, as its points are.
                style={roi.picked(r.key) ? { borderColor: r.color, boxShadow: `0 0 0 1px ${r.color}` } : undefined}
                className="flex cursor-pointer flex-col gap-1 p-3 hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring xl:px-4">
            <div className="flex min-w-0 items-center justify-between gap-2">
              <p className="flex min-w-0 items-center gap-1.5 text-sm font-semibold">
                <span className="inline-block h-2.5 w-2.5 shrink-0 rounded-sm" style={{ backgroundColor: r.color }} aria-hidden="true" />
                <span className="truncate" title={r.name}>{r.name}</span>
              </p>
              {roi.withCharge && (
                <div role="group" aria-label="Show" onClick={(e) => e.stopPropagation()}
                     className="flex shrink-0 rounded-md border p-0.5 text-[11px] font-medium">
                  {(['counts', 'yield'] as Shown[]).map((v) => (
                    <button key={v} type="button" aria-pressed={shown === v} onClick={() => roi.setShown(r.key, v)}
                            className={cn('rounded px-1.5 py-0.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                              shown === v ? 'bg-muted text-foreground' : 'text-muted-foreground hover:text-foreground')}>
                      {v === 'counts' ? 'Counts' : 'Yield'}
                    </button>
                  ))}
                </div>
              )}
            </div>
            <p className="truncate text-xs text-muted-foreground">
              {/* The spectrum of this channel, selected on arrival. */}
              <span onClick={(e) => e.stopPropagation()}>
                <ChannelLink view="histograms" selection={{ board: r.boardId, channel: r.channel, ...(r.histogramId.startsWith('coinc_') ? { histogram: r.histogramId } : {}) }}
                             title={`Spectrum of ${r.detector}`} className="hover:underline">
                  {r.detector}
                </ChannelLink>
              </span>
              {' · '}{bound(r.low)}–{bound(r.high)} {roi.unit(r)}
            </p>
            {shown === 'yield' ? (
              <p className="mt-1 flex flex-wrap items-baseline gap-x-1.5 text-3xl font-semibold tabular-nums">
                {y ? formatYield(y.slope) : '—'}
                <span className="text-sm font-medium text-muted-foreground">/µC</span>
                {yieldPct !== null && <span className="text-sm font-medium text-muted-foreground">± {percent(yieldPct)} %</span>}
                {trend}
              </p>
            ) : (
              <p className="mt-1 flex flex-wrap items-baseline gap-x-1.5 text-3xl font-semibold tabular-nums">
                {count(r.counts)}
                {countsPct !== null && <span className="text-sm font-medium text-muted-foreground" title={`± ${count(r.sigma)}`}>± {percent(countsPct)} %</span>}
              </p>
            )}
            <p className="flex flex-wrap items-center gap-x-3 text-sm tabular-nums text-muted-foreground">
              {shown === 'yield'
                ? <span>{count(r.counts)} counts</span>
                : roi.withCharge && <span>{y ? formatYield(y.slope) : '—'} /µC {trend}</span>}
              {rate !== null && <span title="Run average">{rate.toFixed(rate < 10 ? 2 : 1)} /s</span>}
            </p>
            {now.trail.length > 1 && (
              <div className="mt-auto min-w-0" style={{ color: r.color }}
                   title={roi.isRunning ? 'Counts per second, last minutes' : 'Counts per second, whole run'}>
                <Sparkline values={now.trail} fromZero inherit height={28} className="min-w-0" />
              </div>
            )}
          </Card>
        )
      })}
    </>
  )
}

/** Folded phone view: one line per ROI. */
export function RoiPhoneLines({ roi }: { roi: RoiReadings }) {
  return (
    <>
      {roi.rows.map((r) => (
        <Fragment key={`phone-roi-${r.key}`}>
          <dt className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
            <span className="inline-block h-2 w-2 shrink-0 rounded-sm" style={{ backgroundColor: r.color }} aria-hidden="true" />
            <span className="truncate">{r.detector} {r.name}</span>
          </dt>
          <dd className="text-right font-semibold tabular-nums">{count(r.counts)}</dd>
        </Fragment>
      ))}
    </>
  )
}

/** Under the grid: which run the ROI counts are from, and the plot toggle. */
export function RoiBasis({ roi }: { roi: RoiReadings }) {
  if (roi.rows.length === 0) return null
  return (
    <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
      <span data-reading>ROIs: {roi.basis}</span>
      {roi.history && (
        <button type="button" aria-pressed={roi.showPlot} onClick={() => roi.setShowPlot(!roi.showPlot)}
                title={roi.showPlot ? 'Hide plot' : roi.withCharge ? 'Plot counts against charge' : 'Plot counts against time'}
                className={cn('rounded p-1 hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                  roi.showPlot ? 'bg-muted text-foreground' : 'text-muted-foreground')}>
          <LineChart className="h-4 w-4" />
        </button>
      )}
    </span>
  )
}

export function RoiPlot({ roi }: { roi: RoiReadings }) {
  if (!roi.history || roi.plotted.length === 0) return null
  return (
    <div className="border-t">
      <RoiHistoryPlot history={roi.history} columns={roi.plotted.map((p) => p.column)}
                      names={roi.plotted.map((p) => `${p.r.detector} ${p.r.name}`)}
                      colors={roi.plotted.map((p) => p.r.color)} />
    </div>
  )
}
