"use client"

import Link from "next/link"
import { StatusBadge } from '@/components/ui/status-badge'
import { deriveRunBadge } from '@/hooks/use-run-badge'
import { useRunStatus } from '@/hooks/use-run-status'
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
} from "recharts"
import { useTheme } from "next-themes"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select"
import { Activity, AlertTriangle, Cpu, HardDrive } from "lucide-react"
import {
  getExperimentStats, getBoardConfiguration, getRunStatus,
  getStatsSampling, setStatsSampling, getRateHistory, type RatePoint,
} from "@/lib/api"
import { Sparkline } from "@/components/stats/sparkline"
import {
  rateUnit, byteRateUnit, maxMagnitude,
  CHART_MARGIN, yAxisLabel, xAxisLabel,
} from "@/lib/chart-format"
import { formatHz } from "@/lib/format-rate"
import { boardLabel } from "@/lib/board-label"
import { useDashboardTabStore } from "@/store/dashboard-tab-store"

// Shape returned by GET /experiment/stats — present only while a run is active.
interface ChannelRate {
  board: number
  channel: number
  event_rate: number
  pileup_rate: number
  lost_rate: number
  satu_rate: number
}
interface BoardRate {
  name: string
  write_rate: number       // bytes/s
  failed: boolean
  board_failures: number
  channels: ChannelRate[]
}
// What the board configuration says, which exists whether or not a run is on.
interface ConfiguredBoard {
  id: string
  name: string
  dpp: string
  chan: number | string
}

// Every rate on this page counts something different, so each metric carries the
// noun that names it: a bare "1.2 k/s" could be events, pile-ups or saturations,
// and the four sat side by side looking identical.
const METRICS = [
  { key: "event_rate", label: "Events", noun: "events", axis: "Events" },
  { key: "pileup_rate", label: "Pile-up", noun: "pile-ups", axis: "Pile-ups" },
  { key: "lost_rate", label: "Lost", noun: "lost", axis: "Lost events" },
  { key: "satu_rate", label: "Saturation", noun: "saturations", axis: "Saturations" },
] as const
type MetricKey = (typeof METRICS)[number]["key"]

// What the chart shows of the run: the server keeps all of it.
const WINDOWS = [
  { s: 0, label: "Whole run" },
  { s: 600, label: "Last 10 min" },
  { s: 60, label: "Last minute" },
] as const

/** Seconds since the run started, as a clock: 42 s, 12:05, 1:02:05. */
function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.round(seconds))
  if (s < 60) return `${s} s`
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60
  const mm = h ? String(m).padStart(2, "0") : String(m)
  return `${h ? `${h}:` : ""}${mm}:${String(r).padStart(2, "0")}`
}

/** Index of a metric in the server's [events, pile-ups, lost, saturations]. */
const METRIC_INDEX: Record<string, number> = { event_rate: 0, pileup_rate: 1, lost_rate: 2, satu_rate: 3 }

// Sampling cadence choices offered on this page. This is NOT a UI-only poll
// rate: one caendaq tick samples the counters, differences them and pushes to
// Graphite, so the same number sets the refresh rate, the averaging window and
// the Graphite resolution. Short = responsive and noisy, long = smooth trends.
const SAMPLING_CHOICES = [
  { ms: 500, label: "0.5 s" },
  { ms: 1000, label: "1 s" },
  { ms: 2000, label: "2 s" },
  { ms: 5000, label: "5 s" },
  { ms: 10000, label: "10 s" },
  { ms: 30000, label: "30 s" },
  { ms: 60000, label: "60 s" },
] as const

const DEFAULT_SAMPLING_MS = 1000
// Never poll faster than the backend recomputes; below this the page just
// re-fetches values that cannot have changed.
const MIN_POLL_MS = 500
// The run state and the tiles are cheap, and stale ones are misleading: they are
// refreshed at least this often whatever the chart's cadence is.
const FAST_POLL_MS = 2000

function samplingLabel(ms: number): string {
  const known = SAMPLING_CHOICES.find((c) => c.ms === ms)
  if (known) return known.label
  return ms >= 1000 ? `${(ms / 1000).toFixed(ms % 1000 ? 1 : 0)} s` : `${ms} ms`
}

