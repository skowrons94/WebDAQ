'use client'

/**
 * Monitoring, in one place: where the rates and trends are kept (DAQ rates,
 * beam current, monitored values — everything the Stats page, the alerts and
 * the run records read) and the Grafana whose alert rules the Alerts page
 * manages.
 *
 * The rates and trends are kept by WebDAQ itself (the built-in store, what a
 * new experiment gets: nothing to install) or on a Graphite server, for the
 * laboratories that have one. "Detect" looks for Graphite and Grafana on the
 * hosts WebDAQ knows about, so nobody has to guess a port.
 */

import { useEffect, useState } from 'react'
import { CheckCircle, Database, Loader2, Plug, Radar, Server, XCircle } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { StatusBadge } from '@/components/ui/status-badge'
import { useToast } from '@/components/ui/use-toast'
import { useRunStatus } from '@/hooks/use-run-status'
import {
  detectMonitoringServers, getCurrentGraphiteConfig, getGrafanaSettings, getMonitoringStatus,
  getStatsGraphiteConfig, saveMetricSettings, setGrafanaSettings, testGrafanaConnection,
  type CurrentGraphiteTarget, type DetectedGrafana, type DetectedGraphite,
  type MetricListenerStatus, type MonitoringDetection, type MonitoringStatus,
} from '@/lib/api'
import {
  daysText, DEFAULT_RETENTION, DEFAULT_RETENTION_LIMITS, estimateStoreBytes, formatBytes,
  retentionProblem, type MetricBackend, type Retention, type RetentionLimits,
} from '@/lib/metric-store'

// Remembered per browser: the note about where the beam current used to go
// is news once, not on every visit.
const LEGACY_NOTE_KEY = 'webdaq.monitoring.legacyCurrentNoteDismissed'

/**
 * Grafana answers /api/health without a login, so "reachable" alone said
 * nothing about the Alerts page: the server also asks for the alert rules,
 * and a 401/403 there means a service-account token is missing or refused.
 */
function grafanaBadge(g: MonitoringStatus['grafana'] | undefined) {
  if (!g) return <StatusBadge state="unknown" label="Grafana: checking" />
  if (!g.reachable) return <StatusBadge state="error" label="Grafana: no answer" />
  if (g.rules_status === 401 || g.rules_status === 403) {
    return <StatusBadge state="warning" label={g.has_token ? 'Grafana: token refused' : 'Grafana: needs a token'}
                        title="Grafana answers, but will not list the alert rules without a valid service-account token" />
  }
  return <StatusBadge state="ready" label="Grafana: reachable" />
}

/** A dotted metric path that may wrap after each dot, and nowhere else. */
function withBreaks(path: string) {
  const parts = path.split('.')
  return parts.map((part, i) => (
    <span key={i}>{part}{i < parts.length - 1 && <>.<wbr /></>}</span>
  ))
}

/** The port on which the built-in store takes Graphite lines: open, switched
 *  off, or not open and why (said in full under the fields). */
function listenerBadge(listener: MetricListenerStatus | undefined) {
  if (!listener) return <StatusBadge state="unknown" label="Port: checking" />
  if (!listener.enabled) return <StatusBadge state="off" label="Port: off" />
  if (listener.listening) return <StatusBadge state="ready" label={`Port ${listener.port}: open`} />
  return <StatusBadge state="warning" label={`Port ${listener.port}: not open`} title={listener.error ?? undefined} />
}

const BACKENDS: { id: MetricBackend; title: string; text: string; Icon: typeof Database }[] = [
  { id: 'builtin', title: 'Built-in', Icon: Database,
    text: 'Kept by WebDAQ, in a file of this experiment. Nothing to install.' },
  { id: 'graphite', title: 'Graphite server', Icon: Server,
    text: 'Sent to and read from a Graphite server the laboratory runs.' },
]

function reachBadge(reachable: boolean | undefined, what: string) {
  if (reachable === undefined) return <StatusBadge state="unknown" label={`${what}: checking`} />
  return reachable
    ? <StatusBadge state="ready" label={`${what}: reachable`} />
    : <StatusBadge state="error" label={`${what}: no answer`} />
}

