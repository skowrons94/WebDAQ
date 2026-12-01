'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { ChevronDown, Download, ExternalLink, Loader2, RefreshCw } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { EmptyState, ErrorState } from '@/components/ui/empty-state'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { StatusBadge } from '@/components/ui/status-badge'
import { toast } from '@/components/ui/use-toast'
import { PageHeader } from '@/components/page-header'
import { useAccount } from '@/hooks/use-account'
import {
  checkDatabases, downloadSupportBundle, getDiagnostics, getSupportBundlePlan, runRecoveryAction, setDiskWarning,
} from '@/lib/api'
import {
  badgeOf, bundleFileName, headline, itemsOf, logTime, parseDiskWarning,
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
      title="System"
      description="What the DAQ server checks about itself: each line says what was found and what to do."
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
        <p className="min-w-0 flex-1 basis-48 text-sm font-medium">{headline(report)}</p>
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

      {isInstallationAdmin && <SupportBundle />}
      {!isInstallationAdmin && (
        <p className="text-sm text-muted-foreground">
          An administrator of the installation can download a support bundle from this page: one file with these
          checks, the end of the server log and the settings without passwords, to send when asking for help.
        </p>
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
    <div className="px-4 py-3 sm:px-6" data-item={item.id} data-status={item.status}>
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
        <span className="text-xs text-muted-foreground">Reads every database once; a few seconds for a large one. Changes nothing.</span>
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
