"use client"

import { useState, useEffect, useMemo, useRef, type ReactNode } from "react"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Badge } from "@/components/ui/badge"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import {
  ComposedChart, Area, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
} from "recharts"
import { getCurrentHistory } from '@/lib/api'
import { useRunStatus } from '@/hooks/use-run-status'
import { cn } from '@/lib/utils'
import {
  currentUnit, maxMagnitude, formatTick, formatValue,
  CHART_MARGIN, yAxisLabel,
} from '@/lib/chart-format'
import { signed } from '@/lib/run-rows'
import { niceAxis } from '@/lib/nice-axis'

/**
 * One plotted point: a time bucket of the beam current, in µA.
 *
 * `value` is the bucket's mean and `low`/`high` its extremes. On a short window
 * a bucket holds one sample and the three are equal; on a three-day run each
 * holds thousands, and the extremes are the only thing keeping a beam trip
 * visible — averaging alone would smooth a two-second trip out of existence.
 */
interface CurrentPoint {
  timestamp: number
  value: number
  low: number
  high: number
}

const STOPPED_WINDOWS = [
  { seconds: 30, label: "30s" },
  { seconds: 60, label: "1m" },
  { seconds: 120, label: "2m" },
  { seconds: 300, label: "5m" },
] as const

/**
 * Points requested from the server, whatever the window's length.
 *
 * The card is at most ~1200 px wide, so beyond roughly this many points every
 * additional one lands on a pixel that is already drawn: it costs payload,
 * parse time and render time and changes nothing on screen. Holding the whole
 * run at full resolution in the browser instead is what made a three-day run
 * unusable — hundreds of thousands of points re-sorted and re-splined once a
 * second.
 */
const TARGET_BINS = 600
// The least room worth a plot in a stretched slot: its heading and about
// 80 px of chart. Less, and the card keeps only its numbers.
const MIN_SLOT_PX = 132

/** Poll bounds. See `refreshDelay`. */
const MIN_REFRESH_MS = 1000
const MAX_REFRESH_MS = 15000

/**
 * How long to wait before refetching.
 *
 * A plot cannot change faster than its own resolution: once a bucket spans
 * seven minutes, redrawing every second is 400 wasted requests and renders per
 * bucket. Pacing the poll to the bucket width means the dashboard gets *lighter*
 * as a run gets longer, which is exactly backwards from how it behaved before.
 */
const refreshDelay = (binWidthSeconds: number | null | undefined): number => {
  if (!binWidthSeconds || !Number.isFinite(binWidthSeconds)) return MIN_REFRESH_MS
  return Math.min(MAX_REFRESH_MS, Math.max(MIN_REFRESH_MS, binWidthSeconds * 1000))
}

const clockLabel = (timestamp: number) =>
  new Date(timestamp).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  })

/** Clock time without seconds, for spans long enough that they add nothing. */
const shortClockLabel = (timestamp: number) =>
  new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })

/** "7 min", "12 s" — the averaging window, for the operator's benefit. */
const describeResolution = (seconds: number): string => {
  if (seconds >= 3600) return `${(seconds / 3600).toFixed(1)} h`
  if (seconds >= 60) return `${Math.round(seconds / 60)} min`
  return `${Math.max(1, Math.round(seconds))} s`
}

/**
 * Server rows to plot points. Binned rows are [time, mean, min, max]; raw rows
 * are [time, value], which collapse to a zero-width band.
 */
const toPoints = (samples: number[][]): CurrentPoint[] =>
  samples.map(([timestamp, value, low, high]) => ({
    timestamp: timestamp * 1000,
    value,
    low: low ?? value,
    high: high ?? value,
  }))

interface CurrentGraphProps {
  title?: string
  description?: string | null
  summary?: ReactNode
  headerActions?: ReactNode
  compact?: boolean
  className?: string
  fillHeight?: boolean
  /** Let the chart grow to fill a card stretched by its row (beside the run
   *  controls on a desktop), keeping its usual height as the minimum. */
  grow?: boolean
}

