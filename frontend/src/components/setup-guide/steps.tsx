'use client'

/**
 * The steps of the setup guide. Each one reads what is set now and saves
 * through the same request the Settings page uses for it (lib/api.ts); the
 * guide itself only keeps which step it is at (components/setup-guide/
 * setup-guide.tsx). The wording and the decisions are in lib/setup-guide.ts.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { CheckCircle2, Cpu, FlaskConical, HardDrive, Loader2, Play, Puzzle, TriangleAlert } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import { useToast } from '@/components/ui/use-toast'
import { BoardScan } from '@/components/board-scan'
import { UsersSettings } from '@/components/account-settings'
import useSiteStore from '@/store/site-store'
import useDemoStore, { useDemo } from '@/store/demo-store'
import { boardLabel } from '@/lib/board-label'
import {
  addBoard, getBoardConfiguration, getExperimentInfo, getRawHistogram, getRunFields, getRunStatus,
  getSaveData, getSetupStorage, getSiteSettings, setAutomaticBackups, setDemo, setExperimentInfo,
  setRunFields, setSaveData, setSiteSettings, startRun, stopRun,
  type DiscoveredBoard, type ExperimentInfo, type GuideOutcome, type RunField, type SetupGuide,
  type SiteSettings, type StorageInfo,
} from '@/lib/api'
import {
  creatorsFromNames, diskVerdict, fieldsInWords, hardwareAdvice, hardwareOutcome, matchingFieldSet,
  moduleWords, namesFromText, nextFreeBoardId, secondsLeft, serverSaid, siteNameProblem, spectrumBars,
  testVerdict, SITE_NAME_MAX, TEST_RUN_SECONDS, type HardwareChoice, type StepKey,
} from '@/lib/setup-guide'

/** What "Save and continue" does for the step on screen: the outcome to record, or false to stay. */
export type StepSave = () => Promise<GuideOutcome | false>

export interface StepProps {
  guide: SetupGuide
  /** The step tells the guide how to save it; null while there is nothing to save. */
  bind: (save: StepSave | null) => void
  goTo: (step: StepKey) => void
}

type Board = { id: string | number; name?: string; dpp?: string; simulated?: boolean; link_type?: string }

function Loading({ what }: { what: string }) {
  return (
    <p className="flex items-center gap-2 text-sm text-muted-foreground">
      <Loader2 className="h-4 w-4 animate-spin" /> Loading {what}…
    </p>
  )
}

function Problem({ children }: { children: React.ReactNode }) {
  return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{children}</p>
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">{children}</p>
}

/** The step's save always sees the latest state: bound once, read through a ref. */
function useBind(bind: StepProps['bind'], save: StepSave | null) {
  const latest = useRef(save)
  latest.current = save
  const has = save !== null
  useEffect(() => {
    bind(has ? () => (latest.current ? latest.current() : Promise.resolve('done')) : null)
    return () => bind(null)
  }, [bind, has])
}

// ── 1. Names ─────────────────────────────────────────────────────────────────

