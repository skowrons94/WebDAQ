'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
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
  badgeOf, bundleFileName, flagged, headline, itemsOf, logTime, parseDiskWarning,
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
      toast({ title: 'Error', description: 'The server could not be reached.', variant: 'destructive' })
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
              If the page stays like this, the server is stopped or cannot be reached. On the DAQ computer,
              the command <code className="font-mono">standalone.py support-bundle</code> collects the same
              checks without it.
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
          {failed ? 'The server stopped answering; this is the last answer.' : `Checked at ${clock(report.generated_at)}`}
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

  return (
    <div id={`check-${item.id}`} className="scroll-mt-20 px-4 py-3 sm:px-6" data-item={item.id} data-status={item.status}>
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <StatusBadge state={badge.state} label={badge.label} className="mt-0.5 w-[5.5rem] justify-center" />
        <div className="min-w-0 flex-1 basis-56">
          <p className="text-sm font-medium">{item.title}</p>
          <p className="break-words text-sm text-muted-foreground">{item.summary}</p>
          {item.advice && (
            <p className="mt-1 break-words text-sm">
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
        <div className="flex flex-wrap items-center gap-2">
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
          {more && (
            <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
              Details
              <ChevronDown className={`ml-1 h-4 w-4 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
            </Button>
          )}
        </div>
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
                {canOperate ? 'No warning or error in the part of the log that was read.'
                  : 'The lines of the log are shown to operators and administrators.'}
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
      toast({ title: 'Saved', description: `The disk is a warning below ${parsed.value} GB free, and a problem below a quarter of that.` })
      onSaved()
    } catch (e: any) {
      setError(e?.response?.data?.message ?? 'The server did not save it.')
    } finally {
      setSaving(false)
    }
  }
  return (
    <div className="max-w-md space-y-1">
      <Label htmlFor="disk-warning">Warn when less than this is free (GB)</Label>
      <div className="flex gap-2">
        <Input id="disk-warning" inputMode="decimal" value={text} onChange={(e) => setText(e.target.value)}
               aria-invalid={!!error} className="max-w-[8rem]" />
        <Button variant="outline" onClick={save} disabled={saving || text.trim() === String(value)}>Save</Button>
      </div>
      {error
        ? <p className="text-xs text-destructive">{error}</p>
        : <p className="text-xs text-muted-foreground">Below a quarter of it, or when the disk fills within a day, the line turns red.</p>}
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
      setError(e?.response?.data?.message ?? 'The server did not answer.')
    } finally {
      setRunning(false)
    }
  }
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={run} disabled={running}>
          {running && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
          Check the databases for damage
        </Button>
        <span className="text-xs text-muted-foreground" role={running ? 'status' : undefined}>
          {running ? `Checking… ${elapsed} s` : 'Read-only check of all databases.'}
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
      setError('The log could not be read.')
    } finally {
      setLoading(false)
    }
  }
  return (
    <div className="space-y-2" data-log-tail>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={load} disabled={loading}>
          {loading && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
          {text === null ? 'Show the end of the server log' : 'Read it again'}
        </Button>
        {text !== null && (
          <Button variant="ghost" size="sm" onClick={() => setText(null)}>Hide</Button>
        )}
      </div>
      {error && <p className="text-xs text-destructive">{error}</p>}
      {text !== null && (
        <>
          <p className="text-xs text-muted-foreground">
            {truncated ? 'The last part of server.log, every line as it was written.' : 'server.log, every line as it was written.'}
          </p>
          <pre tabIndex={0} className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded border bg-muted/40 p-2 font-mono text-xs leading-tight [overflow-wrap:anywhere]">
            {text || 'The log is empty.'}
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
        title: 'The server was not restarted',
        description: data?.message ?? 'The server did not answer.',
        variant: 'destructive',
      })
      load()
    }
  }

  return (
    <Card id="restart-server" data-restart={state ? (state.possible ? 'possible' : 'not-possible') : 'unknown'}>
      <CardHeader className="pb-2">
        <CardTitle className="text-base">Restart the DAQ server</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          The DAQ server runs as a service on the DAQ computer: it starts with the computer and is started again
          if it fails. It is not started or stopped from these pages. An administrator can restart it here, for
          example after a change on the DAQ computer.
        </p>
        {failed && !state && <p className="text-muted-foreground">The server did not say whether it can be restarted from here.</p>}
        {state?.possible && (
          <>
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="outline" onClick={ask} disabled={asking}>
                {asking ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <RotateCw className="mr-1.5 h-4 w-4" />}
                Restart server
              </Button>
              <span className="text-xs text-muted-foreground">
                It is away for about ten seconds. Every page waits and carries on; nobody is logged out.
              </span>
            </div>
            {state.run_going && (
              <p className="text-sm">
                <span className="font-medium">A run is going.</span> Restarting closes it first; you are asked to confirm.
              </p>
            )}
          </>
        )}
        {state && !state.possible && (
          <div className="space-y-2 rounded-md border border-warning/50 bg-warning/5 p-3">
            <p className="font-medium">It cannot be restarted from here</p>
            <p>{state.message}</p>
            {state.command && (
              <>
                <p className="text-muted-foreground">Between runs, stop it where it was started and, on the DAQ computer, run:</p>
                <code className="block break-words rounded border bg-background px-2 py-1 font-mono text-xs [overflow-wrap:anywhere]">
                  {state.command}
                </code>
              </>
            )}
          </div>
        )}
        <p className="text-xs text-muted-foreground">
          A restart is noted in <Link href="/troubleshoot?view=audit" className="underline underline-offset-2">Who did what</Link>.
        </p>
      </CardContent>
      {confirm && (
        <ConfirmAction
          open
          onOpenChange={(open) => { if (!open) setConfirm(null) }}
          title={confirm.run_going ? 'Restart the DAQ server during the run?' : 'Restart the DAQ server?'}
          description={
            <>
              {confirm.run_going && (
                <span className="mb-2 block font-semibold text-destructive">
                  A run is going. It is closed properly first — its data are kept and its end time recorded — but
                  nothing is acquired until someone starts the next run.
                </span>
              )}
              <span className="block">
                The server stops cleanly and is started again by its service. For about ten seconds nothing is
                acquired, monitored or alerted, and every open page waits. Nobody is logged out.
              </span>
            </>
          }
          confirmLabel={confirm.run_going ? 'Close the run and restart' : 'Restart server'}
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
      toast({ title: 'The support bundle was not made', description: 'The server did not answer. On the DAQ computer, standalone.py support-bundle makes the same file.', variant: 'destructive' })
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
          One zip file to send to whoever is helping you. It is made on the DAQ computer and downloaded to this one;
          nothing is sent anywhere by the program. You can open it and read it first.
        </p>
        {failed && <p className="text-muted-foreground">The server did not say what the bundle holds.</p>}
        {plan && (
          <div className="grid gap-4 md:grid-cols-2">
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
                {showFiles ? 'Hide' : 'Show'} the settings files ({plan.settings_files.length} included, {plan.left_out.length} left out)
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
        )}
        <div className="flex flex-wrap items-center gap-3">
          <Button onClick={download} disabled={downloading || !plan}>
            {downloading ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Download className="mr-1.5 h-4 w-4" />}
            Download the support bundle
          </Button>
          <span className="text-xs text-muted-foreground">
            The download is noted in <Link href="/troubleshoot?view=audit" className="underline underline-offset-2">Who did what</Link>.
          </span>
        </div>
        <p className="text-xs text-muted-foreground">
          If the server does not start, make the same file on the DAQ computer:{' '}
          <code className="font-mono">python scripts/standalone.py support-bundle --dir &lt;experiment directory&gt;</code>
        </p>
      </CardContent>
    </Card>
  )
}
