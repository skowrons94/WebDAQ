'use client'

import { useAccount } from '@/hooks/use-account'
import { useCallback, useEffect, useState } from 'react'
import {
  ArrowDownToLine,
  ArrowUpToLine,
  Columns2,
  MoreHorizontal,
  PanelLeft,
  RefreshCw,
  Zap,
} from 'lucide-react'

import CurrentGraph from '@/components/current-graph'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useToast } from '@/components/ui/use-toast'
import {
  getAccumulatedCharge,
  getConnectedCurrent,
  getDataCurrent,
  getRunMetadataAll,
  getRunStartCurrent,
  getTotalAccumulatedCharge,
  resetTotalAccumulatedCharge,
} from '@/lib/api'
import { formatCharge } from '@/lib/format-charge'
import { getCurrentMonitors, type CurrentMonitor } from '@/lib/api'
import { formatMonitorReading, monitorStatus } from '@/lib/current-monitors'
import { StatusBadge } from '@/components/ui/status-badge'
import { signed } from '@/lib/run-rows'
import { RUNS_CHANGED } from '@/components/recent-runs'
import { useRunStatus } from '@/hooks/use-run-status'
import type { BeamPanelPlacement } from '@/store/visualization-settings-store'

const PLACEMENT_OPTIONS = [
  { value: 'beside-controls' as const, label: 'Next to run controls', Icon: Columns2 },
  { value: 'top' as const, label: 'Top of overview', Icon: ArrowUpToLine },
  { value: 'status' as const, label: 'Next to system status', Icon: PanelLeft },
  { value: 'below-status' as const, label: 'Below system status', Icon: ArrowDownToLine },
]

interface BeamControlPanelProps {
  placement: BeamPanelPlacement
  onPlacementChange: (placement: BeamPanelPlacement) => void
}

