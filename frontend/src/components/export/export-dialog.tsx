'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, Check, Download, FolderOutput, Loader2, Upload } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Progress } from '@/components/ui/progress'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import {
  cancelExport, createExport, downloadExport, downloadRunTable, estimateExport, getExport, getExportOptions,
  type RunType,
} from '@/lib/api'
import {
  NO_RUN_FILTER, chosenBytes, chosenFiles, defaultContents, exportProblem, exportStateLabel, filterSelection,
  fitsOnDisk, formatSize, percent, runCount, runListText,
  type ExportEstimate, type ExportFormat, type ExportJob, type ExportOptions, type ExportSelection, type RunFilter,
} from '@/lib/export'
import { serverMessage } from '@/lib/logbook'
import { DepositDialog } from './deposit-dialog'

/** Hand a file the server sent to the browser's own download. */
export function saveBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

const FLAGS = [{ value: 'good', label: 'Good' }, { value: 'unknown', label: 'Unknown' }, { value: 'bad', label: 'Bad' }]

export interface ExportDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The runs ticked in the table, or the one run of a run's page. */
  selected?: number[]
  /** The runs the table shows with its filters, when that is not all of them. */
  filtered?: number[]
  /** Offer to choose by date, type and flag (the logbook; not a single run's page). */
  chooseByFilter?: boolean
  runTypes?: RunType[]
}

type Source = 'selected' | 'filtered' | 'filter'

/**
 * Export runs as a dataset: which runs, what goes in, how large it will be,
 * and then how far it is. The dataset is written on the acquisition computer
 * in the background; closing the dialog does not stop it (Logbook, Exports).
 */