export function NamesStep({ bind }: StepProps) {
  const { toast } = useToast()
  const reloadSite = useSiteStore((s) => s.load)
  const [site, setSite] = useState<SiteSettings | null>(null)
  const [info, setInfo] = useState<ExperimentInfo | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [people, setPeople] = useState('')

  useEffect(() => {
    Promise.all([getSiteSettings(), getExperimentInfo()])
      .then(([s, e]) => {
        setSite(s); setInfo(e)
        setName(s.name); setTitle(e.title ?? ''); setDescription(e.description ?? '')
        setPeople((e.creators ?? []).map((c) => c.name).join('\n'))
      })
      .catch((error) => setFailed(serverSaid(error, 'The names could not be loaded.')))
  }, [])

  const nameProblem = siteNameProblem(name)

  useBind(bind, site && info ? async () => {
    if (nameProblem) {
      toast({ title: 'Not saved', description: nameProblem, variant: 'destructive' })
      return false
    }
    try {
      if (name.trim() !== site.name) {
        await setSiteSettings({ name: name.trim() })
        await reloadSite(true)
      }
      await setExperimentInfo({
        title: title.trim(), description: description.trim(),
        creators: creatorsFromNames(namesFromText(people), info.creators),
      })
      return 'done'
    } catch (error) {
      toast({ title: 'Not saved', description: serverSaid(error, 'The server did not accept it.'), variant: 'destructive' })
      return false
    }
  } : null)

  if (failed) return <Problem>{failed}</Problem>
  if (!site || !info) return <Loading what="the names" />

  return (
    <div className="grid gap-5">
      <div className="grid gap-1.5">
        <Label htmlFor="guide-site-name">Name of this installation or laboratory</Label>
        <Input id="guide-site-name" value={name} maxLength={SITE_NAME_MAX} onChange={(e) => setName(e.target.value)} />
        <p className="text-xs text-muted-foreground">
          Shown in the header of every page, in the browser tab and on the login page.
          {nameProblem && <span className="text-destructive"> {nameProblem}</span>}
        </p>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="guide-title">Title of the experiment</Label>
        <Input id="guide-title" value={title} maxLength={200} placeholder="For example: Detector tests, spring campaign"
          onChange={(e) => setTitle(e.target.value)} />
        <p className="text-xs text-muted-foreground">
          One experiment is one working directory on the DAQ computer. Its title is written into every run record.
        </p>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="guide-description">What it is about (optional)</Label>
        <Textarea id="guide-description" rows={3} value={description} onChange={(e) => setDescription(e.target.value)} />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="guide-people">People (optional)</Label>
        <Textarea id="guide-people" rows={3} value={people} placeholder={'One name per line'}
          onChange={(e) => setPeople(e.target.value)} />
        <p className="text-xs text-muted-foreground">
          Who takes the data. Their affiliation, ORCID and the licence of the data are added later under
          Settings, Experiment description.
        </p>
      </div>
    </div>
  )
}

// ── 2. Modules ───────────────────────────────────────────────────────────────

export function ModulesStep({ bind }: StepProps) {
  const { toast } = useToast()
  const reloadSite = useSiteStore((s) => s.load)
  const [site, setSite] = useState<SiteSettings | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [chosen, setChosen] = useState<Record<string, boolean>>({})

  useEffect(() => {
    getSiteSettings()
      .then((s) => {
        setSite(s)
        setChosen(Object.fromEntries(s.available_modules.map((m) => [m.key, s.modules[m.key] !== false])))
      })
      .catch((error) => setFailed(serverSaid(error, 'The modules could not be loaded.')))
  }, [])

  useBind(bind, site ? async () => {
    try {
      await setSiteSettings({ modules: chosen })
      await reloadSite(true)
      return 'done'
    } catch (error) {
      toast({ title: 'Not saved', description: serverSaid(error, 'The server did not accept it.'), variant: 'destructive' })
      return false
    }
  } : null)

  if (failed) return <Problem>{failed}</Problem>
  if (!site) return <Loading what="the modules" />

  return (
    <div className="grid gap-4">
      <ul className="grid gap-3">
        {site.available_modules.map((module) => {
          const words = moduleWords(module)
          return (
            <li key={module.key} className="flex items-start gap-3 rounded-md border p-3">
              <Checkbox id={`guide-module-${module.key}`} className="mt-0.5" checked={chosen[module.key] !== false}
                onCheckedChange={(checked) => setChosen((c) => ({ ...c, [module.key]: checked === true }))} />
              <Label htmlFor={`guide-module-${module.key}`} className="grid gap-1 font-normal">
                <span className="font-medium">{words.label}</span>
                <span className="text-sm text-muted-foreground">{words.what}</span>
              </Label>
            </li>
          )
        })}
      </ul>
      <p className="text-xs text-muted-foreground">
        Always there, whatever is chosen: run control, live spectra and waveforms, the logbook of runs,
        the beam current and charge, alerts. Not sure about one? Leave it on: it can be switched off
        later under Settings, Installation.
      </p>
    </div>
  )
}