export function BeamControlPanel({
  placement,
  onPlacementChange,
}: BeamControlPanelProps) {
  const isRunning = useRunStatus((state) => state.isRunning)
  const viewer = useAccount().role === 'viewer'
  const runNumber = useRunStatus((state) => state.runNumber)
  const startTime = useRunStatus((state) => state.startTime)
  const unsavedRun = useRunStatus((state) => state.unsavedRun)
  const [beamCurrent, setBeamCurrent] = useState(0)
  const [runCharge, setRunCharge] = useState(0)
  const [totalCharge, setTotalCharge] = useState(0)
  // No module connected: no reading, so no "0.00 µA" or "0.00 µC".
  const [connected, setConnected] = useState(true)
  // The current at the start of the running run, from the server (the run's
  // current log, or the reading taken when it started). It used to be the
  // first reading this page saw, so every reload or other device moved it.
  const [startCurrent, setStartCurrent] = useState<number | null>(null)
  // Stopped: the last run as its record says (number and stored charge). The
  // live accumulator reads 0 after a server restart, and "next run − 1" named
  // run 6 when the last run was an unfinished run 7.
  const [lastRecord, setLastRecord] = useState<{ number: number; charge: number | null; ended: boolean } | null>(null)
  const { toast } = useToast()
  // Reset total charge lives here, in this card's menu, beside the total it
  // zeroes: it used to sit right under Stop run.
  const [confirmReset, setConfirmReset] = useState(false)

  const resetTotal = async () => {
    try {
      await resetTotalAccumulatedCharge()
      setTotalCharge(0)
      toast({ title: 'Lifetime charge reset' })
    } catch (error) {
      console.error('Failed to reset total accumulated charge:', error)
      toast({ title: 'Lifetime charge not reset', variant: 'destructive' })
    }
  }

  const updateBeamTelemetry = useCallback(async () => {
    try {
      const [current, accumulated, total, isConnected] = await Promise.all([
        getDataCurrent(),
        getAccumulatedCharge(),
        getTotalAccumulatedCharge(),
        getConnectedCurrent().catch(() => true),
      ])
      setConnected(isConnected !== false)
      setBeamCurrent(Number(current) || 0)
      setRunCharge(Number(accumulated) || 0)
      setTotalCharge(Number(total) || 0)
    } catch (error) {
      console.error('Failed to update beam telemetry:', error)
    }
  }, [])

  useEffect(() => {
    updateBeamTelemetry()
    const interval = setInterval(updateBeamTelemetry, 1000)
    return () => clearInterval(interval)
  }, [updateBeamTelemetry])

  // The other current monitors (collimators, slits), read every few seconds.
  const [monitors, setMonitors] = useState<CurrentMonitor[]>([])
  useEffect(() => {
    let active = true
    const load = () => getCurrentMonitors().then((r) => { if (active) setMonitors(r.monitors) }).catch(() => {})
    load()
    const id = setInterval(load, 3000)
    return () => { active = false; clearInterval(id) }
  }, [])
  const chargeMonitor = monitors.find((m) => m.is_charge_source)
  const otherMonitors = monitors.filter((m) => !m.is_charge_source)

  // The run's starting current: asked once per run, and again every few
  // seconds until the server knows it (the current log's first line is
  // written a moment after the start).
  useEffect(() => {
    setStartCurrent(null)
    if (!isRunning) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const ask = () => getRunStartCurrent()
      .then((r) => {
        if (!active) return
        if (r && typeof r.current === 'number' && Number.isFinite(r.current)) setStartCurrent(r.current)
        else timer = setTimeout(ask, 5000)
      })
      .catch(() => { if (active) timer = setTimeout(ask, 5000) })
    ask()
    return () => { active = false; if (timer) clearTimeout(timer) }
  }, [isRunning, runNumber, startTime])

  // The last run's record, read when the run state or number changes and
  // when a page says the run list changed (a Stop writes the charge).
  useEffect(() => {
    if (isRunning) return
    let active = true
    const load = () => getRunMetadataAll()
      .then((res) => {
        if (!active) return
        const rows: { run_number: number; end_time?: string | null; accumulated_charge?: number | null }[] =
          Array.isArray(res.data) ? res.data : []
        const last = rows.reduce<(typeof rows)[number] | null>(
          (best, r) => (best === null || r.run_number > best.run_number ? r : best), null)
        setLastRecord(last
          ? {
              number: last.run_number,
              charge: typeof last.accumulated_charge === 'number' ? last.accumulated_charge : null,
              ended: Boolean(last.end_time),
            }
          : null)
      })
      .catch(() => { /* keep what is shown */ })
    load()
    // The charge is stored as the run stops: read again a moment later.
    const later = setTimeout(load, 3000)
    window.addEventListener(RUNS_CHANGED, load)
    return () => {
      active = false
      clearTimeout(later)
      window.removeEventListener(RUNS_CHANGED, load)
    }
  }, [isRunning, runNumber])

  // A run just stopped here without saving has no record: its charge is the
  // live accumulator's, until the server restarts.
  const unsavedJustNow = !isRunning && unsavedRun !== null && unsavedRun === runNumber
  const beamCurrentChange = startCurrent === null ? null : beamCurrent - startCurrent

  const summary = (
    // Flowing, not four fixed columns: in a narrow slot a quarter of the card
    // broke "Run 11 charge, completed" and "3.281 mC" over two lines; now a
    // block that does not fit moves under the others whole.
    <div className="flex flex-wrap gap-x-8 gap-y-3 rounded-md bg-muted/35 p-3 [&>div]:whitespace-nowrap">
      <div>
        <p className="text-xs font-medium text-muted-foreground">
          {otherMonitors.length && chargeMonitor ? `${chargeMonitor.label}, live` : 'Beam current, live'}
        </p>
        <p className="mt-1 text-3xl font-bold tabular-nums">{connected ? `${signed(beamCurrent, 2, false)} µA` : '—'}</p>
        {isRunning && connected && (
          <p className="mt-1 text-xs text-muted-foreground">
            {beamCurrentChange !== null
              ? `${signed(beamCurrentChange, 2)} µA since the run started`
              : 'Current at the run start not known yet'}
          </p>
        )}
      </div>
      <div>
        <p className="flex items-center gap-1 text-xs text-muted-foreground">
          <Zap className="h-3.5 w-3.5" />
          {/* Charge of one run, named by its number: not the lifetime total. */}
          {isRunning
            ? (runNumber !== null ? `Run ${runNumber} charge` : 'Run charge')
            : unsavedJustNow
              ? `Run ${unsavedRun} charge, not saved`
              : lastRecord !== null ? `Run ${lastRecord.number} charge, completed` : 'Last run charge'}
        </p>
        <p className="mt-1 text-3xl font-bold tabular-nums">
          {isRunning || unsavedJustNow
            ? (connected ? formatCharge(runCharge) : '—')
            : lastRecord !== null && lastRecord.charge !== null ? formatCharge(lastRecord.charge) : '—'}
        </p>
        {!isRunning && !unsavedJustNow && lastRecord !== null && !lastRecord.ended && (
          <p className="mt-1 text-xs font-medium text-warning">Never stopped properly</p>
        )}
      </div>
      <div>
        <p className="text-xs text-muted-foreground">Lifetime charge</p>
        <p className="mt-1 text-lg font-semibold tabular-nums">{formatCharge(totalCharge)}</p>
        <p className="mt-1 text-xs text-muted-foreground">Since the last reset</p>
      </div>
      {otherMonitors.length > 0 && (
        // A line of its own, and allowed to wrap: the blocks above stay whole
        // (nowrap), this one would push the page sideways on a phone.
        <div className="min-w-0 basis-full !whitespace-normal">
          <p className="text-xs text-muted-foreground">Other currents</p>
          {/* A TetrAMM's four channels wrap on a phone rather than scroll. */}
          <dl className="mt-1 grid min-w-0 grid-cols-[auto_auto_minmax(0,1fr)] items-center gap-x-3 gap-y-1 text-sm">
            {otherMonitors.map((m) => (
              <div key={m.id} className="contents">
                <dt className="text-muted-foreground">{m.label}</dt>
                <dd><StatusBadge size="sm" state={monitorStatus(m).state} label={monitorStatus(m).label} /></dd>
                {/* One piece per channel, each kept whole: a phone wraps between them. */}
                <dd className="flex min-w-0 flex-wrap gap-x-2 font-mono tabular-nums">
                  {formatMonitorReading(m).split(' · ').map((piece, i) => (
                    <span key={i} className="whitespace-nowrap">{piece}</span>
                  ))}
                </dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </div>
  )

  const headerActions = (
    <div className="flex items-center">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="outline" size="icon" aria-label="Beam control options" title="Options">
            <MoreHorizontal className="h-4 w-4" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-56">
          <DropdownMenuLabel>Beam control position</DropdownMenuLabel>
          <DropdownMenuRadioGroup
            value={placement}
            onValueChange={(value) => onPlacementChange(value as BeamPanelPlacement)}
          >
            {PLACEMENT_OPTIONS.map(({ value, label, Icon }) => (
              <DropdownMenuRadioItem key={value} value={value}>
                <Icon className="mr-2 h-4 w-4 text-muted-foreground" />
                {label}
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
          {!viewer && <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Maintenance</DropdownMenuLabel>
            <DropdownMenuItem onSelect={() => setConfirmReset(true)} className="text-destructive focus:text-destructive">
              <RefreshCw className="mr-2 h-4 w-4" />
              Reset lifetime total…
            </DropdownMenuItem>
          </>}
        </DropdownMenuContent>
      </DropdownMenu>
      <ConfirmAction
        open={confirmReset}
        onOpenChange={setConfirmReset}
        title="Reset the lifetime charge total?"
        description={
          <p>
            It cannot be recovered. The run charge stays.
          </p>
        }
        confirmLabel="Reset"
        onConfirm={resetTotal}
      >
        <p className="rounded-md border bg-muted/40 px-3 py-2 text-sm">
          Total now: <span className="font-semibold tabular-nums">{formatCharge(totalCharge)}</span>
        </p>
      </ConfirmAction>
    </div>
  )

  return (
    <CurrentGraph
      title="Beam control"
      description={null}
      summary={summary}
      headerActions={headerActions}
      compact
      className="h-full"
      fillHeight={placement === 'status'}
      // Beside the run controls the row is as tall as the controls column:
      // the chart takes that height instead of leaving the card empty below it.
      grow={placement === 'beside-controls'}
    />
  )
}
