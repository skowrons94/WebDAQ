"use client"

import { ConversionSettingsFields, useConversionSettings } from "@/components/conversion-settings"
import { tidyChannelName } from '@/lib/board-label'
import { useAccount } from '@/hooks/use-account'
import { StatusBadge } from '@/components/ui/status-badge'
import { useState, useEffect, useCallback, useMemo } from "react"
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer,
} from "recharts"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { Label } from "@/components/ui/label"
import { Input } from "@/components/ui/input"
import { Separator } from "@/components/ui/separator"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { ReloadIcon } from "@radix-ui/react-icons"
import { AlertTriangle, Boxes, CalendarClock, Copy, Database, FileText, Gauge, HardDrive, Zap } from "lucide-react"
import Link from "next/link"
import { useToast } from "@/components/ui/use-toast"
import { InfoTooltip } from "@/components/ui/info-tooltip"
import { MarkdownPreview, RunNotesEditor } from "@/components/run-notes-editor"
import { RunLogEntries } from "@/components/logbook/run-entries"
import {
  getRuns, getRunDetail, getRunCurrent, getRunStats, getConversionStatus, startConversion,
  type RunSummary, type RunDetail, type CurrentData, type RunStatsData,
  type ConversionStatus, type ConversionOptions, type AlertEvent, type AnalysisRunFormat,
  serverAddress, getAnalysisRunFormats,
} from "@/lib/api"
import { parameterText, runTypeLabel, useRunTypes } from "@/components/run-parameters"
import { RunIdentity } from "@/components/run-identity"
import { RunExportButton } from "@/components/export/run-export"
import { RunHistory } from "@/components/audit-trail"
import { RoiHistoryPlot } from "@/components/roi-history-plot"
import { getRoiHistory, type RoiHistory } from "@/lib/roi-yield"
import { alertCount, getAlertsByRun } from "@/lib/run-alerts"
import { formatCharge } from "@/lib/format-charge"
import { useRunStatus } from "@/hooks/use-run-status"
import { useElapsed } from "@/components/run-status-indicator"
import { Checkbox } from "@/components/ui/checkbox"
import {
  currentUnit, maxMagnitude, formatTick, formatValue,
  CHART_MARGIN, LEGEND_PROPS, yAxisLabel, xAxisLabel,
} from "@/lib/chart-format"
import { formatDateTime, formatTime as formatClockTime } from '@/lib/datetime'
import { helpHref } from '@/lib/help'
import { formatSupport, registerNote, sampleText, statsAbsence, toSeconds } from '@/lib/run-detail'

/**
 * Run details — everything a finished run left behind, in one place.
 *
 * Pick a run and you get its record, the beam current it was taken with (with
 * the charge integrated from the full series), the exact board configuration it
 * ran, and a button to convert the raw .caendat into ROOT. This is the read
 * side of the FAIR story: the acquisition writes provenance, this reads it back.
 */

// ── Formatting helpers ───────────────────────────────────────────────────────