// ── 3. Hardware ──────────────────────────────────────────────────────────────

const CHOICES: { key: HardwareChoice; icon: React.ElementType; title: string; text: string }[] = [
  { key: 'caen', icon: Cpu, title: 'I have a CAEN digitizer',
    text: 'Connected to this computer by USB, an optical link or an A4818 adapter.' },
  { key: 'other', icon: Puzzle, title: 'Another kind of hardware',
    text: 'A different digitizer, or your own instrument for the beam current.' },
  { key: 'demo', icon: FlaskConical, title: 'Just try it',
    text: 'No hardware needed: a simulated board with two detectors and a simulated beam.' },
]

export function HardwareStep({ bind }: StepProps) {
  const { toast } = useToast()
  const demo = useDemo()
  const storeDemo = useDemoStore((s) => s.set)
  const sis3316 = useSiteStore((s) => s.modules.sis3316 !== false)
  const [boards, setBoards] = useState<Board[] | null>(null)
  const [choice, setChoice] = useState<HardwareChoice | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const response = await getBoardConfiguration()
      setBoards(Array.isArray(response.data) ? response.data : [])
    } catch {
      setBoards([])
    }
  }, [])
  useEffect(() => { load() }, [load])

  // Open on what the experiment already is.
  useEffect(() => {
    if (choice !== null || boards === null || !demo.known) return
    if (demo.enabled || boards.some((b) => b.simulated)) setChoice('demo')
    else if (boards.length > 0) setChoice('caen')
  }, [boards, choice, demo.enabled, demo.known])

  useBind(bind, async () => hardwareOutcome(boards ?? []))

  async function tryIt() {
    try {
      setBusy(true)
      if (!demo.enabled) storeDemo(await setDemo(true))
      if (!(boards ?? []).some((b) => b.simulated)) {
        await addBoard({ id: String(nextFreeBoardId(boards ?? [])), simulated: true })
      }
      await load()
      demo.reload()
      toast({ title: 'Demo mode is on', description: 'A simulated board was added.' })
    } catch (error) {
      toast({ title: 'Demo mode could not be set up', description: serverSaid(error, 'The server did not accept it.'), variant: 'destructive' })
      demo.reload()
    } finally {
      setBusy(false)
    }
  }

  async function demoOff() {
    try {
      setBusy(true)
      storeDemo(await setDemo(false))
    } catch (error) {
      toast({ title: 'Not changed', description: serverSaid(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  async function addDiscovered(board: DiscoveredBoard, suggestedId: string) {
    try {
      await addBoard({ id: suggestedId, vme: board.vme, link_type: board.link_type, link_num: board.link_num,
                       dpp: board.dpp ?? 'DPP-PHA' })
      await load()
      toast({ title: `${board.model} added` })
    } catch (error) {
      toast({ title: 'Cannot add this board', description: serverSaid(error, 'The board did not answer.'), variant: 'destructive' })
    }
  }

  if (boards === null) return <Loading what="the boards" />

  const advice = choice ? hardwareAdvice(choice, demo.enabled, boards) : null
  const simulated = boards.filter((b) => b.simulated)

  return (
    <div className="grid gap-5">
      <div role="radiogroup" aria-label="What hardware do you have?" className="grid gap-3 sm:grid-cols-3">
        {CHOICES.map(({ key, icon: Icon, title, text }) => (
          <button key={key} type="button" role="radio" aria-checked={choice === key} onClick={() => setChoice(key)}
            className={`flex flex-col gap-1.5 rounded-lg border p-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
              choice === key ? 'border-primary bg-primary/5' : 'hover:bg-muted'}`}>
            <Icon className="h-5 w-5 text-primary" aria-hidden="true" />
            <span className="text-sm font-semibold">{title}</span>
            <span className="text-xs text-muted-foreground">{text}</span>
          </button>
        ))}
      </div>

      {boards.length > 0 && (
        <div className="rounded-md border bg-muted/30 p-3 text-sm">
          <p className="font-medium">Boards of this experiment</p>
          <ul className="mt-1 grid gap-0.5 text-muted-foreground">
            {boards.map((b) => (
              <li key={String(b.id)}>{boardLabel(b)} · {b.dpp}{b.simulated ? ' · Simulated' : ` · ${b.link_type ?? ''}`}</li>
            ))}
          </ul>
        </div>
      )}

      {advice && <Note>{advice}</Note>}

      {choice === 'caen' && (
        advice ? (
          demo.enabled && simulated.length === 0 && (
            <div><Button variant="outline" disabled={busy} onClick={demoOff}>Switch demo mode off</Button></div>
          )
        ) : (
          <div className="grid gap-3">
            <p className="text-sm text-muted-foreground">
              Switch the board on, connect it, then scan. Each board that answers can be added with one click.
              A board that is not found can be entered by hand on the{' '}
              <Link href="/board" className="underline underline-offset-2">Boards page</Link>; the guide keeps your place.
            </p>
            <BoardScan boards={boards as never[]} onUse={addDiscovered} onAdd={addDiscovered} />
          </div>
        )
      )}

      {choice === 'other' && (
        <div className="grid gap-2 text-sm">
          {sis3316 && (
            <p>
              A <strong>Struck SIS3316</strong> is supported: add it by its network address on the{' '}
              <Link href="/board" className="underline underline-offset-2">Boards page</Link>.
            </p>
          )}
          <p>
            An instrument that measures the <strong>beam current</strong> is added as a plug-in: one Python
            file with three functions (open, read, close). The file <code>doc/hardware-plugins.md</code> in
            the installation explains it step by step, and <code>doc/examples/current_module_example.py</code> is
            a working example to copy.
          </p>
          <p className="text-muted-foreground">
            Other digitizers need a readout written for them and are not a plug-in yet. Until yours is
            supported, you can go on with the guide and try the program with a simulated board.
          </p>
        </div>
      )}

      {choice === 'demo' && !advice && (
        <div className="grid gap-3 text-sm">
          <p>
            Demo mode adds a simulated board with two detectors (a germanium detector on channel 0, a
            scintillator on channel 1) and a simulated beam current. Runs start and stop, spectra fill,
            statistics have values. Every page says &quot;simulated data&quot; while it is on, and every such run is
            marked as simulated for good.
          </p>
          {demo.enabled && simulated.length > 0 ? (
            <p className="flex items-center gap-2 font-medium text-success">
              <CheckCircle2 className="h-4 w-4" aria-hidden="true" /> Demo mode is on and a simulated board is ready.
            </p>
          ) : (
            <div>
              <Button disabled={busy} onClick={tryIt}>
                {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <FlaskConical className="mr-1.5 h-4 w-4" />}
                Switch demo mode on and add a simulated board
              </Button>
            </div>
          )}
          <p className="text-xs text-muted-foreground">
            Demo mode belongs to this experiment directory. For real data later, make another experiment
            (Settings, Installation), or switch demo mode off under Settings and remove the simulated board.
          </p>
        </div>
      )}
    </div>
  )
}

// ── 4. Run parameters ────────────────────────────────────────────────────────

export function RunFieldsStep({ guide, bind }: StepProps) {
  const { toast } = useToast()
  const [fields, setFields] = useState<RunField[] | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  // 'keep': leave the experiment's list as it is.
  const [chosen, setChosen] = useState<string>('keep')

  useEffect(() => {
    getRunFields()
      .then((setup) => setFields(setup.fields))
      .catch((error) => setFailed(serverSaid(error, 'The run parameters could not be loaded.')))
  }, [])

  const sets = guide.run_field_sets
  const now = matchingFieldSet(fields ?? undefined, sets)

  useBind(bind, fields ? async () => {
    const set = sets.find((s) => s.key === chosen)
    if (!set) return 'done'
    try {
      await setRunFields({ fields: set.fields })
      return 'done'
    } catch (error) {
      toast({ title: 'Not saved', description: serverSaid(error, 'The server did not accept it.'), variant: 'destructive' })
      return false
    }
  } : null)

  if (failed) return <Problem>{failed}</Problem>
  if (!fields) return <Loading what="the run parameters" />

  const options = [
    { key: 'keep', label: 'Keep what is set now', description: fieldsInWords(fields), fields },
    ...sets.filter((s) => s.key !== now),
  ]

  return (
    <div className="grid gap-4">
      <div role="radiogroup" aria-label="What is recorded with each run" className="grid gap-3">
        {options.map((option) => (
          <button key={option.key} type="button" role="radio" aria-checked={chosen === option.key}
            onClick={() => setChosen(option.key)}
            className={`grid gap-1 rounded-lg border p-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
              chosen === option.key ? 'border-primary bg-primary/5' : 'hover:bg-muted'}`}>
            <span className="text-sm font-semibold">{option.label}</span>
            <span className="text-sm text-muted-foreground">{option.description}</span>
            {option.key !== 'keep' && option.fields.length > 0 && (
              <span className="text-xs text-muted-foreground">Recorded: {fieldsInWords(option.fields)}</span>
            )}
          </button>
        ))}
      </div>
      <p className="text-xs text-muted-foreground">
        A starting point only: parameters are added, renamed and removed under Settings, Run types and
        parameters. Runs already taken keep the values they were given.
      </p>
    </div>
  )
}

// ── 5. Storage ───────────────────────────────────────────────────────────────

export function StorageStep({ bind }: StepProps) {
  const { toast } = useToast()
  const [storage, setStorage] = useState<StorageInfo | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    getSetupStorage()
      .then(setStorage)
      .catch((error) => setFailed(serverSaid(error, 'The data directory could not be read.')))
  }, [])

  useBind(bind, async () => 'done')

  async function backups(on: boolean) {
    try {
      setBusy(true)
      const saved = await setAutomaticBackups(on)
      setStorage((s) => (s ? { ...s, automatic_backups: saved.automatic } : s))
    } catch (error) {
      toast({ title: 'Not changed', description: serverSaid(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  if (failed) return <Problem>{failed}</Problem>
  if (!storage) return <Loading what="the data directory" />

  const disk = diskVerdict(storage.free_bytes, storage.total_bytes)

  return (
    <div className="grid gap-5">
      <div className="grid gap-2 rounded-md border p-3">
        <p className="flex items-center gap-2 text-sm font-semibold">
          <HardDrive className="h-4 w-4 text-muted-foreground" aria-hidden="true" /> On the DAQ computer
        </p>
        <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_minmax(0,1fr)]">
          <dt className="text-muted-foreground">Experiment</dt>
          <dd className="break-all font-mono text-xs sm:text-sm">{storage.directory}</dd>
          <dt className="text-muted-foreground">Runs</dt>
          <dd className="break-all font-mono text-xs sm:text-sm">{storage.data_directory}</dd>
          <dt className="text-muted-foreground">Backups</dt>
          <dd className="break-all font-mono text-xs sm:text-sm">{storage.backups_directory}</dd>
        </dl>
        {disk.usedPercent !== null && (
          <div className="h-2 overflow-hidden rounded-full bg-muted" role="img" aria-label={`${disk.usedPercent} percent of the disk is in use`}>
            <div className={`h-full ${disk.state === 'low' ? 'bg-warning' : 'bg-primary'}`} style={{ width: `${disk.usedPercent}%` }} />
          </div>
        )}
        <p className={`text-sm ${disk.state === 'low' ? 'font-medium text-warning' : 'text-muted-foreground'}`}>{disk.text}</p>
        <p className="text-xs text-muted-foreground">
          The directory is the one of this experiment. For another disk, make an experiment there (Settings,
          Installation): each directory is an experiment of its own. Whether a run is saved at all is chosen with the
          Save switch next to the Start button.
        </p>
      </div>
      <div className="flex items-start gap-3 rounded-md border p-3">
        <div className="min-w-0 flex-1 space-y-1">
          <Label htmlFor="guide-backups" className="text-sm font-semibold">Back up the records every day</Label>
          <p className="text-sm text-muted-foreground">
            A small archive of the logbook, the settings, the calibrations and each run&apos;s record files,
            once a day; the newest {storage.keep_automatic} are kept. The large data files of the runs are
            not in it: copy those with whatever your laboratory uses for its data.
          </p>
        </div>
        <Switch id="guide-backups" checked={storage.automatic_backups} disabled={busy} onCheckedChange={backups} />
      </div>
    </div>
  )
}

// ── 6. People ────────────────────────────────────────────────────────────────

export function PeopleStep({ bind }: StepProps) {
  useBind(bind, async () => 'done')
  return (
    <div className="grid gap-4">
      <ul className="grid gap-1 text-sm text-muted-foreground">
        <li><strong className="text-foreground">Viewer</strong>: sees everything, changes nothing.</li>
        <li><strong className="text-foreground">Operator</strong>: starts and stops runs, changes settings.</li>
        <li><strong className="text-foreground">Administrator</strong>: also manages the accounts and the installation.</li>
      </ul>
      {/* The card of Settings → Users, as it is. */}
      <UsersSettings />
    </div>
  )
}

// ── 7. The test run ──────────────────────────────────────────────────────────

type TestState =
  | { phase: 'idle' }
  | { phase: 'running'; startedAt: number; left: number }
  | { phase: 'stopping' }
  | { phase: 'done'; counts: number }
  | { phase: 'failed'; why: string }

export function TestStep({ bind, goTo }: StepProps) {
  const demo = useDemo()
  const [boards, setBoards] = useState<Board[] | null>(null)
  const [state, setState] = useState<TestState>({ phase: 'idle' })
  const [picture, setPicture] = useState<{ bars: number[]; total: number; max: number }>({ bars: [], total: 0, max: 0 })
  // What has to be undone if the page is left mid-test.
  const live = useRef<{ running: boolean; restoreSave: boolean; timer: number | null }>(
    { running: false, restoreSave: false, timer: null })

  useEffect(() => {
    getBoardConfiguration()
      .then((response) => setBoards(Array.isArray(response.data) ? response.data : []))
      .catch(() => setBoards([]))
  }, [])

  const finish = useCallback(async () => {
    const now = live.current
    if (now.timer !== null) { window.clearInterval(now.timer); now.timer = null }
    if (now.running) {
      now.running = false
      try { await stopRun() } catch { /* said below, by the caller */ }
    }
    if (now.restoreSave) {
      now.restoreSave = false
      try { await setSaveData(true) } catch { /* the Save switch on the dashboard shows it */ }
    }
  }, [])

  // Leaving the step ends the test: a run nobody watches must not go on.
  useEffect(() => () => { finish() }, [finish])

  useBind(bind, async () => (state.phase === 'done' && state.counts > 0 ? 'done' : 'skipped'))

  const board = boards?.[0]
  const kind = String(board?.dpp ?? '').toUpperCase().endsWith('PSD') ? 'qlong' : 'energy'

  async function look(): Promise<number> {
    if (!board) return 0
    try {
      const drawn = spectrumBars(await getRawHistogram(String(board.id), 0, kind))
      setPicture(drawn)
      return drawn.total
    } catch {
      return 0
    }
  }

  async function start() {
    if (!board) return
    setPicture({ bars: [], total: 0, max: 0 })
    try {
      if (await getRunStatus()) {
        setState({ phase: 'failed', why: 'A run is going already. Stop it on the Dashboard, then try again.' })
        return
      }
      // The test leaves no run behind: saving is switched off for it and put back after.
      if (await getSaveData()) {
        await setSaveData(false)
        live.current.restoreSave = true
      }
      await startRun()
      live.current.running = true
    } catch (error) {
      await finish()
      setState({ phase: 'failed', why: serverSaid(error, 'The run did not start. The server log says why.') })
      return
    }
    const startedAt = Date.now()
    setState({ phase: 'running', startedAt, left: TEST_RUN_SECONDS })
    live.current.timer = window.setInterval(async () => {
      const left = secondsLeft(startedAt, Date.now())
      if (left > 0) {
        setState({ phase: 'running', startedAt, left })
        look()
        return
      }
      if (live.current.timer !== null) { window.clearInterval(live.current.timer); live.current.timer = null }
      setState({ phase: 'stopping' })
      const counts = await look()
      await finish()
      setState({ phase: 'done', counts })
    }, 1000)
  }

  if (boards === null) return <Loading what="the boards" />

  if (!board) {
    return (
      <div className="grid gap-3">
        <Note>There is no board yet, so there is nothing to take a run with.</Note>
        <div><Button variant="outline" onClick={() => goTo('hardware')}>Go to the hardware step</Button></div>
      </div>
    )
  }

  const simulated = board.simulated === true || demo.simulated
  const verdict = state.phase === 'done' ? testVerdict(state.counts, simulated) : null
  const busy = state.phase === 'running' || state.phase === 'stopping'

  return (
    <div className="grid gap-4">
      <p className="text-sm">
        A {TEST_RUN_SECONDS}-second run with <strong>{boardLabel(board)}</strong>
        {simulated ? ' (simulated)' : ''}, showing the spectrum of its channel 0 as it fills. Nothing is saved
        and no run number is used.
      </p>
      {demo.state?.problem && <Note>{demo.state.problem}</Note>}
      <div>
        <Button onClick={start} disabled={busy}>
          {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Play className="mr-1.5 h-4 w-4" />}
          {state.phase === 'running' ? `Running: ${state.left} s left`
            : state.phase === 'stopping' ? 'Stopping'
            : state.phase === 'idle' ? `Start a ${TEST_RUN_SECONDS}-second test run` : 'Run the test again'}
        </Button>
      </div>

      {(busy || state.phase === 'done') && (
        <div className="rounded-md border p-3">
          <div className="flex items-baseline justify-between gap-2 text-xs text-muted-foreground">
            <span>Spectrum of channel 0{simulated ? ' (simulated data)' : ''}</span>
            <span className="tabular-nums">{picture.total.toLocaleString('en-US')} counts</span>
          </div>
          <Spectrum bars={picture.bars} max={picture.max} />
        </div>
      )}

      {verdict && (
        <div role="status" className={`flex items-start gap-3 rounded-md border p-3 ${verdict.ok ? 'border-success/50 bg-success/10' : 'border-warning/40 bg-warning/10'}`}>
          {verdict.ok
            ? <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-success" aria-hidden="true" />
            : <TriangleAlert className="mt-0.5 h-5 w-5 shrink-0 text-warning" aria-hidden="true" />}
          <div>
            <p className="font-semibold">{verdict.title}</p>
            <p className="text-sm text-muted-foreground">{verdict.text}</p>
          </div>
        </div>
      )}
      {state.phase === 'failed' && <Problem>{state.why}</Problem>}
    </div>
  )
}

/** A small picture of a filling spectrum: bars on a square-root scale, so the continuum shows under the peaks. */
function Spectrum({ bars, max }: { bars: number[]; max: number }) {
  const height = 96
  if (bars.length === 0 || max <= 0) {
    return <p className="flex items-center justify-center text-sm text-muted-foreground" style={{ height }}>Waiting for the first counts…</p>
  }
  return (
    <svg viewBox={`0 0 ${bars.length} ${height}`} preserveAspectRatio="none" className="mt-2 block w-full text-primary"
      style={{ height }} role="img" aria-label="Energy spectrum of the test run">
      {bars.map((value, i) => {
        const h = value > 0 ? Math.max(1, Math.sqrt(value / max) * height) : 0
        return <rect key={i} x={i} y={height - h} width={0.9} height={h} fill="currentColor" />
      })}
    </svg>
  )
}
