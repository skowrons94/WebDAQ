'use client'

import { useCallback, useEffect, useState } from 'react'
import { ChevronDown, Download, ExternalLink, Loader2, RefreshCw, RotateCw } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { EmptyState, ErrorState } from '@/components/ui/empty-state'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { StatusBadge } from '@/components/ui/status-badge'
import { toast } from '@/components/ui/use-toast'
import { PageHeader } from '@/components/page-header'
import { useAccount } from '@/hooks/use-account'
import {
  checkDatabases, downloadSupportBundle, getDiagnostics, getRestartState, getServerLog, getSupportBundlePlan,
  restartServer, runRecoveryAction, setDiskWarning, type RestartState,
} from '@/lib/api'
import {
  badgeOf, bundleFileName, firstSentence, flagged, headline, itemsOf, logTime, parseDiskWarning,
  type BundlePlan, type DatabaseCheck, type DiagnosticItem, type DiagnosticReport,
} from '@/lib/diagnostics'

const POLL_MS = 30_000

/**
 * The System page: every check of the DAQ server on one page, each with a
 * colour, what was found and one sentence on what to do. Operators see the
 * state and the fixes; administrators also see paths, the update check and
 * the support bundle. The checks themselves are the server's
 * (server/app/services/diagnostics.py).
 */
