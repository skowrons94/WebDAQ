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
      .catch((error) => setFailed(said(error, 'The backups could not be listed.'))), [])

  useEffect(() => { load() }, [load])

  async function backUpNow() {
    try {
      setBusy(true)
      const { backup } = await createBackup(!withoutCredentials, withTrends)
      toast({ title: 'Backup written', description: `${backup.name} (${formatBackupSize(backup.size)})` })
      await load()
    } catch (error) {
      toast({ title: 'No backup was made', description: said(error, 'The server could not write it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  async function automatic(on: boolean) {
    try {
      setBusy(true)
      const saved = await setAutomaticBackups(on)
      setList((l) => (l ? { ...l, automatic: saved.automatic } : l))
      toast({ title: saved.automatic ? 'Daily backups switched on' : 'Daily backups switched off' })
    } catch (error) {
      toast({ title: 'Not changed', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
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
        <Loader2 className="h-4 w-4 animate-spin" /> Loading the backups…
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
            <dd>Into a new directory, from a terminal; never over an experiment (see below).</dd>
          </dl>
          <p role="note" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
            <strong>Raw data files (.caendat, .h5, .root) are not in a backup,</strong> and the
            archives are on the same disk as the experiment: copy both elsewhere, the whole backups folder (logbook attachments sit beside the automatic archives).
          </p>
          <p className="text-sm text-muted-foreground">
            An archive holds the run database, the settings, the calibrations and each run&apos;s record
            files. The server makes one at start and one a day if something changed, and keeps the
            newest {list.keep_automatic}; those made here stay until removed.
          </p>
          <div className="flex items-start gap-2">
            <Checkbox id="backup-automatic" className="mt-0.5" disabled={busy} checked={list.automatic !== false}
              onCheckedChange={(checked) => automatic(checked === true)} />
            <Label htmlFor="backup-automatic" className="grid gap-0.5 font-normal">
              <span>Make a backup every day</span>
              <span className="text-xs text-muted-foreground">
                The installation&apos;s accounts are copied every day regardless.
              </span>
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
                <span>Leave out the passwords</span>
                <span className="text-xs text-muted-foreground">
                  For an archive handed to someone: no logbook, Grafana, Telegram or Zulip credentials.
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
                    The monitored trends, now {formatBackupSize(list.trends_bytes)}; a larger archive.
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
              No backup yet. The server makes the first one when it starts.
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
                      aria-label={`Download the backup of ${when(backup.created)}`}>
                      <Download className="mr-1.5 h-4 w-4" /> Download
                    </Button>
                    {backup.kind === 'manual' && (
                      <ConfirmAction
                        trigger={
                          <Button variant="outline" size="sm" disabled={busy}
                            aria-label={`Remove the backup of ${when(backup.created)}`}>
                            <Trash2 className="mr-1.5 h-4 w-4" /> Remove
                          </Button>
                        }
                        title="Remove this backup?"
                        description={`The archive of ${when(backup.created)} is deleted from the DAQ computer. Copies that were downloaded are not affected.`}
                        confirmLabel="Remove the backup"
                        onConfirm={() => remove(backup)}
                      />
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
          <p className="text-xs text-muted-foreground">
            An archive with passwords in it can be read by whoever has the file: keep it as private as
            the settings themselves.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <h3 className="text-sm font-semibold">Restoring one</h3>
          <p className="text-sm text-muted-foreground">
            On the DAQ computer, into a directory that does not exist yet:
          </p>
          <pre className="overflow-x-auto rounded-md border bg-muted/30 p-3 text-xs">
{`lunadaq backup verify  <archive.zip>
lunadaq backup restore <archive.zip> <new directory>`}
          </pre>
          <p className="text-sm text-muted-foreground">
            (On Windows: <code>webdaq backup …</code>; anywhere: <code>python scripts/standalone.py backup …</code>.) Then copy the
            raw data files into its <code>data/run&lt;N&gt;/</code> directories and open the
            new directory as an experiment (Settings, Installation). The accounts are not part of an experiment: they are copied on the
            same schedule into <code>backups/</code> of the installation directory.
          </p>
        </CardContent>
      </Card>
    </>
  )
}
