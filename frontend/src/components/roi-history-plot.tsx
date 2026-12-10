'use client'

import { useState } from 'react'
import { CartesianGrid, ComposedChart, ErrorBar, Line, ReferenceLine, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from 'recharts'

import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import {
  CHART_MARGIN, chargeUnit, formatTick, maxMagnitude, xAxisLabel, yAxisLabel,
} from '@/lib/chart-format'
import { columnSeries, formatYield, slopeThroughOrigin, timeUnit, yieldBins, type RoiHistory } from '@/lib/roi-yield'

const chartColour = (i: number) => `hsl(var(--chart-${(i % 5) + 1}))`

type View = 'yield' | 'charge' | 'time'

/**
 * Whether the yield of the chosen ROIs holds during the run. Yield (the
 * default): counts per µC in equal-charge bins with their Poisson errors,
 * against the run average (dashed); with several ROIs, each over its own
 * average, so they share one axis. Counts: cumulative counts against the
 * charge, with the line through the origin whose slope is the yield, or
 * against the time. Without a charge (no current module) only against time.
 */
export function RoiHistoryPlot({ history, columns, names, colors }: {
  history: RoiHistory
  /** Indices into history.columns. */
  columns: number[]
  /** What the legend calls each, in the same order. */
  names: string[]
  /** The ROIs' own colours: used when they tell the lines apart. */
  colors?: string[]
}) {
  // Each ROI in its own colour, as in the table; a palette colour only for
  // one with none, an unusable one, or one an earlier ROI already has.
  const hex = (c: string | undefined) => {
    const v = (c ?? '').trim()
    return /^#?([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(v) ? (v.startsWith('#') ? v : `#${v}`).toLowerCase() : null
  }
  const mine = (colors ?? []).map(hex)
  const colour = (k: number) => {
    const c = mine[k]
    return c && mine.indexOf(c) === k ? c : chartColour(k)
  }

  const [chosen, setChosen] = useState<View>('yield')
  const view: View = history.charge_known ? chosen : 'time'
  const by = view === 'time' ? 'time' : 'charge'

  const series = columns.map((c) => columnSeries(history, c, by))
  const xMax = maxMagnitude(series.flatMap((s) => s.map((p) => p.x)))
  const { scale, unit } = by === 'charge' ? chargeUnit(xMax) : timeUnit(xMax)
  // One ROI: its yield in /µC. Several: each over its run average.
  const relative = columns.length > 1
  const averages = series.map((points) => slopeThroughOrigin(points)?.slope ?? null)

  return (
    <div className="px-2 pb-4 pt-2 sm:px-4">
      <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-1">
        {/* A legend only when there is more than one line to tell apart. */}
        {columns.length > 1 && names.map((name, i) => (
          <span key={i} className="flex items-center gap-1.5 text-xs">
            <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: colour(i) }} aria-hidden="true" />
            {name}
          </span>
        ))}
        {history.charge_known && (
          <ToggleGroup type="single" value={view} variant="outline" size="sm"
                       onValueChange={(v) => v && setChosen(v as View)} aria-label="Plot">
            <ToggleGroupItem value="yield" className="h-7 px-2 text-xs">Yield</ToggleGroupItem>
            <ToggleGroupItem value="charge" className="h-7 px-2 text-xs">Counts vs charge</ToggleGroupItem>
            <ToggleGroupItem value="time" className="h-7 px-2 text-xs">Counts vs time</ToggleGroupItem>
          </ToggleGroup>
        )}
      </div>
      <div className="h-56 w-full sm:h-64">
        <ResponsiveContainer width="100%" height="100%">
          {view === 'yield' ? (
            <ComposedChart margin={CHART_MARGIN}>
              <CartesianGrid strokeDasharray="3 3" className="stroke-muted" />
              <XAxis dataKey="x" type="number" domain={[0, 'auto']} allowDuplicatedCategory={false}
                     tickFormatter={formatTick} minTickGap={24} tick={{ fontSize: 11 }}
                     label={xAxisLabel(`Charge (${unit})`)} />
              <YAxis dataKey="y" type="number" domain={['auto', 'auto']} tickFormatter={relative ? (v) => `${Math.round(v * 100)} %` : formatTick}
                     width={56} tick={{ fontSize: 11 }} label={yAxisLabel(relative ? 'Yield / average' : 'Yield (/µC)')} />
              <Tooltip cursor={false} isAnimationActive={false}
                       formatter={(v: number, _n, item: any) => [
                         relative ? `${(v * 100).toFixed(1)} ± ${(item.payload.err * 100).toFixed(1)} %`
                           : `${formatYield(v)} ± ${formatYield(item.payload.err)} /µC`, item.payload.name]}
                       labelFormatter={() => ''} />
              {relative
                ? <ReferenceLine y={1} stroke="hsl(var(--muted-foreground))" strokeDasharray="4 3" />
                : averages[0] !== null && <ReferenceLine y={averages[0]} stroke={colour(0)} strokeDasharray="4 3" />}
              {series.map((points, i) => {
                const avg = averages[i]
                const norm = relative ? (avg && avg > 0 ? avg : null) : 1
                if (norm === null) return null
                const data = yieldBins(points).map((b) => ({ x: b.x * scale, y: b.y / norm, err: b.err / norm, name: names[i] }))
                return (
                  <Scatter key={`y${i}`} name={names[i]} data={data} dataKey="y" fill={colour(i)} shape={<Dot r={3} />}
                           isAnimationActive={false}>
                    <ErrorBar dataKey="err" direction="y" width={0} stroke={colour(i)} strokeWidth={1} />
                  </Scatter>
                )
              })}
            </ComposedChart>
          ) : (
          <ComposedChart margin={CHART_MARGIN}>
            <CartesianGrid strokeDasharray="3 3" className="stroke-muted" />
            <XAxis dataKey="x" type="number" domain={[0, 'auto']} allowDuplicatedCategory={false}
                   tickFormatter={formatTick} minTickGap={24} tick={{ fontSize: 11 }}
                   label={xAxisLabel(`${by === 'charge' ? 'Charge' : 'Time'} (${unit})`)} />
            <YAxis dataKey="y" type="number" domain={[0, 'auto']} tickFormatter={formatTick} width={56}
                   tick={{ fontSize: 11 }} label={yAxisLabel('Counts')} />
            {series.map((points, i) => {
              const data = points.map((p) => ({ x: p.x * scale, y: p.y }))
              const fit = by === 'charge' ? slopeThroughOrigin(points) : null
              const last = data[data.length - 1]
              return [
                by === 'charge'
                  ? <Scatter key={`p${i}`} name={names[i]} data={data} dataKey="y" fill={colour(i)} shape={<Dot />}
                             isAnimationActive={false} legendType="circle" />
                  : <Line key={`p${i}`} name={names[i]} data={data} dataKey="y" stroke={colour(i)} strokeWidth={1.5}
                          dot={false} isAnimationActive={false} legendType="plainline" />,
                fit && last && (
                  <Line key={`f${i}`} data={[{ x: 0, y: 0 }, { x: last.x, y: fit.slope * points[points.length - 1].x }]}
                        dataKey="y" stroke={colour(i)} strokeWidth={1} strokeDasharray="4 3" dot={false}
                        isAnimationActive={false} legendType="none" />
                ),
              ]
            })}
          </ComposedChart>
          )}
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function Dot(props: any) {
  const { cx, cy, fill, r = 2.5 } = props
  if (!Number.isFinite(cx) || !Number.isFinite(cy)) return null
  return <circle cx={cx} cy={cy} r={r} fill={fill} />
}