// Categorical series colours, in fixed order, validated for colour-vision
// deficiency against both surfaces (worst adjacent CVD ΔE 9.1 light / 8.4 dark).
// Six is the ceiling here: past it hues stop being tellable apart, so the UI
// caps how many channels can be plotted at once rather than inventing more.
const SERIES_LIGHT = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"]
const SERIES_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300"]
const MAX_PLOTTED_CHANNELS = SERIES_LIGHT.length

/**
 * A counting rate in the site's one format ("96 Hz", "1.23 kHz"); what it
 * counts is said by the label beside it (Events, Pile-ups…).
 */
function formatRate(value: number, _noun = ""): string {
  return formatHz(value)
}

/**
 * Time ticks on round values (5, 10, 15, 30 s; 1, 2, 5, 10, 15, 30 min;
 * 1, 2, 3, 6, 12 h) about every `px` pixels, and one way of writing them for
 * the whole axis: Recharts' own picks gave "1 s, 7 s, 13 s" on a desktop and
 * "1 s, 1:21, 2:37" on a phone.
 */
const TIME_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200]
function timeTicks(from: number, to: number, widthPx: number): { ticks: number[]; format: (s: number) => string } {
  const span = Math.max(1, to - from)
  const wanted = Math.max(2, Math.floor(widthPx / 80))
  const step = TIME_STEPS.find((s) => span / s <= wanted) ?? Math.ceil(span / wanted / 3600) * 3600
  const ticks: number[] = []
  for (let t = Math.ceil(from / step) * step; t <= to + 1e-6; t += step) ticks.push(t)
  const format = (s: number) => {
    const v = Math.round(s)
    if (to < 60) return `${v} s`
    if (step % 3600 === 0) return `${v / 3600} h`
    if (step % 60 === 0 && to < 3600) return `${v / 60} min`
    const h = Math.floor(v / 3600), m = Math.floor((v % 3600) / 60), r = v % 60
    if (to >= 3600) return step % 60 === 0 ? `${h}:${String(m).padStart(2, "0")}` : `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`
    return `${m}:${String(r).padStart(2, "0")}`
  }
  return { ticks, format }
}

/**
 * Round y ticks from 0 to just above the largest value: a step of 1, 2, 2.5 or
 * 5 times a power of ten, four or five ticks. Recharts' own choice gave steps
 * like 0.55 (0.550, 1.10, 1.65 …), which nobody reads at a glance.
 */
function niceTicks(max: number): number[] {
  if (!Number.isFinite(max) || max <= 0) return [0, 1]
  const raw = max / 4
  const power = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw) ?? 10 * power
  // Rounded to the step's precision so 3 × 0.1 does not print 0.30000000000000004.
  const digits = Math.max(0, -Math.floor(Math.log10(step)) + 1)
  const n = Math.max(1, Math.ceil(max / step - 1e-9))
  const ticks = Array.from({ length: n + 1 }, (_, i) => Number((i * step).toFixed(digits)))
  return ticks
}

/** A data rate, scaled to whatever it actually is — including 0 B/s. */
function formatBytes(bytesPerSecond: number): string {
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond < 0) return "—"
  const { scale, unit } = byteRateUnit(bytesPerSecond)
  const scaled = bytesPerSecond * scale
  return `${scaled.toFixed(scaled >= 100 || unit === "B/s" ? 0 : scaled >= 10 ? 1 : 2)} ${unit}`
}

/** The history key for one channel's one metric. */
function seriesKey(channel: number, metric: MetricKey): string {
  return `ch${channel}_${metric}`
}

