"use client"

import Link from "next/link"
import { StatusBadge } from '@/components/ui/status-badge'
import { useRunStatus } from '@/hooks/use-run-status'
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react"
import { HideMenu } from "@/components/hide-menu"
import { useHidden, useSnoozeStore } from "@/store/snooze-store"
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
} from "recharts"
import { useTheme } from "next-themes"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select"
import { Activity, AlertTriangle, CheckCircle2, Cpu, Square, XCircle } from "lucide-react"
import {
  getExperimentStats, getBoardConfiguration, getRunStatus, getRunMetadataAll,
  getStatsSampling, setStatsSampling, getRateHistory, type RatePoint,
} from "@/lib/api"
import {
  rateUnit, maxMagnitude,
  CHART_MARGIN, yAxisLabel, xAxisLabel,
} from "@/lib/chart-format"
import { formatHz } from "@/lib/format-rate"
import { boardLabel } from "@/lib/board-label"
import { useDashboardTabStore } from "@/store/dashboard-tab-store"
import {
  bytesWritten, channelProblems, formatBytes, formatPercent, fraction, mean, recentMean, silentSeconds,
  statusLine, toneOf, channelHideKey, PROBLEM_WORD, RECENT_S, type ChannelInput, type Problem, type Rates, type Sample, type Tone,
} from "@/lib/channel-health"
import { cn } from "@/lib/utils"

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
// Past six, hues stop being tellable apart: the seventh channel takes the
// first colour again, dashed, the thirteenth dotted, and so on. Any number of
// channels can be plotted.
const SERIES_LIGHT = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"]
const SERIES_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300"]
const SERIES_DASHES: (string | undefined)[] = [undefined, "6 3", "1.5 3", "8 3 1.5 3"]

