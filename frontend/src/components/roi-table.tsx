'use client'

import { useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, LineChart } from 'lucide-react'

import { Card } from '@/components/ui/card'
import { ChannelLink } from '@/components/channel-link'
import { RUNS_CHANGED } from '@/components/recent-runs'
import { useRunStatus } from '@/hooks/use-run-status'
import { getBoardsWithDrivers, getCalibStatus, getRunMetadataAll, type CalibStatus } from '@/lib/api'
import { channelLabel } from '@/lib/board-label'
import { getHistogramDashboardConfig, getROIIntegrals, roiKey } from '@/lib/histogram-config'
import { runBasis } from '@/lib/measurement'
import {
  columnFor, columnSeries, formatYield, getRoiHistory, slopeThroughOrigin, yieldTrend, type RoiHistory,
} from '@/lib/roi-yield'
import { RoiHistoryPlot } from '@/components/roi-history-plot'

/**
 * The overview's ROI integrals as one table under the run they belong to
 * (plan: "compact ROI table" pilot). It replaces one 13 rem card per ROI: a
 * shift with many ROIs compares them in one column instead of scrolling.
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
  name: string
  color: string
  low: number
  high: number
  counts: number
}

const POLL_MS = 1000
// The server samples every 10 s (services/roi_history.py); asking more often gains nothing.
const HISTORY_POLL_MS = 10000

// The plot is this browser's choice (shown or not, and which ROIs), kept over reloads.
const PLOT_KEY = 'roi-plot'
const readPlot = (): { show: boolean; keys: string[] } => {
  try {
    const v = JSON.parse(window.localStorage.getItem(PLOT_KEY) || 'null')
    if (v && typeof v.show === 'boolean' && Array.isArray(v.keys)) return v
  } catch { /* private window or bad value: plot hidden */ }
  return { show: false, keys: [] }
}

const bound = (v: number) => Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })

