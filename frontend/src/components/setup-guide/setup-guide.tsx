'use client'

/**
 * The setup guide: a new installation walked through in seven steps, each of
 * which can be skipped. Where it is, and whether it was finished or closed,
 * is kept by the server (server/app/services/setup_guide.py), so it carries
 * on in another browser and does not come back for the next administrator.
 * Only an administrator of the installation is ever shown it.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { ArrowLeft, ArrowRight, Check, CheckCircle2, Loader2, Save } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { useSite } from '@/store/site-store'
import { useDemo } from '@/store/demo-store'
import { getSetupGuide, saveExperimentTemplate, setSetupGuide, type GuideOutcome, type SetupGuide as Guide } from '@/lib/api'
import {
  clampStep, isLastStep, progress, serverSaid, stepState, stepsInOrder, type StepKey,
} from '@/lib/setup-guide'
import {
  HardwareStep, ModulesStep, NamesStep, PeopleStep, RunFieldsStep, StorageStep, TestStep,
  type StepProps, type StepSave,
} from '@/components/setup-guide/steps'

const STEP_COMPONENTS: Record<StepKey, React.ComponentType<StepProps>> = {
  names: NamesStep, modules: ModulesStep, hardware: HardwareStep, run_fields: RunFieldsStep,
  storage: StorageStep, people: PeopleStep, test: TestStep,
}

/** Remembered for the tab only: the dashboard sends an administrator here once, not on every visit. */
export const GUIDE_OPENED_KEY = 'setupGuideOpened'