export default function CurrentGraph({
  title = "Current on target",
  description,
  summary,
  headerActions,
  compact = false,
  className,
  fillHeight = false,
  grow = false,
}: CurrentGraphProps = {}) {
  const [data, setData] = useState<CurrentPoint[]>([])
  const [binWidth, setBinWidth] = useState<number | null>(null)
  const [stoppedWindow, setStoppedWindow] = useState(30)
  const isRunning = useRunStatus((state) => state.isRunning)
  const startTime = useRunStatus((state) => state.startTime)

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    setData([])
    setBinWidth(null)

    // The whole window is refetched each time rather than accumulated here.
    // The server reduces it to TARGET_BINS points with numpy — cheaper than the
    // browser merging and re-sorting a growing array, and it leaves no state to
    // drift out of step with the run.
    const fetchData = async () => {
      try {
        const history = isRunning
          ? (startTime
            ? await getCurrentHistory({
              since: new Date(startTime).getTime() / 1000,
              bins: TARGET_BINS,
            })
            : null)
          : await getCurrentHistory({ seconds: stoppedWindow, bins: TARGET_BINS })

        if (cancelled || !history) return
        setData(toPoints(history.samples))
        setBinWidth(history.bin_width_s ?? null)
        return history.bin_width_s
      } catch (error) {
        console.error("Error fetching current data:", error)
      }
      return null
    }

    // Chained rather than setInterval: a slow or stalled request must not queue
    // another behind it, which is its own way of wedging the page.
    const poll = async () => {
      const width = await fetchData()
      if (cancelled) return
      timer = setTimeout(poll, refreshDelay(width))
    }
    poll()

    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [isRunning, startTime, stoppedWindow])

  // Get theme colors from CSS variables for dark mode compatibility
  const getThemeColors = () => {
    const isDarkMode = document.documentElement.classList.contains('dark')
    return {
      text: isDarkMode ? 'hsl(var(--foreground))' : 'hsl(var(--foreground))',
      background: isDarkMode ? 'hsl(var(--card))' : 'hsl(var(--card))',
      gridLines: isDarkMode ? 'hsl(var(--border))' : 'hsl(var(--border))',
      lineColor: 'hsl(var(--primary))',
      tooltipBg: isDarkMode ? 'hsl(var(--popover))' : 'hsl(var(--popover))',
      tooltipBorder: isDarkMode ? 'hsl(var(--border))' : 'hsl(var(--border))'
    }
  }

  // Get initial colors
  const [themeColors, setThemeColors] = useState(getThemeColors())

  // Update colors when theme changes
  useEffect(() => {
    const updateColors = () => setThemeColors(getThemeColors())

    // Update on theme change
    const observer = new MutationObserver(mutations => {
      mutations.forEach(mutation => {
        if (mutation.attributeName === 'class') {
          updateColors()
        }
      })
    })

    observer.observe(document.documentElement, { attributes: true })

    return () => observer.disconnect()
  }, [])

  // The log is in µA, but the beam may be nanoamps or milliamps. Pick the unit
  // from the data so the axis shows short numbers instead of "0.0004" or
  // "12000" — long tick labels are what makes them collide.
  const { scale, unit } = useMemo(
    () => currentUnit(maxMagnitude(data.map(d => d.high))),
    [data],
  )
  const scaled = useMemo(
    () => data.map(d => ({
      timestamp: d.timestamp,
      value: d.value * scale,
      // Recharts draws an Area between the two ends of a [low, high] pair.
      range: [d.low * scale, d.high * scale] as [number, number],
    })),
    [data, scale],
  )

  const yAxis = useMemo(() => {
    if (!scaled.length) return null
    let lo = Infinity, hi = -Infinity
    for (const d of scaled) {
      lo = Math.min(lo, d.range[0], d.value)
      hi = Math.max(hi, d.range[1], d.value)
    }
    // A current is drawn from zero, as before, unless it is negative.
    return niceAxis(Math.min(0, lo), hi)
  }, [scaled])
  const yTick = (v: number) => (yAxis ? signed(v, yAxis.decimals, false) : formatTick(v).replace(/^-/, "−"))
  // Over a few minutes the seconds of each clock label are noise, and the
  // shorter labels let a phone show more than the first and the last.
  const spanMs = scaled.length > 1 ? scaled[scaled.length - 1].timestamp - scaled[0].timestamp : 0
  const xTick = spanMs > 3 * 60 * 1000 ? shortClockLabel : clockLabel

  // Only worth drawing where a bucket actually covers a spread of samples.
  const hasBand = useMemo(
    () => data.some(d => d.high > d.low),
    [data],
  )

  // The height a stretched slot leaves for the plot (xl only; null: not measured).
  const slotRef = useRef<HTMLDivElement>(null)
  const [slotHeight, setSlotHeight] = useState<number | null>(null)
  useEffect(() => {
    const el = slotRef.current
    if (!fillHeight || !el || typeof ResizeObserver === 'undefined') return
    const wide = window.matchMedia('(min-width: 1280px)')
    const measure = () => setSlotHeight(wide.matches ? el.clientHeight : null)
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    wide.addEventListener('change', measure)
    measure()
    return () => { observer.disconnect(); wide.removeEventListener('change', measure) }
  }, [fillHeight])
  const showPlot = !fillHeight || slotHeight === null || slotHeight >= MIN_SLOT_PX

  const resolutionNote = binWidth && binWidth >= 2
    ? `${describeResolution(binWidth)} average`
    : null

  const historyControl = isRunning ? (
    <div className="flex items-center gap-2">
      <Badge variant="outline" className="w-fit gap-1.5">
        <span className="h-1.5 w-1.5 rounded-full bg-success" />
        Since run start
      </Badge>
      {resolutionNote && (
        <span className="text-xs text-muted-foreground">{resolutionNote}</span>
      )}
    </div>
  ) : (
    <div className="flex items-center gap-2">
      <span className="text-xs text-muted-foreground">Past</span>
      <ToggleGroup
        type="single"
        value={String(stoppedWindow)}
        onValueChange={(value) => value && setStoppedWindow(Number(value))}
        variant="outline"
        size="sm"
        aria-label="Current history time range"
      >
        {STOPPED_WINDOWS.map(option => (
          <ToggleGroupItem
            key={option.seconds}
            value={String(option.seconds)}
            aria-label={`Show the past ${option.label}`}
            className="h-7 px-2 text-xs"
          >
            {option.label}
          </ToggleGroupItem>
        ))}
      </ToggleGroup>
    </div>
  )

  const plotHeading = (
    <div className="flex flex-col gap-2 border-t pt-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex items-baseline gap-2">
        <span className="text-sm font-medium">Current on target</span>
        <span className="text-xs text-muted-foreground">({unit})</span>
      </div>
      {historyControl}
    </div>
  )

  return (
    <Card className={cn((fillHeight || grow) && 'flex flex-col', className)}>
      <CardHeader className={cn('pb-2', fillHeight ? 'space-y-3 p-4' : 'space-y-4')}>
        {/* Title and actions share a line and wrap only when they must: a
            stacked layout left the "…" menu alone on its own line on a phone. */}
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <CardTitle className="flex items-baseline gap-2">
              {title}
              {!summary && (
                <span className="text-sm font-normal text-muted-foreground">({unit})</span>
              )}
            </CardTitle>
            {description !== null && (
              <p className="mt-1 text-xs text-muted-foreground">
                {description ?? (
                  isRunning ? "Since the run started" : "Rolling history"
                )}
              </p>
            )}
          </div>
          {headerActions ?? (!summary ? historyControl : null)}
        </div>
        {summary}
        {summary && !fillHeight && plotHeading}
      </CardHeader>
      {/* Stretched by its row, the chart takes the height the row has and
          asks for no more than its minimum (flex-basis 0): the row's height
          is set by the taller neighbour, and the chart fills the rest. In a
          slot too short for a readable plot only the numbers stay. */}
      <CardContent ref={slotRef}
                   className={cn((fillHeight || grow) && 'flex flex-1 flex-col', fillHeight && 'px-4 pb-4 xl:min-h-0 xl:basis-0')}>
        {summary && fillHeight && showPlot && <div className="mb-2">{plotHeading}</div>}
        {showPlot && <div className={fillHeight
          ? "h-52 xl:h-auto xl:min-h-0 xl:flex-1"
          : grow ? (compact ? "min-h-52 flex-1 basis-0 xl:min-h-36" : "min-h-64 flex-1 basis-0")
          : compact ? "h-52 sm:h-56" : "h-64"}>
          <ResponsiveContainer width="100%" height="100%">
            {/* No room under the clock ticks: this axis has no title, and the
                shared margin's 28 px for one left a blank band in the card. */}
            <ComposedChart data={scaled} margin={{ ...CHART_MARGIN, bottom: 4 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={themeColors.gridLines} />
              <XAxis
                dataKey="timestamp"
                type="number"
                scale="time"
                domain={["dataMin", "dataMax"]}
                stroke={themeColors.text}
                tick={{ fill: themeColors.text, fontSize: 11 }}
                tickFormatter={xTick}
                // Timestamps are wide; thin them out rather than letting recharts
                // stack every label along the axis. No axis title: clock times
                // say what they are, and the title cost a line on a phone.
                minTickGap={24}
                interval="preserveStartEnd"
              />
              <YAxis
                stroke={themeColors.text}
                tick={{ fill: themeColors.text, fontSize: 11 }}
                tickFormatter={yTick}
                ticks={yAxis?.ticks}
                domain={yAxis ? [yAxis.ticks[0], yAxis.ticks[yAxis.ticks.length - 1]] : undefined}
                // Reserve a fixed gutter so the rotated title never lands on the
                // tick labels, however wide those get.
                width={64}
                label={yAxisLabel(`Current (${unit})`)}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: themeColors.tooltipBg,
                  border: `1px solid ${themeColors.tooltipBorder}`,
                  fontSize: 12,
                }}
                labelStyle={{ color: themeColors.text }}
                itemStyle={{ color: themeColors.text }}
                labelFormatter={(label) => clockLabel(Number(label))}
                formatter={(v: number | number[], name: string) => (
                  Array.isArray(v)
                    ? [`${formatValue(v[0], unit)} – ${formatValue(v[1], unit)}`, "Range"]
                    : [formatValue(v, unit), name === "range" ? "Range" : "Current"]
                )}
                isAnimationActive={false}
              />
              {hasBand && (
                <Area
                  dataKey="range"
                  name="Range"
                  stroke="none"
                  fill={themeColors.lineColor}
                  fillOpacity={0.18}
                  isAnimationActive={false}
                  activeDot={false}
                />
              )}
              <Line
                // Linear, not monotone: a spline over hundreds of points is
                // solved on every render and is meaningless at this spacing,
                // where consecutive points are a pixel apart.
                type="linear"
                dataKey="value"
                name="Current"
                stroke={themeColors.lineColor}
                strokeWidth={2}
                dot={false}
                isAnimationActive={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>}
      </CardContent>
    </Card>
  )
}
