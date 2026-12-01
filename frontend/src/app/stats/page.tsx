'use client'
import Link from 'next/link'

import { EmptyState, ErrorState } from '@/components/ui/empty-state'
import { useCallback, useEffect, useState } from 'react'
import { AuthGate } from '@/components/auth-gate'
import { Eye, EyeOff, Gauge, Pencil, Pin, PinOff, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { PageHeader } from '@/components/page-header'
import { Layout } from '@/components/dashboard-layout'
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useStatsStore } from '@/store/stats-store'
import {
  getStatsPaths,
  addStatsPath,
  removeStatsPath,
  updateStatsPath,
  getStatsMetricLastValue,
  getStatsMetricSeries,
  getStatsGraphiteConfig,
  getStatsConnection,
  getPinnedMetrics,
  setPinnedMetrics,
} from '@/lib/api'
import {
  formatPinnedValue, formatReadingAuto as formatValue, isPinned, MAX_DECIMALS, pinRequests,
  togglePin, withDecimals, type PinnedMetric, type PinRequest,
} from '@/lib/pinned-metrics'
import { Label } from '@/components/ui/label'
import { useToast } from '@/components/ui/use-toast'
import { MetricBrowser } from '@/components/stats/metric-browser'
import { MetricDetailsDialog } from '@/components/stats/metric-details-dialog'
import { Sparkline } from '@/components/stats/sparkline'
import { connectionLight, metricFailure, sourceName, type MetricConnection } from '@/lib/metric-store'
import { formatTime } from '@/lib/datetime'

// How much history the trend line on each card covers. The minute unit is
// "min", for the built-in store as for Graphite — "-30m" is rejected outright
// ("Invalid offset unit 'm'").
const HISTORY_WINDOW = '-30min'
const VALUE_REFRESH_MS = 5000
const HISTORY_REFRESH_MS = 60000
const CONNECTION_REFRESH_MS = 15000