export function ExportDialog({ open, onOpenChange, selected = [], filtered = [], chooseByFilter = false, runTypes = [] }: ExportDialogProps) {
  const { toast } = useToast()
  const { isExperimentAdmin, canOperate } = useAccount()
  const [options, setOptions] = useState<ExportOptions | null>(null)
  const [source, setSource] = useState<Source>('selected')
  const [filter, setFilter] = useState<RunFilter>(NO_RUN_FILTER)
  const [contents, setContents] = useState<string[]>([])
  const [format, setFormat] = useState<ExportFormat>('zip')
  const [compress, setCompress] = useState(false)
  const [location, setLocation] = useState('')
  const [estimate, setEstimate] = useState<ExportEstimate | null>(null)
  const [estimateProblem, setEstimateProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const [job, setJob] = useState<ExportJob | null>(null)
  const [depositing, setDepositing] = useState(false)
  const asked = useRef(0)

  // Each time it opens: as the table stands now.
  useEffect(() => {
    if (!open) return
    setJob(null)
    setEstimate(null)
    setEstimateProblem('')
    setSource(selected.length ? 'selected' : filtered.length ? 'filtered' : 'filter')
    getExportOptions().then((o) => {
      setOptions(o)
      setContents((current) => current.length ? current : defaultContents(o.contents))
    }).catch((e) => setEstimateProblem(serverMessage(e, 'The server did not answer.')))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const selection = useMemo<ExportSelection | string>(() => {
    if (source === 'selected') return selected.length ? { runs: selected } : 'No run is ticked.'
    if (source === 'filtered') return filtered.length ? { runs: filtered } : 'No run matches the filters of the table.'
    return filterSelection(filter)
  }, [source, selected, filtered, filter])
  const selectionKey = JSON.stringify(selection)

  // One estimate of everything per choice of runs: ticking a box then needs no request.
  useEffect(() => {
    if (!open || job) return
    if (typeof selection === 'string') { setEstimate(null); setEstimateProblem(selection); return }
    const mine = ++asked.current
    setEstimate(null)
    setEstimateProblem('')
    const timer = setTimeout(() => {
      estimateExport(selection, location || null)
        .then((found) => { if (mine === asked.current) setEstimate(found) })
        .catch((e) => { if (mine === asked.current) setEstimateProblem(serverMessage(e, 'The size could not be worked out.')) })
    }, 250)
    return () => clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, selectionKey, location, !!job])

  // While it is being written: ask how far it is.
  useEffect(() => {
    if (!open || !job || !job.active) return
    const timer = setInterval(() => {
      getExport(job.id).then(setJob).catch(() => { /* the next tick asks again */ })
    }, 1000)
    return () => clearInterval(timer)
  }, [open, job])

  const toggle = (key: string, on: boolean) =>
    setContents((current) => on ? [...current.filter((k) => k !== key), key] : current.filter((k) => k !== key))

  const bytes = chosenBytes(estimate, contents)
  const problem = estimateProblem || exportProblem(estimate, contents)
  const ready = !problem && typeof selection !== 'string'

  const start = async () => {
    if (typeof selection === 'string') return
    setBusy(true)
    try {
      // The runs the dialog showed, by number: what is written is what was read.
      const chosen: ExportSelection = estimate && estimate.runs.length ? { runs: estimate.runs } : selection
      setJob(await createExport({ selection: chosen, contents, format, compress, location: location || null }))
    } catch (e) {
      toast({ title: 'Not started', description: serverMessage(e, 'The server did not start the export.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  const stop = async () => {
    if (!job) return
    try {
      setJob(await cancelExport(job.id))
    } catch (e) {
      toast({ title: 'Not stopped', description: serverMessage(e, 'The server did not stop the export.'), variant: 'destructive' })
    }
  }

  const download = useCallback(async (finished: ExportJob) => {
    setBusy(true)
    try {
      saveBlob(await downloadExport(finished.id), finished.outputs[0].name)
    } catch (e) {
      toast({ title: 'Not downloaded', description: serverMessage(e, 'The server did not send the file.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }, [toast])

  const table = async (kind: 'csv' | 'json') => {
    try {
      saveBlob(await downloadRunTable(kind, estimate?.runs), `runs.${kind}`)
    } catch (e) {
      toast({ title: 'Not downloaded', description: serverMessage(e, 'The server did not send the table.'), variant: 'destructive' })
    }
  }

  const sources: { value: Source; label: string }[] = []
  if (selected.length) sources.push({ value: 'selected', label: selected.length === 1 ? `Run ${selected[0]}` : `The ${runCount(selected.length)} ticked: ${runListText(selected, 4)}` })
  if (filtered.length) sources.push({ value: 'filtered', label: `The ${runCount(filtered.length)} the table shows with its filters` })
  if (chooseByFilter) sources.push({ value: 'filter', label: 'Runs by date, type or flag' })

  return (
    <>
      <Dialog open={open && !depositing} onOpenChange={onOpenChange}>
        <DialogContent className="max-w-2xl">
          {job ? (
            <ExportProgress job={job} busy={busy} onStop={stop} onDownload={() => download(job)}
              onClose={() => onOpenChange(false)} />
          ) : (
            <>
              <DialogHeader>
                <DialogTitle>Export data</DialogTitle>
                <DialogDescription>
                  A dataset that explains itself: the files you choose, a README with the table of runs,
                  and a list of every file with its checksum. It is written on the acquisition computer.
                </DialogDescription>
              </DialogHeader>

              <fieldset className="grid gap-2">
                <legend className="mb-1 text-sm font-medium">Which runs</legend>
                {sources.length > 1 ? sources.map((s) => (
                  <label key={s.value} className="flex items-start gap-2 text-sm">
                    <input type="radio" name="export-source" className="mt-1" checked={source === s.value}
                      onChange={() => setSource(s.value)} />
                    <span>{s.label}</span>
                  </label>
                )) : <p className="text-sm">{sources[0]?.label ?? 'No run is chosen.'}</p>}
                {source === 'filter' && chooseByFilter && (
                  <div className="grid gap-3 rounded-md border p-3 sm:grid-cols-2">
                    <div className="grid gap-1">
                      <Label htmlFor="export-from">Started from</Label>
                      <Input id="export-from" type="date" value={filter.from}
                        onChange={(e) => setFilter({ ...filter, from: e.target.value })} />
                    </div>
                    <div className="grid gap-1">
                      <Label htmlFor="export-to">to (that day included)</Label>
                      <Input id="export-to" type="date" value={filter.to}
                        onChange={(e) => setFilter({ ...filter, to: e.target.value })} />
                    </div>
                    <div className="grid gap-1">
                      <span className="text-sm font-medium">Run type</span>
                      <div className="flex flex-wrap gap-x-4 gap-y-1">
                        {runTypes.map((type) => (
                          <label key={type.value} className="flex items-center gap-1.5 text-sm">
                            <Checkbox checked={filter.runTypes.includes(type.value)}
                              onCheckedChange={(on) => setFilter({ ...filter, runTypes: on === true
                                ? [...filter.runTypes, type.value] : filter.runTypes.filter((t) => t !== type.value) })} />
                            {type.label}
                          </label>
                        ))}
                      </div>
                    </div>
                    <div className="grid gap-1">
                      <span className="text-sm font-medium">Quality flag</span>
                      <div className="flex flex-wrap gap-x-4 gap-y-1">
                        {FLAGS.map((flag) => (
                          <label key={flag.value} className="flex items-center gap-1.5 text-sm">
                            <Checkbox checked={filter.flags.includes(flag.value)}
                              onCheckedChange={(on) => setFilter({ ...filter, flags: on === true
                                ? [...filter.flags, flag.value] : filter.flags.filter((f) => f !== flag.value) })} />
                            {flag.label}
                          </label>
                        ))}
                      </div>
                    </div>
                    <p className="text-xs text-muted-foreground sm:col-span-2">
                      Nothing chosen means every run. {estimate ? `Matches ${runCount(estimate.n_runs)}${estimate.n_runs ? `: ${runListText(estimate.runs, 6)}` : ''}.` : ''}
                    </p>
                  </div>
                )}
              </fieldset>

              <fieldset className="grid gap-2">
                <legend className="mb-1 text-sm font-medium">What goes in</legend>
                <ul className="grid gap-2">
                  {(options?.contents ?? []).map((item) => {
                    const found = estimate?.by_content[item.key]
                    const none = !!estimate && (found?.files ?? 0) === 0
                    return (
                      <li key={item.key} className="flex items-start gap-2">
                        <Checkbox id={`export-${item.key}`} className="mt-0.5" checked={contents.includes(item.key)}
                          onCheckedChange={(on) => toggle(item.key, on === true)} />
                        <Label htmlFor={`export-${item.key}`} className="grid flex-1 gap-0.5 font-normal">
                          <span className="flex items-baseline justify-between gap-3">
                            <span className="font-medium">{item.label}</span>
                            <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                              {!estimate ? '' : none ? 'none' : `${found!.files} ${found!.files === 1 ? 'file' : 'files'}, ${formatSize(found!.bytes)}`}
                            </span>
                          </span>
                          <span className="text-xs text-muted-foreground">{item.description}</span>
                        </Label>
                      </li>
                    )
                  })}
                </ul>
                <p className="text-xs text-muted-foreground">
                  Always included: the README, the run table (runs.csv), the description for programs
                  (RO-Crate) and a small program that checks the files.
                </p>
              </fieldset>

              <div className="grid gap-3 sm:grid-cols-2">
                <div className="grid gap-1">
                  <Label htmlFor="export-format">Written as</Label>
                  <Select value={format} onValueChange={(v) => setFormat(v as ExportFormat)}>
                    <SelectTrigger id="export-format"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {(options?.formats ?? []).map((f) => <SelectItem key={f.key} value={f.key}>{f.label}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
                {isExperimentAdmin && (options?.locations.length ?? 0) > 0 && (
                  <div className="grid gap-1">
                    <Label htmlFor="export-location">Written to</Label>
                    <Select value={location || '-'} onValueChange={(v) => setLocation(v === '-' ? '' : v)}>
                      <SelectTrigger id="export-location"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="-">The exports folder of the experiment</SelectItem>
                        {options!.locations.map((name) => <SelectItem key={name} value={name}>{name}</SelectItem>)}
                      </SelectContent>
                    </Select>
                  </div>
                )}
                {format !== 'directory' && (
                  <div className="flex items-start gap-2 sm:col-span-2">
                    <Checkbox id="export-compress" className="mt-0.5" checked={compress}
                      onCheckedChange={(on) => setCompress(on === true)} />
                    <Label htmlFor="export-compress" className="grid gap-0.5 font-normal">
                      <span>Compress the data files</span>
                      <span className="text-xs text-muted-foreground">
                        Smaller, and much slower. Not while a run is being taken: it takes the processor.
                      </span>
                    </Label>
                  </div>
                )}
              </div>

              <div className={`rounded-md border p-3 text-sm ${estimate && !fitsOnDisk(bytes, estimate) ? 'border-destructive/50' : ''}`}
                aria-live="polite">
                {estimate ? (
                  <>
                    <p className="font-medium">
                      {runCount(estimate.n_runs)}, about {chosenFiles(estimate, contents) + 6} files, {formatSize(bytes)}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {estimate.free_bytes !== null && <>{formatSize(estimate.free_bytes)} free on the disk it is written to; {formatSize(estimate.reserve_bytes)} are kept free for data taking. </>}
                      {!location && options ? `Removed after ${options.keep_days} days.` : ''}
                    </p>
                    {estimate.skipped.map((s) => (
                      <p key={s.run_number} className="mt-1 text-xs text-amber-700 dark:text-amber-400">
                        Run {s.run_number} is {s.reason} and is left out.
                      </p>
                    ))}
                    {estimate.left_out > 0 && (
                      <p className="mt-1 text-xs text-muted-foreground">
                        {estimate.left_out} {estimate.left_out === 1 ? 'file' : 'files'} in the run directories that the acquisition did not write {estimate.left_out === 1 ? 'is' : 'are'} not exported.
                      </p>
                    )}
                  </>
                ) : !estimateProblem && (
                  <p className="flex items-center gap-2 text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Working out the size…</p>
                )}
                {problem && problem !== 'Working out the size…' && (
                  <p role="alert" className="flex items-start gap-2 text-destructive">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /> {problem}
                  </p>
                )}
              </div>

              <DialogFooter className="gap-2 sm:items-center sm:justify-between">
                <p className="min-w-0 text-xs text-muted-foreground">
                  Only the table of these runs:{' '}
                  <button type="button" className="underline underline-offset-2" disabled={!estimate} onClick={() => table('csv')}>runs.csv</button>
                  {' · '}
                  <button type="button" className="underline underline-offset-2" disabled={!estimate} onClick={() => table('json')}>runs.json</button>
                </p>
                <div className="flex shrink-0 flex-wrap justify-end gap-2 sm:flex-nowrap">
                  {isExperimentAdmin && (
                    <Button type="button" variant="outline" disabled={!ready || busy} onClick={() => setDepositing(true)}>
                      <Upload className="mr-1.5 h-4 w-4" /> Deposit in a repository…
                    </Button>
                  )}
                  <Button type="button" disabled={!ready || busy || !canOperate} onClick={start}>
                    {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <FolderOutput className="mr-1.5 h-4 w-4" />}
                    Start the export
                  </Button>
                </div>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>
      {depositing && estimate && (
        <DepositDialog open onOpenChange={(on) => { if (!on) { setDepositing(false); onOpenChange(false) } }}
          selection={{ runs: estimate.runs }} contents={contents} onBack={() => setDepositing(false)} />
      )}
    </>
  )
}

/** The second face of the dialog: how far the export is, and what to do with it once it is there. */
function ExportProgress({ job, busy, onStop, onDownload, onClose }: {
  job: ExportJob; busy: boolean; onStop: () => void; onDownload: () => void; onClose: () => void
}) {
  const done = job.status === 'done'
  return (
    <>
      <DialogHeader>
        <DialogTitle>{done ? 'The export is ready' : job.active ? 'Exporting…' : `Export: ${exportStateLabel(job).toLowerCase()}`}</DialogTitle>
        <DialogDescription>
          {job.description}. {job.active ? 'You can close this window: the export goes on, and is listed under Logbook, Exports.' : ''}
        </DialogDescription>
      </DialogHeader>
      {job.active && (
        <div className="grid gap-2">
          <Progress value={percent(job.done_bytes, job.total_bytes)} aria-label="Progress of the export" />
          <p className="text-sm tabular-nums">
            {job.status === 'waiting' ? 'Waiting for another export to finish.'
              : `${formatSize(job.done_bytes)} of ${formatSize(job.total_bytes)} (${percent(job.done_bytes, job.total_bytes)} %)`}
          </p>
          {job.current && <p className="truncate text-xs text-muted-foreground">{job.current}</p>}
        </div>
      )}
      {done && (
        <div className="grid gap-2 text-sm">
          <p className="flex items-center gap-2"><Check className="h-4 w-4 text-emerald-600" /> {job.outputs.length === 1 ? job.outputs[0].name : `${job.outputs.length} files`}, {formatSize(job.bytes)}</p>
          <p className="text-muted-foreground">
            On the acquisition computer in <code className="break-all">{job.directory}</code>
            {job.expires ? `, until ${new Date(job.expires).toLocaleDateString()}.` : '.'}
          </p>
          {!job.browser_download && job.downloadable && (
            <p className="text-muted-foreground">
              It is too large to download through this page. Copy it from that folder, or fetch it with
              a script (Logbook, Exports shows the command).
            </p>
          )}
        </div>
      )}
      {job.error && <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{job.error}</p>}
      <DialogFooter className="gap-2">
        {job.active && <Button type="button" variant="outline" onClick={onStop}>Stop the export</Button>}
        {done && job.browser_download && (
          <Button type="button" onClick={onDownload} disabled={busy}>
            {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Download className="mr-1.5 h-4 w-4" />} Download
          </Button>
        )}
        <Button type="button" variant={done && job.browser_download ? 'outline' : 'default'} onClick={onClose}>Close</Button>
      </DialogFooter>
    </>
  )
}