export function SystemStatus() {
  const { canOperate, isExperimentAdmin, isInstallationAdmin } = useAccount()
  const [report, setReport] = useState<DiagnosticReport | null>(null)
  const [failed, setFailed] = useState(false)
  const [loading, setLoading] = useState(false)
  const [acting, setActing] = useState<string | null>(null)

  const refresh = useCallback(async (fresh = false) => {
    try {
      if (fresh) setLoading(true)
      setReport(await getDiagnostics(fresh))
      setFailed(false)
    } catch {
      setFailed(true)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    refresh()
    const timer = setInterval(() => refresh(), POLL_MS)
    return () => clearInterval(timer)
  }, [refresh])

  const recover = async (item: DiagnosticItem) => {
    if (!item.action) return
    try {
      setActing(item.id)
      const result = await runRecoveryAction(item.action.name)
      toast({
        title: result.success ? item.action.label : `${item.action.label} did not work`,
        description: result.message,
        variant: result.success ? undefined : 'destructive',
      })
      await refresh(true)
    } catch {
      toast({ title: 'No answer from the server', variant: 'destructive' })
    } finally {
      setActing(null)
    }
  }

  const header = (
    <PageHeader
      title="System status"
      actions={
        <Button variant="outline" size="sm" onClick={() => refresh(true)} disabled={loading}>
          {loading ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-1.5 h-4 w-4" />}
          Check again
        </Button>
      }
    />
  )

  if (!report) {
    return (
      <div className="space-y-4">
        {header}
        {failed
          ? <ErrorState title="The DAQ server did not answer">
              On the DAQ computer, <code className="font-mono">standalone.py support-bundle</code> runs the
              same checks.
            </ErrorState>
          : <EmptyState icon={Loader2} title="Checking…" />}
      </div>
    )
  }

  const overall = badgeOf(report.overall)

  return (
    <div className="space-y-4">
      {header}
      <div
        role="status"
        className={`flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border px-4 py-3 ${
          report.overall === 'bad' ? 'border-destructive/60 bg-destructive/5'
            : report.overall === 'warn' ? 'border-warning/60 bg-warning/5' : ''}`}
      >
        <StatusBadge state={overall.state} label={overall.label} size="md" />
        <p className="min-w-0 flex-1 basis-48 text-sm font-medium">
          {headline(report)}
          {flagged(report).length > 0 && (
            <span className="block text-xs font-normal">
              {flagged(report).map((item, index) => (
                <span key={item.id}>
                  {index > 0 && ' · '}
                  <a href={`#check-${item.id}`} className="underline underline-offset-2">{item.title}</a>
                </span>
              ))}
            </span>
          )}
        </p>
        <p className="text-xs text-muted-foreground">
          {failed ? `Server not answering. Last checked at ${clock(report.generated_at)}` : `Checked at ${clock(report.generated_at)}`}
        </p>
      </div>

      {report.groups.map((group) => {
        const items = itemsOf(report, group.id)
        if (!items.length) return null
        return (
          <Card key={group.id}>
            <CardHeader className="pb-2">
              <CardTitle className="text-base">{group.title}</CardTitle>
            </CardHeader>
            <CardContent className="divide-y p-0">
              {items.map((item) => (
                <Line
                  key={item.id}
                  item={item}
                  canOperate={canOperate}
                  canSet={isExperimentAdmin || isInstallationAdmin}
                  busy={acting === item.id}
                  onRecover={() => recover(item)}
                  onChanged={() => refresh(true)}
                />
              ))}
            </CardContent>
          </Card>
        )
      })}

      {/* What changes the server, away from what only reports on it. */}
      {isInstallationAdmin && (
        <section aria-labelledby="maintenance" className="space-y-4 border-t pt-4">
          <h2 id="maintenance" className="text-base font-semibold">Maintenance</h2>
          <RestartServer />
          <SupportBundle />
        </section>
      )}
    </div>
  )
}

function clock(iso: string): string {
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function Line({ item, canOperate, canSet, busy, onRecover, onChanged }: {
  item: DiagnosticItem
  canOperate: boolean
  canSet: boolean
  busy: boolean
  onRecover: () => void
  onChanged: () => void
}) {
  const [open, setOpen] = useState(false)
  const badge = badgeOf(item.status)
  const details = Object.entries({ ...item.details, ...item.admin })
  const entries = item.entries ?? []
  const more = details.length > 0 || entries.length > 0 || item.id === 'disk' || item.id === 'database'

  // A line that is in order is one row: badge, name, what was found. Its
  // details open from the row itself; only a line that needs attention keeps
  // its advice on the page, said once.
  const attention = item.status !== 'ok'
  const found = attention && item.advice ? firstSentence(item.summary) : item.summary
  return (
    <div id={`check-${item.id}`} className="scroll-mt-20 px-4 py-2 sm:px-6" data-item={item.id} data-status={item.status}>
      <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
        <StatusBadge state={badge.state} label={badge.label} className="w-[5.5rem] justify-center" />
        <div className="min-w-0 flex-1 basis-56">
          {more ? (
            <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}
                    title={open ? 'Hide details' : 'Show details'}
                    className="group w-full rounded-sm text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
              <span className={attention ? 'block' : 'flex flex-nowrap items-baseline gap-x-2'}>
                <span className="shrink-0 text-sm font-medium group-hover:underline">
                  {item.title}
                  <ChevronDown className={`ml-1 inline h-3.5 w-3.5 text-muted-foreground transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
                </span>
                <span className={`min-w-0 break-words text-sm text-muted-foreground ${attention ? 'block' : 'truncate'}`}>{found}</span>
              </span>
            </button>
          ) : (
            <p className={attention ? '' : 'flex flex-nowrap items-baseline gap-x-2'}>
              <span className="block shrink-0 text-sm font-medium">{item.title}</span>
              <span className={`block min-w-0 break-words text-sm text-muted-foreground ${attention ? '' : 'truncate'}`}>{found}</span>
            </p>
          )}
          {attention && item.advice && (
            <p className="mt-0.5 break-words text-sm">
              <span className="font-medium">What to do: </span>{item.advice}
            </p>
          )}
          {item.url && /^https:\/\/github\.com\//.test(item.url) && (
            <a href={item.url} target="_blank" rel="noopener noreferrer"
               className="mt-1 inline-flex items-center gap-1 text-sm underline underline-offset-2">
              Release notes <ExternalLink className="h-3.5 w-3.5" />
            </a>
          )}
        </div>
        {item.action && canOperate && (
          <Button
            size="sm"
            variant={item.status === 'bad' ? 'default' : 'outline'}
            disabled={busy || !item.action.enabled}
            title={item.action.enabled ? item.action.description : item.action.blocked_reason}
            onClick={onRecover}
          >
            {busy && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
            {item.action.label}
          </Button>
        )}
      </div>
      {item.action && canOperate && !item.action.enabled && item.action.blocked_reason && (
        <p className="mt-1 text-xs text-muted-foreground sm:pl-[6.25rem]">
          {item.action.label}: {item.action.blocked_reason}
        </p>
      )}
      {open && (
        <div className="mt-3 space-y-3 sm:pl-[6.25rem]">
          {details.length > 0 && (
            <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[minmax(10rem,auto)_1fr]">
              {details.map(([key, value]) => (
                <div key={key} className="contents">
                  <dt className="text-muted-foreground">{key}</dt>
                  <dd className="min-w-0 break-words [overflow-wrap:anywhere]">{value === null || value === '' ? '—' : String(value)}</dd>
                </div>
              ))}
            </dl>
          )}
          {item.id === 'disk' && item.settings && (
            <DiskWarning value={item.settings.disk_warning_gb} canSet={canSet} onSaved={onChanged} />
          )}
          {item.id === 'database' && <DatabaseCheckButton canRun={canSet} onDone={onChanged} />}
          {item.id === 'log' && (
            entries.length > 0 ? (
              <ul className="space-y-1.5">
                {entries.map((entry, index) => (
                  <li key={index} className="rounded-md border bg-muted/30 px-2 py-1.5 text-xs">
                    <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                      <span className={`font-semibold ${entry.level === 'WARNING' ? 'text-warning' : 'text-destructive'}`}>
                        {entry.level === 'WARNING' ? 'Warning' : 'Error'}
                      </span>
                      {entry.count > 1 && <span className="rounded-full border px-1.5 font-medium">{entry.count} times</span>}
                      <span className="text-muted-foreground">
                        {entry.count > 1 && logTime(entry.first) && logTime(entry.first) !== logTime(entry.last)
                          ? `${logTime(entry.first)} to ${logTime(entry.last)}` : logTime(entry.last)}
                      </span>
                      <span className="font-mono text-muted-foreground">{entry.source}</span>
                    </span>
                    <span className="mt-0.5 block whitespace-pre-wrap break-words font-mono [overflow-wrap:anywhere]">{entry.message}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-sm text-muted-foreground">
                {canOperate ? 'No warnings or errors'
                  : 'Operators and administrators see the log lines.'}
              </p>
            )
          )}
          {item.id === 'log' && canOperate && <LogTail />}
        </div>
      )}
    </div>
  )
}

/** The free space below which the disk line turns amber: a setting of the experiment. */
function DiskWarning({ value, canSet, onSaved }: { value: number; canSet: boolean; onSaved: () => void }) {
  const [text, setText] = useState(String(value))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { setText(String(value)) }, [value])

  if (!canSet) return null
  const save = async () => {
    const parsed = parseDiskWarning(text)
    if ('error' in parsed) { setError(parsed.error); return }
    try {
      setSaving(true)
      setError('')
      await setDiskWarning(parsed.value)
      toast({ title: `Disk warning at ${parsed.value} GB` })
      onSaved()
    } catch (e: any) {
      setError(e?.response?.data?.message ?? 'Not saved')
    } finally {
      setSaving(false)
    }
  }
  return (
    <div className="max-w-md space-y-1">
      <Label htmlFor="disk-warning">Warn below (GB free)</Label>
      <div className="flex gap-2">
        <Input id="disk-warning" inputMode="decimal" value={text} onChange={(e) => setText(e.target.value)}
               aria-invalid={!!error} className="max-w-[8rem]" />
        <Button variant="outline" onClick={save} disabled={saving || text.trim() === String(value)}>Save</Button>
      </div>
      {error
        ? <p className="text-xs text-destructive">{error}</p>
        : <p className="text-xs text-muted-foreground">Red below a quarter of this, or when the disk fills within a day.</p>}
    </div>
  )
}

function DatabaseCheckButton({ canRun, onDone }: { canRun: boolean; onDone: () => void }) {
  const [running, setRunning] = useState(false)
  // Seconds since the check started, beside the button while it runs.
  const [elapsed, setElapsed] = useState(0)
  useEffect(() => {
    if (!running) return
    const started = Date.now()
    setElapsed(0)
    const timer = setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 1000)
    return () => clearInterval(timer)
  }, [running])
  const [results, setResults] = useState<DatabaseCheck[] | null>(null)
  const [error, setError] = useState('')
  if (!canRun) return null
  const run = async () => {
    try {
      setRunning(true)
      setError('')
      setResults((await checkDatabases()).databases)
      onDone()
    } catch (e: any) {
      setError(e?.response?.data?.message ?? 'No answer from the server')
    } finally {
      setRunning(false)
    }
  }
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={run} disabled={running}>
          {running && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
          Check databases
        </Button>
        <span className="text-xs text-muted-foreground" role={running ? 'status' : undefined}>
          {running ? `Checking… ${elapsed} s` : 'Read-only'}
        </span>
      </div>
      {error && <p className="text-xs text-destructive">{error}</p>}
      {results && (
        <ul className="space-y-1 text-sm">
          {results.map((r) => (
            <li key={r.name} className="flex flex-wrap items-center gap-2">
              <StatusBadge state={r.ok === true ? 'ready' : r.ok === false ? 'error' : 'unknown'}
                           label={r.ok === true ? 'OK' : r.ok === false ? 'Damaged' : 'Unknown'} />
              <span className="font-medium">{r.name}</span>
              <span className="min-w-0 break-words text-muted-foreground">{r.message}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** The end of server.log as it is on the DAQ computer: read-only, on request. */
function LogTail() {
  const [text, setText] = useState<string | null>(null)
  const [truncated, setTruncated] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const load = async () => {
    try {
      setLoading(true)
      setError('')
      const data = await getServerLog()
      setText(data.log ?? '')
      setTruncated(Boolean(data.truncated))
    } catch {
      setError('The log did not load.')
    } finally {
      setLoading(false)
    }
  }
  return (
    <div className="space-y-2" data-log-tail>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={load} disabled={loading}>
          {loading && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
          {text === null ? 'Show server log' : 'Reload'}
        </Button>
        {text !== null && (
          <Button variant="ghost" size="sm" onClick={() => setText(null)}>Hide</Button>
        )}
      </div>
      {error && <p className="text-xs text-destructive">{error}</p>}
      {text !== null && (
        <>
          <p className="text-xs text-muted-foreground">
            {truncated ? 'End of server.log' : 'server.log'}
          </p>
          <pre tabIndex={0} className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded border bg-muted/40 p-2 font-mono text-xs leading-tight [overflow-wrap:anywhere]">
            {text || 'Empty'}
          </pre>
        </>
      )}
    </div>
  )
}

/**
 * Restart the DAQ server: the one thing about its running that is done from a
 * page. It runs as a service; starting and stopping it is done on the DAQ
 * computer. Offered only where the server knows something starts it again —
 * otherwise the page says why not, and how to install the service.
 */
function RestartServer() {
  const [state, setState] = useState<RestartState | null>(null)
  const [failed, setFailed] = useState(false)
  const [confirm, setConfirm] = useState<RestartState | null>(null)
  const [asking, setAsking] = useState(false)

  const load = useCallback(async () => {
    try {
      const found = await getRestartState()
      setState(found)
      setFailed(false)
      return found
    } catch {
      setFailed(true)
      return null
    }
  }, [])
  useEffect(() => { load() }, [load])

  // Asked again at the click: whether a run is going decides what the
  // confirmation says, and it may have started since the page was opened.
  const ask = async () => {
    setAsking(true)
    const found = await load()
    setAsking(false)
    if (found?.possible) setConfirm(found)
  }

  const restart = async (duringRun: boolean) => {
    try {
      // The pages wait for the server by themselves from here (ServerGate):
      // "restarting", then everything loaded afresh. Nobody is logged out.
      await restartServer(duringRun)
    } catch (e: any) {
      const data = e?.response?.data
      if (data?.code === 'run_going') {
        // A run started between the question and the answer: ask again, with the warning.
        const found = await load()
        if (found?.possible) setConfirm(found)
        return
      }
      toast({
        title: 'Server not restarted',
        description: data?.message,
        variant: 'destructive',
      })
      load()
    }
  }

  return (
    <Card id="restart-server" data-restart={state ? (state.possible ? 'possible' : 'not-possible') : 'unknown'}>
      <CardHeader className="pb-2">
        <CardTitle className="text-base">Restart DAQ server</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {failed && !state && <p className="text-muted-foreground">Unknown whether a restart is possible.</p>}
        {state?.possible && (
          <>
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="outline" onClick={ask} disabled={asking}>
                {asking ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <RotateCw className="mr-1.5 h-4 w-4" />}
                Restart server
              </Button>
              <span className="text-xs text-muted-foreground">
                About ten seconds. Nobody is logged out.
              </span>
            </div>
            {state.run_going && (
              <p className="text-sm">
                <span className="font-medium">A run is going.</span> Restarting stops it.
              </p>
            )}
          </>
        )}
        {state && !state.possible && (
          <p className="text-muted-foreground">Only possible when the server runs as a service.</p>
        )}
      </CardContent>
      {confirm && (
        <ConfirmAction
          open
          onOpenChange={(open) => { if (!open) setConfirm(null) }}
          title={confirm.run_going ? 'Stop the run and restart?' : 'Restart the DAQ server?'}
          description={
            <>
              {confirm.run_going && (
                <span className="mb-2 block font-semibold text-destructive">
                  Stops the run. Its data are kept. Nothing is acquired until the next run starts.
                </span>
              )}
              <span className="block">
                For about ten seconds nothing is acquired, monitored or alerted.
              </span>
            </>
          }
          confirmLabel={confirm.run_going ? 'Stop run and restart' : 'Restart server'}
          onConfirm={() => restart(confirm.run_going)}
        />
      )}
    </Card>
  )
}

/** One file to send when asking for help; the page says what is in it first. */
function SupportBundle() {
  const [plan, setPlan] = useState<BundlePlan | null>(null)
  const [failed, setFailed] = useState(false)
  const [downloading, setDownloading] = useState(false)
  const [showFiles, setShowFiles] = useState(false)

  useEffect(() => {
    let current = true
    getSupportBundlePlan()
      .then((data) => { if (current) setPlan(data) })
      .catch(() => { if (current) setFailed(true) })
    return () => { current = false }
  }, [])

  const download = async () => {
    try {
      setDownloading(true)
      // Fetched with the session and handed to the browser: a plain link
      // would carry no login.
      const { blob, disposition } = await downloadSupportBundle()
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = bundleFileName(disposition)
      document.body.appendChild(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 10_000)
    } catch {
      toast({ title: 'Support bundle not made', description: 'On the DAQ computer, run standalone.py support-bundle.', variant: 'destructive' })
    } finally {
      setDownloading(false)
    }
  }

  return (
    <Card id="support-bundle">
      <CardHeader className="pb-2">
        <CardTitle className="text-base">Support bundle</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          A zip file to send to whoever helps you. Nothing is sent automatically.
        </p>
        {failed && <p className="text-muted-foreground">Contents unknown</p>}
        {plan && (
          <details>
          <summary className="cursor-pointer select-none font-medium">Contents</summary>
          <div className="mt-2 grid gap-4 md:grid-cols-2">
            <div>
              <p className="font-medium">In it</p>
              <ul className="mt-1 space-y-1.5">
                {plan.contents.map((entry) => (
                  <li key={entry.name}>
                    <span className="font-mono text-xs">{entry.name}</span>
                    <span className="block text-muted-foreground">{entry.what}</span>
                  </li>
                ))}
              </ul>
            </div>
            <div>
              <p className="font-medium">Never in it</p>
              <ul className="mt-1 list-disc space-y-1 pl-5 text-muted-foreground">
                {plan.never.map((line) => <li key={line}>{line}</li>)}
              </ul>
              <button type="button" className="mt-3 inline-flex items-center gap-1 text-sm underline underline-offset-2"
                      aria-expanded={showFiles} onClick={() => setShowFiles((s) => !s)}>
                {showFiles ? 'Hide' : 'Show'} settings files ({plan.settings_files.length} in, {plan.left_out.length} left out)
              </button>
              {showFiles && (
                <div className="mt-2 space-y-2 text-xs">
                  <p className="break-words font-mono [overflow-wrap:anywhere]">{plan.settings_files.join(', ') || 'none'}</p>
                  {plan.left_out.length > 0 && (
                    <ul className="space-y-0.5 text-muted-foreground">
                      {plan.left_out.map((entry) => (
                        <li key={entry.file} className="break-words [overflow-wrap:anywhere]">
                          <span className="font-mono">{entry.file}</span>: {entry.why}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          </div>
          </details>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <Button onClick={download} disabled={downloading || !plan}>
            {downloading ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Download className="mr-1.5 h-4 w-4" />}
            Download support bundle
          </Button>
        </div>
      </CardContent>
    </Card>
  )
}