export function MonitoringSettings() {
  const { toast } = useToast()
  const isRunning = useRunStatus((st) => st.isRunning)

  const [backend, setBackend] = useState<MetricBackend>('builtin')
  const [savedBackend, setSavedBackend] = useState<MetricBackend | null>(null)
  const [host, setHost] = useState('localhost')
  const [webPort, setWebPort] = useState('80')
  const [carbonPort, setCarbonPort] = useState('2003')
  const [prefix, setPrefix] = useState('ancillary.rates')
  // The built-in store: the port it takes Graphite lines on, and how long
  // it keeps each level of detail.
  const [listenerOn, setListenerOn] = useState(true)
  const [listenerPort, setListenerPort] = useState('2003')
  const [listenerOpen, setListenerOpen] = useState(false)   // to other computers
  const [retention, setRetention] = useState<Record<keyof Retention, string>>({
    raw_days: String(DEFAULT_RETENTION.raw_days), minute_days: String(DEFAULT_RETENTION.minute_days),
    ten_minute_days: String(DEFAULT_RETENTION.ten_minute_days),
  })
  const [limits, setLimits] = useState<RetentionLimits>(DEFAULT_RETENTION_LIMITS)
  const [grafanaUrl, setGrafanaUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [hasToken, setHasToken] = useState(false)
  const [legacy, setLegacy] = useState<CurrentGraphiteTarget['legacy']>(null)
  const [legacyDismissed, setLegacyDismissed] = useState(true)

  const [status, setStatus] = useState<MonitoringStatus | null>(null)
  // What is saved now (not what is typed): Detect marks a match as in use.
  const [savedCfg, setSavedCfg] = useState<{ host: string; web: number; carbon: number; grafana: string } | null>(null)
  const [confirmSave, setConfirmSave] = useState<null | { clear_api_key?: boolean }>(null)
  const [detection, setDetection] = useState<MonitoringDetection | null>(null)
  const [detecting, setDetecting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null)

  const checkStatus = () => {
    setStatus(null)
    getMonitoringStatus().then(setStatus).catch(() => setStatus({
      graphite: { reachable: false, host: '', port: null },
      carbon: { reachable: false, host: '', port: 2003 },
      grafana: { reachable: false, url: '', version: '' },
    }))
  }

  const loadGrafana = () => getGrafanaSettings().then((g) => {
    setGrafanaUrl(g.url || '')
    setSavedCfg((prev) => ({ host: prev?.host ?? '', web: prev?.web ?? 0, carbon: prev?.carbon ?? 0, grafana: g.url || '' }))
    // The token arrives masked; the field stays empty so saving without
    // touching it keeps the stored one.
    setApiKey('')
    setHasToken(Boolean(g.api_key))
  })

  useEffect(() => {
    getStatsGraphiteConfig().then((c) => {
      setSavedCfg((prev) => ({ grafana: prev?.grafana ?? '', host: c.graphite_host || 'localhost',
                               web: Number(c.graphite_port || 80), carbon: Number(c.carbon_port || 2003) }))
      setHost(c.graphite_host || 'localhost')
      setWebPort(String(c.graphite_port || 80))
      setCarbonPort(String(c.carbon_port || 2003))
      setPrefix(c.graphite_prefix || 'ancillary.rates')
      // A server from before the choice existed only knew Graphite.
      setBackend(c.metric_backend ?? 'graphite')
      setSavedBackend(c.metric_backend ?? 'graphite')
      setListenerOn(c.listener_enabled !== false)
      setListenerPort(String(c.listener_port || 2003))
      setListenerOpen(!!c.listener_host && c.listener_host !== '127.0.0.1' && c.listener_host !== 'localhost')
      if (c.retention) {
        setRetention({ raw_days: String(c.retention.raw_days), minute_days: String(c.retention.minute_days),
                       ten_minute_days: String(c.retention.ten_minute_days) })
      }
      if (c.retention_limits) setLimits(c.retention_limits)
    }).catch(() => {})
    loadGrafana().catch(() => {})
    getCurrentGraphiteConfig().then((c) => setLegacy(c.legacy)).catch(() => {})
    try { setLegacyDismissed(window.localStorage.getItem(LEGACY_NOTE_KEY) === '1') } catch { setLegacyDismissed(false) }
    checkStatus()
  }, [])

  const dismissLegacy = () => {
    setLegacyDismissed(true)
    try { window.localStorage.setItem(LEGACY_NOTE_KEY, '1') } catch { /* private window: shown again next time */ }
  }

  const detect = async () => {
    setDetecting(true)
    try {
      setDetection(await detectMonitoringServers())
    } catch (e: any) {
      toast({ title: 'Detection failed', description: e?.response?.data?.error ?? 'The DAQ server did not answer.', variant: 'destructive' })
    } finally {
      setDetecting(false)
    }
  }

  const pickGraphite = (g: DetectedGraphite) => {
    setBackend('graphite')
    setHost(g.host)
    if (g.web_port) setWebPort(String(g.web_port))
    if (g.carbon_port) setCarbonPort(String(g.carbon_port))
    toast({ title: 'Filled in', description: `Graphite at ${g.host}. Press Save to use it.` })
  }

  const pickGrafana = (g: DetectedGrafana) => {
    setGrafanaUrl(g.url)
    toast({ title: 'Filled in', description: `Grafana at ${g.url}. Press Save to use it.` })
  }

  const retentionDays: Retention = {
    raw_days: Number(retention.raw_days), minute_days: Number(retention.minute_days),
    ten_minute_days: Number(retention.ten_minute_days),
  }
  const retentionWrong = backend === 'builtin' ? retentionProblem(retentionDays, limits) : null

  const save = async (extra: { clear_api_key?: boolean } = {}) => {
    const web = parseInt(webPort)
    const carbon = parseInt(carbonPort)
    const listener = parseInt(listenerPort)
    if (backend === 'graphite' && (!host.trim() || !(web > 0 && web < 65536) || !(carbon > 0 && carbon < 65536))) {
      toast({ title: 'Not saved', description: 'Graphite needs a host and two port numbers.', variant: 'destructive' })
      return
    }
    if (backend === 'builtin' && !(listener > 0 && listener < 65536)) {
      toast({ title: 'Not saved', description: 'The port is a number from 1 to 65535.', variant: 'destructive' })
      return
    }
    if (retentionWrong) {
      toast({ title: 'Not saved', description: retentionWrong, variant: 'destructive' })
      return
    }
    setSaving(true)
    try {
      // Only the fields of the place that is chosen: the other one's stay as
      // they were, for the day it is chosen again.
      const saved = await saveMetricSettings(backend === 'graphite'
        ? { metric_backend: 'graphite', graphite_host: host.trim(), graphite_port: web, carbon_port: carbon,
            graphite_prefix: prefix }
        : { metric_backend: 'builtin', listener_enabled: listenerOn, listener_port: listener,
            listener_host: listenerOpen ? '0.0.0.0' : '127.0.0.1', retention: retentionDays,
            graphite_prefix: prefix })
      if (saved?.graphite_prefix) setPrefix(saved.graphite_prefix)
      setSavedBackend(backend)
      if (backend === 'graphite') {
        setSavedCfg((prev) => ({ grafana: prev?.grafana ?? '', host: host.trim(), web, carbon }))
      }
      await setGrafanaSettings({ url: grafanaUrl, api_key: apiKey, ...extra })
      await loadGrafana()
      setTestResult(null)
      getCurrentGraphiteConfig().then((c) => setLegacy(c.legacy)).catch(() => {})
      const closed = backend === 'builtin' && saved?.listener?.enabled && !saved.listener.listening
        && saved.listener.error
      toast({
        title: 'Saved',
        description: closed
          ? `Rates and trends are kept by WebDAQ, but its port is not open: ${saved.listener.error}`
          : `${backend === 'builtin'
              ? 'Rates and beam current are kept by WebDAQ'
              : `Rates and beam current go to ${host.trim()}:${carbon}`}${grafanaUrl ? `; Grafana is ${grafanaUrl}` : ''}.`,
      })
      checkStatus()
    } catch (e: any) {
      toast({ title: 'Not saved', description: e?.response?.data?.error ?? 'Could not save the monitoring settings', variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  // Mid-run the new addresses take effect at once: asked first, not only said.
  const requestSave = (extra: { clear_api_key?: boolean } = {}) => {
    if (isRunning) setConfirmSave(extra)
    else void save(extra)
  }

  const graphiteInUse = (g: DetectedGraphite) => savedBackend === 'graphite' && !!savedCfg && g.host === savedCfg.host
    && (!g.web_port || g.web_port === savedCfg.web) && (!g.carbon_port || g.carbon_port === savedCfg.carbon)
  const grafanaInUse = (g: DetectedGrafana) => !!savedCfg?.grafana
    && g.url.replace(/\/+$/, '') === savedCfg.grafana.replace(/\/+$/, '')

  const testGrafana = async () => {
    setTesting(true)
    try {
      setTestResult(await testGrafanaConnection())
    } catch {
      setTestResult({ success: false, message: 'The DAQ server could not be reached.' })
    } finally {
      setTesting(false)
    }
  }

  const nothingFound = detection && detection.graphite.length === 0 && detection.grafana.length === 0
  // What the server says about the built-in store, when that is what is saved.
  const store = status?.builtin?.store ?? null
  const listener = status?.builtin?.listener
  const builtinSaved = savedBackend === 'builtin'
  const listenerClosed = builtinSaved && backend === 'builtin' && listener?.enabled && !listener.listening
  const metricCount = Math.max(store?.metrics ?? 0, 1)

  return (
    <div className="grid min-w-0 gap-6">
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0 flex-1 basis-64">
              <CardTitle>Find the servers</CardTitle>
              <CardDescription>
                Looks for a Graphite server and for Grafana on this PC and on the hosts already
                named here. Takes a few seconds; nothing changes until you press Save. Neither
                is needed: without a Graphite server WebDAQ keeps the rates and trends itself.
              </CardDescription>
            </div>
            <Button variant="outline" onClick={detect} disabled={detecting} className="max-sm:w-full">
              {detecting ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Radar className="mr-1.5 h-4 w-4" />}
              {detecting ? 'Looking…' : 'Detect'}
            </Button>
          </div>
        </CardHeader>
        {detection && (
          <CardContent className="space-y-2">
            {detection.graphite.map((g) => (
              <div key={`g-${g.host}-${g.web_port}-${g.carbon_port}`}
                   className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2">
                <p className="min-w-0 flex-1 basis-48 break-words text-sm">
                  {g.web_port
                    ? <>Graphite at <span className="font-mono">{g.host}:{g.web_port}</span>{' '}
                        {g.carbon_port
                          ? <span className="text-muted-foreground">(Carbon {g.carbon_port})</span>
                          : <span className="text-warning">(Carbon port closed)</span>}</>
                    : <>Carbon only at <span className="font-mono">{g.host}:{g.carbon_port}</span>{' '}
                        <span className="text-muted-foreground">(no web API found)</span></>}
                </p>
                {graphiteInUse(g)
                  ? <span className="text-xs font-medium text-muted-foreground">Already in use</span>
                  : <Button size="sm" variant="secondary" className="min-h-9" onClick={() => pickGraphite(g)}>Use</Button>}
              </div>
            ))}
            {detection.grafana.map((g) => (
              <div key={`f-${g.url}`}
                   className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2">
                <p className="min-w-0 flex-1 basis-48 break-words text-sm">
                  Grafana at <span className="font-mono">{g.url}</span>
                  {g.version && <span className="text-muted-foreground"> (version {g.version})</span>}
                </p>
                {grafanaInUse(g)
                  ? <span className="text-xs font-medium text-muted-foreground">Already in use</span>
                  : <Button size="sm" variant="secondary" className="min-h-9" onClick={() => pickGrafana(g)}>Use</Button>}
              </div>
            ))}
            {nothingFound && (
              <p className="text-sm text-muted-foreground">
                No Graphite or Grafana answered on {detection.hosts.join(', ')}. That is fine: the
                built-in store below needs neither.
              </p>
            )}
            {!nothingFound && detection.graphite.length === 0 && (
              <p className="text-sm text-muted-foreground">No Graphite found.</p>
            )}
            {!nothingFound && detection.grafana.length === 0 && (
              <p className="text-sm text-muted-foreground">No Grafana found.</p>
            )}
            <p className="text-xs text-muted-foreground">
              Looked on {detection.hosts.join(', ')} in {detection.elapsed_s} s
              {detection.unresolved.length > 0 && <> ({detection.unresolved.join(', ')}: unknown name)</>}.
            </p>
          </CardContent>
        )}
      </Card>

      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0 flex-1 basis-64">
              <CardTitle>Rates and trends</CardTitle>
              <CardDescription>
                Where the counting rates, the beam current and other monitored values are kept.
                The Stats page, the alerts and each run&apos;s record of them read from there.
              </CardDescription>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {savedBackend === 'builtin' && backend === 'builtin' && <>
                {status === null
                  ? <StatusBadge state="unknown" label="Store: checking" />
                  : store?.error
                    ? <StatusBadge state="error" label="Store: not readable" title={store.error} />
                    : <StatusBadge state="ready" label="Store: working" />}
                {listenerBadge(listener)}
              </>}
              {savedBackend === 'graphite' && backend === 'graphite' && <>
                {reachBadge(status?.graphite.reachable, 'Web')}
                {reachBadge(status?.carbon.reachable, 'Carbon')}
              </>}
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          <div role="radiogroup" aria-label="Where rates and trends are kept" className="grid gap-3 sm:grid-cols-2">
            {BACKENDS.map(({ id, title, text, Icon }) => (
              <button key={id} type="button" role="radio" aria-checked={backend === id}
                      onClick={() => setBackend(id)}
                      className={`flex items-start gap-3 rounded-md border p-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                        backend === id ? 'border-primary bg-primary/5' : 'hover:bg-muted/50'}`}>
                <Icon className={`mt-0.5 h-5 w-5 shrink-0 ${backend === id ? 'text-primary' : 'text-muted-foreground'}`} />
                <span className="min-w-0">
                  <span className="block text-sm font-medium">{title}</span>
                  <span className="block text-xs text-muted-foreground">{text}</span>
                </span>
              </button>
            ))}
          </div>
          {savedBackend !== null && backend !== savedBackend && (
            <p className="text-xs text-muted-foreground" role="note">
              {backend === 'builtin'
                ? 'After Save, new values are kept by WebDAQ. What is on the Graphite server stays there, and is shown again if you switch back.'
                : 'After Save, new values go to the Graphite server. What WebDAQ has kept stays in its file, and is shown again if you switch back.'}
            </p>
          )}

          {backend === 'builtin' && <>
            {listenerClosed && listener?.error && (
              // Not a fault of the store: the pages work and the beam current
              // is kept. Only what arrives through this port does not.
              <p className="rounded-md border border-warning/50 bg-warning/10 px-3 py-2 text-sm" role="note">
                {listener.error} Until then the counting rates of the acquisition are not kept
                (the Data rates page still shows them live).
              </p>
            )}
            {builtinSaved && listener?.enabled && !listener.listening && !listener.error && listener.running === false && (
              <p className="text-xs text-muted-foreground" role="note">The port opens when the DAQ server is started normally.</p>
            )}
            <div className="grid gap-4 sm:grid-cols-3">
              <div className="space-y-2">
                <Label htmlFor="listener-port">Port for Graphite lines</Label>
                <Input id="listener-port" inputMode="numeric" value={listenerPort} disabled={!listenerOn}
                       onChange={(e) => setListenerPort(e.target.value)} placeholder="2003" />
              </div>
              <div className="space-y-3 sm:col-span-2 sm:pt-7">
                <div className="flex items-start gap-2">
                  <Checkbox id="listener-on" className="mt-0.5" checked={listenerOn}
                            onCheckedChange={(checked) => setListenerOn(checked === true)} />
                  <Label htmlFor="listener-on" className="grid gap-0.5 font-normal">
                    <span>Take values on this port</span>
                    <span className="text-xs text-muted-foreground">
                      The acquisition sends its counting rates here. Anything else that can send to
                      Graphite can too: point it at this computer and this port.
                    </span>
                  </Label>
                </div>
                <div className="flex items-start gap-2">
                  <Checkbox id="listener-open" className="mt-0.5" checked={listenerOpen} disabled={!listenerOn}
                            onCheckedChange={(checked) => setListenerOpen(checked === true)} />
                  <Label htmlFor="listener-open" className="grid gap-0.5 font-normal">
                    <span>Also from other computers</span>
                    <span className="text-xs text-muted-foreground">
                      This port asks for no password: only on a network you trust. A script on another
                      computer can instead send its values with a login (see the manual, &quot;Sending your own values&quot;).
                    </span>
                  </Label>
                </div>
              </div>
            </div>
            <div className="space-y-2">
              <p className="text-sm font-medium">How long values are kept</p>
              <div className="grid gap-4 sm:grid-cols-3">
                {([['raw_days', 'Every value'], ['minute_days', 'One-minute averages'],
                   ['ten_minute_days', 'Ten-minute averages']] as [keyof Retention, string][]).map(([key, label]) => (
                  <div key={key} className="space-y-2">
                    <Label htmlFor={`retention-${key}`}>{label} (days)</Label>
                    <Input id={`retention-${key}`} inputMode="numeric" value={retention[key]}
                           onChange={(e) => setRetention((r) => ({ ...r, [key]: e.target.value }))} />
                  </div>
                ))}
              </div>
              {retentionWrong
                ? <p className="text-xs text-destructive" role="alert">{retentionWrong}</p>
                : <p className="text-xs text-muted-foreground">
                    A plot of the last {daysText(retentionDays.raw_days)} shows every value; further back it
                    shows averages, and after {daysText(retentionDays.ten_minute_days)} a value is removed.
                    {' '}With {metricCount === 1 ? 'one metric' : `${metricCount} metrics`} written every second
                    the file grows to about {formatBytes(estimateStoreBytes(retentionDays, metricCount))}
                    {builtinSaved && store && !store.error && <> (now {formatBytes(store.size_bytes)}, {store.metrics ?? 0} metric{store.metrics === 1 ? '' : 's'})</>}.
                  </p>}
            </div>
          </>}

          {backend === 'graphite' && <>
          {legacy && !legacyDismissed && (
            // Information, not a warning: nothing is broken, the beam current
            // simply follows this one server now. Two plain choices end it.
            <div className="space-y-2 rounded-md border bg-muted/50 px-3 py-2" role="note">
              <p className="text-sm">
                For information: the beam current now goes to the same server as the rates,{' '}
                <span className="font-mono">{status?.carbon.host || host}:{status?.carbon.port ?? carbonPort}</span>.
                An older setting sent it to <span className="font-mono">{legacy.host}:{legacy.port}</span>.
              </p>
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="secondary" className="min-h-9" onClick={dismissLegacy}>Keep this server</Button>
                <Button size="sm" variant="ghost" className="min-h-9" onClick={() => {
                  setHost(legacy.host)
                  setCarbonPort(String(legacy.port))
                  dismissLegacy()
                  toast({ title: 'Filled in', description: `Graphite at ${legacy.host}:${legacy.port}. Check the web port, then press Save.` })
                }}>Use {legacy.host} instead</Button>
              </div>
            </div>
          )}
          <p className="text-xs text-muted-foreground">
            The DAQ counting rates and the beam current are sent to the server&apos;s Carbon port; the
            Stats page and monitored values read from its web port.
          </p>
          <div className="grid gap-4 sm:grid-cols-3">
            <div className="space-y-2 sm:col-span-3 md:col-span-1">
              <Label htmlFor="graphite-host">Host</Label>
              <Input id="graphite-host" value={host} onChange={(e) => setHost(e.target.value)} placeholder="graphite.example.org" />
            </div>
            <div className="space-y-2">
              <Label htmlFor="graphite-port">Web port</Label>
              <Input id="graphite-port" inputMode="numeric" value={webPort} onChange={(e) => setWebPort(e.target.value)} placeholder="80" />
            </div>
            <div className="space-y-2">
              <Label htmlFor="carbon-port">Carbon port</Label>
              <Input id="carbon-port" inputMode="numeric" value={carbonPort} onChange={(e) => setCarbonPort(e.target.value)} placeholder="2003" />
            </div>
          </div>
          </>}
          <div className="space-y-2">
            <Label htmlFor="graphite-prefix">Metric prefix (experiment)</Label>
            <Input id="graphite-prefix" value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="ancillary.rates.12c12c" />
            <p className="text-xs text-muted-foreground">
              Give each experiment its own subtree so campaigns never share a series: rates land under{' '}
              {/* Broken only after a dot (<wbr>), never inside a word. */}
              <code className="break-words font-mono">{withBreaks(`${prefix || 'ancillary.rates'}.bo_<board>.ch_<channel>.totalRate`)}</code>.
              The beam current keeps its own names (<code className="font-mono">tetramm.*</code>,{' '}
              <code className="font-mono">rbd9103.current</code>).
            </p>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0 flex-1 basis-64">
              <CardTitle>Grafana</CardTitle>
              <CardDescription>
                The Grafana whose alert rules the Alerts page manages, and that run control activates
                and silences with the run. The DAQ server makes these requests, so the address must
                be reachable from the server machine.
              </CardDescription>
            </div>
            {grafanaUrl
              ? grafanaBadge(status?.grafana)
              : <StatusBadge state="off" label="Not set" />}
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="grafana-url">Grafana URL</Label>
            <Input id="grafana-url" value={grafanaUrl} onChange={(e) => setGrafanaUrl(e.target.value)} placeholder="http://grafana.example.org:3000" />
            <p className="text-xs text-muted-foreground">Grafana itself (usually port 3000, or 3001 on this PC) — not Graphite.</p>
          </div>
          <div className="space-y-2">
            <Label htmlFor="grafana-token">Service-account token</Label>
            <Input id="grafana-token" type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)}
                   placeholder={hasToken ? 'Unchanged' : 'Not set'} autoComplete="off" />
            <p className="text-xs text-muted-foreground">
              Needed when Grafana requires a login. The token must be allowed to read and edit alert rules.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            {hasToken && (
              <Button variant="outline" onClick={() => requestSave({ clear_api_key: true })} disabled={saving}>Remove token</Button>
            )}
            <Button variant="outline" onClick={testGrafana} disabled={testing || !grafanaUrl}>
              {testing ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Plug className="mr-1.5 h-4 w-4" />}
              Test alert-rule access
            </Button>
            {testResult && (
              <span className={`flex items-center gap-1.5 text-sm ${testResult.success ? 'text-success' : 'text-destructive'}`}>
                {testResult.success ? <CheckCircle className="h-4 w-4 shrink-0" /> : <XCircle className="h-4 w-4 shrink-0" />}
                {testResult.message}
              </span>
            )}
          </div>
        </CardContent>
      </Card>

      {/* The running acquisition and the picoammeter take the new address up
          at once: say so before it is changed mid-run. */}
      {isRunning && (
        <p className="text-xs text-warning" role="note">
          A run is going: this applies now. The run&apos;s rates move to the new place from its next
          statistics interval, the beam current from its next sample.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={() => requestSave()} disabled={saving} className="max-sm:w-full">
          {saving && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
          {saving ? 'Saving…' : 'Save'}
        </Button>
        <Button variant="ghost" onClick={checkStatus} disabled={saving} className="max-sm:w-full">Check again</Button>
        <p className="text-xs text-muted-foreground">
          Grafana is optional, and reads from a Graphite server:{' '}
          <code className="font-mono">scripts/monitoring.sh start</code> runs both on this PC in Docker.
        </p>
      </div>
      <ConfirmAction
        open={confirmSave !== null}
        onOpenChange={(o) => { if (!o) setConfirmSave(null) }}
        title="Save during the run?"
        description={<p>A run is going: this applies now. Its rates move to the new place from the next statistics interval, the beam current from its next sample.</p>}
        confirmLabel="Save now"
        variant="default"
        onConfirm={() => { const extra = confirmSave ?? {}; setConfirmSave(null); void save(extra) }}
      />
    </div>
  )
}
