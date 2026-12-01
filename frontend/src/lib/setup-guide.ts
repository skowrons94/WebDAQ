/**
 * The setup guide's logic, apart from its pages (components/setup-guide):
 * which step comes next, what the progress line says, what the hardware
 * choices lead to, how the test run's spectrum is drawn. No React and no
 * requests here, so it is tested on its own (tests/unit/setup-guide.test.ts).
 *
 * The state itself is the server's (server/app/services/setup_guide.py): a
 * guide finished or closed in one browser is finished or closed for everyone.
 */
import type { ExperimentCreator, GuideOutcome, GuideStatus, RunField, RunFieldSet } from '@/lib/api'

export type StepKey = 'names' | 'modules' | 'hardware' | 'run_fields' | 'storage' | 'people' | 'test'

export interface StepInfo {
  key: StepKey
  /** In the progress line: one or two words. */
  short: string
  title: string
  /** One sentence under the title: what this step is for. */
  about: string
}

// Described here in the order the server keeps (its `order` decides; a step
// this page does not know is left out, one the server dropped is not shown).
export const STEP_INFO: Record<StepKey, StepInfo> = {
  names: {
    key: 'names', short: 'Names', title: 'Name the laboratory and the experiment',
    about: 'The pages and every run record carry these names. All of it can be changed later.',
  },
  modules: {
    key: 'modules', short: 'Modules', title: 'Choose what this laboratory uses',
    about: 'A part that is switched off is not shown anywhere. Nothing is lost by switching one off, and it comes back when switched on.',
  },
  hardware: {
    key: 'hardware', short: 'Hardware', title: 'Connect the hardware',
    about: 'The boards that record the detector signals. Without hardware at hand, the program can be tried with a simulated board.',
  },
  run_fields: {
    key: 'run_fields', short: 'Run record', title: 'Choose what is recorded with each run',
    about: 'Every run has a number, its times, a type, a name and notes. These are the extra values the operator fills in when a run starts.',
  },
  storage: {
    key: 'storage', short: 'Data', title: 'Where the data goes',
    about: 'Each run is written to its own folder in the working directory of this experiment.',
  },
  people: {
    key: 'people', short: 'People', title: 'Add your colleagues',
    about: 'Everyone gets their own account, so the logbook says who did what. This can wait.',
  },
  test: {
    key: 'test', short: 'Test', title: 'Try a short run',
    about: 'Ten seconds of data, to see that everything is connected. The test is not saved.',
  },
}

/** The steps to show, in the server's order. */
export function stepsInOrder(order: readonly string[] | undefined): StepInfo[] {
  const known = (order ?? []).filter((key): key is StepKey => key in STEP_INFO)
  const keys = known.length > 0 ? known : (Object.keys(STEP_INFO) as StepKey[])
  return keys.map((key) => STEP_INFO[key])
}

/** A step index that exists, whatever was stored. */
export function clampStep(step: unknown, count: number): number {
  const n = typeof step === 'number' && Number.isFinite(step) ? Math.trunc(step) : 0
  return Math.min(Math.max(n, 0), Math.max(count - 1, 0))
}

export const isLastStep = (step: number, count: number): boolean => step >= count - 1

/** Whether the guide opens by itself: only an unfinished one, only for an administrator of the installation. */
export function opensByItself(status: GuideStatus | undefined, isInstallationAdmin: boolean | undefined): boolean {
  return isInstallationAdmin === true && status === 'pending'
}

export interface Progress {
  done: number
  skipped: number
  total: number
  /** 0–100, of the steps gone through (done or skipped). */
  percent: number
  text: string
}

export function progress(steps: Record<string, GuideOutcome> | undefined, order: readonly StepInfo[]): Progress {
  const outcomes = order.map((s) => steps?.[s.key])
  const done = outcomes.filter((o) => o === 'done').length
  const skipped = outcomes.filter((o) => o === 'skipped').length
  const total = order.length
  const percent = total ? Math.round(((done + skipped) / total) * 100) : 0
  const text = skipped
    ? `${done} of ${total} steps done, ${skipped} skipped`
    : `${done} of ${total} steps done`
  return { done, skipped, total, percent, text }
}

/** What a step looks like in the progress line. */
export function stepState(index: number, current: number, outcome: GuideOutcome | undefined):
  'current' | 'done' | 'skipped' | 'todo' {
  if (index === current) return 'current'
  return outcome ?? 'todo'
}

// ── Step 1: names ────────────────────────────────────────────────────────────