export default function RunStats() {
  const { resolvedTheme } = useTheme()
  const palette = resolvedTheme === "dark" ? SERIES_DARK : SERIES_LIGHT

  const [configured, setConfigured] = useState<ConfiguredBoard[]>([])
  const [rates, setRates] = useState<BoardRate[]>([])
  const [isRunning, setIsRunning] = useState(false)
  const [boardIdx, setBoardIdx] = useState(0)
  const [metric, setMetric] = useState<MetricKey>("event_rate")
  const [selected, setSelected] = useState<number[]>([])
  // The whole run's rates, from the server (it keeps them, thinned when long).
  const [points, setPoints] = useState<RatePoint[]>([])
  const [historyStep, setHistoryStep] = useState(1)
  const [windowS, setWindowS] = useState<number>(0)
  // True while the last poll failed: the numbers on screen are the last known
  // ones, not current.
  const [unreachable, setUnreachable] = useState(false)
  const followRef = useRef<{ generation?: number; last?: number }>({})

  // The board list comes from the configuration, so the page has something to
  // show between runs: it used to render nothing at all until rates arrived,
  // which reads as a broken page rather than as "no run in progress".
  const loadBoards = useCallback(async () => {
    try {
      const response = await getBoardConfiguration()
      setConfigured((response.data ?? []).map((board: ConfiguredBoard) => ({
        ...board,
        id: String(board.id),
      })))
    } catch {
      /* leave whatever we had */
    }
  }, [])

  useEffect(() => { loadBoards() }, [loadBoards])

  // Sampling cadence, owned by the server (conf/stats.json) so it survives a
  // reload and applies to the next run too. Held in state here so the poll
  // interval below can follow it.
  const [samplingMs, setSamplingMs] = useState<number>(DEFAULT_SAMPLING_MS)
  const [savingSampling, setSavingSampling] = useState(false)

  useEffect(() => {
    let active = true
    getStatsSampling()
      .then((s) => {
        if (!active) return
        // Prefer what the running collector actually uses; fall back to the
        // stored setting when no run is active.
        setSamplingMs(s.active_interval_ms ?? s.stats_interval_ms)
      })
      .catch(() => { /* keep the default */ })
    return () => { active = false }
  }, [])

  const changeSampling = useCallback(async (ms: number) => {
    const previous = samplingMs
    setSamplingMs(ms)            // optimistic: the plot re-paces immediately
    setSavingSampling(true)
    try {
      const saved = await setStatsSampling(ms)
      // The server clamps, so adopt what it stored rather than what was asked.
      setSamplingMs(saved.active_interval_ms ?? saved.stats_interval_ms)
    } catch {
      setSamplingMs(previous)    // put the control back if it did not stick
    } finally {
      setSavingSampling(false)
    }
  }, [samplingMs])

  useEffect(() => {
    let active = true
    const poll = async () => {
      const [stats, running] = await Promise.all([
        getExperimentStats().then((r) => r as BoardRate[] | null).catch(() => null),
        getRunStatus().then((r) => Boolean(r)).catch(() => null),
      ])
      if (!active) return

      // A failed request is not news about the run: it used to be read as
      // "stopped", which threw away the whole trace and restarted the time axis.
      setUnreachable(running === null || stats === null)
      if (running !== null) setIsRunning(running)
      if (stats === null) return
      const boardRates: BoardRate[] = Array.isArray(stats) ? stats : []
      setRates(boardRates)

      // The history: everything newer than what is held, or all of it again
      // when the server has thinned it (or a new run began) since.
      const follow = followRef.current
      const h = await getRateHistory(follow.last, follow.generation).catch(() => null)
      if (!active || !h) return
      setHistoryStep(h.step_s)
      if (h.incremental) {
        if (h.points.length) setPoints((p) => [...p, ...h.points])
      } else {
        setPoints(h.points)
      }
      followRef.current = {
        generation: h.generation,
        last: h.points.length ? h.points[h.points.length - 1].t : follow.last,
      }
    }
    poll()
    // Poll at the cadence the backend evaluates at: polling faster only re-reads
    // a value that cannot have changed yet, and makes the chart draw flat steps.
    const id = setInterval(poll, Math.max(samplingMs, MIN_POLL_MS))
    return () => { active = false; clearInterval(id) }
  }, [samplingMs])

  // The run state and the headline numbers do not have to wait for the chart's
  // cadence: at 60 s the page would say "Stopped" for a minute after Start.
  useEffect(() => {
    if (Math.max(samplingMs, MIN_POLL_MS) <= FAST_POLL_MS) return
    let active = true
    const pollStatus = async () => {
      const [stats, running] = await Promise.all([
        getExperimentStats().then((r) => r as BoardRate[] | null).catch(() => null),
        getRunStatus().then((r) => Boolean(r)).catch(() => null),
      ])
      if (!active) return
      setUnreachable(running === null || stats === null)
      if (running !== null) setIsRunning(running)
      if (Array.isArray(stats)) setRates(stats)
    }
    const id = setInterval(pollStatus, FAST_POLL_MS)
    return () => { active = false; clearInterval(id) }
  }, [samplingMs])

  // A new run means new boards. Its history comes with a new generation from
  // the server, so the trace starts over by itself; a run that *stops* keeps
  // its trace on screen.
  useEffect(() => {
    if (isRunning) loadBoards()
  }, [isRunning, loadBoards])

  // One row per configured board, carrying its live rates when a run supplies
  // them. Board order matches: the acquisition adds boards sorted by id.
  // Rates are matched to boards by id. Matching by position silently showed one
  // board's rates under another's name whenever the two lists disagreed (a board
  // added or removed while the page was open).
  const boardRows = useMemo(() => configured.map((board, index) => {
    // webdaq_id is the board's id here; board_id is a CAEN board's VME
    // register id (older servers send only that).
    const byId = rates.find((r) => {
      const ids = r as BoardRate & { board_id?: unknown; webdaq_id?: unknown }
      return String(ids.webdaq_id ?? ids.board_id ?? '') === String(board.id)
    })
    const byName = rates.filter((r) => r.name === board.name)
    // Older servers do not report board_id: fall back to position, but only when
    // the two lists line up in length, and only when the name agrees.
    const byPosition = rates.length === configured.length
      && rates[index]?.name === board.name ? rates[index] : undefined
    const live = byId ?? (byName.length === 1 ? byName[0] : byPosition) ?? null
    return {
      ...board,
      live,
      channelCount: Number(board.chan) || live?.channels.length || 0,
    }
  }), [configured, rates])

  // A link from another view (a board or an ROI on the Overview) names the
  // board and channel to show: taken once, when that board is in the list.
  const linked = useDashboardTabStore((s) => s.selection)
  const setLinked = useDashboardTabStore((s) => s.setSelection)
  useEffect(() => {
    if (!linked) return
    const index = boardRows.findIndex((b) => String(b.id) === linked.board)
    if (index < 0) return
    setBoardIdx(index)
    if (linked.channel !== undefined) setSelected([linked.channel])
    setLinked(null)
  }, [linked, boardRows, setLinked])

  // A board removed while the page was open must not leave the selection pointing
  // at somebody else.
  useEffect(() => {
    if (boardRows.length && boardIdx >= boardRows.length) setBoardIdx(0)
  }, [boardRows.length, boardIdx])

  const activeBoard = boardRows[boardIdx] ?? boardRows[0]

  // Which key of the history a board is under: its id, or the only one there.
  const keyOf = useCallback((id: string | undefined) => {
    const last = points[points.length - 1]
    if (!last || id === undefined) return undefined
    if (last.b[id]) return id
    const keys = Object.keys(last.b)
    return keys.length === 1 ? keys[0] : undefined
  }, [points])

  // Rows for the chart: every metric of every channel of the shown board.
  const history = useMemo(() => {
    const key = keyOf(activeBoard?.id)
    if (!key) return []
    const end = points.length ? points[points.length - 1].t : 0
    const from = windowS > 0 ? end - windowS : -Infinity
    return points.filter((p) => p.t >= from && p.b[key]).map((p) => {
      const row: Record<string, number | string> = { time: p.t }
      for (const [ch, values] of Object.entries(p.b[key].ch)) {
        for (const m of METRICS) row[seriesKey(Number(ch), m.key)] = values[METRIC_INDEX[m.key]] ?? 0
      }
      return row
    })
  }, [points, activeBoard, keyOf, windowS])

  // Per board over the whole run: its total event rate, point by point, for
  // the trend line and the run average on its card.
  const boardTrend = useCallback((id: string) => {
    const key = keyOf(id)
    if (!key) return null
    const totals = points.map((p) => {
      const b = p.b[key]
      return b ? Object.values(b.ch).reduce((sum, v) => sum + (v[0] ?? 0), 0) : null
    })
    const valid = totals.filter((v): v is number => v !== null)
    const every = Math.max(1, Math.ceil(totals.length / 120))
    return {
      average: valid.length ? valid.reduce((a, b) => a + b, 0) / valid.length : null,
      line: totals.filter((_, i) => i % every === 0),
    }
  }, [points, keyOf])
  // This tab polls on its own; the name of the state follows the header's rule.
  const shared = useRunStatus()
  const runBadge = deriveRunBadge(
    { ...shared, known: true, unreachable: false, isRunning },
    { boardFailed: boardRows.some((b) => b.live?.failed) },
  )
  const channelNumbers = useMemo(() => {
    if (activeBoard?.live) return activeBoard.live.channels.map((c) => c.channel)
    return Array.from({ length: activeBoard?.channelCount ?? 0 }, (_, i) => i)
  }, [activeBoard])

  // Start with the first few channels so the plot is never empty by default.
  useEffect(() => {
    setSelected((current) => {
      const stillThere = current.filter((ch) => channelNumbers.includes(ch))
      if (stillThere.length) return stillThere
      return channelNumbers.slice(0, 4)
    })
  }, [channelNumbers])

  // A channel keeps its colour for as long as it stays selected: assigning by
  // position would repaint every other line whenever one is toggled.
  const colourOf = useCallback((channel: number) => {
    const slot = selected.indexOf(channel)
    return palette[slot >= 0 ? slot % palette.length : 0]
  }, [selected, palette])

  const toggleChannel = (channel: number) => {
    setSelected((current) => current.includes(channel)
      ? current.filter((ch) => ch !== channel)
      : current.length >= MAX_PLOTTED_CHANNELS ? current : [...current, channel])
  }

  // Rates span orders of magnitude between a quiet detector and a hot one, so
  // choose /s, k/s or M/s from the data rather than printing six-digit ticks.
  const { scale, unit, axisUnit, yTicks } = useMemo(() => {
    const values: number[] = []
    for (const point of history) {
      for (const ch of selected) {
        const v = point[seriesKey(ch, metric)]
        if (typeof v === "number") values.push(v)
      }
    }
    // The prefix is said once: the axis reads "Events (kHz)", the tooltip
    // "1.23 kHz".
    const max = maxMagnitude(values)
    const choice = rateUnit(max)
    const prefix = choice.unit.replace("/s", "")
    return {
      scale: choice.scale,
      unit: `${prefix}Hz`,
      // Hz like every other rate on the site: "Events (kHz)".
      axisUnit: `${prefix}Hz`,
      yTicks: niceTicks(max * choice.scale),
    }
  }, [history, selected, metric])

  // One key per plotted channel ("ch3"), scaled, so the chart and its legend do
  // not have to know which metric is on screen.
  const scaledHistory = useMemo(() => history.map((point) => {
    const next: Record<string, number | string> = { time: point.time }
    for (const ch of selected) {
      const v = point[seriesKey(ch, metric)]
      if (typeof v === "number") next[`ch${ch}`] = v * scale
    }
    return next
  }), [history, selected, scale, metric])

  // The chart's width, for how many time ticks fit.
  const chartBoxRef = useRef<HTMLDivElement>(null)
  const [chartWidth, setChartWidth] = useState(600)
  useEffect(() => {
    const el = chartBoxRef.current
    if (!el) return
    const ro = new ResizeObserver(() => setChartWidth(el.clientWidth || 600))
    ro.observe(el)
    return () => ro.disconnect()
  })
  const xAxis = useMemo(() => {
    const first = Number(scaledHistory[0]?.time ?? 0)
    const last = Number(scaledHistory[scaledHistory.length - 1]?.time ?? 1)
    // The whole run starts at 0; a window starts where its data does.
    const from = windowS ? first : 0
    const plotPx = Math.max(120, chartWidth - 64 - CHART_MARGIN.left - CHART_MARGIN.right)
    const { ticks, format } = timeTicks(from, Math.max(last, from + 1), plotPx)
    return { from, to: Math.max(last, from + 1), ticks, format }
  }, [scaledHistory, chartWidth, windowS])

  const yLabel = useMemo(() => {
    const base = METRICS.find((m) => m.key === metric)?.axis ?? ""
    return `${base} (${axisUnit})`
  }, [metric, axisUnit])

  // Totals for the selected board, as headline numbers rather than a chart.
  const totals = useMemo(() => {
    const channels = activeBoard?.live?.channels ?? []
    const sum = (key: MetricKey) => channels.reduce((acc, c) => acc + (c[key] ?? 0), 0)
    return {
      event_rate: sum("event_rate"),
      pileup_rate: sum("pileup_rate"),
      lost_rate: sum("lost_rate"),
      satu_rate: sum("satu_rate"),
      write: activeBoard?.live?.write_rate ?? 0,
    }
  }, [activeBoard])

  const latest = history[history.length - 1]
  const currentOf = (channel: number) => {
    const value = latest?.[seriesKey(channel, metric)]
    return typeof value === "number" ? value : null
  }

  return (
    <div className="space-y-4">
      {/* Boards — always listed, whether or not a run is in progress, and
          selectable so rates can be set up before pressing Start. The window of
          the live numbers is said once, above the four totals. */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        {boardRows.map((board, index) => {
          const isActive = index === boardIdx
          const live = board.live
          const boardEvents = live?.channels.reduce((s, c) => s + c.event_rate, 0) ?? null
          return (
            <button
              key={`${board.id}-${board.name}`}
              onClick={() => setBoardIdx(index)}
              aria-pressed={isActive}
              title={`Show the rates of board ${board.id}`}
              className={`rounded-lg border p-3 text-left transition-colors ${
                isActive ? "bg-muted/50 ring-1 ring-foreground/20" : "hover:bg-muted/30"
              } ${live?.failed ? "border-destructive" : isActive ? "border-foreground/50" : ""}`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5">
                  <Cpu className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                  <span className="truncate text-sm font-medium">{boardLabel(board)}</span>
                </span>
                {live?.failed && (
                  <Badge variant="destructive" className="shrink-0 gap-1 text-xs">
                    <AlertTriangle className="h-3 w-3" />
                    {live.board_failures}
                  </Badge>
                )}
              </div>
              {/* Live only: between runs the tile says so instead of a dash
                  that could pass for a dead board. Its window is said once,
                  above the totals. */}
              <div className="mt-2 text-xl font-semibold tabular-nums">
                {boardEvents === null
                  ? <span className="text-base font-medium text-muted-foreground">{isRunning ? "No rate yet" : "Idle"}</span>
                  : formatRate(boardEvents, "events")}
              </div>
              <div className="mt-1.5 flex items-center justify-between gap-2 text-xs text-muted-foreground">
                <span>{board.dpp} · {board.channelCount} ch</span>
                {live && <span className="tabular-nums">{formatBytes(live.write_rate)} to file</span>}
              </div>
              {(() => {
                const trend = boardTrend(board.id)
                if (!trend || trend.line.length < 2) return null
                // A summary of a whole run, not a live value: named as such,
                // with the period the line covers.
                return (
                  <div className="mt-2 border-t pt-2">
                    <div className="flex items-baseline justify-between gap-2 text-xs">
                      <span className="text-muted-foreground">
                        {isRunning ? "This run so far" : "Last run"}, average
                      </span>
                      <span className="font-medium tabular-nums">
                        {trend.average === null ? "—" : formatRate(trend.average, "events")}
                      </span>
                    </div>
                    <Sparkline values={trend.line} height={28} fromZero className="mt-1 text-primary" />
                  </div>
                )
              })()}
            </button>
          )
        })}

        {boardRows.length === 0 && (
          <Card className="sm:col-span-2 lg:col-span-3 xl:col-span-4">
            <CardContent className="flex flex-col items-center gap-2 py-8 text-center">
              <Cpu className="h-7 w-7 text-muted-foreground" />
              <p className="text-sm text-muted-foreground">
                No board yet, so there are no rates to show. Add one on the Boards page.
              </p>
              <Button asChild size="sm" variant="outline"><Link href="/board">Add a board</Link></Button>
            </CardContent>
          </Card>
        )}
      </div>

      {/* Totals for the selected board: four counting rates, each naming what it
          counts, and the byte rate kept separate — it is a different quantity and
          used to sit in the same row looking like a fifth rate. */}
      {activeBoard && (
        <div className="space-y-3">
          {/* The scope of the four numbers, once: which board, which
              channels, which window. */}
          <h2 className="text-sm font-medium">
            {boardLabel(activeBoard)}
            <span className="font-normal text-muted-foreground">
              {" "}· all channels · {activeBoard.live ? `live, last ${samplingLabel(samplingMs)}` : "no run"}
            </span>
          </h2>
          <div className="grid gap-3 grid-cols-2 lg:grid-cols-4">
            {METRICS.map((m) => {
              const value = totals[m.key]
              const highlight = m.key !== "event_rate" && value > 0
              return (
                <Card key={m.key} className={metric === m.key ? "border-foreground/50 ring-1 ring-foreground/20" : ""}>
                  <CardContent className="p-3">
                    <p className="text-xs text-muted-foreground">{m.axis}</p>
                    <p className={`text-lg font-semibold tabular-nums ${
                      highlight ? "text-warning" : ""}`}>
                      {activeBoard.live ? formatRate(value, m.noun) : "—"}
                    </p>
                  </CardContent>
                </Card>
              )
            })}
          </div>

          <Card>
            <CardContent className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 p-3 text-sm">
              <span className="flex items-center gap-2 text-muted-foreground">
                <HardDrive className="h-4 w-4" />
                Written to file
              </span>
              <span className="flex flex-wrap items-center gap-x-6 gap-y-1">
                <span>
                  <span className="text-muted-foreground">{boardLabel(activeBoard)}: </span>
                  <span className="font-semibold tabular-nums">
                    {activeBoard.live ? formatBytes(totals.write) : "—"}
                  </span>
                </span>
                <span>
                  <span className="text-muted-foreground">
                    all {rates.length || boardRows.length} board
                    {(rates.length || boardRows.length) === 1 ? "" : "s"}:{" "}
                  </span>
                  <span className="font-semibold tabular-nums">
                    {rates.length
                      ? formatBytes(rates.reduce((sum, b) => sum + b.write_rate, 0))
                      : "—"}
                  </span>
                </span>
              </span>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Rate plot */}
      <Card>
        <CardHeader className="flex flex-col gap-3 pb-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <CardTitle>
              {METRICS.find((m) => m.key === metric)?.axis} per second
              {activeBoard ? ` · ${boardLabel(activeBoard)}` : ""}
            </CardTitle>
            {/* Three facts, three places: the period shown, the point
                spacing, and (between runs) that this is the last run's. */}
            {points.length ? (
              <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                {!isRunning && (
                  <Badge variant="outline" className="font-normal">Last run, kept until the next starts</Badge>
                )}
                <span>{windowS ? WINDOWS.find((w) => w.s === windowS)?.label : "Whole run"}</span>
                <span>
                  One point every {historyStep > samplingMs / 1000 + 0.01
                    ? `${historyStep.toFixed(historyStep < 10 ? 1 : 0)} s (averaged: a long run is thinned)`
                    : samplingLabel(samplingMs)}
                </span>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">No run yet: rates start when a run does.</p>
            )}
          </div>
          {/* Filters in one row above the plot, each saying what it changes. */}
          <div className="flex flex-wrap items-end gap-3">
            <div className="space-y-1">
              <Label className="text-xs text-muted-foreground">
                Sampling
              </Label>
            <Select
              value={String(samplingMs)}
              onValueChange={(v) => changeSampling(Number(v))}
              disabled={savingSampling}
            >
              <SelectTrigger
                aria-label="Sampling interval"
                className="h-9 w-32"
                title="How often rates are evaluated. Also the window they are averaged over and the rate they reach Graphite."
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {SAMPLING_CHOICES.map((c) => (
                  <SelectItem key={c.ms} value={String(c.ms)}>Every {c.label}</SelectItem>
                ))}
                {/* A value set elsewhere (or clamped by the server) still shows. */}
                {!SAMPLING_CHOICES.some((c) => c.ms === samplingMs) && (
                  <SelectItem value={String(samplingMs)}>
                    Every {samplingLabel(samplingMs)}
                  </SelectItem>
                )}
              </SelectContent>
            </Select>
            </div>

            <div className="space-y-1">
              <Label className="text-xs text-muted-foreground">
                Show
              </Label>
              <Select value={String(windowS)} onValueChange={(v) => setWindowS(Number(v))}>
                <SelectTrigger className="h-9 w-36" aria-label="Time shown"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {WINDOWS.map((w) => <SelectItem key={w.s} value={String(w.s)}>{w.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1">
              <Label className="text-xs text-muted-foreground">
                Rate shown
              </Label>
              <Select value={metric} onValueChange={(v) => setMetric(v as MetricKey)}>
                <SelectTrigger className="h-9 w-44" aria-label="Rate shown"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {METRICS.map((m) => (
                    <SelectItem key={m.key} value={m.key}>{m.axis} per second</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {/* The header's rule (hooks/use-run-badge.ts) on this tab's own poll:
                a failed board wins over "Running"; a Tuner run says so. */}
            <StatusBadge size="md"
                   state={unreachable ? "warning" : runBadge.state}
                   label={unreachable ? "No answer" : runBadge.label}
                   title={unreachable
                     ? "The last request to the DAQ server failed — these numbers are the last known ones"
                     : runBadge.title} />
          </div>
        </CardHeader>

        <CardContent className="space-y-3">
          {/* Channel picker. Capped: past six lines nobody can tell the colours
              apart, so the cap is enforced instead of adding more hues. */}
          {channelNumbers.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              {channelNumbers.map((channel) => {
                const on = selected.includes(channel)
                const full = !on && selected.length >= MAX_PLOTTED_CHANNELS
                return (
                  <Button
                    key={channel}
                    variant={on ? "secondary" : "ghost"}
                    size="sm"
                    disabled={full}
                    onClick={() => toggleChannel(channel)}
                    className="h-7 gap-1.5 px-2 text-xs"
                    title={full ? `At most ${MAX_PLOTTED_CHANNELS} channels at a time` : undefined}
                  >
                    <span
                      className="inline-block h-2 w-2 rounded-sm"
                      style={{ backgroundColor: on ? colourOf(channel) : "transparent",
                               border: on ? undefined : "1px solid currentColor" }}
                    />
                    ch {channel}
                  </Button>
                )
              })}
              {selected.length >= MAX_PLOTTED_CHANNELS && (
                <span className="ml-1 text-xs text-muted-foreground">
                  {MAX_PLOTTED_CHANNELS} channels max — deselect one to add another
                </span>
              )}
            </div>
          )}

          {history.length === 0 || selected.length === 0 ? (
            <div className="flex h-[340px] flex-col items-center justify-center gap-2 rounded-lg border border-dashed text-center">
              <Activity className="h-7 w-7 text-muted-foreground" />
              <p className="text-sm text-muted-foreground">
                {!isRunning && !points.length
                  ? "Rates appear here once a run starts."
                  : selected.length === 0
                    ? "Select a channel above to plot it."
                    : "Waiting for the first samples…"}
              </p>
              {!isRunning && activeBoard && (
                <p className="text-xs text-muted-foreground">
                  {activeBoard.name} is configured with {activeBoard.channelCount} channels.
                </p>
              )}
            </div>
          ) : (
            <div ref={chartBoxRef}>
            <ResponsiveContainer width="100%" height={340}>
              <LineChart data={scaledHistory} margin={CHART_MARGIN}>
                <CartesianGrid strokeDasharray="3 3" className="stroke-muted" />
                <XAxis
                  dataKey="time"
                  type="number"
                  domain={[xAxis.from, xAxis.to]}
                  ticks={xAxis.ticks}
                  tick={{ fontSize: 11 }}
                  tickFormatter={xAxis.format}
                  interval={0}
                  label={xAxisLabel("Time since run start")}
                />
                <YAxis
                  tick={{ fontSize: 11 }}
                  tickFormatter={(v: number) => String(v)}
                  ticks={yTicks}
                  domain={[0, yTicks[yTicks.length - 1]]}
                  width={64}
                  label={yAxisLabel(yLabel)}
                />
                <Tooltip
                  // Themed, and the values in the text colour: series colours as
                  // text fell below 3:1, and the default white box was unreadable
                  // in dark mode. The channel buttons carry the colours.
                  contentStyle={{
                    fontSize: 12,
                    background: 'hsl(var(--popover))',
                    color: 'hsl(var(--popover-foreground))',
                    border: '1px solid hsl(var(--border))',
                  }}
                  itemStyle={{ color: 'hsl(var(--popover-foreground))' }}
                  formatter={(v: number, name: string) => [formatHz(v / scale), name]}
                  labelFormatter={(v) => `t = ${formatElapsed(Number(v))}`}
                />
                {/* No chart legend: the channel buttons above carry the colours
                    (it was the third copy of the same key). */}
                {selected.map((channel) => (
                  <Line
                    key={channel}
                    type="monotone"
                    dataKey={`ch${channel}`}
                    name={`ch ${channel}`}
                    stroke={colourOf(channel)}
                    strokeWidth={2}
                    dot={false}
                    isAnimationActive={false}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
            </div>
          )}

          {/* The numbers behind the lines: three of these hues sit below 3:1
              against a light surface, so the values are written out rather than
              left to colour alone. */}
          {selected.length > 0 && activeBoard?.live && (
            <div className="flex flex-wrap gap-x-6 gap-y-1 border-t pt-2 text-xs">
              {selected.map((channel) => (
                <span key={channel} className="flex items-center gap-1.5">
                  <span
                    className="inline-block h-2 w-2 rounded-sm"
                    style={{ backgroundColor: colourOf(channel) }}
                  />
                  <span className="text-muted-foreground">ch {channel}</span>
                  <span className="font-medium tabular-nums">
                    {currentOf(channel) === null ? "—"
                      : formatRate(currentOf(channel)!,
                                   METRICS.find((m) => m.key === metric)?.noun)}
                  </span>
                </span>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

    </div>
  )
}