/** A channel's key: a short line in its colour and dash, as drawn on the plot. */
function Swatch({ colour, dash }: { colour?: string; dash?: string }) {
  return (
    <svg width="14" height="8" aria-hidden="true" className="shrink-0">
      {colour
        ? <line x1="0" y1="4" x2="14" y2="4" stroke={colour} strokeWidth="2.5" strokeDasharray={dash} />
        : <rect x="3.5" y="0.5" width="7" height="7" rx="1" fill="none" stroke="currentColor" />}
    </svg>
  )
}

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

  const channelNumbers = useMemo(() => {
    if (activeBoard?.live) return activeBoard.live.channels.map((c) => c.channel)
    return Array.from({ length: activeBoard?.channelCount ?? 0 }, (_, i) => i)
  }, [activeBoard])

  // Start with the first few channels so the plot is never empty by default.
  // Only when the board's channels change: the list is rebuilt at every poll,
  // and "None" must stay none.
  const channelKey = `${activeBoard?.id ?? ''}:${channelNumbers.join(',')}`
  const shownKey = useRef<string | null>(null)
  useEffect(() => {
    if (shownKey.current === channelKey) return
    shownKey.current = channelKey
    setSelected((current) => {
      const stillThere = current.filter((ch) => channelNumbers.includes(ch))
      if (stillThere.length) return stillThere
      return channelNumbers.slice(0, 4)
    })
  }, [channelKey])

  // A channel keeps its colour for as long as it stays selected: assigning by
  // position would repaint every other line whenever one is toggled.
  const colourOf = useCallback((channel: number) => {
    const slot = selected.indexOf(channel)
    return palette[slot >= 0 ? slot % palette.length : 0]
  }, [selected, palette])
  const dashOf = useCallback((channel: number) => {
    const slot = Math.max(0, selected.indexOf(channel))
    return SERIES_DASHES[Math.floor(slot / palette.length) % SERIES_DASHES.length]
  }, [selected, palette])

  const toggleChannel = (channel: number) => {
    setSelected((current) => current.includes(channel)
      ? current.filter((ch) => ch !== channel)
      : [...current, channel])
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

  // Between runs the numbers are the last run's: which run, said once.
  const unsavedRun = useRunStatus((st) => st.unsavedRun)
  const [lastRun, setLastRun] = useState<string | undefined>(undefined)
  useEffect(() => {
    if (isRunning) return
    let active = true
    getRunMetadataAll()
      .then((res) => {
        if (!active) return
        const rows: { run_number: number; end_time?: string | null }[] = Array.isArray(res.data) ? res.data : []
        const last = rows.reduce<(typeof rows)[number] | null>(
          (best, r) => (best === null || r.run_number > best.run_number ? r : best), null)
        setLastRun(unsavedRun !== null ? `Run ${unsavedRun}, not saved`
          : last ? `Run ${last.run_number}${last.end_time ? ", completed" : ""}` : undefined)
      })
      .catch(() => { /* keep what is shown */ })
    return () => { active = false }
  }, [isRunning, unsavedRun])

  // Every channel of every board, judged by the rules of lib/channel-health:
  // live rates while running, the run's averages between runs.
  const hidden = useSnoozeStore((st) => st.hidden)
  const hideNow = useSnoozeStore((st) => st.now)
  const showSnoozed = useSnoozeStore((st) => st.show)
  useHidden()   // loads what this person hid, once
  const health = useMemo(() => {
    const live = isRunning
    const series = (key: string | undefined, pick: (b: RatePoint["b"][string]) => number | undefined): Sample[] => {
      if (!key) return []
      const out: Sample[] = []
      for (const p of points) {
        const b = p.b[key]
        const v = b ? pick(b) : undefined
        if (typeof v === "number") out.push({ t: p.t, v })
      }
      return out
    }
    const runS = points.length ? points[points.length - 1].t : 0
    const boards = boardRows.map((board, boardIndex) => {
      const key = keyOf(board.id)
      const lastPoint = key ? points[points.length - 1]?.b[key] : undefined
      const numbers = live && board.live
        ? board.live.channels.map((c) => c.channel)
        : lastPoint ? Object.keys(lastPoint.ch).map(Number).sort((a, b) => a - b)
        : Array.from({ length: board.channelCount }, (_, i) => i)
      const channels = numbers.map((channel) => {
        const metricSeries = [0, 1, 2, 3].map((i) => series(key, (b) => b.ch[String(channel)]?.[i]))
        const averages = metricSeries.map(mean)
        const average: Rates | null = averages[0] === null ? null
          : { events: averages[0]!, pileups: averages[1] ?? 0, lost: averages[2] ?? 0, saturations: averages[3] ?? 0 }
        const now = board.live?.channels.find((c) => c.channel === channel)
        const rates: Rates | null = live
          ? (now ? { events: now.event_rate, pileups: now.pileup_rate, lost: now.lost_rate, saturations: now.satu_rate } : null)
          : average
        const input: ChannelInput = {
          rates,
          averageEvents: average?.events ?? null,
          recentEvents: recentMean(metricSeries[0], RECENT_S),
          silentS: silentSeconds(metricSeries[0]),
          runS,
        }
        return { channel, input, average }
      })
      const written = bytesWritten(series(key, (b) => b.w))
      return { board, boardIndex, channels, written }
    })
    const all = boards.flatMap((b) => b.channels.map((c) => ({ ...c, board: b.board })))
    const counting = all.filter((c) => (c.input.rates?.events ?? 0) > 0).length
    // A warning this person hid for a while ("Hide for 8 hours") is left out
    // of the line and the table until the time is up; the count says so.
    const hiddenKeys: string[] = []
    const verdicts = all.map((c) => {
      const othersCount = counting - ((c.input.rates?.events ?? 0) > 0 ? 1 : 0) > 0
      const problems = channelProblems(c.input, { running: live, othersCount }).filter((p) => {
        const key = channelHideKey(c.board.id, c.channel, p)
        if ((hidden[key] ?? 0) > hideNow) { hiddenKeys.push(key); return false }
        return true
      })
      return {
        ...c,
        problems,
        label: boards.length > 1 ? `${boardLabel(c.board)} ch ${c.channel}` : `ch ${c.channel}`,
      }
    })
    const shownKeys = verdicts.flatMap((v) => v.problems.map((p) => channelHideKey(v.board.id, v.channel, p)))
    const byKey = new Map(verdicts.map((v) => [`${v.board.id}:${v.channel}`, v.problems]))
    const anyRates = all.some((c) => c.input.rates !== null)
    const line = statusLine({
      channels: verdicts,
      failedBoards: live ? boardRows.filter((b) => b.live?.failed).map((b) => boardLabel(b)) : [],
      totalHz: anyRates ? all.reduce((sum, c) => sum + (c.input.rates?.events ?? 0), 0) : null,
      writeBps: rates.reduce((sum, b) => sum + b.write_rate, 0),
      running: live,
      lastRun: points.length ? lastRun : undefined,
    })
    return { boards, line, problemsOf: (id: string, ch: number) => byKey.get(`${id}:${ch}`) ?? [], hiddenKeys, shownKeys }
  }, [boardRows, points, keyOf, isRunning, rates, lastRun, hidden, hideNow])

  // A row picks its channel for the plot: on the plotted board it is added or
  // taken away like a channel button; on another board it starts a new plot.
  const pickChannel = (boardIndex: number, channel: number) => {
    if (boardIndex !== boardIdx) {
      setBoardIdx(boardIndex)
      setSelected([channel])
    } else {
      toggleChannel(channel)
    }
  }

  const latest = history[history.length - 1]
  const currentOf = (channel: number) => {
    const value = latest?.[seriesKey(channel, metric)]
    return typeof value === "number" ? value : null
  }

  return (
    <div className="space-y-4">
      {boardRows.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-2 py-8 text-center">
            <Cpu className="h-7 w-7 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">
              No board yet
            </p>
            <Button asChild size="sm" variant="outline"><Link href="/board">Add a board</Link></Button>
          </CardContent>
        </Card>
      ) : (
        <>
          {/* One line for the whole DAQ: its problems, worst first, or that
              all is well, at what rate and how fast it writes. */}
          {(() => {
            const tone: Tone = unreachable ? "warning" : health.line.tone
            const Icon = { ok: CheckCircle2, warning: AlertTriangle, error: XCircle, idle: Square }[tone]
            return (
              <p role="status" className={cn(
                "flex items-start gap-2 rounded-md border px-3 py-2 text-sm font-medium",
                tone === "ok" && "border-success/40 bg-success/10 text-success",
                tone === "warning" && "border-warning/50 bg-warning/10 text-warning",
                tone === "error" && "border-destructive/50 bg-destructive/10 text-destructive",
                tone === "idle" && "bg-muted/40 text-foreground",
              )}>
                <Icon className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                {/* Each part whole: a line break falls between parts, not
                    inside "25.5 kB/s". */}
                <span className="flex-1 tabular-nums">
                  {(unreachable ? "No answer from the server · last known numbers" : health.line.text)
                    .split(" · ").map((part, i) => (
                      <Fragment key={i}>{i > 0 && " · "}<span className="whitespace-nowrap">{part}</span></Fragment>
                    ))}
                  {health.hiddenKeys.length > 0 && (
                    <button type="button" className="ml-2 whitespace-nowrap text-xs font-normal text-muted-foreground underline underline-offset-2"
                            title="Hidden by you for a while. Click to show them again."
                            onClick={() => { for (const k of health.hiddenKeys) void showSnoozed(k) }}>
                      {health.hiddenKeys.length} hidden
                    </button>
                  )}
                </span>
                {!unreachable && health.shownKeys.length > 0 && (
                  <span className="-my-1.5 text-foreground"><HideMenu compact keys={health.shownKeys} what="these warnings" /></span>
                )}
              </p>
            )
          })()}

          {/* One row per channel; a row that is not normal says why in one
              word and colours the cell. A click plots the channel. */}
          <div className="overflow-x-auto rounded-md border">
            <table className="w-full whitespace-nowrap text-xs tabular-nums sm:text-sm">
              <thead className="border-b bg-muted/40 text-xs text-muted-foreground">
                <tr>
                  <th scope="col" className="px-1.5 py-1.5 sm:px-3 text-left font-medium">Channel</th>
                  <th scope="col" className="px-1.5 py-1.5 sm:px-3 text-right font-medium">{isRunning ? "Rate" : "Average"}</th>
                  <th scope="col" className="px-1.5 py-1.5 sm:px-3 text-right font-medium">Pile-up</th>
                  <th scope="col" className="px-1.5 py-1.5 sm:px-3 text-right font-medium">Lost</th>
                  <th scope="col" className="px-1.5 py-1.5 sm:px-3 text-right font-medium">Saturated</th>
                  {isRunning && <th scope="col" className="px-1.5 py-1.5 sm:px-3 text-right font-medium">Average</th>}
                </tr>
              </thead>
              {health.boards.map(({ board, boardIndex, channels, written }) => {
                const plotted = boardIndex === boardIdx
                const boardHz = channels.reduce((sum, c) => sum + (c.input.rates?.events ?? 0), 0)
                const anyRate = channels.some((c) => c.input.rates !== null)
                return (
                  <tbody key={`${board.id}-${board.name}`} className="divide-y border-b last:border-b-0">
                    {health.boards.length > 1 && (
                      <tr className="cursor-pointer bg-muted/20 text-xs" onClick={() => setBoardIdx(boardIndex)}>
                        <th scope="rowgroup" colSpan={isRunning ? 6 : 5} className="px-1.5 py-1.5 sm:px-3 text-left font-medium">
                          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
                            <span className={cn(plotted && "underline underline-offset-4")}>{boardLabel(board)}</span>
                            {isRunning && board.live?.failed && (
                              <StatusBadge state="error" label={`Board failure (${board.live.board_failures})`} />
                            )}
                            <span className="ml-auto font-normal text-muted-foreground">
                              {anyRate ? formatHz(boardHz) : "—"}
                              {written > 0 && ` · ${formatBytes(written)} written`}
                            </span>
                          </span>
                        </th>
                      </tr>
                    )}
                    {channels.map(({ channel, input, average }) => {
                      const problems = health.problemsOf(board.id, channel)
                      const tone = toneOf(problems)
                      const on = plotted && selected.includes(channel)
                      const r = input.rates
                      const flag = (p: Problem) => problems.includes(p)
                        ? (p === "dead" ? "font-semibold text-destructive" : "font-semibold text-warning") : ""
                      return (
                        <tr key={channel} className="cursor-pointer hover:bg-muted/40"
                            onClick={() => pickChannel(boardIndex, channel)}>
                          <td className="px-1.5 py-1.5 sm:px-3">
                            <button type="button" aria-pressed={on}
                                    onClick={(e) => { e.stopPropagation(); pickChannel(boardIndex, channel) }}
                                    className="flex items-center gap-1.5 whitespace-nowrap rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                              <span className="inline-block h-2 w-2 rounded-sm"
                                    style={{ backgroundColor: on ? colourOf(channel) : "transparent",
                                             border: on ? undefined : "1px solid currentColor", opacity: on ? 1 : 0.4 }} />
                              ch {channel}
                              {problems.length > 0 && (
                                <span className={cn("text-xs font-semibold",
                                  tone === "error" ? "text-destructive" : "text-warning")}>
                                  {PROBLEM_WORD[problems[0]]}
                                </span>
                              )}
                            </button>
                          </td>
                          <td className={cn("px-1.5 py-1.5 sm:px-3 text-right", flag("dead"), flag("falling"))}>
                            {r ? formatHz(r.events) : "—"}
                          </td>
                          <td className={cn("px-1.5 py-1.5 sm:px-3 text-right", flag("pileup"))}>
                            {r ? formatPercent(fraction(r.pileups, r.events)) : "—"}
                          </td>
                          <td className={cn("px-1.5 py-1.5 sm:px-3 text-right", flag("lost"))}>
                            {r ? formatHz(r.lost) : "—"}
                          </td>
                          <td className={cn("px-1.5 py-1.5 sm:px-3 text-right", flag("saturated"))}>
                            {r ? formatPercent(fraction(r.saturations, r.events)) : "—"}
                          </td>
                          {isRunning && (
                            <td className="px-1.5 py-1.5 sm:px-3 text-right text-muted-foreground">
                              {average ? formatHz(average.events) : "—"}
                            </td>
                          )}
                        </tr>
                      )
                    })}
                  </tbody>
                )
              })}
            </table>
          </div>
        </>
      )}

      {/* Rate plot */}
      <Card>
        <CardHeader className="flex flex-col gap-2 pb-3 lg:flex-row lg:items-start lg:justify-between">
          <div>
            <CardTitle>
              {METRICS.find((m) => m.key === metric)?.axis} per second
              {activeBoard ? ` · ${boardLabel(activeBoard)}` : ""}
            </CardTitle>
            {/* The period shown and the point spacing. */}
            {points.length ? (
              <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                <span>{windowS ? WINDOWS.find((w) => w.s === windowS)?.label : "Whole run"}</span>
                <span>
                  One point every {historyStep > samplingMs / 1000 + 0.01
                    ? `${historyStep.toFixed(historyStep < 10 ? 1 : 0)} s, averaged`
                    : samplingLabel(samplingMs)}
                </span>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">No run yet</p>
            )}
          </div>
          {/* The plot's three controls, small, in one line. */}
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted-foreground">
            <label className="flex items-center gap-1.5">
              Sampling
              <Select
                value={String(samplingMs)}
                onValueChange={(v) => changeSampling(Number(v))}
                disabled={savingSampling}
              >
                <SelectTrigger
                  aria-label="Sampling interval"
                  className="h-7 w-[4.5rem] px-2 text-xs text-foreground"
                  title="Also the averaging window and the rate sent to the metric store."
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {SAMPLING_CHOICES.map((c) => (
                    <SelectItem key={c.ms} value={String(c.ms)}>{c.label}</SelectItem>
                  ))}
                  {/* A value set elsewhere (or clamped by the server) still shows. */}
                  {!SAMPLING_CHOICES.some((c) => c.ms === samplingMs) && (
                    <SelectItem value={String(samplingMs)}>{samplingLabel(samplingMs)}</SelectItem>
                  )}
                </SelectContent>
              </Select>
            </label>
            <label className="flex items-center gap-1.5">
              Show
              <Select value={String(windowS)} onValueChange={(v) => setWindowS(Number(v))}>
                <SelectTrigger className="h-7 w-28 px-2 text-xs text-foreground" aria-label="Time shown"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {WINDOWS.map((w) => <SelectItem key={w.s} value={String(w.s)}>{w.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </label>
            <label className="flex items-center gap-1.5">
              Rate
              <Select value={metric} onValueChange={(v) => setMetric(v as MetricKey)}>
                <SelectTrigger className="h-7 w-28 px-2 text-xs text-foreground" aria-label="Rate shown"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {METRICS.map((m) => (
                    <SelectItem key={m.key} value={m.key}>{m.axis}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>
          </div>
        </CardHeader>

        <CardContent className="space-y-3">
          {/* Channel picker: any number; past six the colours repeat dashed. */}
          {channelNumbers.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              {channelNumbers.map((channel) => {
                const on = selected.includes(channel)
                return (
                  <Button
                    key={channel}
                    variant={on ? "secondary" : "ghost"}
                    size="sm"
                    onClick={() => toggleChannel(channel)}
                    className="h-7 gap-1.5 px-2 text-xs"
                    aria-pressed={on}
                  >
                    <Swatch colour={on ? colourOf(channel) : undefined} dash={on ? dashOf(channel) : undefined} />
                    ch {channel}
                  </Button>
                )
              })}
              {channelNumbers.length > 1 && (
                <>
                  <Button variant="ghost" size="sm" className="h-7 px-2 text-xs text-muted-foreground"
                          onClick={() => setSelected(channelNumbers)}>All</Button>
                  <Button variant="ghost" size="sm" className="h-7 px-2 text-xs text-muted-foreground"
                          onClick={() => setSelected([])}>None</Button>
                </>
              )}
            </div>
          )}

          {history.length === 0 || selected.length === 0 ? (
            <div className="flex h-[340px] flex-col items-center justify-center gap-2 rounded-lg border border-dashed text-center">
              <Activity className="h-7 w-7 text-muted-foreground" />
              <p className="text-sm text-muted-foreground">
                {!isRunning && !points.length
                  ? "No run yet"
                  : selected.length === 0
                    ? "Select a channel"
                    : "Waiting for samples…"}
              </p>
              {!isRunning && activeBoard && (
                <p className="text-xs text-muted-foreground">
                  {activeBoard.name}, {activeBoard.channelCount} channels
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
                    strokeDasharray={dashOf(channel)}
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
                  <Swatch colour={colourOf(channel)} dash={dashOf(channel)} />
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