export const SITE_NAME_MAX = 40

/** Why a name cannot be saved, or null. The server has the last word. */
export function siteNameProblem(name: string): string | null {
  const clean = name.trim().split(/\s+/).join(' ')
  if (!clean) return 'Give the installation a name.'
  if (clean.length > SITE_NAME_MAX) return `At most ${SITE_NAME_MAX} characters.`
  return null
}

/** The people of an experiment as typed, one per line; empty lines and repeats dropped. */
export function namesFromText(text: string): string[] {
  const seen = new Set<string>()
  const names: string[] = []
  for (const line of text.split(/\r?\n/)) {
    const name = line.trim().split(/\s+/).join(' ')
    if (!name || seen.has(name.toLowerCase())) continue
    seen.add(name.toLowerCase())
    names.push(name)
  }
  return names
}

/**
 * The experiment's people after the guide's list was edited: someone who was
 * there already keeps their ORCID and affiliation (entered under Settings →
 * Experiment description), a new name is just a name.
 */
export function creatorsFromNames(names: readonly string[], existing: readonly ExperimentCreator[] = []): ExperimentCreator[] {
  const known = new Map(existing.map((c) => [c.name.trim().toLowerCase(), c]))
  return names.map((name) => known.get(name.toLowerCase()) ?? { name })
}

// ── Step 2: modules ──────────────────────────────────────────────────────────

/** Each module in plain words: what it is, and what it is for. */
const MODULE_WORDS: Record<string, { label: string; what: string }> = {
  monitoring: {
    label: 'Monitoring over time',
    what: 'Plots of count rates, beam current and other values against time, and alerts when one leaves its range. Needs a Graphite server (and Grafana for the alerts).',
  },
  elog: {
    label: 'ELOG logbook',
    what: 'Sends an entry for each run to the ELOG logbook server of your group. Only useful if you already run ELOG.',
  },
  sis3316: {
    label: 'Struck SIS3316 boards',
    what: 'Lets you add Struck SIS3316 digitizers, connected by network cable, next to CAEN boards.',
  },
  coincidences: {
    label: 'Coincidences',
    what: 'Spectra of events that arrive together in two detectors, built while the run is going.',
  },
  analysis: {
    label: 'Analysis',
    what: 'Peak fits, sums of runs and plots made from finished runs, without leaving the program.',
  },
  tuner: {
    label: 'Tuner',
    what: 'Step-by-step help for setting up a digitizer channel: threshold, shaping times, energy scale.',
  },
}

/** A module the guide has no words for (added by a later version) keeps the server's. */
export function moduleWords(module: { key: string; label: string; description: string }): { label: string; what: string } {
  return MODULE_WORDS[module.key] ?? { label: module.label, what: module.description }
}

// ── Step 3: hardware ─────────────────────────────────────────────────────────

export type HardwareChoice = 'caen' | 'other' | 'demo'

export interface BoardLike { id: string | number; simulated?: boolean }

/** The lowest board number not in use. */
export function nextFreeBoardId(boards: readonly BoardLike[]): number {
  const taken = new Set(boards.map((b) => String(b.id)))
  let next = 0
  while (taken.has(String(next))) next++
  return next
}

/**
 * What stands between a choice and going on with it, in the server's rules
 * (services/demo.py): real and simulated boards never take data together.
 */
export function hardwareAdvice(choice: HardwareChoice, demoOn: boolean, boards: readonly BoardLike[]): string | null {
  const simulated = boards.filter((b) => b.simulated === true).length
  const real = boards.length - simulated
  if (choice === 'demo') {
    if (real > 0) {
      return 'This experiment already has real boards. Demo mode is for an experiment of its own: make a new one under Settings, Installation to try it.'
    }
    return null
  }
  if (choice === 'caen') {
    if (simulated > 0) return 'This experiment has a simulated board. Remove it on the Boards page before adding a real one.'
    if (demoOn) return 'This experiment is in demo mode. Switch demo mode off to add a real board.'
  }
  return null
}

/** What the step did, for the guide's record. */
export function hardwareOutcome(boards: readonly BoardLike[]): GuideOutcome {
  return boards.length > 0 ? 'done' : 'skipped'
}

// ── Step 4: run parameters ───────────────────────────────────────────────────

/** The ready-made set the experiment's parameters are now, if they are one. */
export function matchingFieldSet(fields: readonly RunField[] | undefined, sets: readonly RunFieldSet[]): string | null {
  if (!fields) return null
  const now = fields.map((f) => f.key).join(',')
  return sets.find((set) => set.fields.map((f) => f.key).join(',') === now)?.key ?? null
}

