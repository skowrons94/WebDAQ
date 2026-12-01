'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import {
  CheckCircle2, Copy, Download, ExternalLink, FolderOutput, Loader2, RefreshCw, ShieldCheck, Trash2, Upload, XCircle,
} from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { Label } from '@/components/ui/label'
import { Progress } from '@/components/ui/progress'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import {
  apiAddress, cancelExport, deleteExport, discardDeposit, downloadExport, getDeposits, getExports, publishDeposit,
  refreshDeposit, removeDeposit, resumeDeposit, stopDeposit, verifyExport,
} from '@/lib/api'
import {
  depositActions, depositPercent, depositStateLabel, downloadCommand, exportOutputText, exportStateLabel,
  formatSize, percent, publishWarning, repositoryName, runCount, runListText,
  type Deposit, type ExportJob,
} from '@/lib/export'
import { serverMessage } from '@/lib/logbook'
import { DepositDialog } from './deposit-dialog'
import { ExportDialog, saveBlob } from './export-dialog'

function when(iso: string | null | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString()
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

/**
 * Logbook, Exports: the datasets written on the acquisition computer, how far
 * the ones in progress are, and the deposits in the repository. What a page
 * that was closed or reloaded finds again.
 */
export function ExportsPanel() {
  const { toast } = useToast()
  const { canOperate, isExperimentAdmin } = useAccount()
  const [exports, setExports] = useState<ExportJob[] | null>(null)
  const [deposits, setDeposits] = useState<Deposit[]>([])
  const [folder, setFolder] = useState('')
  const [keepDays, setKeepDays] = useState(14)
  const [failed, setFailed] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [exporting, setExporting] = useState(false)
  const [newVersion, setNewVersion] = useState<Deposit | null>(null)
  const [publishing, setPublishing] = useState<Deposit | null>(null)
  const [understood, setUnderstood] = useState(false)
  const asked = useRef(false)

  const load = useCallback(async () => {
    try {
      const [found, deposited] = await Promise.all([getExports(), getDeposits()])
      setExports(found.exports)
      setFolder(found.folder)
      setKeepDays(found.keep_days)
      setDeposits(deposited)
      setFailed('')
      return deposited
    } catch (e) {
      setFailed(serverMessage(e, 'The exports could not be listed.'))
      return []
    }
  }, [])

  // Once, when an administrator opens the page: has a draft been published on
  // the repository itself meanwhile? Its DOI then goes onto the runs.
  useEffect(() => {
    load().then((found) => {
      if (asked.current || !isExperimentAdmin) return
      asked.current = true
      const waiting = found.filter((d) => d.status === 'draft' || d.status === 'submitted')
      if (waiting.length === 0) return
      Promise.allSettled(waiting.map((d) => refreshDeposit(d.id))).then(() => load())
    })
  }, [load, isExperimentAdmin])

  const working = (exports ?? []).some((e) => e.active || e.verifying) || deposits.some((d) => d.working)
  useEffect(() => {
    if (!working) return
    const timer = setInterval(load, 1500)
    return () => clearInterval(timer)
  }, [working, load])

  const act = async (id: string, what: () => Promise<unknown>, done: string, notDone: string) => {
    setBusy(id)
    try {
      await what()
      if (done) toast({ title: done })
      await load()
    } catch (e) {
      toast({ title: notDone, description: serverMessage(e, 'The server refused.'), variant: 'destructive' })
      await load()
    } finally {
      setBusy(null)
    }
  }

  const download = (job: ExportJob, part: string) => act(job.id, async () => {
    saveBlob(await downloadExport(job.id, job.outputs.length > 1 ? part : undefined), part)
  }, '', 'Not downloaded')

  if (exports === null) {
    return failed
      ? <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
      : <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading the exports…</p>
  }

  return (
    <div className="mx-auto grid w-full max-w-4xl gap-4">
      <Card>
        <CardContent className="space-y-3 pt-6">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0 flex-1 basis-72">
              <h3 className="text-sm font-semibold">Exports</h3>
              <p className="text-sm text-muted-foreground">
                Datasets of chosen runs, written on the acquisition computer in <code className="break-all">{folder}</code> and
                removed after {keepDays} days. Tick runs in the Runs tab to export those, or start here to choose by date, type or flag.
              </p>
            </div>
            {canOperate && (
              <Button onClick={() => setExporting(true)}><FolderOutput className="mr-1.5 h-4 w-4" /> Export data…</Button>
            )}
          </div>
          {failed && <p role="alert" className="text-sm text-destructive">{failed}</p>}
          {exports.length === 0 ? (
            <p className="rounded-md border border-dashed p-4 text-center text-sm text-muted-foreground">No export yet.</p>
          ) : (
            <ul className="divide-y rounded-md border">
              {exports.map((job) => (
                <li key={job.id} className="grid gap-2 p-3">
                  <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
                    <div className="min-w-0 flex-1 basis-64">
                      <p className="text-sm font-medium">
                        {job.description}
                        <span className={`ml-2 rounded border px-1.5 py-0.5 text-xs font-normal ${job.status === 'failed' || job.status === 'interrupted' ? 'border-destructive/50 text-destructive' : 'text-muted-foreground'}`}>
                          {exportStateLabel(job)}
                        </span>
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {when(job.created)}{job.by ? ` by ${job.by}` : ''}
                        {job.status === 'done' ? ` · ${exportOutputText(job)}` : ''}
                        {job.location ? ` · in ${job.location}` : job.expires ? ` · until ${new Date(job.expires).toLocaleDateString()}` : ''}
                      </p>
                    </div>
                    {canOperate && (
                      <div className="flex flex-wrap gap-2">
                        {job.active && (
                          <Button variant="outline" size="sm" disabled={busy === job.id}
                            onClick={() => act(job.id, () => cancelExport(job.id), 'Export stopped', 'Not stopped')}>Stop</Button>
                        )}
                        {job.status === 'done' && job.browser_download && (
                          <Button variant="outline" size="sm" disabled={busy === job.id} onClick={() => download(job, job.outputs[0].name)}>
                            <Download className="mr-1.5 h-4 w-4" /> Download
                          </Button>
                        )}
                        {job.status === 'done' && (
                          <Button variant="outline" size="sm" disabled={busy === job.id || !!job.verifying}
                            title="Read every file again and compare it with its checksum"
                            onClick={() => act(job.id, () => verifyExport(job.id), '', 'Not checked')}>
                            <ShieldCheck className="mr-1.5 h-4 w-4" /> Check
                          </Button>
                        )}
                        {!job.active && (
                          <ConfirmAction
                            trigger={<Button variant="outline" size="sm" disabled={busy === job.id || !!job.verifying} aria-label={`Remove the export of ${job.description}`}><Trash2 className="h-4 w-4" /></Button>}
                            title="Remove this export?"
                            description="Its files are deleted from the acquisition computer. The runs themselves are not touched, and the export can be made again."
                            confirmLabel="Remove the export"
                            onConfirm={() => act(job.id, () => deleteExport(job.id), 'Export removed', 'Not removed')}
                          />
                        )}
                      </div>
                    )}
                  </div>
                  {job.active && (
                    <div className="grid gap-1">
                      <Progress className="h-2" value={percent(job.done_bytes, job.total_bytes)} aria-label={`Progress of the export of ${job.description}`} />
                      <p className="truncate text-xs tabular-nums text-muted-foreground">
                        {job.status === 'waiting' ? 'Waiting for another export to finish'
                          : `${formatSize(job.done_bytes)} of ${formatSize(job.total_bytes)}${job.current ? ` · ${job.current}` : ''}`}
                      </p>
                    </div>
                  )}
                  {job.verifying && (
                    <p className="flex items-center gap-2 text-xs text-muted-foreground">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" /> Reading every file again: {formatSize(job.verifying.done_bytes)} of {formatSize(job.verifying.total_bytes)}
                    </p>
                  )}
                  {job.verified && !job.verifying && (job.verified.ok ? (
                    <p className="flex items-center gap-2 text-xs text-emerald-700 dark:text-emerald-400">
                      <CheckCircle2 className="h-3.5 w-3.5" /> Checked {when(job.verified.at)}: all {job.verified.files_checked} files are whole.
                    </p>
                  ) : (
                    <div role="alert" className="text-xs text-destructive">
                      <p className="flex items-center gap-2"><XCircle className="h-3.5 w-3.5" /> Checked {when(job.verified.at)}: this export is not whole.</p>
                      <ul className="ml-6 list-disc">{job.verified.problems.slice(0, 5).map((p) => <li key={p}>{p}</li>)}</ul>
                    </div>
                  ))}
                  {job.error && <p role="alert" className="text-xs text-destructive">{job.error}</p>}
                  {job.status === 'done' && (!job.browser_download || job.outputs.length > 1) && (
                    <div className="grid gap-1 text-xs text-muted-foreground">
                      <p>On the acquisition computer: <code className="break-all">{job.directory}</code></p>
                      {job.downloadable && job.outputs.map((output) => (
                        <p key={output.name} className="flex flex-wrap items-center gap-x-2">
                          <span className="break-all">{output.name} ({formatSize(output.bytes)})</span>
                          {output.bytes <= 1024 ** 3 && canOperate && (
                            <button type="button" className="underline underline-offset-2" onClick={() => download(job, output.name)}>download</button>
                          )}
                          <button type="button" className="inline-flex items-center gap-1 underline underline-offset-2"
                            title="Copy a command that fetches this file with an API token"
                            onClick={async () => toast(await copyText(downloadCommand(apiAddress(), job, output.name))
                              ? { title: 'Command copied', description: 'Set WEBDAQ_TOKEN to an API token (Settings, My account) and run it; it goes on after an interruption.' }
                              : { title: 'Could not copy', variant: 'destructive' })}>
                            <Copy className="h-3 w-3" /> curl command
                          </button>
                        </p>
                      ))}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Deposits in a repository</h3>
            <p className="text-sm text-muted-foreground">
              Runs sent to a data repository, which gives them a DOI. A draft is not public; it is published by a person,
              there or here. {isExperimentAdmin
                ? <>To deposit, choose runs, press Export data and then “Deposit in a repository”. The repository is set under <Link className="underline underline-offset-2" href="/settings?view=repository">Settings, Data repository</Link>.</>
                : 'Depositing is done by an administrator of this experiment.'}
            </p>
          </div>
          {deposits.length === 0 ? (
            <p className="rounded-md border border-dashed p-4 text-center text-sm text-muted-foreground">Nothing has been deposited.</p>
          ) : (
            <ul className="divide-y rounded-md border">
              {deposits.map((deposit) => {
                const can = depositActions(deposit, isExperimentAdmin)
                const idle = busy !== deposit.id
                return (
                  <li key={deposit.id} className="grid gap-2 p-3">
                    <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
                      <div className="min-w-0 flex-1 basis-64">
                        <p className="text-sm font-medium">
                          {deposit.title}
                          <span className={`ml-2 rounded border px-1.5 py-0.5 text-xs font-normal ${deposit.status === 'published' ? 'border-emerald-600/50 text-emerald-700 dark:text-emerald-400' : 'text-muted-foreground'}`}>
                            {depositStateLabel(deposit.status)}
                          </span>
                          {deposit.test && <span className="ml-2 rounded border border-amber-500/50 px-1.5 py-0.5 text-xs font-normal text-amber-700 dark:text-amber-400">test repository</span>}
                        </p>
                        <p className="text-xs text-muted-foreground">
                          {runCount(deposit.runs.length)} ({runListText(deposit.runs, 5)}) · {repositoryName(deposit.base_url)} · {when(deposit.created)}{deposit.by ? ` by ${deposit.by}` : ''}
                        </p>
                        <p className="text-xs">
                          DOI{deposit.status === 'published' ? '' : ' (reserved, does not work yet)'}: <span className="font-mono">{deposit.doi}</span>
                          {deposit.html_url && (
                            <a href={deposit.html_url} target="_blank" rel="noreferrer" className="ml-2 inline-flex items-center gap-1 underline underline-offset-2">
                              {deposit.status === 'published' ? 'the record' : 'read the draft'} <ExternalLink className="h-3 w-3" />
                            </a>
                          )}
                        </p>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {can.stop && <Button variant="outline" size="sm" disabled={!idle} onClick={() => act(deposit.id, () => stopDeposit(deposit.id), 'Stopped', 'Not stopped')}>Stop</Button>}
                        {can.resume && <Button size="sm" disabled={!idle} onClick={() => act(deposit.id, () => resumeDeposit(deposit.id), 'Going on', 'Could not go on')}>Go on</Button>}
                        {can.refresh && (
                          <Button variant="outline" size="sm" disabled={!idle} title="Ask the repository whether the draft was published there"
                            onClick={() => act(deposit.id, () => refreshDeposit(deposit.id), '', 'The repository did not answer')}>
                            <RefreshCw className="h-4 w-4" />
                          </Button>
                        )}
                        {can.publish && <Button size="sm" disabled={!idle} onClick={() => { setUnderstood(false); setPublishing(deposit) }}><Upload className="mr-1.5 h-4 w-4" /> Publish…</Button>}
                        {can.newVersion && <Button variant="outline" size="sm" disabled={!idle} onClick={() => setNewVersion(deposit)}>New version…</Button>}
                        {can.discard && (
                          <ConfirmAction
                            trigger={<Button variant="outline" size="sm" disabled={!idle}>Discard the draft</Button>}
                            title="Discard this draft?"
                            description={`The draft and the files sent so far are removed from ${repositoryName(deposit.base_url)}. Its reserved DOI is given up. The runs here are not touched.`}
                            confirmLabel="Discard the draft"
                            onConfirm={() => act(deposit.id, () => discardDeposit(deposit.id), 'Draft discarded', 'Not discarded')}
                          />
                        )}
                        {can.remove && (
                          <ConfirmAction
                            trigger={<Button variant="outline" size="sm" disabled={!idle} aria-label={`Take ${deposit.title} off the list`}><Trash2 className="h-4 w-4" /></Button>}
                            title="Take this deposit off the list?"
                            description={deposit.status === 'published'
                              ? 'It is on a test repository: its DOI is taken off the runs again, and each run gets back the DOI it had before.'
                              : 'It is only removed from this list.'}
                            confirmLabel="Take it off the list"
                            onConfirm={() => act(deposit.id, () => removeDeposit(deposit.id), 'Removed from the list', 'Not removed')}
                          />
                        )}
                      </div>
                    </div>
                    {deposit.working && (
                      <div className="grid gap-1">
                        <Progress className="h-2" value={depositPercent(deposit)} aria-label={`Progress of the deposit ${deposit.title}`} />
                        <p className="text-xs tabular-nums text-muted-foreground">
                          {deposit.status === 'building' ? 'Writing the dataset'
                            : `Sending: ${formatSize(deposit.done_bytes)} of ${formatSize(deposit.total_bytes)}, file ${Math.min(deposit.files.length, deposit.files.filter((f) => f.status === 'done').length + 1)} of ${deposit.files.length}`}
                        </p>
                      </div>
                    )}
                    {deposit.status === 'draft' && (
                      <p className="text-xs text-muted-foreground">All files have arrived. Read the draft on the repository, then publish it there or here.</p>
                    )}
                    {deposit.error && <p role="alert" className="text-xs text-destructive">{deposit.error}</p>}
                    {deposit.status === 'published' && deposit.citation && (
                      <p className="text-xs text-muted-foreground">Cite as: {deposit.citation}</p>
                    )}
                  </li>
                )
              })}
            </ul>
          )}
        </CardContent>
      </Card>

      <ExportDialog open={exporting} onOpenChange={(on) => { setExporting(on); if (!on) void load() }} chooseByFilter />
      {newVersion && (
        <DepositDialog open onOpenChange={(on) => { if (!on) { setNewVersion(null); void load() } }}
          selection={{ runs: newVersion.runs }} contents={newVersion.contents} versionOf={newVersion.id} />
      )}
      {publishing && (
        <ConfirmAction
          open onOpenChange={(on) => { if (!on) setPublishing(null) }}
          title={`Publish “${publishing.title}”?`}
          description={<>{publishWarning(publishing).map((line) => <p key={line}>{line}</p>)}</>}
          confirmLabel={understood ? 'Publish for good' : 'Tick the box to publish'}
          onConfirm={() => {
            const deposit = publishing
            setPublishing(null)
            if (!understood) {
              toast({ title: 'Not published', description: 'The box was not ticked.' })
              return
            }
            return act(deposit.id, () => publishDeposit(deposit.id),
              deposit.community ? 'Sent to the community\'s curators' : 'Published: the DOI is on the runs', 'Not published')
          }}
        >
          <div className="flex items-start gap-2">
            <Checkbox id="publish-understood" className="mt-0.5" checked={understood} onCheckedChange={(on) => setUnderstood(on === true)} />
            <Label htmlFor="publish-understood" className="font-normal">I have read the draft on the repository, and I understand that publishing cannot be undone.</Label>
          </div>
        </ConfirmAction>
      )}
    </div>
  )
}