function StatsPageContent() {
  const { toast } = useToast()
  const { paths, currentValues, setCurrentValue, setPaths } = useStatsStore()
  const [isLoading, setIsLoading] = useState(false)
  const [pathToDelete, setPathToDelete] = useState<string | null>(null)
  const [error, setLocalError] = useState<string | null>(null)
  const [browserOpen, setBrowserOpen] = useState(false)
  const [history, setHistory] = useState<Record<string, (number | null)[]>>({})
  // null while the first check is in flight, so the light can say "checking"
  // instead of claiming the server is down.
  const [connection, setConnection] = useState<MetricConnection | null>(null)
  // A reading that failed because the place the metrics are kept is not
  // answering: said once, calmly, above the cards — not once per card.
  const [readProblem, setReadProblem] = useState<string | null>(null)
  // The metrics this experiment keeps at the top of the page. They are chosen
  // among the ones below, so their names and units are typed once.
  const [pinned, setPinned] = useState<PinnedMetric[]>([])
  // The metric being named: a new one picked in the browser, or an existing one
  // being renamed. Both use the same dialog.
  const [details, setDetails] = useState<
    { mode: 'add' | 'edit'; path: string; name: string; unit: string } | null
  >(null)

  // Where the metrics are kept — WebDAQ's built-in store or a Graphite server —
  // is shown and checked here; it is chosen in Settings.
  const [graphiteHost, setGraphiteHost] = useState('localhost')
  const [graphitePort, setGraphitePort] = useState('80')

  useEffect(() => {
    const loadGraphiteConfig = async () => {
      try {
        const config = await getStatsGraphiteConfig()
        setGraphiteHost(config.graphite_host || 'localhost')
        setGraphitePort(String(config.graphite_port || 80))
      } catch (error) {
        console.error('Failed to load graphite config:', error)
      }
    }
    loadGraphiteConfig()
  }, [])

  // Is it answering? Without this, a server that is down looks exactly like
  // metrics that happen to have no data.
  useEffect(() => {
    const check = async () => {
      try {
        const status = await getStatsConnection()
        setConnection(status)
        if (status.reachable) setReadProblem(null)
      } catch {
        setConnection((previous) => ({ ...(previous ?? {}), reachable: false, error: 'The DAQ server did not answer.' }))
      }
    }
    check()
    const interval = setInterval(check, CONNECTION_REFRESH_MS)
    return () => clearInterval(interval)
  }, [graphiteHost, graphitePort])

  const reloadPaths = useCallback(async () => {
    const data = await getStatsPaths()
    setPaths(data || [])
    // Read together with the metrics: a pinned card's name and unit are its
    // metric's, and removing a metric removes its pin. A server from before
    // pinning has no such list; the page is then simply without the row.
    try {
      setPinned((await getPinnedMetrics()) || [])
    } catch {
      setPinned([])
    }
    return data || []
  }, [setPaths])

  useEffect(() => {
    const loadPaths = async () => {
      try {
        setIsLoading(true)
        await reloadPaths()
        setLocalError(null)
      } catch (err) {
        setLocalError(err instanceof Error ? err.message : 'Failed to load paths')
      } finally {
        setIsLoading(false)
      }
    }
    loadPaths()
  }, [reloadPaths])

  // Latest reading of every enabled metric.
  useEffect(() => {
    const refreshValues = async () => {
      for (const path of paths.filter(p => p.enabled)) {
        try {
          const data = await getStatsMetricLastValue(path.path)
          if (data && data.value !== undefined) {
            setCurrentValue(path.path, data.value, data.timestamp)
          }
        } catch (err) {
          console.error(`Failed to fetch value for ${path.path}:`, err)
        }
      }
    }
    if (paths.length === 0) return
    refreshValues()
    const interval = setInterval(refreshValues, VALUE_REFRESH_MS)
    return () => clearInterval(interval)
  }, [paths, setCurrentValue])

  // History for the trend lines. Far more data per request than the readings,
  // so it refreshes on its own, slower schedule.
  useEffect(() => {
    const refreshHistory = async () => {
      for (const path of paths.filter(p => p.enabled)) {
        try {
          const series = await getStatsMetricSeries(path.path, HISTORY_WINDOW)
          setHistory(prev => ({
            ...prev,
            [path.path]: Array.isArray(series) ? series.map(point => point?.[1] ?? null) : [],
          }))
        } catch (err) {
          setHistory(prev => ({ ...prev, [path.path]: [] }))
          const problem = metricFailure(err)
          if (problem) setReadProblem(problem)
        }
      }
    }
    if (paths.length === 0) return
    refreshHistory()
    const interval = setInterval(refreshHistory, HISTORY_REFRESH_MS)
    return () => clearInterval(interval)
  }, [paths])

  const handleAddPath = async (path: string, alias: string, unit: string) => {
    try {
      setIsLoading(true)
      await addStatsPath(path, alias || path, unit)
      await reloadPaths()
      setLocalError(null)
      toast({ title: 'Metric added', description: unit ? `${alias} [${unit}]` : alias })
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : 'Failed to add path')
    } finally {
      setIsLoading(false)
    }
  }

  const handleEditPath = async (path: string, alias: string, unit: string) => {
    try {
      setIsLoading(true)
      await updateStatsPath(path, alias, undefined, unit)
      await reloadPaths()
      setLocalError(null)
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : 'Failed to update the metric')
    } finally {
      setIsLoading(false)
    }
  }

  const handleDeletePath = async (path: string) => {
    try {
      setIsLoading(true)
      await removeStatsPath(path)
      await reloadPaths()
      setPathToDelete(null)
      setLocalError(null)
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : 'Failed to delete path')
    } finally {
      setIsLoading(false)
    }
  }

  const handleTogglePath = async (path: string, currentEnabled: boolean) => {
    try {
      setIsLoading(true)
      await updateStatsPath(path, undefined, !currentEnabled)
      await reloadPaths()
      setLocalError(null)
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : 'Failed to update path')
    } finally {
      setIsLoading(false)
    }
  }

  const savePinned = async (next: PinRequest[]) => {
    try {
      setPinned((await setPinnedMetrics(next)) || [])
      setLocalError(null)
    } catch (err: any) {
      // The server's own sentence where it gave one (a metric removed meanwhile).
      setLocalError(err?.response?.data?.error
        || (err instanceof Error ? err.message : 'Failed to save the pinned metrics'))
    }
  }

  const handleTogglePin = (path: string) => {
    const next = togglePin(pinRequests(pinned), path)
    if (typeof next === 'string') {
      toast({ title: 'Not pinned', description: next, variant: 'destructive' })
      return
    }
    void savePinned(next)
  }

  const handleRefreshValues = async () => {
    try {
      setIsLoading(true)
      for (const path of paths.filter(p => p.enabled)) {
        try {
          const data = await getStatsMetricLastValue(path.path)
          if (data && data.value !== undefined) {
            setCurrentValue(path.path, data.value, data.timestamp)
          }
        } catch (err) {
          console.error(`Failed to fetch value for ${path.path}:`, err)
        }
      }
      setLocalError(null)
    } finally {
      setIsLoading(false)
    }
  }

  const enabledCount = paths.filter(p => p.enabled).length
  const light = connectionLight(connection, graphiteHost, graphitePort)
  const builtin = connection?.backend === 'builtin'
  const source = sourceName(connection, graphiteHost, graphitePort)

  return (
    <Layout>
      <div className="space-y-6">
        {/* Header — what the page is, and the two things you do here */}
        <PageHeader
          title="Stats"
          description={
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
              {/* The light: green while the place the metrics are kept answers
                  (WebDAQ's own store, or the Graphite server), red when it
                  does not, grey until the first check comes back. */}
              <span
                className={`inline-block h-2.5 w-2.5 shrink-0 rounded-full ${
                  light.state === 'checking'
                    ? 'bg-muted-foreground/40'
                    : light.state === 'ok'
                      ? 'bg-success'
                      : 'bg-destructive animate-pulse'
                }`}
                title={light.title}
              />
              <span>{light.text}</span>
              {paths.length > 0 && (
                <span>
                  · {enabledCount} of {paths.length} metric{paths.length === 1 ? '' : 's'} shown
                </span>
              )}
            </span>
          }
          actions={<>
            <Button onClick={handleRefreshValues} disabled={isLoading} variant="outline" size="sm">
              <RefreshCw className={`mr-2 h-4 w-4 ${isLoading ? 'animate-spin' : ''}`} />
              Refresh
            </Button>
            <Button onClick={() => setBrowserOpen(true)} size="sm">
              <Plus className="mr-2 h-4 w-4" />
              Add metric
            </Button>
          </>}
        />

        {error && (
          <ErrorState
            title="Something went wrong"
            action={
              <Button onClick={() => setLocalError(null)} variant="ghost" size="sm">
                Dismiss
              </Button>
            }
          >
            {error}
          </ErrorState>
        )}

        {/* The metrics are chosen but the place they are kept is not
            answering: one calm line. The cards below keep their last readings. */}
        {paths.length > 0 && connection && !connection.reachable && (
          <p role="status" className="rounded-md border border-warning/50 bg-warning/10 px-3 py-2 text-sm">
            {builtin
              ? (connection.error || 'The built-in store cannot be read.')
              : `The metric server (${source}) is not answering${readProblem && !/not answering/i.test(readProblem) ? `: ${readProblem}` : '.'}`}
            {' '}The values below are the last ones read.{' '}
            <Link href="/settings?view=monitoring" className="underline underline-offset-2">Settings → Monitoring</Link>
          </p>
        )}

        {/* Metrics — the reason for the page, so they come first */}
        {/* With nothing answering there is nothing to browse: say so and
            point to where it is set. The header has the one "Add metric"
            button; the empty state does not repeat it. */}
        {paths.length === 0 && connection && !connection.reachable ? (
          <EmptyState
            icon={Gauge}
            title={builtin ? 'The built-in store cannot be read' : 'The metric server is not answering'}
            action={
              <Button asChild size="sm" variant="outline">
                <Link href="/settings?view=monitoring">Settings → Monitoring</Link>
              </Button>
            }
          >
            {builtin
              ? (connection.error || 'WebDAQ keeps the metrics in a file of this experiment, and cannot read it.')
              : <>No answer from the Graphite server at {source}
                  {connection.error && !/^no answer/i.test(connection.error) ? ` (${connection.error})` : ''}. Check the
                  address, or whether the server is up. If the laboratory has no Graphite server, choose
                  &quot;Built-in&quot; there: WebDAQ then keeps the metrics itself.</>}
          </EmptyState>
        ) : paths.length === 0 ? (
          <EmptyState icon={Gauge} title="No metrics yet">
            {builtin
              ? <>Use Add metric above to pick the values to watch among the ones WebDAQ is receiving: the
                  counting rates of a run, the beam current, and anything your own scripts send.</>
              : <>Use Add metric above to browse what Graphite is collecting and pick
                  the ones to watch.</>}
          </EmptyState>
        ) : (<>
          {/* Pinned — what this experiment wants to see first. Which metrics
              those are is its own choice; none are built in. */}
          {pinned.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              Nothing is pinned. Use the <Pin className="inline h-3.5 w-3.5 align-text-bottom" aria-label="pin" /> on
              a metric below to keep it in a larger card at the top of this page.
            </p>
          ) : (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {pinned.map((pin) => {
                const reading = currentValues[pin.path]
                const value = pin.enabled && reading?.value !== undefined ? reading.value : null
                return (
                  <Card key={pin.path} className={pin.enabled ? 'min-w-0' : 'min-w-0 opacity-60'}>
                    <CardHeader className="flex flex-row items-start justify-between gap-2 space-y-0 pb-2">
                      <div className="min-w-0">
                        <CardTitle className="truncate text-base font-semibold" title={pin.label}>
                          {pin.label}
                        </CardTitle>
                        <p className="truncate text-xs text-muted-foreground" title={pin.path}>
                          {pin.path}
                        </p>
                      </div>
                      <div className="flex shrink-0 items-center gap-1">
                        <select
                          aria-label={`Decimals shown for ${pin.label}`}
                          title="Decimals shown"
                          className="h-7 rounded-md border border-input bg-background px-1 text-xs text-muted-foreground"
                          value={pin.decimals === null ? 'auto' : String(pin.decimals)}
                          onChange={(e) => void savePinned(withDecimals(pinRequests(pinned), pin.path, e.target.value))}
                        >
                          <option value="auto">auto</option>
                          {Array.from({ length: MAX_DECIMALS + 1 }, (_, n) => (
                            <option key={n} value={String(n)}>{n === 0 ? 'no decimals' : `${n} decimal${n === 1 ? '' : 's'}`}</option>
                          ))}
                        </select>
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-7 w-7 p-0"
                          onClick={() => handleTogglePin(pin.path)}
                          title="Unpin"
                          aria-label={`Unpin ${pin.label}`}
                        >
                          <PinOff className="h-3.5 w-3.5 text-muted-foreground" />
                        </Button>
                      </div>
                    </CardHeader>
                    <CardContent>
                      <div className="flex items-baseline gap-2">
                        <span className="text-4xl font-bold tabular-nums">
                          {pin.enabled ? formatPinnedValue(value === null ? null : Number(value), pin.decimals) : 'Off'}
                        </span>
                        {pin.unit && <span className="text-base text-muted-foreground">{pin.unit}</span>}
                      </div>
                      <p className="text-xs text-muted-foreground">
                        {!pin.enabled
                          ? 'This metric is switched off below'
                          : reading?.timestamp
                            ? formatTime(reading.timestamp as string)
                            : 'No data in the last readings'}
                      </p>
                      {pin.enabled && (
                        <div className="mt-2 border-t pt-2">
                          <Sparkline values={history[pin.path] ?? []} height={56} />
                        </div>
                      )}
                    </CardContent>
                  </Card>
                )
              })}
            </div>
          )}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {paths.map((path) => {
              const reading = currentValues[path.path]
              const value = reading?.value
              const hasValue = path.enabled && value !== undefined && value !== null
              return (
                <Card key={path.path} className={path.enabled ? 'min-w-0' : 'min-w-0 opacity-60'}>
                  <CardHeader className="flex flex-row items-start justify-between gap-2 space-y-0 pb-2">
                    <div className="min-w-0">
                      <CardTitle className="truncate text-sm font-semibold" title={path.alias}>
                        {path.alias}
                      </CardTitle>
                      <p className="truncate text-xs text-muted-foreground" title={path.path}>
                        {path.path}
                      </p>
                    </div>
                    <div className="flex shrink-0">
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0"
                        onClick={() => handleTogglePin(path.path)}
                        disabled={isLoading}
                        title={isPinned(pinned, path.path) ? 'Unpin from the top of the page' : 'Pin to the top of the page'}
                        aria-pressed={isPinned(pinned, path.path)}
                      >
                        <Pin className={`h-3.5 w-3.5 ${isPinned(pinned, path.path) ? 'text-primary' : 'text-muted-foreground'}`} />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0"
                        onClick={() => setDetails({
                          mode: 'edit',
                          path: path.path,
                          name: path.alias,
                          unit: path.unit ?? '',
                        })}
                        disabled={isLoading}
                        title="Rename or set the unit"
                      >
                        <Pencil className="h-3.5 w-3.5 text-muted-foreground" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0"
                        onClick={() => handleTogglePath(path.path, path.enabled)}
                        disabled={isLoading}
                        title={path.enabled ? 'Stop reading this metric' : 'Read this metric again'}
                      >
                        {path.enabled
                          ? <Eye className="h-3.5 w-3.5 text-success" />
                          : <EyeOff className="h-3.5 w-3.5 text-muted-foreground" />}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0"
                        onClick={() => setPathToDelete(path.path)}
                        disabled={isLoading}
                        title="Remove"
                      >
                        <Trash2 className="h-3.5 w-3.5 text-destructive" />
                      </Button>
                    </div>
                  </CardHeader>
                  <CardContent>
                    <div className="flex items-baseline gap-1.5">
                      <span className="text-2xl font-bold">
                        {hasValue ? formatValue(Number(value)) : (path.enabled ? 'N/A' : 'Off')}
                      </span>
                      {hasValue && path.unit && (
                        <span className="text-sm text-muted-foreground">{path.unit}</span>
                      )}
                    </div>
                    <p className="text-xs text-muted-foreground">
                      {path.enabled && reading?.timestamp
                        ? formatTime(reading.timestamp as string)
                        : path.enabled ? 'No data in the last readings' : 'Disabled'}
                    </p>
                    {path.enabled && (
                      <div className="mt-2 border-t pt-2">
                        <Sparkline values={history[path.path] ?? []} />
                      </div>
                    )}
                  </CardContent>
                </Card>
              )
            })}
          </div>
        </>)}

        {/* The server itself is set up in Settings → Monitoring. */}
        <p className="text-xs text-muted-foreground">
          {builtin
            ? <>The metrics are kept by WebDAQ (built-in store) —{' '}</>
            : <>Graphite server <span className="font-mono">{graphiteHost}:{graphitePort}</span> —{' '}</>}
          <Link href="/settings?view=monitoring" className="underline underline-offset-2 hover:text-foreground">change it in Settings</Link>.
        </p>

        <MetricBrowser
          open={browserOpen}
          onOpenChange={setBrowserOpen}
          existing={paths.map(p => p.path)}
          onSelect={(path, leafName) => {
            // Picking the metric is only half of it: name and unit come next,
            // because both end up in the run's stats.csv.
            setBrowserOpen(false)
            setDetails({ mode: 'add', path, name: leafName, unit: '' })
          }}
        />

        {details && (
          <MetricDetailsDialog
            open={!!details}
            onOpenChange={(open) => !open && setDetails(null)}
            mode={details.mode}
            path={details.path}
            initialName={details.name}
            initialUnit={details.unit}
            onSubmit={(name, unit) => {
              const { mode, path } = details
              setDetails(null)
              if (mode === 'add') handleAddPath(path, name, unit)
              else handleEditPath(path, name, unit)
            }}
          />
        )}

        <ConfirmAction
          open={!!pathToDelete}
          onOpenChange={(open) => !open && setPathToDelete(null)}
          title="Remove this metric?"
          description={
            <p>
              It disappears from this page. The data itself is kept, so you can add it
              back at any time.
            </p>
          }
          confirmLabel="Remove metric"
          onConfirm={() => { if (pathToDelete) void handleDeletePath(pathToDelete) }}
        />
      </div>
    </Layout>
  )
}

// The sign-in check (and the QueryClient) is AuthGate's: this page's own
// polling starts only once a token is known.
export default function StatsPage() {
  return (
    <AuthGate>
      <StatsPageContent />
    </AuthGate>
  )
}