/** "Beam energy (keV), Beam particle" — what a set records, in one line. */
export function fieldsInWords(fields: readonly RunField[]): string {
  if (fields.length === 0) return 'Nothing more than the run itself.'
  return fields.map((f) => (f.unit ? `${f.label} (${f.unit})` : f.label)).join(', ')
}

// ── Step 5: storage ──────────────────────────────────────────────────────────

export function formatBytes(bytes: number | null | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return 'unknown'
  const units = ['B', 'kB', 'MB', 'GB', 'TB', 'PB']
  let value = bytes
  let unit = 0
  while (value >= 1000 && unit < units.length - 1) { value /= 1000; unit++ }
  const digits = unit === 0 || value >= 100 ? 0 : 1
  return `${value.toFixed(digits)} ${units[unit]}`
}

// Below this a day of list-mode data may not fit.
export const LOW_DISK_BYTES = 20e9

export interface DiskVerdict {
  state: 'ok' | 'low' | 'unknown'
  /** 0–100 of the disk in use; null when unknown. */
  usedPercent: number | null
  text: string
}

export function diskVerdict(free: number | null | undefined, total: number | null | undefined): DiskVerdict {
  if (typeof free !== 'number' || typeof total !== 'number' || total <= 0) {
    return { state: 'unknown', usedPercent: null, text: 'The free space could not be read.' }
  }
  const usedPercent = Math.min(100, Math.max(0, Math.round(((total - free) / total) * 100)))
  const said = `${formatBytes(free)} free of ${formatBytes(total)}`
  if (free < LOW_DISK_BYTES) {
    return { state: 'low', usedPercent, text: `${said}. That is little: a long run with waveforms can fill it.` }
  }
  return { state: 'ok', usedPercent, text: `${said}.` }
}

// ── Step 7: the test run ─────────────────────────────────────────────────────

export const TEST_RUN_SECONDS = 10

export function secondsLeft(startedAt: number, now: number, duration: number = TEST_RUN_SECONDS): number {
  return Math.max(0, Math.ceil(duration - (now - startedAt) / 1000))
}

/**
 * A spectrum as the server sends it (a ROOT histogram: fArray with one
 * underflow and one overflow bin around the channels), reduced to a few bars
 * for a small picture. Empty channels at the top are cut off first, so the
 * picture shows the part of the scale that has counts.
 */
export function spectrumBars(histogram: unknown, bars: number = 120): { bars: number[]; total: number; max: number } {
  const raw = (histogram as { fArray?: unknown })?.fArray
  const empty = { bars: [] as number[], total: 0, max: 0 }
  if (!Array.isArray(raw) || raw.length < 3 || bars < 1) return empty
  const channels = raw.slice(1, -1).map((v) => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : 0))
  let last = channels.length - 1
  while (last > 0 && channels[last] === 0) last--
  const total = channels.reduce((sum, v) => sum + v, 0)
  if (total === 0) return empty
  // A little room above the last count, and never fewer channels than bars.
  const used = Math.min(channels.length, Math.max(bars, Math.ceil((last + 1) * 1.05)))
  const width = used / bars
  const out = new Array<number>(bars).fill(0)
  for (let i = 0; i < used; i++) out[Math.min(bars - 1, Math.floor(i / width))] += channels[i]
  return { bars: out, total, max: Math.max(...out) }
}

export type TestVerdict = { ok: boolean; title: string; text: string }

/** What the test showed, in words. */
export function testVerdict(counts: number, simulated: boolean, seconds: number = TEST_RUN_SECONDS): TestVerdict {
  if (counts > 0) {
    return {
      ok: true,
      title: 'Everything works',
      text: `${counts.toLocaleString('en-US')} counts in ${seconds} seconds`
        + (simulated ? ', from the simulated board.' : '.'),
    }
  }
  return {
    ok: false,
    title: 'The run worked, but nothing was counted',
    text: 'The run started and stopped, and no signal passed the threshold of the first channel. '
      + 'Check that a detector is connected and powered, then look at the channel settings under DAQ settings.',
  }
}

/** The server's own words for a refusal, when it gave any. */
export function serverSaid(error: unknown, fallback: string): string {
  const data = (error as { response?: { data?: { message?: unknown; error?: unknown } } })?.response?.data
  const said = data?.message ?? data?.error
  return typeof said === 'string' && said.trim() ? said : fallback
}
