'use client'

import { useCallback, useEffect, useState } from 'react'
import { Archive, ArchiveRestore, FolderOpen, FolderPlus, Loader2, Plus } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/checkbox'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { useToast } from '@/components/ui/use-toast'
import {
  addExistingExperiment, createExperiment, getCurrentExperiment, getRunStatus, listExperiments,
  openExperiment, setExperimentArchived, setExperimentsBase,
} from '@/lib/api'
import {
  cannotOpen, experimentLabel, newNameProblem, runsText, sizeText, visibleExperiments, waitForExperiment,
  type Experiment, type ExperimentList,
} from '@/lib/experiments'
import { formatDate } from '@/lib/datetime'

const said = (error: unknown, fallback: string): string =>
  (error as { response?: { data?: { message?: string } } })?.response?.data?.message || fallback

/**
 * Settings → Experiments (administrators of the installation): the
 * experiments this installation knows, a new one, the archive, and opening
 * another — for which the DAQ server stops and starts again in it.
 */
export function ExperimentsSettings() {
  const { toast } = useToast()
  const [list, setList] = useState<ExperimentList | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [runGoing, setRunGoing] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [showArchived, setShowArchived] = useState(false)

  const [name, setName] = useState('')
  const [creating, setCreating] = useState(false)
  const [existing, setExisting] = useState('')
  const [base, setBase] = useState('')

  // While the server is away: which experiment it is going to, and whether
  // it has taken too long.
  const [opening, setOpening] = useState<Experiment | null>(null)
  const [late, setLate] = useState(false)

  const load = useCallback(async () => {
    try {
      const data = await listExperiments()
      setList(data)
      setBase(data.base)
      setFailed(null)
    } catch (error) {
      setFailed(said(error, 'The experiments could not be loaded.'))
    }
    try {
      setRunGoing(Boolean(await getRunStatus()))
    } catch {
      /* the buttons then rely on the server's own refusal */
    }
  }, [])

  useEffect(() => { load() }, [load])

  /** One change to the list; the server's refusal is shown as it is. */
  async function change(key: string, action: () => Promise<unknown>, done: string, notDone: string) {
    try {
      setBusy(key)
      await action()
      toast({ title: done })
      return true
    } catch (error) {
      toast({ title: notDone, description: said(error, 'The server did not accept it.'), variant: 'destructive' })
      return false
    } finally {
      setBusy(null)
      await load()
    }
  }

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault()
    if (!list || newNameProblem(name, list.experiments)) return
    setCreating(true)
    const made = await change('new', () => createExperiment(name.trim()),
      `Experiment ${name.trim()} made`, 'The experiment was not made')
    if (made) setName('')
    setCreating(false)
  }

  async function open(experiment: Experiment) {
    try {
      setBusy(experiment.id)
      await openExperiment(experiment.id)
    } catch (error) {
      toast({ title: 'The experiment was not opened', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
      setBusy(null)
      await load()
      return
    }
    // The server has answered and is now stopping. Wait until it answers
    // again from the other experiment, then load every page afresh: nothing
    // this browser holds (runs, boards, settings) is that experiment's.
    setLate(false)
    setOpening(experiment)
    const back = await waitForExperiment(getCurrentExperiment, experiment.id, { timeoutMs: 120_000 })
    if (back) {
      window.location.assign('/dashboard')
      return
    }
    setLate(true)
    setBusy(null)
  }

  if (failed) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }
  if (!list) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading the experiments…
      </p>
    )
  }

  const shown = visibleExperiments(list.experiments, showArchived)
  const archivedCount = list.experiments.filter((e) => e.archived && !e.current).length
  const nameProblem = name.trim() ? newNameProblem(name, list.experiments) : null

  return (
    <>
      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Experiments</h3>
            <p className="text-sm text-muted-foreground">
              Each experiment is a folder on the DAQ computer with its own runs, settings and data.
              The DAQ server works in one of them at a time; its name is shown in the header.
            </p>
          </div>

          {!list.switching.possible && (
            <p className="rounded-md border bg-muted/30 p-3 text-sm">
              <span className="font-medium">Another experiment cannot be opened from here. </span>
              {list.switching.message}
            </p>
          )}

          <ul className="divide-y">
            {shown.map((experiment) => {
              const why = cannotOpen(experiment, list.switching, runGoing)
              const label = experimentLabel(experiment)
              const facts = [runsText(experiment), sizeText(experiment),
                experiment.last_opened && !experiment.current
                  ? `last opened ${formatDate(experiment.last_opened)}` : '']
                .filter(Boolean).join(' · ')
              return (
                <li key={experiment.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 first:pt-0 last:pb-0">
                  <div className="min-w-0 flex-1 basis-56">
                    <p className="truncate text-sm font-medium">
                      {label}
                      {experiment.current && <Badge className="ml-2">Open now</Badge>}
                      {experiment.archived && <Badge variant="outline" className="ml-2">Archived</Badge>}
                      {experiment.missing && <Badge variant="outline" className="ml-2 text-destructive">Folder missing</Badge>}
                    </p>
                    <p className="truncate font-mono text-xs text-muted-foreground" title={experiment.directory}>
                      {experiment.directory}
                    </p>
                    <p className="text-xs text-muted-foreground">{facts}</p>
                  </div>
                  {!experiment.current && (
                    <div className="flex gap-1">
                      {why ? (
                        <Button variant="outline" size="sm" className="h-9" disabled title={why}>
                          <FolderOpen className="mr-1.5 h-4 w-4" />
                          Open
                        </Button>
                      ) : (
                        <ConfirmAction
                          trigger={
                            <Button variant="outline" size="sm" className="h-9" disabled={busy !== null}>
                              <FolderOpen className="mr-1.5 h-4 w-4" />
                              Open
                            </Button>
                          }
                          variant="default"
                          title={`Open ${label}?`}
                          description={`The DAQ server stops and starts again in ${experiment.directory}. This takes about half a minute, and for that time the pages of everyone who is connected stop updating. Nobody is logged out. ${experimentLabel(list.current)} is left as it is and can be opened again from here.`}
                          confirmLabel="Restart the server in this experiment"
                          onConfirm={() => open(experiment)}
                        />
                      )}
                      {experiment.archived ? (
                        <Button variant="outline" size="sm" className="h-9" disabled={busy !== null}
                          onClick={() => change(experiment.id, () => setExperimentArchived(experiment.id, false),
                            `${label} is back on the list`, 'Not changed')}>
                          <ArchiveRestore className="mr-1.5 h-4 w-4" />
                          Unarchive
                        </Button>
                      ) : (
                        <ConfirmAction
                          trigger={
                            <Button variant="outline" size="sm" className="h-9" disabled={busy !== null}>
                              <Archive className="mr-1.5 h-4 w-4" />
                              Archive
                            </Button>
                          }
                          variant="default"
                          title={`Archive ${label}?`}
                          description="It is hidden from this list and cannot be opened until it is taken out of the archive. Nothing is deleted: its folder, runs and data stay exactly as they are."
                          confirmLabel="Archive"
                          onConfirm={() => { change(experiment.id, () => setExperimentArchived(experiment.id, true),
                            `${label} archived`, 'Not archived') }}
                        />
                      )}
                    </div>
                  )}
                  {why && !experiment.current && !experiment.archived && list.switching.possible && (
                    <p className="basis-full text-xs text-muted-foreground">{why}</p>
                  )}
                </li>
              )
            })}
          </ul>

          {archivedCount > 0 && (
            <div className="flex items-center gap-2">
              <Checkbox id="experiments-archived" checked={showArchived}
                onCheckedChange={(checked) => setShowArchived(checked === true)} />
              <Label htmlFor="experiments-archived" className="font-normal">
                Show the archive ({archivedCount})
              </Label>
            </div>
          )}
          <p className="text-xs text-muted-foreground">
            An experiment is never deleted from here. To remove one for good, delete its folder on the DAQ computer.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-4 pt-6">
          <form onSubmit={handleCreate} className="space-y-3">
            <div>
              <h3 className="text-sm font-semibold">New experiment</h3>
              <p className="text-sm text-muted-foreground">
                Makes a new folder in <span className="font-mono text-xs">{list.base}</span> with this
                laboratory&apos;s template as its first settings (Settings → Name, modules and template).
                It is not opened: the server stays where it is until you open it from the list.
              </p>
            </div>
            <div className="flex flex-wrap items-end gap-3">
              <div className="min-w-0 flex-1 basis-60 space-y-1.5">
                <Label htmlFor="experiment-name">Name</Label>
                <Input id="experiment-name" autoComplete="off" maxLength={80} placeholder="Carbon burning 2027"
                  value={name} onChange={(e) => setName(e.target.value)} aria-describedby="experiment-name-hint" />
              </div>
              <Button type="submit" disabled={creating || busy !== null || !name.trim() || !!nameProblem}>
                {creating ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Plus className="mr-1.5 h-4 w-4" />}
                Make the experiment
              </Button>
            </div>
            <p id="experiment-name-hint" className={`text-xs ${nameProblem ? 'text-destructive' : 'text-muted-foreground'}`}>
              {nameProblem ?? 'The folder is called after it, with dashes for spaces. A folder that already exists is never used.'}
            </p>
          </form>

          <form className="space-y-1.5 border-t pt-4"
            onSubmit={(e) => { e.preventDefault(); change('base', () => setExperimentsBase(base.trim()), 'Folder for new experiments changed', 'Not changed') }}>
            <Label htmlFor="experiments-base">Folder new experiments are made in</Label>
            <div className="flex flex-wrap gap-3">
              <Input id="experiments-base" className="min-w-0 flex-1 basis-60 font-mono text-xs" value={base}
                onChange={(e) => setBase(e.target.value)} />
              <Button type="submit" variant="outline" disabled={busy !== null || !base.trim() || base.trim() === list.base}>Save</Button>
            </div>
            <p className="text-xs text-muted-foreground">
              A folder on the DAQ computer, with its whole path. It is made if it is not there.
              {list.base_is_default && ' Not set yet: the folder next to the open experiment is used.'}
            </p>
          </form>

          <form className="space-y-1.5 border-t pt-4"
            onSubmit={async (e) => {
              e.preventDefault()
              if (await change('existing', () => addExistingExperiment(existing.trim()), 'Folder put on the list', 'Not added')) setExisting('')
            }}>
            <Label htmlFor="experiments-existing">Add an existing folder</Label>
            <div className="flex flex-wrap gap-3">
              <Input id="experiments-existing" className="min-w-0 flex-1 basis-60 font-mono text-xs" value={existing}
                placeholder="/data/experiments/2025-neon" onChange={(e) => setExisting(e.target.value)} />
              <Button type="submit" variant="outline" disabled={busy !== null || !existing.trim()}>
                <FolderPlus className="mr-1.5 h-4 w-4" />
                Add to the list
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              For an experiment that was taken before, or restored from a backup. The folder is not changed.
            </p>
          </form>
        </CardContent>
      </Card>

      {/* Cannot be closed while the server is away: there is nothing to go back to. */}
      <Dialog open={!!opening} onOpenChange={(isOpen) => { if (!isOpen && late) setOpening(null) }}>
        <DialogContent onInteractOutside={(e) => e.preventDefault()} onEscapeKeyDown={(e) => { if (!late) e.preventDefault() }}>
          <DialogHeader>
            <DialogTitle>{late ? 'The DAQ server has not come back' : `Opening ${opening ? experimentLabel(opening) : ''}…`}</DialogTitle>
            <DialogDescription>
              {late
                ? 'It was told to restart in the other experiment two minutes ago and does not answer yet. Look at the DAQ computer: its log is server.log in the folder of the experiment. This page will work again when the server is running.'
                : 'The DAQ server is stopping and starting again in the other experiment. This page reloads by itself when it is back; you stay logged in.'}
            </DialogDescription>
          </DialogHeader>
          {late ? (
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => window.location.reload()}>Try again</Button>
            </div>
          ) : (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> Waiting for the server…
            </p>
          )}
        </DialogContent>
      </Dialog>
    </>
  )
}
