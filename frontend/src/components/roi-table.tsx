'use client'

import { useEffect, useRef, useState } from 'react'

import { Card } from '@/components/ui/card'
import { ChannelLink } from '@/components/channel-link'
import { RUNS_CHANGED } from '@/components/recent-runs'
import { useRunStatus } from '@/hooks/use-run-status'
import { getBoardsWithDrivers, getCalibStatus, getRunMetadataAll, type CalibStatus } from '@/lib/api'
import { channelLabel } from '@/lib/board-label'
import { getHistogramDashboardConfig, getROIIntegrals, roiKey } from '@/lib/histogram-config'
import { runBasis } from '@/lib/measurement'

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

  useEffect(() => {
    getBoardsWithDrivers().then((r: any) => { boardsRef.current = r?.data ?? [] }).catch(() => {})
    getCalibStatus().then(setCalib).catch(() => {})
  }, [])

  useEffect(() => {
    let alive = true
    const poll = async () => {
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
      }
    }
    poll()
    const id = setInterval(poll, POLL_MS)
    return () => { alive = false; clearInterval(id) }
  }, [])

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

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 px-4 pt-3">
        <h2 className="text-sm font-semibold">ROI integrals</h2>
        <p className="text-xs text-muted-foreground" data-reading>{basis}</p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b text-left text-xs text-muted-foreground">
              <th scope="col" className="px-4 py-2 font-medium">Detector</th>
              <th scope="col" className="px-2 py-2 font-medium">ROI</th>
              <th scope="col" className="hidden px-2 py-2 text-right font-medium sm:table-cell">Window</th>
              <th scope="col" className="px-2 py-2 text-right font-medium last:pr-4">Counts</th>
              {isRunning && <th scope="col" className="hidden px-4 py-2 text-right font-medium sm:table-cell">Run average</th>}
            </tr>
          </thead>
          <tbody className="divide-y">
            {rows.map((r) => (
              <tr key={r.key}>
                <td className="max-w-[12rem] truncate px-4 py-1.5">
                  {/* The spectrum of this channel, selected on arrival. */}
                  <ChannelLink view="histograms" selection={{ board: r.boardId, channel: r.channel }}
                               title={`Spectrum of ${r.detector}`} className="hover:underline">
                    {r.detector}
                  </ChannelLink>
                </td>
                <td className="px-2 py-1.5">
                  <span className="flex items-center gap-1.5">
                    <span className="inline-block h-2.5 w-2.5 shrink-0 rounded-sm" style={{ backgroundColor: r.color }} aria-hidden="true" />
                    {r.name}
                  </span>
                </td>
                <td className="hidden whitespace-nowrap px-2 py-1.5 text-right text-muted-foreground sm:table-cell">
                  {bound(r.low)}–{bound(r.high)} {unit(r)}
                </td>
                <td className="whitespace-nowrap px-2 py-1.5 text-right font-semibold last:pr-4">
                  {Number.isFinite(r.counts) ? Math.round(r.counts).toLocaleString('en-US') : '—'}
                </td>
                {isRunning && (
                  <td className="hidden whitespace-nowrap px-4 py-1.5 text-right text-muted-foreground sm:table-cell">
                    {Number.isFinite(r.counts) && elapsed > 0
                      ? `${(r.counts / elapsed).toFixed(r.counts / elapsed < 10 ? 2 : 1)} /s`
                      : '—'}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}