export function SetupGuide() {
  const router = useRouter()
  const { toast } = useToast()
  const account = useAccount()
  const site = useSite()
  const demo = useDemo()
  const [guide, setGuide] = useState<Guide | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const save = useRef<StepSave | null>(null)
  const bind = useCallback((fn: StepSave | null) => { save.current = fn }, [])
  const top = useRef<HTMLHeadingElement>(null)

  useEffect(() => { document.title = `Setup guide · ${site.name}` }, [site.name])

  useEffect(() => {
    try { sessionStorage.setItem(GUIDE_OPENED_KEY, '1') } catch { /* private mode */ }
  }, [])

  useEffect(() => {
    if (account.isInstallationAdmin !== true) return
    let active = true
    getSetupGuide()
      // Opening this page is asking for the guide: one that was closed, or
      // never started, is taken up where it was.
      .then((g) => (g.status === 'never' || g.status === 'dismissed' ? setSetupGuide({ status: 'pending' }) : g))
      .then((g) => { if (active) setGuide(g) })
      .catch((error) => { if (active) setFailed(serverSaid(error, 'The setup guide could not be loaded. Is the DAQ server running?')) })
    return () => { active = false }
  }, [account.isInstallationAdmin])

  const steps = stepsInOrder(guide?.order)
  const current = clampStep(guide?.step, steps.length)

  async function record(change: Parameters<typeof setSetupGuide>[0]): Promise<Guide | null> {
    try {
      const saved = await setSetupGuide(change)
      setGuide(saved)
      return saved
    } catch (error) {
      toast({ title: 'The guide could not go on', description: serverSaid(error, 'The server did not answer.'), variant: 'destructive' })
      return null
    }
  }

  /** The index the server knows a step by (its own order, not this page's). */
  const serverIndex = (key: string) => Math.max(0, guide?.order.indexOf(key) ?? 0)

  async function leaveStep(outcome: GuideOutcome | null, to: number) {
    const key = steps[current].key
    const last = isLastStep(current, steps.length) && to > current
    const target = steps[Math.min(Math.max(to, 0), steps.length - 1)].key
    const moved = await record({
      ...(outcome ? { steps: { [key]: outcome } } : {}),
      ...(last ? { status: 'done' as const } : { step: serverIndex(target) }),
    })
    if (moved) top.current?.focus()
  }

  async function next() {
    setBusy(true)
    try {
      const outcome = save.current ? await save.current() : 'done'
      if (outcome !== false) await leaveStep(outcome, current + 1)
    } finally {
      setBusy(false)
    }
  }

  async function skip() {
    setBusy(true)
    try { await leaveStep('skipped', current + 1) } finally { setBusy(false) }
  }

  async function back() {
    setBusy(true)
    try { await leaveStep(null, current - 1) } finally { setBusy(false) }
  }

  async function notNow() {
    setBusy(true)
    if (await record({ status: 'dismissed' })) router.push('/dashboard')
    else setBusy(false)
  }

  // ── Who sees it ────────────────────────────────────────────────────────────
  if (account.role !== undefined && !account.isInstallationAdmin) {
    return (
      <Frame name={site.name}>
        <Card><CardContent className="space-y-3 pt-6">
          <p className="font-semibold">The setup guide is for the administrator of the installation.</p>
          <p className="text-sm text-muted-foreground">Nothing needs to be set up from your account.</p>
          <Button asChild><Link href="/dashboard">Go to the dashboard</Link></Button>
        </CardContent></Card>
      </Frame>
    )
  }
  if (failed) {
    return (
      <Frame name={site.name}>
        <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
        <Button asChild variant="outline"><Link href="/dashboard">Go to the dashboard</Link></Button>
      </Frame>
    )
  }
  if (!guide) {
    return (
      <Frame name={site.name}>
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading the setup guide…
        </p>
      </Frame>
    )
  }

  if (guide.status === 'done') {
    return (
      <Frame name={site.name} demo={demo.simulated}>
        <Finished guide={guide} onAgain={async () => { await record({ status: 'pending', restart: true }) }} />
      </Frame>
    )
  }

  const step = steps[current]
  const Step = STEP_COMPONENTS[step.key]
  const done = progress(guide.steps, steps)
  const last = isLastStep(current, steps.length)

  return (
    <Frame name={site.name} demo={demo.simulated}
      action={<Button variant="ghost" size="sm" disabled={busy} onClick={notNow}>Not now</Button>}>
      {/* Progress: a line that always fits, and the steps by name where there is room. */}
      <nav aria-label="Steps of the setup guide" className="grid gap-2">
        <div className="flex items-baseline justify-between gap-2 text-sm">
          <span className="font-medium">Step {current + 1} of {steps.length}</span>
          <span className="text-xs text-muted-foreground">{done.text}</span>
        </div>
        <ol className="flex gap-1">
          {steps.map((s, i) => {
            const state = stepState(i, current, guide.steps[s.key])
            return (
              <li key={s.key} className="min-w-0 flex-1">
                <button type="button" disabled={busy || i === current}
                  onClick={() => { setBusy(true); leaveStep(null, i).finally(() => setBusy(false)) }}
                  aria-current={state === 'current' ? 'step' : undefined}
                  title={`${s.title}${state === 'done' ? ' (done)' : state === 'skipped' ? ' (skipped)' : ''}`}
                  className="group grid w-full gap-1 rounded-sm text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                  <span className={`block h-1.5 rounded-full ${
                    state === 'current' ? 'bg-primary'
                      : state === 'done' ? 'bg-primary/50'
                      : state === 'skipped' ? 'bg-muted-foreground/40' : 'bg-muted'}`} />
                  <span className={`hidden truncate text-xs sm:block ${state === 'current' ? 'font-semibold text-foreground' : 'text-muted-foreground group-hover:text-foreground'}`}>
                    {state === 'done' && <Check className="mr-0.5 inline h-3 w-3" aria-hidden="true" />}
                    {s.short}
                  </span>
                  <span className="sr-only sm:hidden">{s.short}</span>
                </button>
              </li>
            )
          })}
        </ol>
      </nav>

      <Card>
        <CardContent className="grid gap-5 pt-6">
          <div>
            <h2 ref={top} tabIndex={-1} className="text-lg font-semibold outline-none">{step.title}</h2>
            <p className="mt-1 text-sm text-muted-foreground">{step.about}</p>
          </div>
          {/* key: a step starts from what the server has now, every time it is opened */}
          <Step key={step.key} guide={guide} bind={bind}
            goTo={(key) => { const i = steps.findIndex((s) => s.key === key); if (i >= 0) leaveStep(null, i) }} />
        </CardContent>
      </Card>

      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" disabled={busy || current === 0} onClick={back}>
          <ArrowLeft className="mr-1.5 h-4 w-4" /> Back
        </Button>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Button variant="ghost" disabled={busy} onClick={skip}>{last ? 'Skip the test' : 'Skip this step'}</Button>
          <Button disabled={busy} onClick={next}>
            {busy && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
            {last ? 'Finish' : 'Save and continue'}
            {!last && <ArrowRight className="ml-1.5 h-4 w-4" />}
          </Button>
        </div>
      </div>
    </Frame>
  )
}

/** The guide's own page frame: the name, the way out, one narrow column. */
function Frame({ name, action, demo = false, children }: {
  name: string; action?: React.ReactNode; demo?: boolean; children: React.ReactNode
}) {
  return (
    <div className="min-h-screen">
      {demo && (
        <p role="status" className="border-b border-warning/40 bg-warning/10 px-4 py-1.5 text-center text-xs">
          <span className="font-semibold">Demo mode</span> {'—'} simulated data. Nothing here is measured.
        </p>
      )}
      <main className="mx-auto grid w-full max-w-3xl gap-5 px-4 py-6 sm:py-10">
        <header className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold text-primary">{name}</p>
            <h1 className="text-xl font-semibold tracking-tight">Setup guide</h1>
          </div>
          {action}
        </header>
        {children}
      </main>
    </div>
  )
}

function Finished({ guide, onAgain }: { guide: Guide; onAgain: () => Promise<void> }) {
  const { toast } = useToast()
  const steps = stepsInOrder(guide.order)
  const [template, setTemplate] = useState<'idle' | 'saving' | 'saved'>('idle')
  const skipped = steps.filter((s) => guide.steps[s.key] !== 'done')

  async function saveTemplate() {
    try {
      setTemplate('saving')
      await saveExperimentTemplate()
      setTemplate('saved')
    } catch (error) {
      setTemplate('idle')
      toast({ title: 'The template was not saved', description: serverSaid(error, 'The server did not accept it.'), variant: 'destructive' })
    }
  }

  return (
    <>
      <Card>
        <CardContent className="grid gap-4 pt-6">
          <div className="flex items-start gap-3">
            <CheckCircle2 className="mt-0.5 h-6 w-6 shrink-0 text-success" aria-hidden="true" />
            <div>
              <h2 className="text-lg font-semibold">The installation is set up</h2>
              <p className="mt-1 text-sm text-muted-foreground">
                Runs are started on the Dashboard. Everything chosen here can be changed under Settings.
              </p>
            </div>
          </div>
          {skipped.length > 0 && (
            <p className="text-sm text-muted-foreground">
              Left for later: {skipped.map((s) => s.short.toLowerCase()).join(', ')}.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button asChild><Link href="/dashboard">Go to the dashboard</Link></Button>
            <Button variant="ghost" onClick={onAgain}>Go through the guide again</Button>
          </div>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="grid gap-3 pt-6">
          <div>
            <h2 className="text-sm font-semibold">Start new experiments the same way</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              Save these choices as the template for new experiments: the run types and parameters, the
              current module, the monitoring and notification settings. An experiment started later in a
              new directory then begins with them. Boards, runs and demo mode are not part of it.
            </p>
          </div>
          {template === 'saved' ? (
            <p className="flex items-center gap-2 text-sm font-medium text-success">
              <CheckCircle2 className="h-4 w-4" aria-hidden="true" /> Saved as the template for new experiments.
            </p>
          ) : (
            <div>
              <Button variant="outline" disabled={template === 'saving'} onClick={saveTemplate}>
                {template === 'saving' ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Save className="mr-1.5 h-4 w-4" />}
                Save these choices as the template for new experiments
              </Button>
            </div>
          )}
        </CardContent>
      </Card>
    </>
  )
}