export function RoiTable({ isRunning, runNumber, elapsed }: {
  isRunning: boolean
  runNumber: number | null
  /** Seconds since the run started, for the run-average rate. */
  elapsed: number
}) {
  const [rows, setRows] = useState<Row[] | null>(null)
  const [calib, setCalib] = useState<CalibStatus | null>(null)
  const boardsRef = useRef<any[]>([])
  const unsavedRun = useRunStatus((s) => s.unsavedRun)
  // The run a stopped spectrum came from: the highest run on record (a run
  // just stopped unsaved has none, and is named as such).
  const [lastRecord, setLastRecord] = useState<number | null>(null)
  const [history, setHistory] = useState<RoiHistory | null>(null)
  // Plot shown or not, and the rows picked for it (none picked: every ROI).
  const [showPlot, setShowPlot] = useState(false)
  const [open, setOpen] = useState<Set<string>>(new Set())
  useEffect(() => {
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
        const counts = new Map(integrals.map((r) => [roiKey(r.histogramId, r.roiId), r.net]))
        const next: Row[] = []
        for (const h of config.histograms) {
          if (!h.visible || !h.rois?.length) continue
          const board = boardsRef.current.find((b) => String(b.id) === String(h.boardId))
          for (const roi of h.rois) {
            if (!roi.enabled) continue
            const key = roiKey(h.id, roi.id)
            next.push({
              key,
              histogramId: h.id,
              roiId: roi.id,
              boardId: String(h.boardId),
              channel: h.channel,
              detector: h.customLabel || channelLabel(board, h.channel, h.boardId),
              name: roi.name,
              color: roi.color,
              low: roi.low,
              high: roi.high,
              // Zero is a measurement; a missing integral is not.
              counts: counts.get(key) ?? NaN,
            })
          }
        }
        setRows(next)
      } catch {
        // Keep the last table: an empty one would claim there are no ROIs.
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

  if (!rows || rows.length === 0) return null

  const unsavedJustNow = !isRunning && unsavedRun !== null && unsavedRun === runNumber
  const basis = unsavedJustNow ? `Run ${unsavedRun}, not saved` : runBasis(isRunning, runNumber, lastRecord)
  const unit = (r: Row) => calib?.[r.boardId]?.[r.channel]?.calibrated ? 'keV' : 'ADC'
  const withCharge = !!history?.charge_known
  // A row click while the plot is hidden shows it with that ROI alone.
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
    if (!history || column < 0) return { column, yield: null, trend: null }
    const series = columnSeries(history, column, 'charge')
    return { column, yield: slopeThroughOrigin(series), trend: yieldTrend(series) }
  }
  const anyPicked = rows.some((r) => open.has(r.key))
  const plotted = (showPlot ? rows.filter((r) => !anyPicked || open.has(r.key)) : []).map((r) => ({ r, column: reading(r).column }))
    .filter((p) => p.column >= 0)

  return (
    <Card className="min-w-0 overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 px-4 pt-3">
        <h2 className="text-sm font-semibold">ROI integrals</h2>
        <div className="flex items-center gap-2">
          <p className="text-xs text-muted-foreground" data-reading>{basis}</p>
          {history && (
            <button type="button" aria-pressed={showPlot} onClick={() => savePlot(!showPlot, open)}
                    title={showPlot ? 'Hide plot' : withCharge ? 'Plot counts against charge' : 'Plot counts against time'}
                    className={`rounded p-1 hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${showPlot ? 'bg-muted text-foreground' : 'text-muted-foreground'}`}>
              <LineChart className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b text-left text-xs text-muted-foreground">
              <th scope="col" className="px-3 py-2 font-medium sm:px-4">Detector</th>
              <th scope="col" className="px-2 py-2 font-medium">ROI</th>
              <th scope="col" className="hidden px-2 py-2 text-right font-medium sm:table-cell">Window</th>
              <th scope="col" className="px-2 py-2 text-right font-medium last:pr-4">Counts</th>
              {withCharge && <th scope="col" className="px-2 py-2 text-right font-medium last:pr-4">Counts/µC</th>}
              {isRunning && <th scope="col" className="hidden px-4 py-2 text-right font-medium sm:table-cell">Run average</th>}
            </tr>
          </thead>
          <tbody className="divide-y">
            {rows.map((r) => {
              const now = reading(r)
              return (
              <tr key={r.key} tabIndex={0} aria-selected={picked(r.key)}
                  className={`cursor-pointer hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${picked(r.key) ? 'bg-muted/40' : ''}`}
                  onClick={() => toggle(r.key)}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(r.key) } }}>
                <td className="max-w-[7rem] truncate px-3 py-1.5 sm:max-w-[12rem] sm:px-4" onClick={(e) => e.stopPropagation()}>
                  {/* The spectrum of this channel, selected on arrival. */}
                  <ChannelLink view="histograms" selection={{ board: r.boardId, channel: r.channel }}
                               title={`Spectrum of ${r.detector}`} className="hover:underline">
                    {/* On a phone the cell is narrow: the channel must not be what is cut. */}
                    <span className="sm:hidden">{r.detector.includes(' · ch ') ? `${r.boardId} · ch ${r.channel}` : r.detector}</span>
                    <span className="hidden sm:inline">{r.detector}</span>
                  </ChannelLink>
                </td>
                <td className="max-w-[8rem] px-2 py-1.5 sm:max-w-none">
                  <span className="flex min-w-0 items-center gap-1.5">
                    <span className="inline-block h-2.5 w-2.5 shrink-0 rounded-sm" style={{ backgroundColor: r.color }} aria-hidden="true" />
                    <span className="truncate">{r.name}</span>
                  </span>
                </td>
                <td className="hidden whitespace-nowrap px-2 py-1.5 text-right text-muted-foreground sm:table-cell">
                  {bound(r.low)}–{bound(r.high)} {unit(r)}
                </td>
                <td className="whitespace-nowrap px-2 py-1.5 text-right font-semibold last:pr-4">
                  {Number.isFinite(r.counts) ? Math.round(r.counts).toLocaleString('en-US') : '—'}
                </td>
                {withCharge && (
                  <td className="whitespace-nowrap px-2 py-1.5 text-right tabular-nums last:pr-4">
                    {now.trend && (
                      <span className="mr-1.5 inline-flex items-center text-xs text-warning">
                        {now.trend.change < 0
                          ? <ArrowDown className="h-3 w-3" aria-label="falling" />
                          : <ArrowUp className="h-3 w-3" aria-label="rising" />}
                        {Math.abs(Math.round(now.trend.change * 100))} %
                      </span>
                    )}
                    {now.yield ? formatYield(now.yield.slope) : '—'}
                  </td>
                )}
                {isRunning && (
                  <td className="hidden whitespace-nowrap px-4 py-1.5 text-right text-muted-foreground sm:table-cell">
                    {Number.isFinite(r.counts) && elapsed > 0
                      ? `${(r.counts / elapsed).toFixed(r.counts / elapsed < 10 ? 2 : 1)} /s`
                      : '—'}
                  </td>
                )}
              </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {history && plotted.length > 0 && (
        <div className="border-t">
          <RoiHistoryPlot history={history} columns={plotted.map((p) => p.column)}
                          names={plotted.map((p) => `${p.r.detector} ${p.r.name}`)}
                          colors={plotted.map((p) => p.r.color)} />
        </div>
      )}
    </Card>
  )
}