const formatBytes = (bytes: number): string => {
  if (!bytes) return "—"
  const units = ["B", "kB", "MB", "GB", "TB"]
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit++ }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`
}

const formatDuration = (seconds: number | null): string => {
  if (seconds === null || seconds === undefined) return "—"
  // Whole seconds, floored as the run clock is: 31.9 s shows as 31 s everywhere.
  if (seconds < 60) return `${Math.floor(seconds)} s`
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.floor(seconds % 60)
  return h > 0 ? `${h} h ${m} min` : `${m} min ${s} s`
}

/** "3725 s": whole seconds, as people copy a run's length into their notes. */
const formatSeconds = (seconds: number | null): string =>
  seconds === null || seconds === undefined ? "—" : `${Math.floor(seconds)} s`

/** A run time, as the installation shows times (lib/datetime). */
const formatTime = (iso: string | null): string =>
  formatDateTime(iso, { seconds: true, browser: 'iso' })   // as the run lists write it

const FLAG_VARIANT: Record<string, "default" | "secondary" | "destructive" | "outline"> = {
  good: "default", bad: "destructive", unknown: "secondary",
}

/**
 * The run's badges, each saying what it is about ("Flag: Good", "Sync:
 * independent boards") instead of a bare "unknown" or "independent". A flag
 * nobody has set yet, and a value that is not known, are simply not shown.
 */
const SYNC_LABEL: Record<string, { label: string; title: string }> = {
  "daisy-chain": {
    label: "Sync: daisy-chain",
    title: "Boards started together. Timestamps share one origin.",
  },
  independent: {
    label: "Sync: independent boards",
    title: "Each board started on its own. Timestamps of different boards do not compare.",
  },
}

function RunBadges({ detail }: { detail: RunDetail }) {
  const flag = (detail.flag || "").toLowerCase()
  // How boards were synchronised says nothing for a run with one board.
  const sync = detail.sync_mode && detail.sync_mode !== "unknown" && detail.board_info.length > 1 ? detail.sync_mode : null
  return (
    <>
      {flag && flag !== "unknown" && (
        <Badge variant={FLAG_VARIANT[flag] ?? "secondary"} title="Data quality, set in the Logbook">
          Flag: {flag.charAt(0).toUpperCase() + flag.slice(1)}
        </Badge>
      )}
      {sync && (
        <Badge variant="outline" title={SYNC_LABEL[sync]?.title}>
          {SYNC_LABEL[sync]?.label ?? `Sync: ${sync}`}
        </Badge>
      )}
    </>
  )
}

/** The duration of a finished run, or the live elapsed time of the one being
 *  taken (the header's clock), never "—" while it runs. */
function useRunDuration(detail: RunDetail): string {
  const isRunning = useRunStatus((s) => s.isRunning)
  const current = useRunStatus((s) => s.runNumber)
  const startTime = useRunStatus((s) => s.startTime)
  const live = !detail.complete && isRunning && current === detail.run_number
  const elapsed = useElapsed(live, startTime)
  return live ? `${elapsed} s` : formatSeconds(detail.duration_s)
}

/** One label/value row. */
function Field({ label, value, hint }: { label: string; value?: React.ReactNode; hint?: string }) {
  const empty = value === undefined || value === null || value === ""
  return (
    // items-baseline: the label sits on the first line of its value. Stretched
    // and centred, it floated below a value that wrapped onto two lines.
    <div className="flex items-baseline justify-between gap-4 py-1 border-b border-border/40 last:border-0">
      <span className="text-xs text-muted-foreground shrink-0 inline-flex items-baseline gap-1.5">
        {label}
        {hint && <span className="self-center"><InfoTooltip text={hint} /></span>}
      </span>
      <span className={`min-w-0 break-words text-xs text-right ${empty ? "text-muted-foreground" : ""}`}>
        {empty ? "—" : value}
      </span>
    </div>
  )
}

// ── Beam current ─────────────────────────────────────────────────────────────

// Distinct hues that stay legible in both themes.
const CHANNEL_COLOURS = ["#2563eb", "#16a34a", "#ea580c", "#9333ea", "#0891b2"]

/** A log column as the page names it: "Ch2(uA)" → "ch2"; a single current by its monitor's label. */
function channelTitle(column: string, single: boolean, label?: string | null): string {
  if (single) return label || 'Beam current'
  const n = /^ch(\d+)/i.exec(column)?.[1]
  return n !== undefined ? `ch${n}` : column.replace(/\(uA\)$/i, '')
}

function CurrentTab({ runNumber }: { runNumber: number }) {
  const [data, setData] = useState<CurrentData | null>(null)
  const [loading, setLoading] = useState(true)
  const { toast } = useToast()

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    getRunCurrent(runNumber)
      .then(d => { if (!cancelled) setData(d) })
      .catch(error => {
        if (cancelled) return
        // A run with no data directory simply has no current log — that is a
        // normal state to report, not an error to raise.
        const status = (error as { response?: { status?: number } })?.response?.status
        if (status === 404) {
          setData({
            available: false, start_time: null, columns: [], samples: [],
            n_samples: 0, downsampled: false, integration: null,
          })
          return
        }
        toast({
          title: "Current log not read",
          variant: "destructive",
        })
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [runNumber, toast])

  // The log is in µA; scale to whatever unit keeps the axis readable.
  const { scale, unit } = useMemo(() => {
    if (!data?.samples?.length) return { scale: 1, unit: "µA" }
    return currentUnit(maxMagnitude(data.samples.flatMap(row => row.slice(1))))
  }, [data])

  // Recharts wants objects; the API sends rows to keep the payload small.
  const chartData = useMemo(() => {
    if (!data?.samples?.length) return []
    const channels = data.columns.slice(1)
    return data.samples.map(row => {
      const point: Record<string, number> = { t: row[0] }
      channels.forEach((name, i) => { point[name] = row[i + 1] * scale })
      return point
    })
  }, [data, scale])

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12 text-muted-foreground">
        <ReloadIcon className="mr-2 h-4 w-4 animate-spin" /> Loading…
      </div>
    )
  }

  const others = data?.monitors ?? []

  if (!data?.available) {
    return (
      <div className="space-y-6">
        <Alert>
          <AlertTitle>No beam current recorded</AlertTitle>
          <AlertDescription>
            The current is logged only for a saved run with a current module reading.
          </AlertDescription>
        </Alert>
        {others.map((m) => <MonitorLog key={m.file} log={m} />)}
      </div>
    )
  }

  const channels = data.columns.slice(1)
  const single = channels.length === 1
  const title = (name: string) => channelTitle(name, single, data.label)

  return (
    <div className="space-y-6">
      {/* Integrated charge — the headline number */}
      <div>
        <h4 className="text-sm font-semibold mb-1">Integrated charge{data.label ? `, ${data.label}` : ""}</h4>
        <p className="text-xs text-muted-foreground mb-3">
          Over{" "}
          {data.integration?.span === "run" ? "the whole run" : "the recorded readings"}{" "}
          ({formatDuration(data.integration?.duration_s ?? null)})
          {data.downsampled ? `, all ${data.n_samples.toLocaleString()} samples` : ""}.
        </p>
        {(data.integration?.uncovered_s ?? 0) >= 1 && (
          <p className="mb-3 rounded-md border border-warning/40 bg-warning/5 p-2 text-xs text-warning">
            No current reading for {formatDuration(data.integration!.uncovered_s!)} of this run.
            The charge leaves that time out.
          </p>
        )}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {data.integration?.channels.map((c, i) => (
            <Card key={c.name}>
              <CardContent className="pt-4">
                <div className="flex items-center gap-2">
                  <span
                    className="inline-block h-2.5 w-2.5 rounded-full shrink-0"
                    style={{ backgroundColor: CHANNEL_COLOURS[i % CHANNEL_COLOURS.length] }}
                  />
                  <span className="text-xs text-muted-foreground">{title(c.name)}</span>
                </div>
                <div className="text-lg font-semibold mt-1">{formatCharge(c.charge_uC)}</div>
                <div className="text-xs text-muted-foreground">
                  mean {c.mean_current_uA.toFixed(4)} µA
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      </div>

      <Separator />

      {/* The current itself */}
      <div>
        <h4 className="text-sm font-semibold mb-3">Beam current</h4>
        <div className="h-80 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData} margin={CHART_MARGIN}>
              <CartesianGrid strokeDasharray="3 3" className="stroke-muted" />
              <XAxis
                dataKey="t" type="number" domain={["auto", "auto"]}
                tickFormatter={(v: number) => v.toFixed(0)}
                minTickGap={32}
                label={xAxisLabel("Time (s)")}
                tick={{ fontSize: 11 }}
              />
              <YAxis
                tickFormatter={formatTick}
                width={64}
                label={yAxisLabel(`Current (${unit})`)}
                tick={{ fontSize: 11 }}
              />
              <Tooltip
                labelFormatter={(v: number) => `t = ${Number(v).toFixed(2)} s`}
                formatter={(v: number, name: string) => [formatValue(v, unit), name]}
                contentStyle={{ fontSize: 12, background: 'hsl(var(--popover))', color: 'hsl(var(--popover-foreground))', border: '1px solid hsl(var(--border))' }}
                itemStyle={{ color: 'hsl(var(--popover-foreground))' }}
              />
              <Legend {...LEGEND_PROPS} formatter={(value) => <span className="text-foreground">{value}</span>} />
              {channels.map((name, i) => (
                <Line
                  key={name} type="monotone" dataKey={name} name={title(name)} dot={false} strokeWidth={1.5}
                  stroke={CHANNEL_COLOURS[i % CHANNEL_COLOURS.length]} isAnimationActive={false}
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
        <TimeBasis start={data.start_time} what="logging"
                   samples={sampleText(data.n_samples, chartData.length, data.downsampled)} />
      </div>

      {others.map((m) => <MonitorLog key={m.file} log={m} />)}
    </div>
  )
}

/** One of the other current monitors (a collimator, a second Faraday cup):
 *  its charge over the run and a small plot. */
function MonitorLog({ log }: { log: NonNullable<CurrentData['monitors']>[number] }) {
  const { scale, unit } = useMemo(
    () => currentUnit(maxMagnitude(log.samples.flatMap(row => row.slice(1)))), [log])
  const channels = log.columns.slice(1)
  const single = channels.length === 1
  const chartData = useMemo(() => log.samples.map(row => {
    const point: Record<string, number> = { t: row[0] }
    channels.forEach((name, i) => { point[name] = row[i + 1] * scale })
    return point
  }), [log, scale, channels])
  return (
    <div>
      <Separator className="mb-6" />
      <h4 className="mb-1 text-sm font-semibold">{log.label}</h4>
      <p className="mb-2 text-xs text-muted-foreground">
        {(log.integration?.channels ?? []).map((c) =>
          `${single ? '' : `${channelTitle(c.name, false)} `}${formatCharge(c.charge_uC)}, mean ${c.mean_current_uA.toFixed(4)} µA`).join(' · ')}
      </p>
      <div className="h-40 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={chartData} margin={CHART_MARGIN}>
            <CartesianGrid strokeDasharray="3 3" className="stroke-muted" />
            <XAxis dataKey="t" type="number" domain={["auto", "auto"]}
                   tickFormatter={(v: number) => v.toFixed(0)} minTickGap={32} tick={{ fontSize: 11 }} />
            <YAxis tickFormatter={formatTick} width={64} label={yAxisLabel(unit)} tick={{ fontSize: 11 }} />
            <Tooltip
              labelFormatter={(v: number) => `t = ${Number(v).toFixed(2)} s`}
              formatter={(v: number, name: string) => [formatValue(v, unit), name]}
              contentStyle={{ fontSize: 12, background: 'hsl(var(--popover))', color: 'hsl(var(--popover-foreground))', border: '1px solid hsl(var(--border))' }}
              itemStyle={{ color: 'hsl(var(--popover-foreground))' }}
            />
            {!single && <Legend {...LEGEND_PROPS} formatter={(value) => <span className="text-foreground">{value}</span>} />}
            {channels.map((name, i) => (
              <Line key={name} type="monotone" dataKey={name} name={channelTitle(name, single, log.label)} dot={false} strokeWidth={1.5}
                    stroke={CHANNEL_COLOURS[i % CHANNEL_COLOURS.length]} isAnimationActive={false} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

/**
 * Under a run's plot: what t = 0 is and how many samples there are, so the
 * axis can be read without guessing. The timestamp as the file wrote it, to
 * the last digit, is one click further.
 */
function TimeBasis({ start, what, samples }: { start: string | null; what: string; samples: string }) {
  return (
    <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-muted-foreground">
      <span>
        Seconds from the start of {what}
        {start ? <>, <span className="tabular-nums text-foreground">{toSeconds(start)}</span></> : ""}
      </span>
      <span className="tabular-nums">{samples}</span>
      {start && toSeconds(start) !== start && (
        <details className="basis-full">
          <summary className="cursor-pointer select-none">As recorded</summary>
          <span className="font-mono">{start}</span>
        </details>
      )}
    </div>
  )
}

// ── Monitored metrics (stats.csv) ────────────────────────────────────────────

/**
 * The machine the run was taken on, as it was recorded minute by minute.
 *
 * One plot per metric rather than one plot with every metric on it: a terminal
 * voltage of 130 kV and a collimator current of a few µA share no axis, and
 * stacking them hides whichever is smaller. Each keeps the operator's own alias
 * and unit from the Stats page, so the plot is labelled the way they named it.
 */
function StatsTab({ runNumber }: { runNumber: number }) {
  const [data, setData] = useState<RunStatsData | null>(null)
  const [loading, setLoading] = useState(true)
  const { toast } = useToast()

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    getRunStats(runNumber)
      .then(d => { if (!cancelled) setData(d) })
      .catch(error => {
        if (cancelled) return
        // No data directory is a normal state to report, not an error to raise.
        const status = (error as { response?: { status?: number } })?.response?.status
        if (status === 404) {
          setData({
            available: false, start_time: null, columns: [], metrics: [],
            samples: [], n_samples: 0, downsampled: false,
          })
          return
        }
        toast({
          title: "Statistics not read",
          variant: "destructive",
        })
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [runNumber, toast])

  // Recharts wants one object per row; the API sends arrays to keep it small.
  const series = useMemo(() => {
    if (!data?.samples?.length) return []
    const names = data.columns.slice(1)
    return names.map((name, index) => ({
      name,
      unit: data.metrics[index]?.unit ?? "",
      source: data.metrics[index]?.source ?? "",
      points: data.samples.map(row => ({ t: row[0], v: row[index + 1] })),
    }))
  }, [data])

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12 text-muted-foreground">
        <ReloadIcon className="mr-2 h-4 w-4 animate-spin" /> Loading…
      </div>
    )
  }

  if (!data?.available || series.length === 0 || data.n_samples === 0) {
    const absence = statsAbsence(data)
    return (
      <Alert>
        <AlertTitle>{absence.title}</AlertTitle>
        <AlertDescription>{absence.text}</AlertDescription>
      </Alert>
    )
  }

  return (
    <div className="space-y-4">
      <h4 className="text-sm font-semibold">Monitored metrics</h4>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        {series.map((metric, index) => (
          <Card key={metric.name}>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-semibold">
                {metric.name}{metric.unit ? ` (${metric.unit})` : ""}
              </CardTitle>
              {metric.source && (
                <span className="text-xs text-muted-foreground font-mono">{metric.source}</span>
              )}
            </CardHeader>
            <CardContent>
              <div className="h-56 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={metric.points} margin={CHART_MARGIN}>
                    <CartesianGrid strokeDasharray="3 3" className="stroke-muted" />
                    <XAxis
                      dataKey="t" type="number" domain={["auto", "auto"]}
                      tickFormatter={(v: number) => v.toFixed(0)}
                      minTickGap={32}
                      label={xAxisLabel("Time (s)")}
                      tick={{ fontSize: 11 }}
                    />
                    <YAxis
                      tickFormatter={formatTick}
                      width={64}
                      label={yAxisLabel(metric.unit || metric.name)}
                      tick={{ fontSize: 11 }}
                    />
                    <Tooltip
                      labelFormatter={(v: number) => `t = ${Number(v).toFixed(2)} s`}
                      formatter={(v: number) => [formatValue(v, metric.unit), metric.name]}
                      contentStyle={{ fontSize: 12, background: 'hsl(var(--popover))', color: 'hsl(var(--popover-foreground))', border: '1px solid hsl(var(--border))' }}
                itemStyle={{ color: 'hsl(var(--popover-foreground))' }}
                    />
                    <Line
                      type="monotone" dataKey="v" dot={false} strokeWidth={1.5}
                      stroke={CHANNEL_COLOURS[index % CHANNEL_COLOURS.length]}
                      isAnimationActive={false}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </CardContent>
          </Card>
        ))}
      </div>

      <TimeBasis start={data.start_time} what="recording"
                 samples={sampleText(data.n_samples, series[0].points.length, data.downsampled)} />
    </div>
  )
}

// ── Board configuration ──────────────────────────────────────────────────────

function BoardsTab({ detail }: { detail: RunDetail }) {
  const [filter, setFilter] = useState("")

  if (detail.board_info.length === 0 && detail.board_configs.length === 0) {
    return (
      <Alert>
        <AlertTitle>No board record</AlertTitle>
        <AlertDescription>
          The run was not saved, or is older than board records.
        </AlertDescription>
      </Alert>
    )
  }

  return (
    <div className="space-y-6">
      {/* What the CAEN API reported at run start */}
      {detail.board_info.length > 0 && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {detail.board_info.map(b => (
            <Card key={b.board_id}>
              <CardHeader className="pb-3">
                <CardTitle className="flex items-center gap-2 flex-wrap">
                  {b.configured_name ?? b.model_name}
                  {b.dpp_type && <Badge variant="outline" className="text-xs font-mono">{b.dpp_type}</Badge>}
                  {b.sync_role && (b.sync_role as string) !== "unknown" && (
                    <Badge
                      variant={b.sync_role === "master" ? "default" : b.sync_role === "slave" ? "outline" : "secondary"}
                      className="text-xs"
                      title="Place in the sync chain"
                    >
                      Sync: {b.sync_role === "independent" ? "independent board" : b.sync_role}
                    </Badge>
                  )}
                </CardTitle>
              </CardHeader>
              <CardContent>
                <Field label="Model" value={`${b.model_name} (${b.model})`} />
                <Field label="Serial number" value={b.serial_number} />
                <Field label="Channels" value={b.adc_bits ? `${b.channels} × ${b.adc_bits} bit` : b.channels} />
                <Field label="ROC firmware" value={b.roc_firmware} />
                <Field label="AMC firmware" value={b.amc_firmware} />
                <Field label="DPP licence" value={b.license || undefined} />
                <Field label="Start mode" value={b.start_mode_name}
                  hint="Acquisition Control 0x8100, bits [1:0]" />
                <Field label="Sampling" value={b.ns_per_sample ? `${b.ns_per_sample} ns/sample` : undefined} />
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {/* The complete register dumps stored next to the data */}
      {detail.board_configs.length > 0 && (
        <div>
          <div className="flex items-baseline justify-between gap-4 mb-3">
            <h4 className="text-sm font-semibold">Register configuration</h4>
            {detail.board_configs.some(c => c.n_registers > 0) && (
              <Input
                value={filter}
                onChange={e => setFilter(e.target.value)}
                placeholder="Filter"
                aria-label="Filter registers"
                className="h-8 w-56 text-xs"
              />
            )}
          </div>
          <div className="space-y-4">
            {detail.board_configs.map(config => {
              const rows = Object.entries(config.registers)
                .filter(([key, r]) =>
                  !filter ||
                  r.name.toLowerCase().includes(filter.toLowerCase()) ||
                  key.toLowerCase().includes(filter.toLowerCase()) ||
                  r.address.toLowerCase().includes(filter.toLowerCase()))
                .sort((a, b) => a[1].address.localeCompare(b[1].address))
              return (
                <Card key={config.file}>
                  <CardHeader className="pb-2">
                    <CardTitle className="text-sm font-mono flex items-center gap-2">
                      {config.file}
                      {config.n_registers > 0 && (
                        <span className="text-xs font-sans font-normal text-muted-foreground">
                          {rows.length} of {config.n_registers} registers
                        </span>
                      )}
                    </CardTitle>
                  </CardHeader>
                  <CardContent>
                    {config.n_registers === 0 ? (
                      <p className="text-xs text-muted-foreground">{registerNote(0, 0, "")}</p>
                    ) : (
                    <div className="max-h-80 overflow-auto">
                      <table className="w-full text-xs">
                        <thead className="sticky top-0 bg-background">
                          <tr className="border-b text-muted-foreground">
                            <th className="text-left py-1.5 pr-3 font-medium">Register</th>
                            <th className="text-left py-1.5 pr-3 font-medium">Ch</th>
                            <th className="text-left py-1.5 pr-3 font-medium">Address</th>
                            <th className="text-right py-1.5 font-medium">Value</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map(([key, r]) => (
                            <tr key={key} className="border-b border-border/40 last:border-0">
                              <td className="py-1 pr-3">{r.name}</td>
                              <td className="py-1 pr-3 text-muted-foreground">{r.channel}</td>
                              <td className="py-1 pr-3 font-mono text-muted-foreground">{r.address}</td>
                              <td className="py-1 text-right font-mono">{r.value}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      {registerNote(config.n_registers, rows.length, filter) && (
                        <p className="text-xs text-muted-foreground py-3">{registerNote(config.n_registers, rows.length, filter)}</p>
                      )}
                    </div>
                    )}
                  </CardContent>
                </Card>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

// ── ROOT conversion ──────────────────────────────────────────────────────────

function ConvertTab({ detail, onConverted }: { detail: RunDetail; onConverted: () => void }) {
  const viewer = !useAccount().canOperate
  const [status, setStatus] = useState<ConversionStatus | null>(null)
  const [starting, setStarting] = useState(false)
  const [conversion, setConversion] = useConversionSettings()
  const [algo, setAlgo] = useState("zlib")
  // "" means "leave RUReader's own default alone" for both of these.
  const [compression, setCompression] = useState("")
  const [bufferMb, setBufferMb] = useState("")
  const [forceDualTrace, setForceDualTrace] = useState(false)
  const [ignorePsdBoards, setIgnorePsdBoards] = useState(false)
  const [verbose, setVerbose] = useState(false)
  const [waveSelect, setWaveSelect] = useState<Record<string, number>>({})
  const [showAdvanced, setShowAdvanced] = useState(false)
  const { toast } = useToast()

  // Boards of this run, for the per-board trace choice. RUReader addresses them
  // by the id in the aggregate header, which is board_reg_id.
  const boards = detail.board_info ?? []

  const refresh = useCallback(async () => {
    try { setStatus(await getConversionStatus(detail.run_number)) } catch { /* transient */ }
  }, [detail.run_number])

  // Which raw data the run holds, and whether RUReader reads it (the same
  // answer the Analysis page gives per run).
  const [format, setFormat] = useState<AnalysisRunFormat | undefined>(undefined)
  const [formatKnown, setFormatKnown] = useState(false)
  useEffect(() => {
    let active = true
    getAnalysisRunFormats()
      .then((all) => { if (active) { setFormat(all.runs[String(detail.run_number)]); setFormatKnown(true) } })
      .catch(() => { /* the line then says nothing is known */ })
    return () => { active = false }
  }, [detail.run_number])

  useEffect(() => { refresh() }, [refresh])

  // Poll only while a conversion is actually in flight.
  useEffect(() => {
    if (status?.state !== "running") return
    const id = setInterval(() => {
      refresh().then(() => { /* onConverted fires on the transition below */ })
    }, 2000)
    return () => clearInterval(id)
  }, [status?.state, refresh])

  // Refresh the run list once a conversion finishes, so the ROOT badge appears.
  useEffect(() => {
    if (status?.state === "done") onConverted()
  }, [status?.state, onConverted])

  // Only send what this build accepts. The server drops the rest anyway and
  // says so in the log, but not asking for it keeps that note for real
  // mismatches rather than for options the UI volunteered.
  const buildOptions = (): ConversionOptions => {
    const caps = status?.capabilities
    const options: ConversionOptions = {}
    if (caps?.ts_unit && conversion) options.ts_unit = conversion.ts_unit
    if (caps?.algo) options.algo = algo
    if (caps?.compression && compression !== "") options.compression = Number(compression)
    if (caps?.buffer && bufferMb !== "") options.buffer_mb = Number(bufferMb)
    if (caps?.force_dual_trace && forceDualTrace) options.force_dual_trace = true
    if (caps?.wave && !forceDualTrace && Object.keys(waveSelect).length > 0) {
      options.wave_select = waveSelect
    }
    if (caps?.ignore_psd_boards && ignorePsdBoards) options.ignore_psd_boards = true
    if (caps?.verbose && verbose) options.verbose = true
    return options
  }

  const launch = async (source?: 'coincidences') => {
    setStarting(true)
    try {
      const result = await startConversion(detail.run_number, source ? { ...buildOptions(), source } : buildOptions())
      setStatus(result as ConversionStatus)
      toast({ title: "Conversion started" })
    } catch (error) {
      const message = (error as { response?: { data?: { message?: string } } })
        ?.response?.data?.message
      toast({
        title: "Conversion not started",
        description: message,
        variant: "destructive",
      })
      refresh()
    } finally {
      setStarting(false)
    }
  }

  const running = status?.state === "running"
  // Both files saved: the coincidence file converts on its own, to run<N>_coinc.root.
  const bothFiles = detail.files.data.some((f) => f.name.endsWith(".caendat"))
    && detail.files.data.some((f) => f.name.endsWith(".wdqc"))
  // A coincidence file and a driver's list-mode files are converted without RUReader.
  const noConverter = status && !status.binary && format?.format !== 'coincidences' && format?.format !== 'listmode'
  const support = formatSupport(format)

  return (
    <div className="space-y-5">
      <div>
        <h4 className="text-sm font-semibold">Convert to ROOT</h4>
        {formatKnown && format?.format && <p className={`text-xs mt-1 max-w-3xl ${support.supported === false ? "text-warning" : "text-muted-foreground"}`}
           data-run-format={format?.format ?? "none"}>
          {support.supported === false ? support.text : `Format: ${support.text}`}
          {support.supported !== false && detail.has_data && (
            <> Writes <span className="font-mono">run{detail.run_number}.root</span>{" "}
              {conversion?.root_dir ? <>to <span className="font-mono break-all">{conversion.root_dir}</span>.</> : "next to the data."}</>
          )}
        </p>}
      </div>

      {noConverter && support.supported !== false && detail.has_data && (
        <Alert variant="destructive">
          <AlertTitle>RUReader not installed</AlertTitle>
          <AlertDescription>
            Build it with <span className="font-mono">./install.sh</span>, or set{" "}
            <span className="font-mono">RUREADER_BIN</span> to its path.{" "}
            <Link href={helpHref("run-data", "3-converting-to-root")} className="underline underline-offset-2">Help</Link>
          </AlertDescription>
        </Alert>
      )}

      {!detail.has_data && (
        <Alert>
          <AlertTitle>Nothing to convert</AlertTitle>
          <AlertDescription>
            The run was taken with saving off.
          </AlertDescription>
        </Alert>
      )}

      <ConversionSettingsFields settings={conversion} onChange={setConversion}
                                disabled={viewer || running} showUnit={!!status?.capabilities?.ts_unit}
                                className="max-w-3xl" />

      <div className="flex items-end gap-4 flex-wrap">

        {status?.capabilities?.algo && (
          <div className="space-y-1.5">
            <Label className="text-xs flex items-center gap-1.5">
              Compression
              <InfoTooltip text="zstd and lz4 read fastest. lzma is smallest and slow to write." />
            </Label>
            <Select value={algo} onValueChange={setAlgo} disabled={running}>
              <SelectTrigger className="h-9 w-36"><SelectValue /></SelectTrigger>
              <SelectContent>
                {["zlib", "lzma", "lz4", "zstd"].map(a => (
                  <SelectItem key={a} value={a}>{a}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}

        {status?.capabilities?.compression && (
          <div className="space-y-1.5">
            <Label className="text-xs flex items-center gap-1.5">
              Level
              <InfoTooltip text="0 (none) to 9 (smallest)" />
            </Label>
            <Input
              type="number" min={0} max={9} placeholder="default"
              className="h-9 w-28" disabled={running}
              value={compression}
              onChange={e => setCompression(e.target.value)}
            />
          </div>
        )}

        <Button onClick={() => launch()} disabled={viewer || starting || running || !detail.has_data || !!noConverter || support.supported === false}
                title={viewer ? "Converting is for operators" : undefined}>
          {(starting || running) && <ReloadIcon className="mr-2 h-4 w-4 animate-spin" />}
          {running ? "Converting…" : detail.converted ? "Convert again" : "Convert to ROOT"}
        </Button>
        {bothFiles && (
          <Button variant="outline" onClick={() => launch("coincidences")}
                  disabled={viewer || starting || running || !!noConverter || !status?.capabilities?.wdqc}
                  title={`The .wdqc file, to run${detail.run_number}_coinc.root`}>
            {status?.coincidences_converted ? "Convert coincidences again" : "Convert coincidences"}
          </Button>
        )}

        {status && !(status.state === "idle" && !status.converted) && (
          <StatusBadge
            state={status.state === "failed" ? "error" : status.state === "running" ? "tuning"
              : status.state === "done" || status.converted ? "ready" : "stopped"}
            label={status.state === "idle" && status.converted ? "Converted"
              : status.state === "done" ? "Done" : status.state === "running" ? "Converting" : status.state === "failed" ? "Failed" : String(status.state)}
          />
        )}
      </div>

      {status?.capabilities && (
        status.capabilities.buffer || status.capabilities.wave ||
        status.capabilities.force_dual_trace || status.capabilities.ignore_psd_boards ||
        status.capabilities.verbose
      ) && (
        <div className="rounded-md border">
          <button
            type="button"
            onClick={() => setShowAdvanced(v => !v)}
            className="flex w-full items-center justify-between px-3 py-2 text-xs font-semibold text-muted-foreground hover:text-foreground"
          >
            More options
            <span className="text-sm">{showAdvanced ? "−" : "+"}</span>
          </button>

          {showAdvanced && (
            <div className="space-y-4 border-t px-3 py-3">
              {status.capabilities.force_dual_trace && (
                <label className="flex items-start gap-2 text-sm">
                  <Checkbox
                    checked={forceDualTrace} disabled={running}
                    onCheckedChange={c => setForceDualTrace(Boolean(c))}
                  />
                  <span>
                    Keep both traces

                  </span>
                </label>
              )}

              {status.capabilities.wave && boards.length > 0 && !forceDualTrace && (
                <div className="space-y-2">
                  <Label className="text-xs flex items-center gap-1.5">
                    Trace to keep, per board
                    <InfoTooltip text="For boards that record two analog traces" />
                  </Label>
                  <div className="flex flex-wrap gap-3">
                    {boards.map(board => {
                      const id = String(board.board_reg_id)
                      return (
                        <div key={id} className="flex items-center gap-2">
                          <span className="text-xs text-muted-foreground">
                            {board.model_name} (id {id})
                          </span>
                          <Select
                            value={String(waveSelect[id] ?? 1)}
                            disabled={running}
                            onValueChange={v => setWaveSelect(prev => ({ ...prev, [id]: Number(v) }))}
                          >
                            <SelectTrigger className="h-8 w-28"><SelectValue /></SelectTrigger>
                            <SelectContent>
                              <SelectItem value="1">trace 1</SelectItem>
                              <SelectItem value="2">trace 2</SelectItem>
                            </SelectContent>
                          </Select>
                        </div>
                      )
                    })}
                  </div>
                </div>
              )}

              {status.capabilities.ignore_psd_boards && (
                <label className="flex items-start gap-2 text-sm">
                  <Checkbox
                    checked={ignorePsdBoards} disabled={running}
                    onCheckedChange={c => setIgnorePsdBoards(Boolean(c))}
                  />
                  <span>
                    Skip DPP-PSD boards

                  </span>
                </label>
              )}

              <div className="flex flex-wrap items-end gap-4">
                {status.capabilities.buffer && (
                  <div className="space-y-1.5">
                    <Label className="text-xs flex items-center gap-1.5">
                      Read buffer (MB)
                      <InfoTooltip text="1 to 1024. Default 64." />
                    </Label>
                    <Input
                      type="number" min={1} max={1024} placeholder="64"
                      className="h-9 w-28" disabled={running}
                      value={bufferMb}
                      onChange={e => setBufferMb(e.target.value)}
                    />
                  </div>
                )}

                {status.capabilities.verbose && (
                  <label className="flex items-center gap-2 pb-2 text-sm">
                    <Checkbox
                      checked={verbose} disabled={running}
                      onCheckedChange={c => setVerbose(Boolean(c))}
                    />
                    <span>
                      Verbose log

                    </span>
                  </label>
                )}
              </div>
            </div>
          )}
        </div>
      )}

      {status?.outputs && status.outputs.length > 0 && (
        <div>
          <h5 className="text-xs font-semibold text-muted-foreground mb-2">
            ROOT output
          </h5>
          {status.outputs.map(name => (
            <div key={name} className="text-xs font-mono">
              {detail.directory}/{name}
            </div>
          ))}
        </div>
      )}

      {status?.log && status.log.length > 0 && (
        <div>
          <h5 className="text-xs font-semibold text-muted-foreground mb-2">
            Converter output
            {status.returncode !== null && status.returncode !== undefined && (
              <span className="font-normal normal-case ml-2">exit code {status.returncode}</span>
            )}
          </h5>
          <pre className="max-h-72 overflow-auto rounded-md bg-muted/50 p-3 text-xs whitespace-pre-wrap">
            {status.log.join("\n")}
          </pre>
        </div>
      )}
    </div>
  )
}

// ── Overview ─────────────────────────────────────────────────────────────────

/** The run's ROI counts against its charge, when it has a roi_history.csv. */
function RunRoiHistory({ detail, className }: { detail: RunDetail; className?: string }) {
  const [history, setHistory] = useState<RoiHistory | null>(null)
  const hasFile = !!detail.files.roi_history
  useEffect(() => {
    if (!hasFile) return
    let alive = true
    getRoiHistory(detail.run_number).then((h) => { if (alive) setHistory(h) }).catch(() => {})
    return () => { alive = false }
  }, [detail.run_number, hasFile])
  if (!hasFile || !history || history.columns.length === 0) return null
  return (
    <Card className={className}>
      <CardHeader className="pb-0"><CardTitle className="text-sm">ROI counts</CardTitle></CardHeader>
      <RoiHistoryPlot history={history} columns={history.columns.map((_, i) => i)}
                      names={history.columns.map((c) => tidyChannelName(c.label,
                        detail.board_info.map((b) => ({ id: b.board_id, model_name: b.model_name }))))}
                      colors={history.columns.every((c) => c.color) ? history.columns.map((c) => c.color as string) : undefined} />
    </Card>
  )
}

function OverviewTab({ detail }: { detail: RunDetail }) {
  const sw = detail.software_versions ?? {}
  const f = detail.files
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
      <Card>
        <CardHeader className="pb-3"><CardTitle>Run</CardTitle></CardHeader>
        <CardContent>
          <Field label="Run number" value={detail.run_number} />
          <Field label="Type" value={detail.run_type} />
          <Field label="Run name" value={detail.target_name} />
          <Field label="Started by" value={detail.username ?? undefined} />
          <Field label="Stopped by" value={detail.stopped_by === "server" ? "the server" : detail.stopped_by ?? undefined} />
          <Field label="Started" value={formatTime(detail.start_time)} />
          <Field label="Stopped" value={formatTime(detail.end_time)} />
          <Field label="Duration" value={detail.duration_s === null ? undefined
            : `${formatSeconds(detail.duration_s)} (${formatDuration(detail.duration_s)})`} />
          {/* What this run recorded, with the units it was recorded in. */}
          {Object.entries(detail.parameters ?? {}).map(([key, entry]) => (
            <Field key={key} label={entry.label} value={parameterText(entry)} hint={entry.description} />
          ))}
          {/* The run record holds only a user number, which says nothing to a
              shifter; the user name would need the server to send it. */}
          <Field
            label="Accumulated charge"
            value={detail.accumulated_charge !== null ? formatCharge(detail.accumulated_charge) : "not recorded"}
            hint="From the current module at run stop"
          />
          <Field label="Quality flag" value={detail.flag && detail.flag !== "unknown"
            ? <Badge variant={FLAG_VARIANT[detail.flag] ?? "secondary"}>{detail.flag}</Badge>
            : "not flagged"} />
          {/* What the run is called outside this directory, and its DOI. */}
          <RunIdentity key={detail.run_number} detail={detail} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3"><CardTitle>Acquisition</CardTitle></CardHeader>
        <CardContent>
          <Field
            label="Synchronisation" value={detail.sync_mode}
            hint="'daisy-chain': boards started together, timestamps share one origin"
          />
          <Field label="Boards" value={detail.board_info.length || undefined} />
          <Field label="WebDAQ" value={sw.webdaq} />
          <Field label="CaenDAQ" value={sw.caendaq ?? undefined} />
          <Field
            label="Acquisition mode" value={sw.acquisition_mode}
            hint="'mock': simulated data, not from real boards"
          />
          <Field label="Python" value={sw.python} />
          <Field label="Platform" value={sw.platform} />
          <Separator className="my-2" />
          <Field label="Directory" value={<span className="font-mono">{detail.directory}</span>} />
          <Field label="Data files" value={`${f.data.length} (${formatBytes(f.data.reduce((s, x) => s + x.bytes, 0))})`} />
          <Field label="Board configs" value={f.board_config.length || undefined} />
          <Field label="Current log" value={f.current ? formatBytes(f.current.bytes) : undefined} />
          <Field label="ROOT output" value={f.root.length ? <span className="font-mono break-all">{f.root.map(r => r.path ?? r.name).join(", ")}</span> : undefined} />
          <Field label="Total size" value={formatBytes(f.total_bytes)} />
        </CardContent>
      </Card>

      <RunRoiHistory detail={detail} className="lg:col-span-2" />

      <Card className="lg:col-span-2">
        <CardHeader className="pb-3"><CardTitle>Notes</CardTitle></CardHeader>
        <CardContent>
          {detail.notes ? (
            <p className="text-sm whitespace-pre-wrap">{detail.notes}</p>
          ) : (
            <p className="text-sm text-muted-foreground">No notes</p>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

function SummaryMetric({
  icon: Icon,
  label,
  value,
  detail,
}: {
  icon: React.ComponentType<{ className?: string }>
  label: string
  value: React.ReactNode
  detail?: string
}) {
  return (
    <div className="min-w-0 rounded-xl border border-border/60 bg-background/70 p-3.5 shadow-sm">
      <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
        <Icon className="h-3.5 w-3.5 text-primary" />
        {label}
      </div>
      <div className="mt-1.5 truncate text-lg font-semibold tabular-nums">{value}</div>
      {detail && <div className="mt-0.5 line-clamp-2 break-words text-xs text-muted-foreground" title={detail}>{detail}</div>}
    </div>
  )
}

function LogbookRunHeader({
  detail,
  action,
}: {
  detail: RunDetail
  action?: React.ReactNode
}) {
  const runTypes = useRunTypes()
  const runType = runTypeLabel(runTypes, detail.run_type) || "No run type"

  const duration = useRunDuration(detail)

  // The alerts that fired during this run (they carry its number): a run with
  // a board failure must not read as a clean "completed run".
  const [alerts, setAlerts] = useState<AlertEvent[] | null>(null)
  useEffect(() => {
    let active = true
    getAlertsByRun()
      .then((byRun) => { if (active) setAlerts(byRun.get(detail.run_number) ?? []) })
      .catch(() => { if (active) setAlerts(null) })
    return () => { active = false }
  }, [detail.run_number, detail.complete])

  return (
    <section className="overflow-hidden rounded-2xl border bg-gradient-to-br from-card via-card to-muted/40 shadow-sm">
      <div className="p-5 sm:p-6">
        <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-start">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-3xl font-bold tracking-tight">Run {detail.run_number}</h1>
              <RunBadges detail={detail} />
              {!detail.complete && <StatusBadge state="running" label="In progress" />}
              {alerts && alerts.length > 0 && (
                <StatusBadge state="error" label={`${alertCount(alerts.length)} during this run`} />
              )}
            </div>
            <p className="mt-2 text-base font-medium">
              {detail.target_name || "Untitled run"}
            </p>
            <p className="mt-0.5 text-sm text-muted-foreground">
              {runType} · started {formatTime(detail.start_time)}
            </p>
          </div>
          {action}
        </div>

        <div className="mt-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
          <SummaryMetric
            icon={CalendarClock}
            label="Duration"
            value={duration}
          />
          <SummaryMetric
            icon={Zap}
            label="Accumulated charge"
            value={
              detail.accumulated_charge === null
                ? "Not recorded"
                : formatCharge(detail.accumulated_charge)
            }
          />
          <SummaryMetric
            icon={HardDrive}
            label="Size on disk"
            value={formatBytes(detail.files.total_bytes)}
          />
          <SummaryMetric
            icon={Boxes}
            label="Digitizers"
            value={detail.board_info.length || "—"}
            detail={detail.board_info.length > 1
              ? detail.board_info.map((board) => board.configured_name ?? board.model_name).join(", ") : undefined}
          />
        </div>

        {alerts && alerts.length > 0 && (
          <div className="mt-4 rounded-xl border border-destructive/50 bg-destructive/5 p-3.5">
            <p className="flex items-center gap-2 text-sm font-semibold text-destructive">
              <AlertTriangle className="h-4 w-4" aria-hidden="true" />
              {alertCount(alerts.length)} during this run
            </p>
            <ul className="mt-2 space-y-1.5 text-sm">
              {alerts.slice(0, 5).map((a) => (
                <li key={a.id} className="flex flex-wrap items-baseline gap-x-2">
                  <span className="font-mono text-xs tabular-nums text-muted-foreground">
                    {formatClockTime(a.at * 1000)}
                  </span>
                  <span className="font-medium">{a.title}</span>
                  {a.lines[0] && <span className="text-xs text-muted-foreground">{a.lines[0]}</span>}
                </li>
              ))}
            </ul>
            <Link href="/troubleshoot" className="mt-2 inline-block text-xs font-medium underline underline-offset-2">
              {alerts.length > 5 ? `All ${alerts.length} in Troubleshoot` : "Open Troubleshoot"}
            </Link>
          </div>
        )}
      </div>
    </section>
  )
}

/**
 * The run directory as a path someone can paste into a shell: the server's
 * working directory (the server says it, read only) plus the
 * run's relative "data/runN". When the working directory is not an absolute
 * path, the relative one is shown as it is.
 */
function useRunPath(directory: string): string {
  const [cwd, setCwd] = useState<string | null>(null)
  useEffect(() => {
    let active = true
    fetch(serverAddress("/api/server-control"))
      .then((r) => r.json())
      .then((d) => { if (active && typeof d?.currentDirectory === "string") setCwd(d.currentDirectory) })
      .catch(() => { /* the relative path is still right */ })
    return () => { active = false }
  }, [])
  if (!directory) return ""
  if (/^([A-Za-z]:[\\/]|\/)/.test(directory)) return directory
  if (cwd && /^([A-Za-z]:[\\/]|\/)/.test(cwd)) return `${cwd.replace(/[\\/]+$/, "")}/${directory}`
  return directory
}

/** "…/data/run12" → "run12": the card shows the folder; the copy button gives the path. */
function folderName(path: string): string {
  return path.replace(/[\\/]+$/, "").split(/[\\/]/).pop() ?? path
}

function RunFilesCard({ detail }: { detail: RunDetail }) {
  const files = detail.files
  const path = useRunPath(detail.directory)
  const { toast } = useToast()
  const SHOWN = 8
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(path)
      toast({ title: "Path copied", description: path })
    } catch {
      toast({ title: "Not copied", variant: "destructive" })
    }
  }
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="flex items-center gap-2 text-sm">
          <Database className="h-4 w-4 text-primary" />
          Data products
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="mb-2 flex items-start gap-2 rounded-md border bg-muted/40 px-2 py-1.5">
          <code className="min-w-0 flex-1 truncate text-xs" title={path}>{folderName(path) || "—"}</code>
          {path && (
            <Button variant="ghost" size="icon" className="-my-1 h-7 w-7 shrink-0" onClick={copy}
                    aria-label="Copy path" title="Copy path">
              <Copy className="h-3.5 w-3.5" />
            </Button>
          )}
        </div>
        {files.data.length > 0 ? (
          <ul className="mb-2 space-y-0.5 text-xs" aria-label="Data files">
            {files.data.slice(0, SHOWN).map((f) => (
              <li key={f.name} className="flex justify-between gap-3">
                <span className="min-w-0 truncate font-mono" title={f.name}>{f.name}</span>
                <span className="shrink-0 tabular-nums text-muted-foreground">{formatBytes(f.bytes)}</span>
              </li>
            ))}
            {files.data.length > SHOWN && (
              <li className="text-muted-foreground">
                and {files.data.length - SHOWN} more ({formatBytes(files.data.slice(SHOWN).reduce((sum, f) => sum + f.bytes, 0))})
              </li>
            )}
          </ul>
        ) : (
          <p className="mb-2 text-xs text-muted-foreground">No data files</p>
        )}
        {files.data.length > 1 && (
          <Field label="Data files" value={`${files.data.length} (${formatBytes(files.data.reduce((sum, file) => sum + file.bytes, 0))})`} />
        )}
        <Field label="Current log" value={files.current ? formatBytes(files.current.bytes) : undefined} />
        <Field label="Board snapshots" value={files.board_config.length || undefined} />
        <Field label="ROOT output" value={files.root.length ? <span className="font-mono break-all">{files.root.map((file) => file.path ?? file.name).join(", ")}</span> : undefined} />
      </CardContent>
    </Card>
  )
}

function LogbookOverviewTab({ detail }: { detail: RunDetail }) {
  const sw = detail.software_versions ?? {}

  return (
    <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-3">
      {/* An empty note has its own tab to be written in; no card for "none". */}
      {detail.notes?.trim() && (
        <Card className="lg:col-span-3">
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-sm">
              <FileText className="h-4 w-4 text-primary" />
              Notes
            </CardTitle>
          </CardHeader>
          <CardContent>
            <MarkdownPreview value={detail.notes ?? ""} compact />
          </CardContent>
        </Card>
      )}

      {/* The run's conditions and times in one card, sized to what it holds;
          its identifier and citation get the card's whole width. */}
      <Card className="lg:col-span-2">
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2 text-sm">
            <Gauge className="h-4 w-4 text-primary" />
            Run conditions
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid gap-x-8 sm:grid-cols-2">
            <div>
              {Object.entries(detail.parameters ?? {}).map(([key, entry]) => (
                <Field key={key} label={entry.label} value={parameterText(entry)} hint={entry.description} />
              ))}
              {Object.keys(detail.parameters ?? {}).length === 0 && (
                <p className="py-1 text-sm text-muted-foreground">No run parameters</p>
              )}
            </div>
            <div>
              <Field label="Started" value={formatTime(detail.start_time)} />
              <Field label="Stopped" value={formatTime(detail.end_time)} />
              <Field label="Started by" value={detail.username ?? undefined} />
              <Field label="Stopped by" value={detail.stopped_by === "server" ? "the server" : detail.stopped_by ?? undefined} />
            </div>
          </div>
          {/* What identifies this run to the outside: its permanent identifier, and a DOI once it has one. */}
          <div className="mt-2 border-t pt-2">
            <RunIdentity key={detail.run_number} detail={detail} />
          </div>
        </CardContent>
      </Card>

      <RunFilesCard detail={detail} />

      <RunRoiHistory detail={detail} className="lg:col-span-3" />

      {/* What the logbook says about this run besides its notes. */}
      {/* Keyed by run: going back or forward between runs must not carry a
          half-written entry (or its run) over to the other run. */}
      <RunLogEntries key={detail.run_number} runNumber={detail.run_number} />

      <Card className="lg:col-span-3">
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2 text-sm">
            <Boxes className="h-4 w-4 text-primary" />
            Acquisition provenance
          </CardTitle>
        </CardHeader>
        <CardContent>
          {/* Each label above its own value: side by side in five narrow
              columns, a long value (the platform string) wrapped and the
              pairs no longer lined up. */}
          <dl className="grid grid-cols-1 gap-x-8 gap-y-3 sm:grid-cols-2 xl:grid-cols-5">
            {([
              ["Mode", sw.acquisition_mode, "'mock': simulated data, not from real boards"],
              ["WebDAQ", sw.webdaq],
              ["CaenDAQ", sw.caendaq ?? undefined],
              ["Python", sw.python],
              ["Platform", sw.platform],
            ] as [string, string | undefined, string?][]).map(([label, value, hint]) => (
              <div key={label} className="min-w-0">
                <dt className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  {label}
                  {hint && <InfoTooltip text={hint} />}
                </dt>
                <dd className={`mt-0.5 break-words font-mono text-xs ${value ? "" : "text-muted-foreground"}`}>
                  {value || "—"}
                </dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>
    </div>
  )
}

// ── Shared run detail ────────────────────────────────────────────────────────

function RunDetailTabs({
  detail,
  onConverted,
  variant = "data",
  onNotesSaved,
  headerAction,
}: {
  detail: RunDetail
  onConverted: () => void
  variant?: "data" | "logbook"
  onNotesSaved?: (notes: string) => void
  headerAction?: React.ReactNode
}) {
  if (variant === "logbook") {
    return (
      <div className="space-y-5">
        <LogbookRunHeader detail={detail} action={headerAction} />

        <Tabs defaultValue="overview">
          <TabsList className="grid h-auto w-full grid-cols-3 gap-1 rounded-xl p-1 sm:grid-cols-7">
            <TabsTrigger value="overview">Overview</TabsTrigger>
            <TabsTrigger value="notes">Notes</TabsTrigger>
            <TabsTrigger value="current">Beam current</TabsTrigger>
            <TabsTrigger value="stats">Stats</TabsTrigger>
            <TabsTrigger value="boards">Boards</TabsTrigger>
            <TabsTrigger value="convert">Convert</TabsTrigger>
            <TabsTrigger value="history">History</TabsTrigger>
          </TabsList>

          <TabsContent value="overview" className="mt-4">
            <LogbookOverviewTab detail={detail} />
          </TabsContent>
          <TabsContent
            value="notes"
            forceMount
            className="mt-4 data-[state=inactive]:hidden"
          >
            <RunNotesEditor
              key={detail.run_number}
              runNumber={detail.run_number}
              notes={detail.notes}
              onSaved={onNotesSaved ?? (() => undefined)}
            />
          </TabsContent>
          <TabsContent value="current" className="mt-4">
            <CurrentTab runNumber={detail.run_number} />
          </TabsContent>
          <TabsContent value="stats" className="mt-4">
            <StatsTab runNumber={detail.run_number} />
          </TabsContent>
          <TabsContent value="boards" className="mt-4">
            <BoardsTab detail={detail} />
          </TabsContent>
          <TabsContent value="convert" className="mt-4">
            <ConvertTab detail={detail} onConverted={onConverted} />
          </TabsContent>
          {/* Who started and stopped it, who edited it (the audit trail). */}
          <TabsContent value="history" className="mt-4">
            <RunHistory runNumber={detail.run_number} />
          </TabsContent>
        </Tabs>
      </div>
    )
  }

  return (
    <>
      <div className="flex items-center gap-2 mb-4 flex-wrap">
        <h2 className="text-lg font-semibold">Run {detail.run_number}</h2>
        <RunBadges detail={detail} />
        {!detail.complete && <StatusBadge state="running" label="In progress" />}
      </div>

      <Tabs defaultValue="overview">
        <TabsList className="grid w-full max-w-3xl grid-cols-6">
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="current">Beam current</TabsTrigger>
          <TabsTrigger value="stats">Stats</TabsTrigger>
          <TabsTrigger value="boards">Boards</TabsTrigger>
          <TabsTrigger value="convert">Convert</TabsTrigger>
          <TabsTrigger value="history">History</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" className="mt-4">
          <OverviewTab detail={detail} />
        </TabsContent>
        <TabsContent value="current" className="mt-4">
          <CurrentTab runNumber={detail.run_number} />
        </TabsContent>
        <TabsContent value="stats" className="mt-4">
          <StatsTab runNumber={detail.run_number} />
        </TabsContent>
        <TabsContent value="boards" className="mt-4">
          <BoardsTab detail={detail} />
        </TabsContent>
        <TabsContent value="convert" className="mt-4">
          <ConvertTab detail={detail} onConverted={onConverted} />
        </TabsContent>
        <TabsContent value="history" className="mt-4">
          <RunHistory runNumber={detail.run_number} />
        </TabsContent>
      </Tabs>
    </>
  )
}

/**
 * Detail view used by a logbook entry route, with the run's fields, plots and
 * provenance controls.
 */
export function RunDetailView({ runNumber }: { runNumber: number }) {
  const [detail, setDetail] = useState<RunDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const loadDetail = useCallback(async () => {
    setLoading(true)
    try {
      setDetail(await getRunDetail(runNumber))
      setError(null)
    } catch (requestError) {
      const status = (requestError as { response?: { status?: number } })?.response?.status
      setDetail(null)
      setError(
        status === 404
          ? `Run ${runNumber} is not in the logbook.`
          : `Run ${runNumber} did not load.`,
      )
    } finally {
      setLoading(false)
    }
  }, [runNumber])

  useEffect(() => { loadDetail() }, [loadDetail])

  if (loading && !detail) {
    return (
      <div className="flex items-center justify-center py-16 text-muted-foreground">
        <ReloadIcon className="mr-2 h-4 w-4 animate-spin" /> Loading run…
      </div>
    )
  }

  if (error || !detail) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Run not found</AlertTitle>
        <AlertDescription>{error ?? `Run ${runNumber} did not load.`}</AlertDescription>
      </Alert>
    )
  }

  const handleNotesSaved = (notes: string) => {
    setDetail((current) => current ? { ...current, notes } : current)
  }

  return (
    <RunDetailTabs
      detail={detail}
      onConverted={loadDetail}
      variant="logbook"
      onNotesSaved={handleNotesSaved}
      headerAction={
        <div className="flex flex-wrap gap-2 self-start">
          <RunExportButton runNumber={detail.run_number} />
          <Button
            variant="outline"
            size="sm"
            onClick={loadDetail}
            disabled={loading}
          >
            {loading && <ReloadIcon className="mr-2 h-4 w-4 animate-spin" />}
            Refresh
          </Button>
        </div>
      }
    />
  )
}

// ── Page ─────────────────────────────────────────────────────────────────────

export default function DataDashboard() {
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [selected, setSelected] = useState<number | null>(null)
  const [detail, setDetail] = useState<RunDetail | null>(null)
  const [loadingRuns, setLoadingRuns] = useState(true)
  const [loadingDetail, setLoadingDetail] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [search, setSearch] = useState("")
  const { toast } = useToast()

  const loadRuns = useCallback(async () => {
    setLoadingRuns(true)
    try {
      const response = await getRuns()
      setRuns(response.runs)
      setError(null)
      // Land on the newest run that actually has something to look at.
      setSelected(prev => prev ?? (response.runs.find(r => r.has_data) ?? response.runs[0])?.run_number ?? null)
    } catch {
      setError("The runs did not load.")
    } finally {
      setLoadingRuns(false)
    }
  }, [])

  useEffect(() => { loadRuns() }, [loadRuns])

  useEffect(() => {
    if (selected === null) { setDetail(null); return }
    let cancelled = false
    setLoadingDetail(true)
    getRunDetail(selected)
      .then(d => { if (!cancelled) setDetail(d) })
      .catch(() => {
        if (!cancelled) toast({
          title: `Run ${selected} did not load`, variant: "destructive",
        })
      })
      .finally(() => { if (!cancelled) setLoadingDetail(false) })
    return () => { cancelled = true }
  }, [selected, toast])

  const visibleRuns = useMemo(() => {
    if (!search.trim()) return runs
    const q = search.toLowerCase()
    return runs.filter(r =>
      String(r.run_number).includes(q) ||
      (r.run_type ?? "").toLowerCase().includes(q) ||
      (r.target_name ?? "").toLowerCase().includes(q) ||
      (r.notes ?? "").toLowerCase().includes(q) ||
      r.flag.toLowerCase().includes(q))
  }, [runs, search])

  if (loadingRuns && runs.length === 0) {
    return (
      <div className="flex items-center justify-center py-16 text-muted-foreground">
        <ReloadIcon className="mr-2 h-4 w-4 animate-spin" /> Loading runs…
      </div>
    )
  }

  if (error) {
    return <Alert variant="destructive"><AlertTitle>{error}</AlertTitle></Alert>
  }

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h1 className="text-2xl font-bold">Data</h1>

        </div>
        <Button variant="outline" onClick={loadRuns} disabled={loadingRuns}>
          {loadingRuns && <ReloadIcon className="mr-2 h-4 w-4 animate-spin" />} Refresh
        </Button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-[20rem_1fr] gap-6 items-start">
        {/* Run picker */}
        <Card className="lg:sticky lg:top-4">
          <CardHeader className="pb-3">
            <CardTitle>Runs</CardTitle>
            <Input
              value={search}
              onChange={e => setSearch(e.target.value)}
              placeholder="Search"
              className="h-8 text-xs mt-2"
            />
          </CardHeader>
          <CardContent className="p-0">
            <div className="max-h-[32rem] overflow-auto">
              {visibleRuns.length === 0 ? (
                <p className="text-sm text-muted-foreground px-6 pb-4">
                  {runs.length === 0 ? "No runs yet" : "No match"}
                </p>
              ) : visibleRuns.map(run => (
                <button
                  key={run.run_number}
                  onClick={() => setSelected(run.run_number)}
                  className={`w-full text-left px-6 py-2.5 border-b border-border/40 last:border-0 transition-colors ${
                    selected === run.run_number ? "bg-muted" : "hover:bg-muted/50"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-medium">Run {run.run_number}</span>
                    <div className="flex items-center gap-1">
                      {run.has_data && <Badge variant="outline" className="text-xs px-1 py-0">data</Badge>}
                      {run.has_current && <Badge variant="outline" className="text-xs px-1 py-0">I</Badge>}
                      {run.converted && <Badge className="text-xs px-1 py-0">root</Badge>}
                    </div>
                  </div>
                  <div className="text-xs text-muted-foreground truncate">
                    {run.target_name || run.run_type || "—"} · {formatDuration(run.duration_s)}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {formatTime(run.start_time)}
                  </div>
                </button>
              ))}
            </div>
          </CardContent>
        </Card>

        {/* Detail */}
        <div>
          {loadingDetail && !detail ? (
            <div className="flex items-center justify-center py-16 text-muted-foreground">
              <ReloadIcon className="mr-2 h-4 w-4 animate-spin" /> Loading run…
            </div>
          ) : !detail ? (
            <Alert>
              <AlertTitle>Select a run</AlertTitle>
            </Alert>
          ) : (
            <RunDetailTabs detail={detail} onConverted={loadRuns} />
          )}
        </div>
      </div>
    </div>
  )
}
