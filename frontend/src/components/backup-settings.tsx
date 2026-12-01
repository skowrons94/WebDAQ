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

  return (
    <>
      <Card>
        <CardContent className="space-y-3 pt-6">
          <div>
            <h3 className="text-sm font-semibold">What a backup is</h3>
            <p className="text-sm text-muted-foreground">
              One archive with the run database (the logbook), every settings file, the calibrations
              and the small record files of each run (metadata, ROIs, current, rates). The server
              writes one when it starts and one a day while it runs, unless nothing changed, and
              keeps the newest {list.keep_automatic}; the ones made here stay until removed.
              The trends on the Stats page (months of rates and monitored values) are not in
              it unless you tick the box below: what a run needs of them is in its own record files.
            </p>
            <p className="mt-2 text-sm text-muted-foreground">
              Files attached to logbook entries are kept once for all the automatic archives, in
              the <code>attachments</code> folder next to them, and not in each archive: copy the
              whole backups folder to keep them together. A backup made here holds everything in
              the one file, attachments included — that is the one to hand to someone.
            </p>
          </div>
          <div className="flex items-start gap-2">
            <Checkbox id="backup-automatic" className="mt-0.5" disabled={busy} checked={list.automatic !== false}
              onCheckedChange={(checked) => automatic(checked === true)} />
            <Label htmlFor="backup-automatic" className="grid gap-0.5 font-normal">
              <span>Make a backup every day</span>
              <span className="text-xs text-muted-foreground">
                Switched off, archives are only made with the button below. The accounts of the
                installation are still copied every day.
              </span>
            </Label>
          </div>
          <p role="note" className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
            <strong>The raw data are not in a backup.</strong> The data files of the runs
            (.caendat, .h5, .root) have to be copied separately. And the archives are on the same
            disk as the experiment (<code className="break-all">{list.directory}</code>): download
            them, or have that directory copied to another computer, or a disk failure takes both.
          </p>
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
                  Without the logbook, Grafana, Telegram and Zulip settings: for an archive that is handed to someone.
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
                    Everything the built-in store of rates and monitored values holds, now {formatBackupSize(list.trends_bytes)}.
                    Takes longer and makes a larger archive.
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
            From a terminal on the DAQ computer, into a directory that does not exist yet — never
            over an experiment, so nothing can be overwritten:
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
