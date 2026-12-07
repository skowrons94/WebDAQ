'use client'

import { useCallback, useEffect, useState } from 'react'
import { Archive, Download, Loader2, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Label } from '@/components/ui/label'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useToast } from '@/components/ui/use-toast'
import {
  createBackup, deleteBackup, downloadBackup, getBackups, setAutomaticBackups, type BackupInfo, type BackupList,
} from '@/lib/api'
import { formatDateTime } from '@/lib/datetime'

const said = (error: unknown, fallback: string): string =>
  (error as { response?: { data?: { message?: string } } })?.response?.data?.message || fallback

export function formatBackupSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`
}

function when(iso: string): string {
  return formatDateTime(iso, { seconds: true, empty: iso })
}

/** What an archive holds, in a few words. */
function holds(backup: BackupInfo): string {
  if (!backup.readable || !backup.included) return 'cannot be read'
  const i = backup.included
  const parts = [i.database ? 'run database' : 'no run database',
    `${i.conf} settings files`, `records of ${i.runs} ${i.runs === 1 ? 'run' : 'runs'}`]
  if (backup.includes_trends) parts.push('with trends')
  if (backup.includes_credentials === false) parts.push('without passwords')
  if (backup.attachments_outside) {
    parts.push(`${backup.attachments_outside} logbook ${backup.attachments_outside === 1 ? 'attachment' : 'attachments'} kept next to it`)
  }
  return parts.join(', ')
}

/**
 * Settings → Backups (administrators): the archives of this experiment's
 * records, one made now, and how to get one back. Restoring is not offered
 * here on purpose: it is done from a terminal, into a new directory.
 */
export function BackupSettings() {
  const { toast } = useToast()
  const [list, setList] = useState<BackupList | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [withoutCredentials, setWithoutCredentials] = useState(false)
  // The trends (the built-in store of rates) are large and not needed to
  // read the runs again: in an archive only when asked for.
  const [withTrends, setWithTrends] = useState(false)

  const load = useCallback(() =>
    getBackups()
      .then((data) => { setList(data); setFailed(null) })
      .catch((error) => setFailed(said(error, 'Could not list the backups.'))), [])

  useEffect(() => { load() }, [load])

  async function backUpNow() {
    try {
      setBusy(true)
      const { backup } = await createBackup(!withoutCredentials, withTrends)
      toast({ title: 'Backup written', description: `${backup.name} (${formatBackupSize(backup.size)})` })
      await load()
    } catch (error) {
      toast({ title: 'Backup failed', description: said(error, 'The server could not write it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  async function automatic(on: boolean) {
    try {
      setBusy(true)
      const saved = await setAutomaticBackups(on)
      setList((l) => (l ? { ...l, automatic: saved.automatic } : l))
      toast({ title: saved.automatic ? 'Daily backups on' : 'Daily backups off' })
    } catch (error) {
      toast({ title: 'Not changed', description: said(error, 'The server refused it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  async function download(backup: BackupInfo) {
    try {
      setBusy(true)
      // Fetched with the session and handed to the browser: a plain link
      // would carry no login.
      const blob = await downloadBackup(backup.name)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${list?.experiment || 'experiment'}-${backup.name}`
      document.body.appendChild(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 10_000)
    } catch (error) {
      toast({ title: 'Not downloaded', description: said(error, 'The server did not send the archive.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  async function remove(backup: BackupInfo) {
    try {
      setBusy(true)
      const result = await deleteBackup(backup.name)
      setList((l) => (l ? { ...l, backups: result.backups } : l))
      toast({ title: 'Backup removed' })
    } catch (error) {
      toast({ title: 'Not removed', description: said(error, 'The server did not remove it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  if (failed && !list) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }
  if (!list) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading…
      </p>
    )
  }

  const latest = list.backups.filter((b) => b.readable)
    .reduce<BackupInfo | null>((a, b) => (!a || b.created > a.created ? b : a), null)

  return (
    <>
      <Card>
        <CardContent className="space-y-3 pt-6">
          {/* Before any control: the latest good archive, where it is, and
              what a restore touches. */}
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm" data-testid="backup-summary">
            <dt className="text-muted-foreground">Latest</dt>
            <dd>
              {latest
                ? <>{when(latest.created)} ({latest.kind === 'auto' ? 'automatic' : 'manual'}, {formatBackupSize(latest.size)})</>
                : <span className="text-warning">None yet</span>}
            </dd>
            <dt className="text-muted-foreground">Kept in</dt>
            <dd className="break-all font-mono text-xs leading-5">{list.directory}</dd>
            <dt className="text-muted-foreground">Restore</dt>
            <dd>From a terminal, into a new directory</dd>
          </dl>
          <p role="note" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
            <strong>Raw data files (.caendat, .h5, .root) are not in a backup.</strong> The archives
            are on the same disk as the experiment. Copy the raw data and the whole backups folder elsewhere.
          </p>
          <p className="text-sm text-muted-foreground">
            One automatic backup at start and one a day if something changed. The newest{' '}
            {list.keep_automatic} are kept. Manual backups stay until removed.
          </p>
          <div className="flex items-start gap-2">
            <Checkbox id="backup-automatic" className="mt-0.5" disabled={busy} checked={list.automatic !== false}
              onCheckedChange={(checked) => automatic(checked === true)} />
            <Label htmlFor="backup-automatic" className="grid gap-0.5 font-normal">
              <span>Back up every day</span>
            </Label>
          </div>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
            <Button onClick={backUpNow} disabled={busy}>
              {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Archive className="mr-1.5 h-4 w-4" />}
              Back up now
            </Button>
            <div className="flex items-start gap-2">
              <Checkbox id="backup-without-credentials" className="mt-0.5" disabled={busy}
                checked={withoutCredentials} onCheckedChange={(checked) => setWithoutCredentials(checked === true)} />
              <Label htmlFor="backup-without-credentials" className="grid gap-0.5 font-normal">
                <span>Leave out passwords</span>
                <span className="text-xs text-muted-foreground">
                  No passwords, tokens or keys (logbook, Grafana, e-mail, Telegram, Zulip, webhooks, repository).
                </span>
              </Label>
            </div>
            {list.trends_bytes != null && (
              <div className="flex items-start gap-2">
                <Checkbox id="backup-with-trends" className="mt-0.5" disabled={busy}
                  checked={withTrends} onCheckedChange={(checked) => setWithTrends(checked === true)} />
                <Label htmlFor="backup-with-trends" className="grid gap-0.5 font-normal">
                  <span>Include trends</span>
                  <span className="text-xs text-muted-foreground">
                    {formatBackupSize(list.trends_bytes)} more
                  </span>
                </Label>
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <h3 className="text-sm font-semibold">Backups of {list.experiment || 'this experiment'}</h3>
          {failed && <p role="alert" className="text-sm text-destructive">{failed}</p>}
          {list.backups.length === 0 ? (
            <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">
              No backup yet.
            </p>
          ) : (
            <ul className="divide-y rounded-md border">
              {list.backups.map((backup) => (
                <li key={backup.name} className="flex flex-wrap items-center gap-x-4 gap-y-2 p-3">
                  <div className="min-w-0 flex-1 basis-56">
                    <p className="text-sm font-medium">
                      {when(backup.created)}
                      <span className="ml-2 rounded border px-1.5 py-0.5 text-xs font-normal text-muted-foreground">
                        {backup.kind === 'auto' ? 'automatic' : 'manual'}
                      </span>
                    </p>
                    <p className={`text-xs ${backup.readable ? 'text-muted-foreground' : 'text-destructive'}`}>
                      {formatBackupSize(backup.size)} · {holds(backup)}
                    </p>
                  </div>
                  <div className="flex gap-2">
                    <Button variant="outline" size="sm" disabled={busy} onClick={() => download(backup)}
                      aria-label={`Download backup of ${when(backup.created)}`}>
                      <Download className="mr-1.5 h-4 w-4" /> Download
                    </Button>
                    {backup.kind === 'manual' && (
                      <ConfirmAction
                        trigger={
                          <Button variant="outline" size="sm" disabled={busy}
                            aria-label={`Remove backup of ${when(backup.created)}`}>
                            <Trash2 className="mr-1.5 h-4 w-4" /> Remove
                          </Button>
                        }
                        title="Remove this backup?"
                        description={`Deletes the archive of ${when(backup.created)} from the DAQ computer. Downloaded copies stay.`}
                        confirmLabel="Remove"
                        onConfirm={() => remove(backup)}
                      />
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
          <p className="text-xs text-muted-foreground">
            Anyone with an archive can read the passwords in it. Keep it private.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <h3 className="text-sm font-semibold">Restore</h3>
          <p className="text-sm text-muted-foreground">
            On the DAQ computer, into a new directory:
          </p>
          <pre className="overflow-x-auto rounded-md border bg-muted/30 p-3 text-xs">
{`lunadaq backup verify  <archive.zip>
lunadaq backup restore <archive.zip> <new directory>`}
          </pre>
          <p className="text-sm text-muted-foreground">
            On Windows use <code>webdaq backup …</code>, anywhere <code>python scripts/standalone.py backup …</code>.
            Copy the raw data into its <code>data/run&lt;N&gt;/</code> directories, then open the new
            directory under Settings → Experiments → Add an existing folder. Accounts are backed up separately, into{' '}
            <code>backups/</code> of the installation directory.
          </p>
        </CardContent>
      </Card>
    </>
  )
}
