/**
 * The experiments of this installation (server: app/services/experiments.py)
 * — the list under Settings → Installation, and opening another one.
 *
 * The types and the small decisions the page makes, kept apart from the
 * component so they can be tested on their own.
 */
import { formatDate } from '@/lib/datetime'

export interface Experiment {
  /** What a request names it by: never its path. */
  id: string
  name: string
  directory: string
  /** The title its people gave it (Settings → Experiment description); '' when none. */
  title: string
  created: string | null
  last_opened: string | null
  archived: boolean
  /** The one the DAQ server is running now. */
  current: boolean
  /** Its folder is not there: a disk that is not mounted, a folder someone moved. */
  missing: boolean
  runs: number
  first_run: string | null
  last_run: string | null
  size_bytes?: number
  /** false: adding the files up took too long; it is at least size_bytes. */
  size_complete?: boolean
}

export interface Switching {
  possible: boolean
  reason: string | null
  /** Why the server cannot be sent to another experiment, in words. */
  message: string | null
}

export interface CurrentExperiment {
  id: string
  name: string
  title: string
  directory: string
}

export interface ExperimentList {
  experiments: Experiment[]
  /** The folder new experiments are made in. */
  base: string
  base_is_default: boolean
  switching: Switching
  current: CurrentExperiment
}

/** What to call an experiment: its title where it has one, else its name on the list. */
export function experimentLabel(e: { title?: string | null; name?: string | null; directory?: string | null }): string {
  return (e.title || '').trim() || (e.name || '').trim() || (e.directory || '').trim() || 'this experiment'
}

/** For the header: the title, else the folder's name; '' until known. */
export function headerExperiment(e: { title?: string; directory?: string } | undefined | null): string {
  if (!e) return ''
  return (e.title || '').trim() || (e.directory || '').trim()
}

const UNITS = ['B', 'kB', 'MB', 'GB', 'TB', 'PB']

export function sizeText(e: Pick<Experiment, 'size_bytes' | 'size_complete' | 'missing'>): string {
  if (e.missing || e.size_bytes === undefined) return ''
  let value = e.size_bytes
  let unit = 0
  while (value >= 1000 && unit < UNITS.length - 1) { value /= 1000; unit += 1 }
  const shown = unit === 0 ? String(value) : value >= 100 ? value.toFixed(0) : value.toFixed(1)
  return `${e.size_complete === false ? 'more than ' : ''}${shown} ${UNITS[unit]} on disk`
}

/** A date from the server: "2026-03-01 10:00:00" (the run database) or ISO. */
function day(text: string | null): string | null {
  if (!text) return null
  const when = new Date(text.replace(' ', 'T'))
  return Number.isNaN(when.getTime()) ? null : formatDate(when)
}

/** "3 runs, 1 Mar 2026 to 9 Mar 2026" / "No runs yet". */
export function runsText(e: Pick<Experiment, 'runs' | 'first_run' | 'last_run' | 'missing'>): string {
  if (e.missing) return 'Its folder is not there'
  if (!e.runs) return 'No runs yet'
  const count = `${e.runs} run${e.runs === 1 ? '' : 's'}`
  const first = day(e.first_run)
  const last = day(e.last_run)
  if (!first || !last) return count
  return first === last ? `${count}, ${first}` : `${count}, ${first} to ${last}`
}

/** Why "Open" is not offered for this one, or null when it is. */
export function cannotOpen(e: Pick<Experiment, 'current' | 'archived' | 'missing'>, switching: Switching,
                           runGoing: boolean): string | null {
  if (e.current) return 'This is the experiment that is open.'
  if (e.missing) return 'Its folder is not there (a disk that is not mounted?).'
  if (e.archived) return 'Take it out of the archive first.'
  if (!switching.possible) return switching.message || 'This server cannot open another experiment.'
  if (runGoing) return 'A run is going. Stop it first: opening another experiment restarts the DAQ server.'
  return null
}

/** The ones to show: the archive only when asked for; the open one always. */
export function visibleExperiments(all: Experiment[], showArchived: boolean): Experiment[] {
  return all.filter((e) => showArchived || !e.archived || e.current)
}

/** Why this cannot be a new experiment's name yet, or null. (The server decides; this saves a round trip.) */
export function newNameProblem(name: string, existing: Pick<Experiment, 'name' | 'archived'>[]): string | null {
  const tidy = name.trim().replace(/\s+/g, ' ')
  if (!tidy) return 'Give the experiment a name.'
  if (tidy.length > 80) return 'At most 80 characters.'
  if (!/[A-Za-z0-9]/.test(tidy.normalize('NFKD').replace(/[^\x00-\x7f]/g, ''))) {
    return 'Use some letters or digits: the name becomes a folder name.'
  }
  if (existing.some((e) => !e.archived && e.name.toLowerCase() === tidy.toLowerCase())) {
    return `There is already an experiment called ${tidy}.`
  }
  return null
}

/**
 * Wait for the DAQ server to come back in another experiment.
 *
 * `ask` asks the server which experiment it runs and may fail while the
 * server is away — that is expected and waited through. true once it answers
 * with the experiment wanted; false when `timeoutMs` passed first.
 */
export async function waitForExperiment(
  ask: () => Promise<{ id: string }>, wantedId: string,
  options: { timeoutMs?: number; everyMs?: number; sleep?: (ms: number) => Promise<void>; now?: () => number } = {},
): Promise<boolean> {
  const { timeoutMs = 120_000, everyMs = 1000, now = Date.now } = options
  const sleep = options.sleep ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  const deadline = now() + timeoutMs
  for (;;) {
    try {
      if ((await ask()).id === wantedId) return true
    } catch {
      /* between the two servers: nothing answers */
    }
    if (now() >= deadline) return false
    await sleep(everyMs)
  }
}
