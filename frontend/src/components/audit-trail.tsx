'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { Ban, ChevronDown, ChevronRight, Download, History, Loader2, RefreshCw } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card, CardContent, CardDescription, CardHeader, CardTitle,
} from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import {
  AUDIT_KINDS, INSTALLATION_KINDS, NO_FILTERS,
  detailsText, outcomeLabel, periodProblem, wasRefused, whoLabel,
  type AuditEntry, type AuditFilters, type AuditScope,
} from '@/lib/audit'
import { exportAudit, getAudit } from '@/lib/audit-api'
import { formatDate, formatTime } from '@/lib/datetime'

/**
 * Who did what — the audit trail.
 *
 * The alert history next to it says what the DAQ did by itself; this says what
 * people asked of it, by account: who started and stopped which run, who
 * changed a register, a setting, an account. Refusals are in it too ("who
 * tried"), marked, since most of a night's entries are things that worked.
 */

const PAGE = 100

const errorText = (error: unknown, fallback: string): string => {
  const response = (error as { response?: { status?: number; data?: { error?: string; message?: string } } })?.response
  if (response?.status === 403) return 'This account may not read the audit trail.'
  return response?.data?.error ?? response?.data?.message ?? fallback
}

/** One entry: when, who, what; the refusal mark; the details on demand. */
function Entry({ entry, showRun = true }: { entry: AuditEntry; showRun?: boolean }) {
  const [open, setOpen] = useState(false)
  const refused = wasRefused(entry)
  const outcome = outcomeLabel(entry)
  const details = detailsText(entry)
  const when = new Date(entry.ts * 1000)

  return (
    <div className={`px-4 py-2.5 ${refused ? 'bg-destructive/5' : ''}`}>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <time dateTime={entry.at} title={entry.at}
              className="w-36 shrink-0 text-xs tabular-nums text-muted-foreground">
          {formatDate(when)} {formatTime(when)}
        </time>
        <span className={`w-28 shrink-0 truncate text-sm font-medium ${entry.user ? '' : 'italic text-muted-foreground'}`}
              title={entry.role ? `${whoLabel(entry)} (${entry.role})` : whoLabel(entry)}>
          {whoLabel(entry)}
        </span>
        <span className="min-w-0 flex-1 text-sm">
          {entry.summary}
          {showRun && entry.run !== null && !entry.summary.includes(`run ${entry.run}`) && (
            <Badge variant="outline" className="ml-2 text-xs">run {entry.run}</Badge>
          )}
          {outcome && (
            <Badge className="ml-2 gap-1 whitespace-nowrap bg-destructive/10 text-xs text-destructive">
              <Ban className="h-3 w-3" aria-hidden="true" />
              {outcome}
            </Badge>
          )}
        </span>
        <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
                className="inline-flex shrink-0 items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
          {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
          {open ? 'Hide details' : 'Show details'}
        </button>
      </div>
      {refused && entry.message && (
        <p className="mt-1 text-xs text-destructive sm:pl-[16.75rem]">The server answered: {entry.message}</p>
      )}
      {open && (
        <div className="mt-2 space-y-1 rounded-md border bg-muted/30 p-3 text-xs sm:ml-[16.75rem]">
          <p className="text-muted-foreground">
            {entry.method} {entry.path}
            {entry.status !== null && <> · answered {entry.status}</>}
            {entry.address && <> · from {entry.address}</>}
            {entry.role && <> · as {entry.role}</>}
          </p>
          <p className="font-mono text-muted-foreground">{entry.action}</p>
          {details
            ? <pre className="overflow-x-auto whitespace-pre-wrap break-words font-mono">{details}</pre>
            : <p className="text-muted-foreground">Nothing was sent with it.</p>}
          {details && (
            <p className="text-muted-foreground">
              What was asked for, shortened; passwords, tokens and keys are never kept.
            </p>
          )}
        </div>
      )}
    </div>
  )
}

/** Loads pages of entries for a set of filters; "older" appends the next page. */
function useAuditEntries(scope: AuditScope, filters: AuditFilters, run?: number, limit = PAGE) {
  const [entries, setEntries] = useState<AuditEntry[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // A slow answer to filters that have since changed must not replace the
  // entries of the ones on screen.
  const request = useRef(0)

  const load = useCallback(async () => {
    const mine = ++request.current
    setLoading(true)
    try {
      const page = await getAudit(scope, filters, { run, limit })
      if (mine !== request.current) return
      setEntries(page.entries)
      setCursor(page.next_cursor)
      setError(null)
    } catch (e) {
      if (mine !== request.current) return
      setEntries([])
      setCursor(null)
      setError(errorText(e, 'The DAQ server did not answer.'))
    } finally {
      if (mine === request.current) setLoading(false)
    }
  }, [scope, filters, run, limit])

  useEffect(() => { load() }, [load])

  const more = useCallback(async () => {
    if (!cursor) return
    const mine = request.current
    setLoadingMore(true)
    try {
      const page = await getAudit(scope, filters, { run, limit, cursor })
      if (mine !== request.current) return
      setEntries((current) => [...current, ...page.entries])
      setCursor(page.next_cursor)
    } catch (e) {
      setError(errorText(e, 'The older entries could not be read.'))
    } finally {
      setLoadingMore(false)
    }
  }, [scope, filters, run, limit, cursor])

  return { entries, loading, loadingMore, error, hasMore: !!cursor, reload: load, more }
}

export default function AuditTrail() {
  const { toast } = useToast()
  // The installation's entries are for its administrators, not this experiment's.
  const { isInstallationAdmin: isAdmin } = useAccount()
  const [scope, setScope] = useState<AuditScope>('experiment')
  // What is typed, and what has been asked for: the list follows the second,
  // so it does not reload on every key.
  const [draft, setDraft] = useState<AuditFilters>(NO_FILTERS)
  const [filters, setFilters] = useState<AuditFilters>(NO_FILTERS)
  const [exporting, setExporting] = useState(false)
  const { entries, loading, loadingMore, error, hasMore, reload, more } = useAuditEntries(scope, filters)

  const problem = periodProblem(draft)
  const filtered = JSON.stringify(filters) !== JSON.stringify(NO_FILTERS)
  const kinds = scope === 'installation' ? INSTALLATION_KINDS : AUDIT_KINDS

  const apply = (next: AuditFilters) => {
    setDraft(next)
    if (!periodProblem(next)) setFilters(next)
  }
  const change = (next: AuditScope) => {
    setScope(next)
    // The kinds of one are not the kinds of the other.
    apply({ ...draft, kind: '' })
  }

  const download = async () => {
    setExporting(true)
    try {
      const name = await exportAudit(scope, filters)
      toast({ title: 'Exported', description: name })
    } catch (e) {
      toast({ title: 'Nothing was exported', description: errorText(e, 'The DAQ server did not answer.'),
              variant: 'destructive' })
    } finally {
      setExporting(false)
    }
  }

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <CardTitle className="flex items-center gap-2">
              <History className="h-4 w-4" />
              Who did what
            </CardTitle>
            <CardDescription className="mt-1 max-w-2xl">
              {scope === 'installation'
                ? 'Logins, accounts, backups and the installation’s own settings, by account.'
                : 'Every change to this experiment, by account: runs, boards, calibrations, settings. '
                  + 'Looking is not recorded; passwords and tokens never are.'}
              {' '}An account shared by a shift cannot say which person acted:{' '}
              <Link href="/settings?view=users" className="underline underline-offset-2">
                give people their own
              </Link>.
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {isAdmin && (
              <div className="flex overflow-hidden rounded-lg border" role="group" aria-label="Which entries">
                {([['experiment', 'This experiment'], ['installation', 'Installation']] as const).map(([value, label]) => (
                  <button key={value} type="button" onClick={() => change(value)} aria-pressed={scope === value}
                          className={`px-3 py-1.5 text-xs font-medium transition-colors ${
                            scope === value ? 'bg-primary text-primary-foreground'
                                            : 'text-muted-foreground hover:text-foreground'}`}>
                    {label}
                  </button>
                ))}
              </div>
            )}
            <Button variant="outline" size="sm" onClick={() => reload()} disabled={loading}>
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
              Refresh
            </Button>
            <Button variant="outline" size="sm" onClick={download} disabled={exporting || loading || !!error}
                    title="Everything the filters match, as a CSV file">
              {exporting ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                         : <Download className="mr-1.5 h-3.5 w-3.5" />}
              Export
            </Button>
          </div>
        </div>

        {/* ── Filters ─────────────────────────────────────────────────────── */}
        <form className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-6"
              onSubmit={(e) => { e.preventDefault(); apply(draft) }}>
          <div className="space-y-1">
            <Label htmlFor="audit-user" className="text-xs">Person</Label>
            <Input id="audit-user" value={draft.user} placeholder="account name" autoComplete="off"
                   className="h-9" onChange={(e) => setDraft({ ...draft, user: e.target.value })} />
          </div>
          <div className="space-y-1">
            <Label htmlFor="audit-kind" className="text-xs">Kind of action</Label>
            <select id="audit-kind" value={draft.kind}
                    className="flex h-9 w-full rounded-md border border-input bg-background px-2 text-sm pointer-coarse:min-h-11"
                    onChange={(e) => apply({ ...draft, kind: e.target.value })}>
              {kinds.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
            </select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="audit-from" className="text-xs">From</Label>
            <Input id="audit-from" type="date" value={draft.from} max={draft.to || undefined} className="h-9"
                   onChange={(e) => apply({ ...draft, from: e.target.value })} />
          </div>
          <div className="space-y-1">
            <Label htmlFor="audit-to" className="text-xs">To</Label>
            <Input id="audit-to" type="date" value={draft.to} min={draft.from || undefined} className="h-9"
                   onChange={(e) => apply({ ...draft, to: e.target.value })} />
          </div>
          <div className="space-y-1">
            <Label htmlFor="audit-q" className="text-xs">Text</Label>
            <Input id="audit-q" value={draft.q} placeholder="threshold, run 412…" autoComplete="off"
                   className="h-9" onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
          </div>
          <div className="flex items-end gap-2">
            <Button type="submit" size="sm" className="h-9" disabled={!!problem}>Search</Button>
            {filtered && (
              <Button type="button" variant="ghost" size="sm" className="h-9" onClick={() => apply(NO_FILTERS)}>
                Clear
              </Button>
            )}
          </div>
          <label className="flex items-center gap-2 text-xs text-muted-foreground sm:col-span-2 lg:col-span-6">
            <input type="checkbox" checked={draft.refusedOnly} className="h-4 w-4"
                   onChange={(e) => apply({ ...draft, refusedOnly: e.target.checked })} />
            Only what was refused or failed
          </label>
          {problem && <p role="alert" className="text-xs text-destructive sm:col-span-2 lg:col-span-6">{problem}</p>}
        </form>
      </CardHeader>

      <CardContent className="p-0">
        {loading ? (
          <div className="flex items-center justify-center gap-2 py-16 text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Reading the audit trail…
          </div>
        ) : error ? (
          <div className="px-4 py-16 text-center text-sm">
            <p className="text-destructive">The audit trail could not be read.</p>
            <p className="mt-1 text-muted-foreground">{error}</p>
            <p className="mt-1 text-muted-foreground">This is not the same as nothing having been done.</p>
          </div>
        ) : entries.length === 0 ? (
          <p className="px-4 py-16 text-center text-sm text-muted-foreground">
            {filtered ? 'Nothing recorded matches these filters.'
                      : 'Nothing recorded yet. Entries start with the version that introduced the audit trail.'}
          </p>
        ) : (
          <>
            <div className="divide-y border-t">
              {entries.map((entry) => <Entry key={entry.id} entry={entry} />)}
            </div>
            <div className="flex items-center justify-between gap-3 border-t px-4 py-3 text-xs text-muted-foreground">
              <span>{entries.length} shown, newest first.</span>
              {hasMore
                ? (
                  <Button variant="outline" size="sm" onClick={more} disabled={loadingMore}>
                    {loadingMore && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
                    Show older
                  </Button>
                )
                : <span>That is all of them.</span>}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}

/**
 * A run's own history: who started it, who stopped it, who edited its notes,
 * its flag and its parameters since. For operators and administrators — a
 * viewer is not shown who did what, here or anywhere.
 */
export function RunHistory({ runNumber }: { runNumber: number }) {
  const { canOperate, role } = useAccount()
  if (role === undefined) return null
  if (!canOperate) {
    return (
      <p className="rounded-lg border border-dashed px-4 py-8 text-center text-sm text-muted-foreground">
        Who did what on this run is shown to operators and administrators.
      </p>
    )
  }
  return <RunHistoryList runNumber={runNumber} />
}

function RunHistoryList({ runNumber }: { runNumber: number }) {
  // One object for the life of the component: the entries reload when the
  // run changes, not on every render.
  const [filters] = useState<AuditFilters>(NO_FILTERS)
  const { entries, loading, loadingMore, error, hasMore, reload, more } =
    useAuditEntries('experiment', filters, runNumber, 50)

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle className="flex items-center gap-2 text-sm">
              <History className="h-4 w-4 text-primary" />
              History of run {runNumber}
            </CardTitle>
            <CardDescription className="mt-1">
              Who started and stopped it, and who has edited its notes, flag and parameters, newest first.
              What the DAQ did by itself (an automatic restart, a size limit) is in the alert history.
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => reload()} disabled={loading}>
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
              Refresh
            </Button>
            <Button asChild variant="ghost" size="sm">
              <Link href="/troubleshoot?view=audit">Everything</Link>
            </Button>
          </div>
        </div>
      </CardHeader>
      <CardContent className="p-0">
        {loading ? (
          <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Reading the history…
          </div>
        ) : error ? (
          <p className="px-4 py-10 text-center text-sm text-destructive">
            The history could not be read. {error}
          </p>
        ) : entries.length === 0 ? (
          <p className="px-4 py-10 text-center text-sm text-muted-foreground">
            Nothing is recorded for this run. Runs taken before the audit trail existed have no history.
          </p>
        ) : (
          <>
            <div className="divide-y border-t">
              {entries.map((entry) => <Entry key={entry.id} entry={entry} showRun={false} />)}
            </div>
            {hasMore && (
              <div className="border-t px-4 py-3 text-right">
                <Button variant="outline" size="sm" onClick={more} disabled={loadingMore}>
                  {loadingMore && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
                  Show older
                </Button>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  )
}
