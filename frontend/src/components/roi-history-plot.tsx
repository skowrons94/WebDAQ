'use client'

import { useState } from 'react'
import { CartesianGrid, ComposedChart, Line, ResponsiveContainer, Scatter, XAxis, YAxis } from 'recharts'

import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import {
  CHART_MARGIN, chargeUnit, formatTick, maxMagnitude, xAxisLabel, yAxisLabel,
} from '@/lib/chart-format'
import { columnSeries, slopeThroughOrigin, timeUnit, type RoiHistory } from '@/lib/roi-yield'

const chartColour = (i: number) => `hsl(var(--chart-${(i % 5) + 1}))`

/**
 * Counts of the chosen ROIs against the run's charge, each with the straight
 * line through the origin whose slope is the yield; or against the time.
 * Without a charge (no current module) only against the time.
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

  const [chosen, setChosen] = useState<'charge' | 'time'>('charge')
  const by = history.charge_known ? chosen : 'time'

  const series = columns.map((c) => columnSeries(history, c, by))
  const xMax = maxMagnitude(series.flatMap((s) => s.map((p) => p.x)))
  const { scale, unit } = by === 'charge' ? chargeUnit(xMax) : timeUnit(xMax)

  return (
    <div className="px-2 pb-2 pt-2 sm:px-4">
      <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-1">
        {/* A legend only when there is more than one line to tell apart. */}
        {columns.length > 1 && names.map((name, i) => (
          <span key={i} className="flex items-center gap-1.5 text-xs">
            <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: colour(i) }} aria-hidden="true" />
            {name}
          </span>
        ))}
        {history.charge_known && (
          <ToggleGroup type="single" value={by} variant="outline" size="sm"
                       onValueChange={(v) => v && setChosen(v as 'charge' | 'time')} aria-label="Counts against">
            <ToggleGroupItem value="charge" className="h-7 px-2 text-xs">Charge</ToggleGroupItem>
            <ToggleGroupItem value="time" className="h-7 px-2 text-xs">Time</ToggleGroupItem>
          </ToggleGroup>
        )}
      </div>
      <div className="h-56 w-full sm:h-64">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart margin={CHART_MARGIN}>
            <CartesianGrid strokeDasharray="3 3" className="stroke-muted" />
            <XAxis dataKey="x" type="number" domain={[0, 'dataMax']} allowDuplicatedCategory={false}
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
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function Dot(props: any) {
  const { cx, cy, fill } = props
  if (!Number.isFinite(cx) || !Number.isFinite(cy)) return null
  return <circle cx={cx} cy={cy} r={2.5} fill={fill} />
}
